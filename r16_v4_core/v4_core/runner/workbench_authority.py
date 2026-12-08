"""Read one protected, current-generation A-panel export for the native workbench."""

from decimal import Decimal, InvalidOperation
from functools import lru_cache
from hashlib import sha256
from math import isfinite
from pathlib import Path
from types import ModuleType

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workbench import APPROVED_FORMULA_SHA256, FORMULA_LABELS, SAFETY_FLAGS
from v4_core.contracts.workflows import SHA256, timestamp
from v4_core.runner.a_daily_verified_backfill import verify_managed_backfill_reference
from v4_core.runner.native_capture import _object, _read_local
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_original_chart import (
    ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, chart_rows_sha256, valid_original_item,
)

MANAGED_SCHEMA = "v4.native_workbench_session_input.v2"
AUTHORITY_SCHEMA = "v4.native_a_panel_workbench_export.v1"
PREFIX_SCHEMA = "v4.native_a_panel_workbench_prefix.v1"
STOCK_DETAIL_ROLE = "stock_detail_prefixes"
ROSTER_SCHEMA = "V4_WORKBENCH_FORMULA_GROUP_OVERRIDE_V1"
OFFICIAL_CLOSE_RANK_BASIS = "CLOSE_GAIN_DESC_SYMBOL_ASC"
ASSETS = Path(__file__).resolve().with_name("authority_assets")
FORMULA_ASSET = "USER_MAIN_CHART_FORMULA_MESSAGE_EXACT_UTF8.txt"
MAX_PREFIX_ROWS = 16_384
OHLC = ("open", "high", "low", "close")
PREFIX_FIELDS = {"trade_date", *OHLC, "vol", "amount_cny"}
RECEIPT_FIELDS = {
    "schema", "market", "producer", "source_date", "observation_date", "generation", "input_sha256", "source_timestamp",
    "selector_sha256", "security_master_sha256", "adjusted_history_sha256", "adjustment_sha256",
    "formula_evaluation_sha256", "numeric_manifest_sha256", "price_basis", "volume_basis", "amount_basis",
    "session_rows_sha256", "group_rosters",
    "members", *SAFETY_FLAGS,
}
PREFIX_RECEIPT_FIELDS = {"schema", "market", "source_date", "generation", "input_sha256", "symbol", "bars", *SAFETY_FLAGS}



def validate_workbench_number(value, *, positive=False):
    if type(value) not in (int, float) or not isfinite(value) or (value <= 0 if positive else value < 0):
        raise ValueError("WORKBENCH_NUMERIC_EVIDENCE_INVALID")
    return value


def validate_workbench_history(symbol, rows, session_row, day):
    if not isinstance(rows, list) or not rows or len(rows) > 2048:
        raise ValueError(f"WORKBENCH_HISTORY_UNBOUND:{symbol}")
    bars = []
    for row in rows:
        row_date = trade_date(row["trade_date"])
        if row_date > day or bars and row_date <= bars[-1]["trade_date"]:
            raise ValueError(f"WORKBENCH_HISTORY_DATE_INVALID:{symbol}")
        prices = {field: validate_workbench_number(row[field], positive=True) for field in ("open", "high", "low", "close")}
        if not (prices["low"] <= min(prices["open"], prices["close"])
                <= max(prices["open"], prices["close"]) <= prices["high"]):
            raise ValueError(f"WORKBENCH_HISTORY_OHLC_INVALID:{symbol}")
        bars.append({"trade_date": row_date, **prices, "volume": validate_workbench_number(row["volume"]),
                     "amount_cny": validate_workbench_number(row["amount_cny"])})
    if bars[-1]["trade_date"] != day or bars[-1]["close"] != session_row["close"]:
        raise ValueError(f"WORKBENCH_HISTORY_END_BAR_UNBOUND:{symbol}")
    return bars

def _safe(value):
    return all(type(value.get(key)) is type(expected) and value[key] == expected for key, expected in SAFETY_FLAGS.items())


