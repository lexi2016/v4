"""Admit original D35C overlays against the exact published chart rows."""

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re

from v4_core.contracts.workbench import FORMULA_LABELS, SAFETY_FLAGS
from v4_core.contracts.workflows import SHA256
from v4_core.publications import read_json_file
from v4_core.read_models import perfect_pattern


COVERAGE_SCHEMA = "v4.workbench_d35c_coverage.v1"
ORIGINAL_MARK_SCHEMA = "V4_WORKBENCH_ORIGINAL_D35C_MARKS_V1"
ORIGINAL_FORMULA_SHA256 = "d35c9a30d7133420272ee5a2014f67ce64c0c7cd5a5ef9c16b846c025e2a05ac"
ORIGINAL_ENGINE_SHA256 = "ae4243ec9582055fb6f2ee796978ad20e17f9dee7a56388063cbdbcb56ef0d1c"
CHART_FIELDS = ("open", "high", "low", "close", "volume")
LINE_NAMES = {"白线", "黄线"}
TEXT_STYLES = {"COLORRED", "COLORGREEN", "COLORYELLOW", "COLORFFFFFF", "COLORFF00FF"}
_SYMBOL = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _compact_sha(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def chart_rows_sha256(bars):
    return _compact_sha([
        {"trade_date": bar["trade_date"].replace("-", ""), **{key: float(bar[key]) for key in CHART_FIELDS}}
        for bar in bars
    ])


def read_original_bundle(data_root, day, digest):
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ValueError("WORKBENCH_D35C_BUNDLE_SHA256_INVALID")
    relative = Path("native_inputs") / day / "staged" / (digest + ".json")
    bundle, observed = read_json_file(data_root, relative)
    if observed != digest:
        raise ValueError("WORKBENCH_D35C_BUNDLE_SHA256_MISMATCH")
    return bundle


def _decimal(value):
    if not isinstance(value, str) or len(value) > 64 or not _DECIMAL.fullmatch(value.strip()):
        return False
    number = float(value)
    mantissa = re.split("[eE]", value, maxsplit=1)[0]
    return math.isfinite(number) and (number != 0 or not re.search("[1-9]", mantissa))


def _valid_marks(marks, dates):
    if not isinstance(marks, list) or len(marks) > len(dates) * 22:
        return False
    seen = set()
    for mark in marks:
        if not isinstance(mark, dict):
            return False
        day, key = mark.get("trade_date"), mark.get("id")
        kind, text, styles = mark.get("kind"), mark.get("payload"), mark.get("styles")
        if (not isinstance(day, str) or day not in dates or type(key) is not int or not 1 <= key <= 22
                or not _decimal(mark.get("y")) or not isinstance(text, str) or not isinstance(styles, list)):
            return False
        icon = kind == "DRAWICON" and text in {"1", "2"} and not styles
        note = (kind == "DRAWTEXT" and 1 <= len(text) <= 24 and len(styles) == 1
                and isinstance(styles[0], str) and styles[0] in TEXT_STYLES)
        if not (icon or note) or (day, key) in seen:
            return False
        seen.add((day, key))
    return True


def valid_chart_lines(lines, dates):
    if not isinstance(lines, dict) or lines.keys() != LINE_NAMES:
        return False
    return all(
        isinstance(points, list) and len(points) == len(dates)
        and all(isinstance(point, dict) and point.keys() == {"trade_date", "y"}
                and point["trade_date"] == day and (point["y"] is None or _decimal(point["y"]))
                for point, day in zip(points, dates))
        for points in lines.values()
    )


def drawable_chart_lines(lines):
    """The default 60-bar view needs a segment for both original lines."""
    for points in lines.values():
        recent = points[-60:]
        if not any(a["y"] is not None and b["y"] is not None for a, b in zip(recent, recent[1:])):
            return False
    return True


def valid_original_item(item, bars):
    if not isinstance(item, dict) or not bars:
        return False
    dates = [bar["trade_date"].replace("-", "") for bar in bars]
    status, unresolved = item.get("status"), item.get("unresolved_conditions")
    unknown = item.get("unresolved_by_trade_date")
    return (isinstance(status, str) and status in {"READY", "PARTIAL_WITH_UNKNOWN"}
            and type(unresolved) is int and 0 <= unresolved <= len(bars) * 22
            and (status == "READY") == (unresolved == 0)
            and (unknown is None or (isinstance(unknown, dict) and unknown.keys() <= set(dates)
                                     and all(type(n) is int and 0 < n <= 22 for n in unknown.values())
                                     and sum(unknown.values()) == unresolved))
            and item.get("source_kind") == "DERIVED_BOUND_SELECTOR_PREFIX"
            and SHA256.fullmatch(str(item.get("source_sha256", ""))) is not None
            and item.get("chart_rows_sha256") == chart_rows_sha256(bars)
            and valid_chart_lines(item.get("lines"), dates)
            and _valid_marks(item.get("marks"), set(dates)))


def _perfect_chart_group(day, observation, ref, *, expected_root=None):
    if ref is None:
        return [], {"status": "CANNOT_CONFIRM", "reason": "WORKBENCH_D35C_PERFECT_PATTERN_REF_UNAVAILABLE"}, None
    root = expected_root if expected_root is not None else perfect_pattern.root_path(os.environ.get(perfect_pattern.ROOT_ENV))
    if root is None or not perfect_pattern.valid_sha(ref.get("publication_version")):
        return [], {"status": "CANNOT_CONFIRM", "reason": "WORKBENCH_D35C_PERFECT_PATTERN_REF_UNBOUND"}, None
    try:
        if expected_root is not None:
            product = perfect_pattern.read_bound(root, day, observation, ref.get("manifest"), ref)
        else:
            product = perfect_pattern.read(root, day, observation)
    except perfect_pattern.Unavailable:
        return [], {"status": "CANNOT_CONFIRM", "reason": "WORKBENCH_D35C_PERFECT_PATTERN_ORIGINAL_UNAVAILABLE"}, None
    manifest = product["manifest"]
    try:
        binding = perfect_pattern.attest(product, ref)
    except perfect_pattern.Unavailable:
        return [], {"status": "CANNOT_CONFIRM", "reason": "WORKBENCH_D35C_PERFECT_PATTERN_REVISION_MISMATCH"}, None
    tables = product["tables"]
    symbols = [row["code"] for group in ("CORE_LE35", "RESERVE_GT35_LE45", "unknown") for row in tables[group]]
    return symbols, {"status": manifest["view"]["status"], "count": len(symbols),
                     "result_sha256": ref["sha256"], "publication_version": manifest["version"]}, binding


def chart_universe(day, observation, rows, top200, refs, ready_groups, *, perfect_root=None):
    """Build the chart scope from verified membership without changing any roster."""
    coverage = {"schema": COVERAGE_SCHEMA, "groups": {}, "symbols": {}}
    symbols, groups = coverage["symbols"], coverage["groups"]
    for group in FORMULA_LABELS:
        codes = [row["symbol"] for row in rows if row["group_states"][group] == "TRUE"]
        evidence = {"status": "READY" if codes else "READY_EMPTY", "count": len(codes)}
        if group not in ready_groups:
            evidence = {"status": "CANNOT_CONFIRM", "reason": "WORKBENCH_D35C_FORMULA_GROUP_UNAVAILABLE"}
        groups[group] = evidence
        for code in codes:
            symbols.setdefault(code, []).append(group)
    groups["top200"] = {"status": "READY", "count": len(top200)}
    for row in top200:
        symbols.setdefault(row["symbol"], []).append("top200")
    codes, groups["perfect_pattern"], pattern = _perfect_chart_group(
        day, observation, refs.get("perfect_pattern"), expected_root=perfect_root,
    )
    if pattern is not None:
        coverage["perfect_pattern_binding"] = pattern
    for code in codes:
        symbols.setdefault(code, []).append("perfect_pattern")
    return coverage


def chart_coverage(coverage, histories, outcomes, marks, *, history_gaps=None):
    """Project each independent chart entry and state its missing proof explicitly."""
    scope = {}
    admitted = marks["charts"] if marks else {}
    for symbol, groups in coverage["symbols"].items():
        row = {"groups": groups}
        if symbol in admitted and symbol in outcomes:
            status = marks["chart_states"][symbol]
            row.update(status=status, reason=None if status == "READY" else "WORKBENCH_D35C_UNRESOLVED_CONDITIONS",
                       chart_rows_sha256=admitted[symbol])
        else:
            if not histories.get(symbol) or symbol not in outcomes:
                reason = (history_gaps or {}).get(symbol, "WORKBENCH_D35C_HISTORY_UNAVAILABLE")
            elif marks is None:
                reason = "WORKBENCH_D35C_ORIGINAL_BUNDLE_UNAVAILABLE"
            else:
                reason = "WORKBENCH_D35C_CHART_UNBOUND"
            row.update(status="CANNOT_CONFIRM", reason=reason)
        scope[symbol] = row
    return {**coverage, "symbols": scope}


def admit_original_d35c(data_root, day, refs, histories, chart_symbols, price_basis, volume_basis):
    pin = refs["original_d35c"]["sha256"]
    bundle = read_original_bundle(data_root, day, pin)
    evaluation = refs.get("formula_evaluation", {})
    expected = {
        "schema": ORIGINAL_MARK_SCHEMA, "formula_sha256": ORIGINAL_FORMULA_SHA256,
        "engine_sha256": ORIGINAL_ENGINE_SHA256, "source_date": day, "historical_PIT": False,
        "price_basis": price_basis, "volume_basis": volume_basis, **SAFETY_FLAGS,
    }
    for field, key in (("generation", "numeric_generation"), ("input_sha256", "numeric_input_sha256"),
                       ("formula_group_sha256", "sha256"), ("engine_sha256", "parser_sha256")):
        value = evaluation.get(key)
        if not isinstance(value, str) or not SHA256.fullmatch(value) or bundle.get(field) != value:
            raise ValueError("WORKBENCH_D35C_NUMERIC_IDENTITY_MISMATCH")
    for field, key in (("numeric_manifest", "numeric_manifest_sha256"), ("selector", "numeric_selector_sha256"),
                       ("snapshot", "adjusted_history_sha256")):
        ref, value = bundle.get(field), evaluation.get(key)
        if (not isinstance(value, str) or not SHA256.fullmatch(value)
                or not isinstance(ref, dict) or ref.get("sha256") != value):
            raise ValueError("WORKBENCH_D35C_NUMERIC_IDENTITY_MISMATCH")
    if (price_basis != f"QFQ_ASOF_{day.replace('-', '')}" or volume_basis != "QFQ_EVENT_VOLUME"
            or any(bundle.get(key) != value for key, value in expected.items())):
        raise ValueError("WORKBENCH_D35C_BUNDLE_IDENTITY_MISMATCH")
    items = bundle.get("items")
    if (not isinstance(items, dict) or any(not isinstance(code, str) or not _SYMBOL.fullmatch(code) for code in items)
            or bundle.get("roster_symbols_sha256") != _compact_sha(sorted(items))):
        raise ValueError("WORKBENCH_D35C_ROSTER_IDENTITY_MISMATCH")

    accepted, chart_states, accepted_items, gaps = {}, {}, {}, []
    for symbol, item in items.items():
        if symbol not in chart_symbols:
            continue
        bars = histories.get(symbol, [])[-120:]
        if not valid_original_item(item, bars):
            gaps.append(f"WORKBENCH_D35C_CHART_UNBOUND:{symbol}")
        else:
            accepted[symbol] = item["chart_rows_sha256"]
            chart_states[symbol] = item["status"]
            accepted_items[symbol] = item
    return {"bundle_sha256": pin, "charts": accepted, "chart_states": chart_states}, gaps, accepted_items


def chart_checkpoint_path(day, symbol, source_sha, *, display=False):
    suffix = "-display" if display else ""
    return Path("workbench_history") / symbol / f"{day}-{source_sha}{suffix}.json"


def read_chart_checkpoint(data_root, day, symbol, source_sha, expected, *, display=False):
    path = chart_checkpoint_path(day, symbol, source_sha, display=display)
    history, observed = read_json_file(data_root, path)
    if observed != expected or history["symbol"] != symbol:
        raise ValueError("WORKBENCH_HISTORY_CHECKPOINT_IDENTITY_MISMATCH")
    if display and (history["source_date"] != day or history["source_input_sha256"] != source_sha
                    or history["rows"][-1]["trade_date"] != day):
        raise ValueError("WORKBENCH_HISTORY_CHECKPOINT_IDENTITY_MISMATCH")
    return history


def original_chart_marks(data_root, day, binding, symbol, bars, display_rows):
    charts = (binding or {}).get("charts", {})
    if symbol not in charts or not bars or charts[symbol] != chart_rows_sha256(bars):
        return None
    pin = binding["bundle_sha256"]
    try:
        raw = read_original_bundle(data_root, day, pin)
        item = raw["items"][symbol]
    except (OSError, ValueError, KeyError):
        return None
    sidecar = {"path": f"v4_core://native_inputs/{day}/staged/{pin}.json", "sha256": pin}
    return project_chart_marks(sidecar, item, display_rows)


def project_chart_marks(sidecar, item, display_rows):
    """Shape an already admitted original formula result for the exact visible rows."""
    count = len(display_rows)
    unresolved, unknown = item["unresolved_conditions"], item.get("unresolved_by_trade_date")
    if count != len(item["lines"]["白线"]) and unresolved and unknown is None:
        # A partial item's unresolved count belongs to its exact full chart.
        return None
    dates = {bar["trade_date"] for bar in display_rows}
    if unknown is not None:
        unresolved = sum(unknown.get(date, 0) for date in dates)
    return {
        "schema": ORIGINAL_MARK_SCHEMA, "formula_sha256": ORIGINAL_FORMULA_SHA256,
        "engine_sha256": ORIGINAL_ENGINE_SHA256, "status": "PARTIAL_WITH_UNKNOWN" if unresolved else "READY",
        "unresolved_conditions": unresolved,
        "sidecar": sidecar,
        "source_sha256": item["source_sha256"], "chart_rows_sha256": chart_rows_sha256(display_rows),
        "marks": [mark for mark in item["marks"] if mark["trade_date"] in dates],
        "lines": {name: points[-count:] for name, points in item["lines"].items()},
    }
