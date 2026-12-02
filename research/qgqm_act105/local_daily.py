"""Read the approved local TDX archive and local Futu cash/split factor receipts."""
from __future__ import annotations

from collections import Counter
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import struct
from zipfile import ZipFile

import numpy as np

from .engine import TRADE, Tape
from .source import FIRST, LAST, fingerprint, require

ARCHIVE_SHA = "a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0"
RECORD_BYTES = 32
DAY_FIELDS = struct.Struct("<IIIIfI")
JSON_LEAF = re.compile(rb"\{[^{}]*\}")
EX_DATE = re.compile(rb'"ex_div_date"\s*:\s*"([0-9]{4}-[0-9]{2}-[0-9]{2})"')
CACHED_CODE = re.compile(rb'"code"\s*:\s*"([A-Za-z.0-9]+)"')
FUTU_HFQ_DOC = "https://openapi.futunn.com/futu-api-doc/quote/get-rehab.html"


def file_sha(path):
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(block)
    return {"bytes": path.stat().st_size, "sha256": digest.hexdigest()}


def _verified_object(path, expected_digest=None):
    raw = path.read_bytes()
    facts = fingerprint(raw)
    require(expected_digest is None or facts["sha256"] == expected_digest, "LOCAL_SOURCE_RECORD_SHA_MISMATCH")
    return json.loads(raw), {**facts, "path": str(path)}


def packed_day_index(calendar):
    require(calendar == tuple(sorted(set(calendar))) and (calendar[0], calendar[-1]) == (FIRST, LAST),
            "LOCAL_CALENDAR_FENCE")
    return {struct.pack("<I", int(day.replace("-", ""))): row for row, day in enumerate(calendar)}


def raw_day_records(raw, keys, evidence):
    require(len(raw) % RECORD_BYTES == 0, "TDX_DAY_MEMBER_INVALID_LENGTH")
    selected = {}
    # The four raw date-key octets are matched before numeric field unpacking.
    for offset in range(0, len(raw), RECORD_BYTES):
        row = keys.get(raw[offset:offset + 4])
        if row is None:
            continue
        require(row not in selected, "TDX_DAY_DUPLICATE_ALLOWED_DATE")
        selected[row] = DAY_FIELDS.unpack_from(raw, offset + 4)
    evidence["predecode_noncalendar_records_skipped"] += len(raw) // RECORD_BYTES - len(selected)
    evidence["daily_numeric_records_decoded"] += len(selected)
    return selected


def rehab_prefix(raw, expected_code, declared_rows, counts):
    """Inspect raw event date tokens and deserialize admitted factor records only."""
    found = CACHED_CODE.search(raw)
    code, market = expected_code.split(".")
    require(found is not None and found.group(1) in (expected_code.encode(), f"{market}.{code}".encode()),
            "REHAB_RESPONSE_CODE_MISMATCH")
    rows, seen = [], 0
    for match in JSON_LEAF.finditer(raw):
        block = match.group()
        day = EX_DATE.search(block)
        if day is None:
            continue
        seen += 1
        key = day.group(1)
        if key > LAST.encode():
            counts["rehab_later_rows_skipped_before_value_decode"] += 1
            continue
        row = json.loads(block)
        a, b = row["backward_adj_factorA"], row["backward_adj_factorB"]
        day_text = key.decode()
        require(date.fromisoformat(day_text).isoformat() == day_text, "INVALID_HFQ_EVENT_DATE")
        require(type(a) in (int, float) and math.isfinite(a) and a > 0
                and type(b) in (int, float) and math.isfinite(b), "INVALID_HFQ_EVENT_COEFFICIENT")
        rows.append((day_text, float(a), float(b)))
    require(seen == declared_rows and len({r[0] for r in rows}) == len(rows), "REHAB_RESPONSE_ROW_COUNT_OR_DUPLICATE")
    return sorted(rows)


def hfq_affine(calendar, factors):
    """Cumulatively compose ex-date backward transforms on their effective dates."""
    p, slope, offset = 0, 1.0, 0.0
    adjustments = []
    for day in calendar:
        while p < len(factors) and factors[p][0] <= day:
            _, a, b = factors[p]
            offset += slope * b
            slope *= a
            p += 1
        adjustments.append((slope, offset))
    return adjustments