def _sha(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def _digest(value):
    return sha256(json_bytes(value)).hexdigest()


def _path(day, generation, digest):
    return f"native_inputs/{day}/authority/{generation}/{digest}.json"


def _input_binding(value):
    ref = value.get("authority_panel")
    if not isinstance(ref, dict) or set(ref) != {"generation", "input_sha256", "sha256"} or not all(map(_sha, ref.values())):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_UNBOUND")
    if value.get("history") or "original_d35c" in value["source_refs"]:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_LEGACY_INPUT_FORBIDDEN")
    return ref


def read_authority_manifest(data_root, day, observation, value):
    """Open only the directly signed current-day export, never CURRENT or history fragments."""
    ref = _input_binding(value)
    raw = _read_local(data_root, _path(day, ref["generation"], ref["sha256"]), ref["sha256"])
    manifest = _object(raw)
    refs = value["source_refs"]
    evaluation = refs["formula_evaluation"]
    expected = {
        "schema": AUTHORITY_SCHEMA, "market": "A", "producer": "CANONICAL_A_PANEL_AUTHORITY",
        "source_date": day, "observation_date": observation, "generation": ref["generation"],
        "input_sha256": ref["input_sha256"], "selector_sha256": refs["selector_close"]["sha256"],
        "security_master_sha256": refs["security_master"]["sha256"],
        "adjusted_history_sha256": refs["history"]["sha256"], "adjustment_sha256": evaluation["adjustment_sha256"],
        "formula_evaluation_sha256": evaluation["sha256"], "price_basis": value["history_price_basis"],
        "numeric_manifest_sha256": evaluation["numeric_manifest_sha256"],
        "volume_basis": value["history_volume_basis"], "amount_basis": "RAW_TURNOVER",
        "session_rows_sha256": _digest(value["rows"]),
    }
    if (set(manifest) != RECEIPT_FIELDS or not _safe(manifest) or any(manifest.get(k) != v for k, v in expected.items())
            or timestamp(manifest["source_timestamp"], day) != timestamp(value["source_timestamp"], day)
            or not _sha(manifest["numeric_manifest_sha256"])
            or evaluation["adjusted_history_sha256"] != manifest["adjusted_history_sha256"]
            or evaluation.get("numeric_generation") != manifest["generation"]
            or evaluation.get("numeric_input_sha256") != manifest["input_sha256"]
            or evaluation.get("numeric_selector_sha256") != manifest["selector_sha256"]):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_IDENTITY_MISMATCH")
    if (not isinstance(manifest["members"], dict) or not manifest["members"]
            or not isinstance(manifest["group_rosters"], dict)):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_MEMBERS_INVALID")
    verify_managed_backfill_reference(data_root, day, manifest, refs)
    return manifest


def stock_detail_members(day, source_refs, authority):
    """Admit exact detail histories without changing the formula or rank rosters."""
    ref = source_refs.get(STOCK_DETAIL_ROLE)
    if ref is None:
        return frozenset()
    members = ref.get("members")
    if (not isinstance(members, dict) or not 1 <= len(members) <= 32 or ref.get("source_date") != day
            or ref.get("sha256") != _digest({"source_date": day, "members": members})
            or any(not isinstance(symbol, str) or not _sha(pin)
                   or authority["members"].get(symbol, {}).get("sha256") != pin
                   for symbol, pin in members.items())):
        raise ValueError("WORKBENCH_EXACT_DETAIL_PREFIX_BINDING_UNAVAILABLE")
    return frozenset(members)


def _read_formula_rosters(data_root, manifest):
    digest = manifest["formula_evaluation_sha256"]
    path = _path(manifest["source_date"], manifest["generation"], digest)
    try:
        artifact = _object(_read_local(data_root, path, digest))
    except OSError as exc:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_ROSTER_UNAVAILABLE") from exc
    if (not _safe(artifact) or artifact.get("schema") != ROSTER_SCHEMA
            or artifact.get("formula_sha256") != APPROVED_FORMULA_SHA256
            or artifact.get("source_date") != manifest["source_date"]
            or artifact.get("observation_date") != manifest["observation_date"]
            or artifact.get("generation") != manifest["generation"]
            or artifact.get("input_sha256") != manifest["input_sha256"]
            or artifact.get("selector_sha256") != manifest["selector_sha256"]
            or artifact.get("numeric_manifest", {}).get("sha256") != manifest["numeric_manifest_sha256"]
            or not isinstance(artifact.get("rows"), list)):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_ROSTER_UNBOUND")
    groups = {group: [] for group in FORMULA_LABELS}
    seen = set()
    for row in artifact["rows"]:
        symbol, membership = row["symbol"], row.get("groups")
        if (not isinstance(symbol, str) or symbol in seen or not isinstance(membership, list) or not membership
                or any(group not in groups for group in membership) or len(set(membership)) != len(membership)):
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_ROSTER_UNBOUND")
        seen.add(symbol)
        for group in membership:
            groups[group].append(symbol)
    counts = artifact.get("group_counts")
    if not isinstance(counts, dict) or counts.keys() != groups.keys():
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_COUNTS_UNBOUND")
    for group, items in groups.items():
        count = counts[group]
        if count is None and not items:
            continue
        if type(count) is not int or count != len(items):
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_COUNTS_UNBOUND")
    return {key: sorted(items) if counts[key] is not None else None for key, items in groups.items()}


def validate_authority_rosters(data_root, manifest, rows, top200, coverage, refs):
    """Preserve the membership of the four independently attested same-date groups."""
    binding = coverage.get("perfect_pattern_binding")
    view = binding["view"] if binding else {}
    if (not binding or view.get("source_generation") != manifest["generation"]
            or view.get("input_sha256") != manifest["input_sha256"]):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_PERFECT_PATTERN_UNBOUND")
    formulas = {
        group: sorted(row["symbol"] for row in rows if row["group_states"][group] == "TRUE")
        if coverage["groups"][group]["status"] in {"READY", "READY_EMPTY"} else None
        for group in FORMULA_LABELS
    }
    evaluation = refs["formula_evaluation"]
    if _read_formula_rosters(data_root, manifest) != formulas:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_ROSTER_UNBOUND")
    expected_counts = {group: len(codes) if codes is not None else None for group, codes in formulas.items()}
    if evaluation.get("group_counts") != expected_counts:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_COUNTS_UNBOUND")
    expected = {
        group: {"count": len(codes), "symbols_sha256": _digest(codes), "source_sha256": evaluation["sha256"]}
        if codes is not None else {"count": None, "status": "CANNOT_CONFIRM", "source_sha256": evaluation["sha256"]}
        for group, codes in formulas.items()
    }
    top = [row["symbol"] for row in top200]
    perfect = sorted(symbol for symbol, groups in coverage["symbols"].items() if "perfect_pattern" in groups)
    rank_ref = refs.get("top200_owner")
    expected["top200"] = {
        "count": len(top), "symbols_sha256": _digest(top),
        "source_sha256": rank_ref["sha256"] if rank_ref else manifest["selector_sha256"],
    }
    expected["perfect_pattern"] = {
        "count": len(perfect), "symbols_sha256": _digest(perfect),
        "source_sha256": binding["files"]["result"]["sha256"], "version": binding["version"],
        "risk_status": view["risk_status"],
    }
    if json_bytes(expected) != json_bytes(manifest["group_rosters"]):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_ROSTERS_UNBOUND")
    return expected


def _numeric_text(value, *, signed=False):
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID") from exc
    if not number.is_finite() or (not signed and number < 0):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID")
    return number


class HistoricalNonpositivePrices(ValueError):
    """A fully identified prefix cannot drive indicators, but its exact last quote is intact."""

    def __init__(self, closing_bar):
        super().__init__("WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE")
        self.closing_bar = closing_bar


def _read_authority_prefix(data_root, day, manifest, symbol):
    """Verify the entire canonical prefix before returning its newest nonpositive boundary."""
    ref = manifest["members"].get(symbol)
    if (not isinstance(ref, dict) or set(ref) != {"sha256", "first_date", "rows", "prefix_sha256"}
            or not _sha(ref["sha256"]) or not _sha(ref["prefix_sha256"]) or type(ref["rows"]) is not int
            or not 0 < ref["rows"] <= MAX_PREFIX_ROWS):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_PREFIX_UNBOUND")
    raw = _read_local(data_root, _path(day, manifest["generation"], ref["sha256"]), ref["sha256"])
    prefix = _object(raw)
    expected = {"schema": PREFIX_SCHEMA, "market": "A", "source_date": day, "generation": manifest["generation"],
                "input_sha256": manifest["input_sha256"], "symbol": symbol}
    rows = prefix.get("bars")
    if (set(prefix) != PREFIX_RECEIPT_FIELDS or not _safe(prefix) or any(prefix.get(k) != v for k, v in expected.items())
            or not isinstance(rows, list) or len(rows) != ref["rows"]):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_PREFIX_IDENTITY_MISMATCH")
    engine_rows, view_rows = [], []
    previous = ""
    last_nonpositive = None
    for row in rows:
        if not isinstance(row, dict) or set(row) != PREFIX_FIELDS or type(row["trade_date"]) is not int:
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID")
        text = str(row["trade_date"])
        parsed = trade_date(f"{text[:4]}-{text[4:6]}-{text[6:]}")
        if len(text) != 8 or not previous < parsed <= day:
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_PREFIX_DATE_INVALID")
        previous = parsed
        open_, high, low, close = [_numeric_text(row[key], signed=parsed < day) for key in OHLC]
        volume = _numeric_text(row["vol"])
        amount = _numeric_text(row["amount_cny"])
        if not low <= min(open_, close) <= max(open_, close) <= high:
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID")
        engine_rows.append({key: row[key] for key in ("trade_date", *OHLC, "vol")})
        converted = list(map(float, (open_, high, low, close, volume, amount)))
        if not all(map(isfinite, converted)):
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID")
        if min(converted[:4]) <= 0:
            if parsed == day or min(open_, high, low, close) > 0:
                raise ValueError("WORKBENCH_CURRENT_AUTHORITY_BAR_INVALID")
            last_nonpositive = len(view_rows)
        view_rows.append({"trade_date": parsed, **dict(zip((*OHLC, "volume", "amount_cny"), converted))})
    prefix_sha = sha256(json_bytes(engine_rows).removesuffix(b"\n")).hexdigest()
    if prefix_sha != ref["prefix_sha256"] or view_rows[0]["trade_date"] != ref["first_date"]:
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FULL_PREFIX_DRIFT")
    if previous != day:
        raise ValueError("WORKBENCH_QFQ_EXACT_CLOSE_BAR_MISSING")
    receipt = {k: ref[k] for k in ("first_date", "rows", "prefix_sha256", "sha256")}
    return engine_rows, view_rows, receipt, last_nonpositive


def read_authority_prefix(data_root, day, manifest, symbol):
    """Read a fully positive canonical prefix for producers and indicator calculations."""
    engine_rows, view_rows, receipt, last_nonpositive = _read_authority_prefix(data_root, day, manifest, symbol)
    if last_nonpositive is not None:
        raise HistoricalNonpositivePrices(view_rows[-1])
    return engine_rows, view_rows, receipt


def read_positive_authority_suffix(data_root, day, manifest, symbol):
    """Read the contiguous positive end of a verified prefix for price-only display."""
    _, view_rows, receipt, last_nonpositive = _read_authority_prefix(data_root, day, manifest, symbol)
    if last_nonpositive is None:
        raise ValueError("WORKBENCH_QFQ_TRUNCATION_BOUNDARY_MISSING")
    cutoff = last_nonpositive + 1
    return view_rows[cutoff:], {
        "prefix": receipt,
        "discarded_rows": cutoff,
        "last_nonpositive_date": view_rows[last_nonpositive]["trade_date"],
        "positive_suffix_rows": len(view_rows) - cutoff,
    }


@lru_cache(maxsize=1)
def formula_engine():
    """Load only release-provisioned exact canonical engine bytes, once per process."""
    source = _read_local(ASSETS, "formula_engine.py", ORIGINAL_ENGINE_SHA256, suffixes=(".py",))
    _read_local(ASSETS, FORMULA_ASSET, ORIGINAL_FORMULA_SHA256, suffixes=(".txt",))
    filename = str(ASSETS / "formula_engine.py")
    engine = ModuleType("workbench_exact_d35c")
    engine.__file__ = filename
    exec(compile(source, filename, "exec"), engine.__dict__)
    return engine


def compute_original_marks(engine, engine_rows, chart_bars, receipt):
    """Compute on the complete prefix; retain only native chart lines and marks for its last 120 sessions."""
    from v4_core.workbench_chart_parallel import checked_formula_tail

    return project_original_marks(checked_formula_tail(engine, engine_rows, ORIGINAL_FORMULA_SHA256), chart_bars, receipt)


def project_original_marks(computed_tail, chart_bars, receipt):
    lines, marks, unresolved_by_day = {"白线": [], "黄线": []}, [], {}
    for computed, bar in zip(computed_tail, chart_bars[-120:], strict=True):
        day = bar["trade_date"].replace("-", "")
        if str(computed["trade_date"]) != day:
            raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_DATE_MISMATCH")
        for line in lines:
            lines[line].append({"trade_date": day, "y": computed["values"][line]})
        for mark in computed["drawings"]:
            if mark["condition"] is None:
                unresolved_by_day[day] = unresolved_by_day.get(day, 0) + 1
            elif mark["condition"] is True:
                marks.append({"trade_date": day, **{key: mark[key] for key in ("id", "kind", "y", "payload", "styles")}})
    unresolved = sum(unresolved_by_day.values())
    item = {"status": "PARTIAL_WITH_UNKNOWN" if unresolved else "READY", "unresolved_conditions": unresolved,
            "unresolved_by_trade_date": unresolved_by_day,
            "source_kind": "DERIVED_BOUND_SELECTOR_PREFIX", "source_sha256": receipt["prefix_sha256"],
            "chart_rows_sha256": chart_rows_sha256(chart_bars[-120:]), "lines": lines, "marks": marks}
    if not valid_original_item(item, chart_bars[-120:]):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_PROJECTION_INVALID")
    return item
