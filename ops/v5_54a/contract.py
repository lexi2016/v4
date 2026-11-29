"""Build and validate a complete, immutable V5-54A research version."""

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

DATE = "2026-11-27"
GENERATION = "ef7f12caa2f67a4a4f26d775d99735b5a9d2845d919087a689d99df6b6322329"
R02_ID = "14xCNoRsYIc-n4twjKBMf_rZMqzjhboRS"
R02_SHA = "f5297f6514c978f1ab9ce849b23eaafacab5e4b86d78d896aef5a831614b5ad6"
BUILD = "V5-54A-20261127-ISOLATED-R01"
MANIFEST = "V5_54A_PV_EXT_20261127_MANIFEST_ISOLATED.json"
DRAFT = "preupload_isolated_manifest.json"
PROJECTION = "V5_54A_FIVE_DAY_PROJECTION_20261127_ISOLATED.json"
PART_LIMIT = 2_097_152
PART_COUNT_LIMIT = 4
SYMBOL_LIMIT = 1_000
PROJECTION_LIMIT = 1_048_576

SAFETY = {
    "RESEARCH_ONLY": True,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}
PART_KEYS = (
    "version", "D", "O", "T", "generation", "QFQ_ASOF", "rule_hash",
    "rule_hashes", "input_binding", "payload_contract", "safety",
)
SYMBOL = re.compile(r"\d{6}\.(SH|SZ|BJ)\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
DRIVE_ID = re.compile(r"[A-Za-z0-9_-]{10,}\Z")


class Refused(ValueError):
    """No member of a refused version may be exposed as accepted."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def descriptor(raw):
    return {"bytes": len(raw), "sha256": sha256(raw)}


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "DUPLICATE_JSON_KEY")
        value[key] = item
    return value


def forbid_constant(token):
    raise Refused(f"INVALID_JSON_CONSTANT:{token}")


def decode(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=forbid_constant)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Refused("INVALID_UTF8_JSON") from exc


def part_name(index):
    return f"V5_54A_PV_EXT_20261127_PART{index:02}.json"


def part_id(index):
    return f"{BUILD}/PART{index:02}"


def row_parts(rows, shared):
    """Pack complete rows with actual UTF-8 costs and at least two real parts."""
    packed = []
    deferred = []
    index = 1
    current = []
    empty_bytes = len(encode({**shared, "part_id": part_id(index), "rows": []}))
    size = empty_bytes
    for row in rows:
        if sum(map(len, packed)) + len(current) >= SYMBOL_LIMIT:
            deferred.append(row["symbol"])
            continue
        row_bytes = len(encode(row)) - 1
        if empty_bytes + row_bytes > PART_LIMIT:
            deferred.append(row["symbol"])
            continue
        cost = row_bytes + bool(current)
        if size + cost > PART_LIMIT:
            if index == PART_COUNT_LIMIT:
                deferred.append(row["symbol"])
                continue
            packed.append(current)
            index += 1
            current = []
            size = empty_bytes
            cost = row_bytes
        current.append(row)
        size += cost
    if current:
        packed.append(current)
    if len(packed) == 1 and len(packed[0]) > 1:
        split = len(packed[0]) // 2
        packed = [packed[0][:split], packed[0][split:]]
    require(2 <= len(packed) <= PART_COUNT_LIMIT, "PART_COUNT")
    return packed, deferred


def encode_parts(packed, shared):
    mapping = {}
    parts = {}
    entries = []
    for index, rows in enumerate(packed, 1):
        name = part_name(index)
        logical_id = part_id(index)
        raw = encode({**shared, "part_id": logical_id, "rows": rows})
        require(0 < len(raw) <= PART_LIMIT, "PART_TOO_LARGE")
        for row in rows:
            symbol = row["symbol"]
            require(symbol not in mapping, "DUPLICATE_SYMBOL")
            mapping[symbol] = logical_id
        parts[name] = raw
        entries.append({"id": logical_id, "path": name, "symbol_count": len(rows), **descriptor(raw)})
    return parts, entries, mapping


def validate_row(row, dates, columns, anchor_columns):
    require(isinstance(row, dict) and SYMBOL.fullmatch(str(row.get("symbol", ""))), "INVALID_SYMBOL")
    candles = row.get("daily_bars")
    require(isinstance(candles, list) and len(candles) == 60, "INVALID_SLOTS")
    require(all(isinstance(bar, list) and len(bar) == len(columns) and bar[0] == day
                for bar, day in zip(candles, dates, strict=True)), "INVALID_SLOTS")
    anchors = row.get("out_of_window_anchors")
    require(isinstance(anchors, dict) and anchor_columns.keys() <= anchors.keys(), "INVALID_ANCHORS")
    for name, fields in anchor_columns.items():
        anchor = anchors[name]
        require((name != "frozen_asof" and anchor is None) or
                (isinstance(anchor, list) and len(anchor) == len(fields)), "INVALID_ANCHORS")
    missing_anchor = any(anchors[name] is None for name in ("last_n_high", "last_n_low", "last_b1_or_key_k"))
    expected = ("OHLCV_ONLY", "ANCHOR_UNKNOWN") if missing_anchor else ("OHLCV_WITH_ANCHORS", "ANCHOR_KNOWN")
    require((row.get("supply_mode"), row.get("anchor_status")) == expected, "INVALID_ANCHOR_STATUS")


def validate(folder, expected_sha256, request, now, *, preupload=False):
    """Bind the external trust digest, request deadline and every part before returning rows."""
    folder = Path(folder)
    path = folder / (DRAFT if preupload else MANIFEST)
    require(path.is_file(), "MISSING_MANIFEST")
    return validate_bytes(folder, path.read_bytes(), expected_sha256, request, now, preupload=preupload)


def validate_bytes(folder, raw, expected_sha256, request, now, *, preupload=False):
    expires = request.get("expires_at")
    require(isinstance(expires, datetime) and isinstance(now, datetime)
            and expires.utcoffset() is not None and now.utcoffset() is not None, "INVALID_REQUEST_CLOCK")
    require(now < expires, "EXPIRED_REQUEST")
    require(sha256(raw) == expected_sha256, "MANIFEST_SHA256")
    manifest = decode(raw)
    require(isinstance(manifest, dict), "INVALID_MANIFEST")
    require(manifest.get("version") == BUILD and manifest.get("D") == DATE
            and manifest.get("generation") == GENERATION and manifest.get("QFQ_ASOF") == DATE,
            "FROZEN_IDENTITY")
    require(manifest.get("safety") == SAFETY and all(type(manifest["safety"][key]) is bool for key in SAFETY),
            "INVALID_SAFETY")
    require(all(manifest.get(key) is not None and manifest[key] == request.get(key)
                for key in ("version", "D", "O", "T", "generation")), "REQUEST_SCOPE")
    require(all(key in manifest for key in PART_KEYS), "INCOMPLETE_MANIFEST")
    entries = manifest.get("parts")
    require(isinstance(entries, list) and 2 <= len(entries) <= PART_COUNT_LIMIT
            and manifest.get("part_count") == len(entries), "PART_COUNT")
    payload = manifest["payload_contract"]
    require(isinstance(payload, dict), "INVALID_PAYLOAD_CONTRACT")
    dates = payload.get("trade_days")
    columns = payload.get("daily_bar_columns")
    anchors = payload.get("out_of_window_anchor_columns")
    require(isinstance(dates, list) and len(dates) == 60 and all(type(day) is int for day in dates)
            and dates == sorted(set(dates)) and dates[-1] == 20261127, "INVALID_CALENDAR")
    require(columns == ["date", "open", "high", "low", "close", "pct_chg", "volume", "amount",
                        "zge_white_line", "zge_yellow_line"], "INVALID_BAR_COLUMNS")
    required_anchors = {"last_n_high": 3, "last_n_low": 3, "last_b1_or_key_k": 5, "frozen_asof": 13}
    require(isinstance(anchors, dict) and anchors.keys() == required_anchors.keys()
            and all(isinstance(anchors[key], list) and len(anchors[key]) == size
                    for key, size in required_anchors.items()), "INVALID_ANCHOR_COLUMNS")
    mapping = {}
    rows = []
    drive_ids = set()
    for index, entry in enumerate(entries, 1):
        name = part_name(index)
        logical_id = part_id(index)
        require(isinstance(entry, dict) and entry.get("id") == logical_id and entry.get("path") == name, "INVALID_PART_ID")
        if "drive_id" in entry:
            drive = entry["drive_id"]
            require(isinstance(drive, str) and DRIVE_ID.fullmatch(drive)
                    and drive not in drive_ids, "INVALID_DRIVE_BINDING")
            drive_ids.add(drive)
        part_path = folder / name
        require(part_path.is_file(), "MISSING_PART")
        with part_path.open("rb") as stream:
            body = stream.read(PART_LIMIT + 1)
        require(len(body) <= PART_LIMIT, "PART_TOO_LARGE")
        require(len(body) == entry.get("bytes"), "PART_BYTES")
        require(sha256(body) == entry.get("sha256"), "PART_SHA256")
        part = decode(body)
        require(isinstance(part, dict) and part.get("part_id") == logical_id, "INVALID_PART_ID")
        require(part.get("generation") == manifest["generation"], "MIXED_GENERATION")
        require(all(part.get(key) == manifest[key] for key in PART_KEYS), "PART_SCOPE")
        items = part.get("rows")
        require(isinstance(items, list) and 0 < len(items) == entry.get("symbol_count") and type(entry["symbol_count"]) is int, "PART_SYMBOL_COUNT")
        for row in items:
            validate_row(row, dates, columns, anchors)
            symbol = row["symbol"]
            require(symbol not in mapping, "DUPLICATE_SYMBOL")
            mapping[symbol] = logical_id
        rows.extend(items)
        require(len(rows) <= SYMBOL_LIMIT, "SYMBOL_LIMIT")
    require(len(drive_ids) == (0 if preupload else len(entries)), "INCOMPLETE_DRIVE_BINDING")
    require(manifest.get("symbol_to_part") == mapping and manifest.get("symbol_count") == len(mapping),
            "SYMBOL_MAP")
    return rows