def _rehab_state(symbol, universe, roots, audit):
    for root, checkpoint in zip(roots, universe, strict=True):
        record = checkpoint.get(symbol)
        if not record or record.get("status") not in ("OK", "EMPTY"):
            continue
        descriptor = record["response"]
        path = Path(descriptor["path"])
        if not path.is_file():
            continue
        require(path.parent == root / "responses" and path.resolve() == path,
                "REHAB_PATH_OUTSIDE_APPROVED_RESPONSES")
        raw = path.read_bytes()
        actual = sha256(raw).hexdigest()
        require(actual == descriptor["sha256"] and re.fullmatch(r"[0-9a-f]{64}\.json", path.name),
                "REHAB_RESPONSE_SHA_MISMATCH")
        key = symbol
        events = rehab_prefix(raw, key, record["row_count"], audit)
        return events, actual, record["status"]
    return None, None, "UNKNOWN_FACTOR_NO_VERIFIED_HISTORY"


def _member_path(symbol):
    code, market = symbol.split(".")
    market = market.lower()
    return f"{market}/lday/{market}{code}.day"


def _authenticate_member(metadata, archive, name, raw, digest):
    if metadata["kind"] == "archive_member":
        require(Path(metadata["path"]) == archive
                and metadata["member"].replace("\\", "/").lower() == name
                and (metadata["inventory_rows"] * RECORD_BYTES, metadata["member_sha256"]) == (len(raw), digest),
                "LOCAL_DAILY_ZIP_AND_CONFIG_MEMBER_DISAGREE")
        return
    require(metadata["kind"] == "day_bytes"
            and (metadata["bytes"], metadata["sha256"]) == (len(raw), digest),
            "LOCAL_DAILY_ZIP_AND_CONFIG_BYTES_DISAGREE")


