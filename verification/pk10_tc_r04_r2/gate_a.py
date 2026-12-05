"""Exact prefix-invariance check of the frozen V1.1 selector."""

from datetime import date
from fractions import Fraction
from hashlib import sha256
import json
from struct import pack

from ohlcv_proxy import CUTOFF
from rules_rev1 import select_at_close

ANCHORS = tuple(date.fromisoformat(day) for day in (
    "2015-08-24", "2018-10-19", "2020-07-06", "2022-10-31", "2024-08-27",
))
VETO_NAMES = ("M03", "M04", "F4")


class GateAError(RuntimeError):
    """Supplied source cannot support a bounded prefix comparison."""


def validate_calendar(sessions):
    sessions = tuple(sessions)
    if not sessions or any(type(day) is not date or day > CUTOFF for day in sessions):
        raise GateAError("The original calendar must end on or before 2024-12-31")
    if any(earlier >= later for earlier, later in zip(sessions, sessions[1:])):
        raise GateAError("The original exchange calendar must be strictly increasing")
    return sessions, {day: index for index, day in enumerate(sessions)}


def check_ordinal(row, calendar_length):
    ordinal = row["D"]
    if type(ordinal) is not int or not 0 <= ordinal < calendar_length:
        raise GateAError("Out-of-calendar observation refused before consumer payload")
    return ordinal


class _HistoryView:
    """Date-only guard on each input row before the frozen selector receives it."""

    def __init__(self, source, calendar_length, day, *, prefix):
        self.source = source
        self.calendar_length = calendar_length
        self.day = day
        self.prefix = prefix
        self.input_rows = 0
        self.future_rows = 0
        self.max_ordinal = None

    def get(self, symbol, default):
        for row in self.source.get(symbol, default):
            ordinal = check_ordinal(row, self.calendar_length)
            if self.prefix and ordinal > self.day:
                continue
            self.input_rows += 1
            self.future_rows += ordinal > self.day
            self.max_ordinal = ordinal if self.max_ordinal is None else max(self.max_ordinal, ordinal)
            yield row

    def evidence(self, sessions):
        return {
            "selector_stock_input_rows": self.input_rows,
            "selector_stock_future_relative_to_D": self.future_rows,
            "selector_stock_input_max_session": (
                sessions[self.max_ordinal].isoformat() if self.max_ordinal is not None else None
            ),
            "selector_stock_input_post_2024_rows": 0,
        }


def _exact(value):
    """Encode floats and rational scores without rounding or NaN coercion."""
    if type(value) is float:
        return {"_ieee754_f64_be": pack(">d", value).hex()}
    if isinstance(value, Fraction):
        return {"_fraction": [value.numerator, value.denominator]}
    if isinstance(value, dict):
        return {key: _exact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_exact(item) for item in value]
    return value


def _bytes(value):
    return json.dumps(
        _exact(value), allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")


def _sections(result):
    features = result["features"]
    slate = result["slate"]
    return {
        "market_stage": [result["market_stage"], result["market_input_status"]],
        "stock_stages": {symbol: fields["stage"] for symbol, fields in features.items()},
        "vetoes": {symbol: {key: fields.get(key) for key in VETO_NAMES}
                   for symbol, fields in features.items()},
        "cross_section_scores": {
            "cross_section": result["cross_section"],
            "rank_audit": result["rank_audit"],
            "T3_residual": result["T3_residual"],
        },
        "top5": [pick["symbol"] for pick in slate],
        "tiers": [pick["tier_source"] for pick in slate],
        "selector_output": result,
    }


def _compare(prefix, full):
    output = {}
    longer_sections = _sections(full)
    for name, value in _sections(prefix).items():
        original, longer = _bytes(value), _bytes(longer_sections[name])
        prefix_digest = sha256(original).hexdigest()
        full_digest = sha256(longer).hexdigest()
        output[name] = {
            "prefix_sha256": prefix_digest,
            "full_window_sha256": full_digest,
            "prefix_bytes": len(original),
            "full_window_bytes": len(longer),
            "byte_equal": original == longer,
        }
    return output


def prove_anchor(sessions, ordinal, daily_common_pool, stock_rows, market_rows):
    """The certified D pool is held fixed; only stock and market histories vary."""
    if not 0 <= ordinal < len(sessions) or sessions[-1] > CUTOFF:
        raise GateAError("Anchor must exist in the bounded original exchange calendar")
    full_market = tuple(market_rows)
    market_ordinals = [check_ordinal(row, len(sessions)) for row in full_market]
    if sum(key == ordinal for key in market_ordinals) != 1:
        raise GateAError("The anchor requires an explicit, unique source market row")
    prefix_market = tuple(row for row, key in zip(full_market, market_ordinals, strict=True) if key <= ordinal)
    prefix_history = _HistoryView(stock_rows, len(sessions), ordinal, prefix=True)
    full_history = _HistoryView(stock_rows, len(sessions), ordinal, prefix=False)

    pool = tuple(daily_common_pool)
    prefix = select_at_close(ordinal, pool, prefix_history, prefix_market)
    full = select_at_close(ordinal, pool, full_history, full_market)
    comparisons = _compare(prefix, full)
    genuine_future_input = bool(full_history.future_rows and any(key > ordinal for key in market_ordinals))
    passed = (
        genuine_future_input and prefix_history.future_rows == 0 and len(full["slate"]) == 5
        and all(section["byte_equal"] for section in comparisons.values())
    )
    return {
        "anchor": sessions[ordinal].isoformat(),
        "status": "PASS" if passed else "FAIL",
        "market_stage": full["market_stage"],
        "pool_count": len(pool),
        "pool_symbols_sha256": sha256(_bytes(pool)).hexdigest(),
        "top5": _exact(full["slate"]),
        "selector_exception": full["exception"],
        "genuine_future_input": genuine_future_input,
        "byte_comparisons": comparisons,
        "prefix_input": {
            **prefix_history.evidence(sessions),
            "market_input_rows": len(prefix_market),
            "market_input_future_relative_to_D": 0,
            "market_input_post_2024_rows": 0,
        },
        "full_window_input": {
            **full_history.evidence(sessions),
            "market_input_rows": len(full_market),
            "market_input_future_relative_to_D": sum(key > ordinal for key in market_ordinals),
            "market_input_post_2024_rows": 0,
        },
        "selector_details_once": _exact(full),
    }


def run_gate_a(exchange_dates, common_pool_by_ordinal, stock_rows, market_rows):
    """Run in frozen order and stop at the first failed or uncovered anchor."""
    sessions, ordinals = validate_calendar(exchange_dates)
    if sessions[-1] != CUTOFF:
        raise GateAError("The full comparison input must reach 2024-12-31")
    market_rows = tuple(market_rows)
    evidence = []
    for day in ANCHORS:
        if day not in ordinals or ordinals[day] not in common_pool_by_ordinal:
            raise GateAError(f"Missing anchor or certified common pool on {day.isoformat()}")
        deferred = common_pool_by_ordinal[ordinals[day]]
        tested = prove_anchor(sessions, ordinals[day], deferred, stock_rows, market_rows)
        evidence.append(tested)
        if tested["status"] != "PASS":
            break
    passed = sum(item["status"] == "PASS" for item in evidence)
    return {"status": "PASS" if passed == len(ANCHORS) else "FAIL_STOP",
            "passed": passed, "requested": len(ANCHORS), "anchors": evidence}