def read_local_tape(calendar, ids, labels, authority_path, config_path, rehab_roots, audit, progress):
    keys = packed_day_index(calendar)
    authority, audit["history_authority"] = _verified_object(authority_path)
    require(authority["status"] == "ATTESTED_READY", "LOCAL_DAILY_AUTHORITY_UNREADY")
    binding = [item for item in authority["metadata_refs"] if item["role"] == "source_config"]
    require(len(binding) == 1 and Path(binding[0]["path"]) == config_path, "LOCAL_DAILY_CONFIG_NOT_BOUND")
    config, audit["source_config"] = _verified_object(config_path, binding[0]["sha256"])
    require(config["schema"] == "v4_a_retained_history_source_config_v1"
            and config["source_resolution"] == "ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2",
            "LOCAL_DAILY_CONFIG_SCHEMA")
    allowed = set(ids)
    configured = {item["code"]: item["sources"] for item in config["stocks"] if item["code"] in allowed}
    package = authority["approved_package"]
    archive = Path(package["path"])
    require(archive.resolve() == archive and package["sha256"] == ARCHIVE_SHA, "LOCAL_DAILY_ARCHIVE_SCOPE")
    audit["archive_zip"] = {**file_sha(archive), "path": str(archive),
                            "member_index_sha256": package["member_index_sha256"]}
    require(audit["archive_zip"]["sha256"] == ARCHIVE_SHA, "LOCAL_DAILY_ARCHIVE_SHA_MISMATCH")
    audit["rehab_checkpoints"] = []
    histories = []
    for root in rehab_roots:
        snapshot, origin = _verified_object(root / "checkpoint.json")
        require(snapshot["asof_date"] >= 20231229, "REHAB_CHECKPOINT_PREDATES_RESEARCH_CUTOFF")
        audit["rehab_checkpoints"].append({**origin, "capture_run_status": snapshot["status"]})
        histories.append(snapshot["symbols"])
    audit["rehab_formula_source"] = FUTU_HFQ_DOC
    audit["archive_primary_members"] = 0
    audit["config_allowed_symbols"] = len(configured)
    audit["volume_unit"] = "shares"
    audit["amount_unit"] = "TDX CNY / 1000 → SOP thousand CNY"
    audit["rehab_later_rows_skipped_before_value_decode"] = 0
    audit["predecode_noncalendar_records_skipped"] = 0
    audit["daily_numeric_records_decoded"] = 0
    audit["market_source_boundary"] = {"first": FIRST, "last": LAST, "sessions": len(calendar),
                                       "later_decoded_bytes": 0,
                                       "TDX_date_gate": "literal packed calendar date match before OHLCV decode",
                                       "rehab_date_gate": "lexical ex-date header before factor value decode"}
    tape = Tape.empty(calendar, ids, labels)
    factor_statuses, asset_rows, rehab_rows = Counter(), [], []
    coverage = Counter()
    with ZipFile(archive) as z:
        expected = {_member_path(symbol) for symbol in ids}
        accepted = {}
        for member in z.infolist():
            key = member.filename.replace("\\", "/").lower()
            if key in expected:
                require(key not in accepted, "DUPLICATE_LOCAL_DAILY_ZIP_MEMBER")
                accepted[key] = member
        require(set(accepted) == expected, "ALLOWED_STOCK_PHYSICAL_SOURCE_COVERAGE")
        for col, symbol in enumerate(ids):
            name = _member_path(symbol)
            member = accepted[name]
            raw = z.read(member)
            archive_digest = sha256(raw).hexdigest()
            metadata = {item["name"]: item for item in configured.get(symbol, ())}
            if "archive" in metadata:
                _authenticate_member(metadata["archive"], archive, name, raw, archive_digest)
            records = raw_day_records(raw, keys, audit)
            audit["archive_primary_members"] += 1
            if "native" in metadata:
                native = metadata["native"]
                path = Path(native["path"])
                require(path.parent == config_path.parent / "raw" and path.resolve() == path
                        and path.name == native["sha256"] + ".day" and native["kind"] == "day_bytes",
                        "LOCAL_NATIVE_DAY_PATH")
                raw_native = path.read_bytes()
                require((len(raw_native), sha256(raw_native).hexdigest()) == (native["bytes"], native["sha256"]),
                        "LOCAL_NATIVE_DAY_SHA")
                for row, candle in raw_day_records(raw_native, keys, audit).items():
                    if row not in records:
                        records[row] = candle
                        coverage["native_fallback_records"] += 1
            factors, factor_sha, factor_status = _rehab_state(symbol, histories, rehab_roots, audit)
            factor_statuses[factor_status] += 1
            rehab_rows.append([symbol, factor_status, factor_sha, len(factors) if factors is not None else None])
            asset_rows.append([symbol, name, len(raw), archive_digest, len(records)])
            if not records:
                coverage["symbols_no_in_window_rows"] += 1
            elif factors is None:
                coverage["unusable_records_no_verified_factor_history"] += len(records)
            else:
                transforms = hfq_affine(calendar, factors)
                coverage["symbols_hfq_eligible"] += 1
                coverage["rehab_events_from_pre_warmup"] += sum(item[0] < FIRST for item in factors)
                coverage["rehab_events_inside_daily_window"] += sum(item[0] >= FIRST for item in factors)
                for row, candle in records.items():
                    opening, high, low, close, amount, volume = candle
                    if not (0 < low <= min(opening, close) <= max(opening, close) <= high and volume > 0):
                        coverage["unusable_invalid_or_zero_volume_daily_records"] += 1
                        continue
                    slope, offset = transforms[row]
                    vector = tuple(raw_price * slope / 100 + offset for raw_price in (opening, high, low, close))
                    if not all(math.isfinite(value) and value > 0 for value in vector):
                        coverage["unusable_invalid_HFQ_records"] += 1
                        continue
                    tape.opening[row, col], tape.high[row, col], tape.low[row, col], tape.close[row, col] = vector
                    tape.volume[row, col] = volume
                    tape.amount[row, col] = amount / 1000 if math.isfinite(amount) and amount >= 0 else np.nan
                    tape.state[row, col] = TRADE
                    coverage["valid_hfq_daily_rows"] += 1
            if (col + 1) % 500 == 0 or col + 1 == len(ids):
                progress(col + 1, len(ids), dict(coverage))
    audit["rehab_symbol_status"] = dict(factor_statuses)
    audit["coverage"] = dict(coverage)
    audit["selected_member_fingerprints"] = fingerprint(json.dumps(asset_rows, separators=(",", ":")).encode())
    audit["selected_rehab_fingerprints"] = fingerprint(json.dumps(rehab_rows, separators=(",", ":")).encode())
    audit["halt_evidence"] = "OFFICIAL_DAILY_HALT_UNAVAILABLE_ABSENT_BARS_UNKNOWN"
    return tape
