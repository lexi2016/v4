"""Offline acceptance skeleton for synthetic Hong Kong vendor feeds.

The harness tests contract mechanics only. It never downloads market data and
does not claim that any synthetic value reflects an actual security event.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
from typing import Any


ALLOWED_OPEN_PROVENANCE = {"INDEPENDENT_OPEN", "CARRY_FORWARD", "UNKNOWN"}
REQUIRED_MEMBERSHIP_DATES = {
    "2023-03-13": "MARCH_2023_EXPANSION_SCENARIO",
    "2023-06-16": "HSI_SEMIANNUAL_REVIEW_SCENARIO",
}
FROZEN_SAMPLE_DATES = (
    "2015-01-02", "2015-06-30", "2016-01-04", "2016-12-30", "2017-06-30",
    "2017-12-29", "2018-03-29", "2018-12-31", "2019-06-28", "2019-12-31",
    "2020-06-30", "2020-12-31", "2021-06-30", "2021-12-31", "2022-06-30",
    "2022-12-30", "2023-03-13", "2023-06-16", "2025-06-30", "2026-06-30",
)


class CaseRejected(ValueError):
    """A vendor fixture does not satisfy a specific acceptance check."""


def _fail(message: str) -> None:
    raise CaseRejected(message)


def _date(value: str) -> date:
    return date.fromisoformat(value)


def _timestamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        _fail("TIMESTAMP_WITHOUT_OFFSET")
    return stamp


def check_delisting_lifecycle(case: dict[str, Any]) -> None:
    """Require distinct identity, explained termination, and no stale tail."""
    identities: dict[str, str] = {}
    if not case["instruments"]:
        _fail("LIFECYCLE_INSTRUMENTS_EMPTY")
    roles = set()
    for instrument in case["instruments"]:
        key = instrument["instrument_id"]
        issuer = instrument["issuer_key"]
        if key in identities and identities[key] != issuer:
            _fail("PERMANENT_ID_REUSED_ACROSS_ISSUERS")
        identities[key] = issuer
        end = instrument.get("delisting_date")
        reason = instrument.get("delisting_reason")
        if end is not None and reason not in {"FORCED", "VOLUNTARY", "MERGER_RENUMBERING", "OTHER"}:
            _fail("MISSING_OR_UNKNOWN_DELISTING_REASON")
        expected_reason = {
            "FORCED_DELISTING": "FORCED",
            "VOLUNTARY_TENDER": "VOLUNTARY",
            "MERGER_RENUMBERING": "MERGER_RENUMBERING",
        }.get(instrument.get("scenario_role"))
        if expected_reason is None or reason != expected_reason:
            _fail("DELISTING_REASON_CLASS_MISMATCH")
        roles.add(instrument.get("scenario_role"))
        if len(instrument["bars"]) < 2:
            _fail("LIFECYCLE_BAR_ENDPOINT_COVERAGE_MISSING")
        dates = []
        for bar in instrument["bars"]:
            dates.append(_date(bar["date"]))
            if end is not None and _date(bar["date"]) > _date(end):
                _fail("POST_DELIST_STALE_PRICE")
            for field in ("open", "high", "low", "close", "volume"):
                if field not in bar:
                    _fail("LIFECYCLE_OHLCV_INCOMPLETE")
            if not (float(bar["low"]) <= min(float(bar["open"]), float(bar["close"])) <= max(float(bar["open"]), float(bar["close"])) <= float(bar["high"])):
                _fail("LIFECYCLE_OHLC_RANGE_INVALID")
        if end is None and reason not in (None, "NOT_DELISTED"):
            _fail("DELISTING_REASON_WITHOUT_END_DATE")
        for bar in instrument["bars"]:
            if end is not None and _date(bar["date"]) > _date(end):
                _fail("POST_DELIST_STALE_PRICE")
            if bar.get("instrument_id") != key:
                _fail("BAR_IDENTITY_MISMATCH")
        if dates != sorted(dates) or len(set(dates)) != len(dates):
            _fail("LIFECYCLE_BAR_DATES_INVALID")
    if roles != {"FORCED_DELISTING", "VOLUNTARY_TENDER", "MERGER_RENUMBERING"}:
        _fail("LIFECYCLE_TYPES_INCOMPLETE")


def check_reused_code_identity(case: dict[str, Any]) -> None:
    """Resolve every (code,date) to exactly one active permanent identity."""
    records = case["episodes"]
    if len(records) < 2:
        _fail("CODE_REUSE_IDENTITIES_INSUFFICIENT")
    seen_ids: dict[str, str] = {}
    seen_dates: set[tuple[str, str]] = set()
    intervals: dict[str, list[tuple[date, date | None]]] = {}
    code_identities: dict[str, set[str]] = {}
    for episode in records:
        instrument_id = episode["instrument_id"]
        issuer = episode["issuer_key"]
        if instrument_id in seen_ids and seen_ids[instrument_id] != issuer:
            _fail("PERMANENT_ID_REUSED_ACROSS_ISSUERS")
        seen_ids[instrument_id] = issuer
        start = _date(episode["valid_from"])
        if len(episode["code"]) != 5 or not episode["code"].isdigit():
            _fail("REUSED_CODE_MUST_BE_FIVE_DIGITS")
        code_identities.setdefault(episode["code"], set()).add(instrument_id)
        end = _date(episode["valid_to"]) if episode.get("valid_to") else None
        if end is not None and end < start:
            _fail("IDENTITY_VALIDITY_INTERVAL_INVALID")
        for old_start, old_end in intervals.setdefault(episode["code"], []):
            if (old_end is None or start <= old_end) and (end is None or old_start <= end):
                _fail("CODE_VALIDITY_INTERVALS_OVERLAP")
        intervals[episode["code"]].append((start, end))
        if not episode["bars"]:
            _fail("IDENTITY_EPISODE_BARS_EMPTY")
        for bar in episode["bars"]:
            bar_date = _date(bar["date"])
            key = (episode["code"], bar["date"])
            if key in seen_dates:
                _fail("CODE_DATE_MAPS_TO_MULTIPLE_IDENTITIES")
            seen_dates.add(key)
            if bar_date < start or (end is not None and bar_date > end):
                _fail("BAR_OUTSIDE_IDENTITY_VALIDITY")
            if bar.get("instrument_id") != instrument_id:
                _fail("CROSS_SUBJECT_BAR_JOIN")
    if not any(len(ids) >= 2 for ids in code_identities.values()):
        _fail("SAME_CODE_MULTIPLE_PERMANENT_IDS_COVERAGE_MISSING")


def check_open_and_zero_volume(case: dict[str, Any]) -> None:
    """Distinguish a real open equal to a prior close from forward-fill."""
    if len(case["bars"]) < 2:
        _fail("OPEN_VOLUME_ROWS_INSUFFICIENT")
    last_close: dict[str, float] = {}
    traded = previous_equal = previous_different = close_equal = close_different = 0
    for bar in sorted(case["bars"], key=lambda row: (row["instrument_id"], row["date"])):
        identity = bar["instrument_id"]
        opened = float(bar["open"])
        close = float(bar["close"])
        volume = float(bar["volume"])
        if bar.get("open_provenance") not in ALLOWED_OPEN_PROVENANCE:
            _fail("MISSING_OPEN_PROVENANCE")
        prior = last_close.get(identity)
        looks_carried = prior is not None and math.isclose(opened, prior, rel_tol=0, abs_tol=1e-10)
        witness = bar.get("independent_open_reference")
        if witness is None or not math.isclose(opened, float(witness), rel_tol=0, abs_tol=1e-10):
            _fail("OPEN_MISMATCH_INDEPENDENT_REFERENCE")
        if bar["open_provenance"] == "CARRY_FORWARD" and not looks_carried:
            _fail("CARRY_OPEN_NOT_EQUAL_PREVIOUS_CLOSE")
        if bar["open_provenance"] == "INDEPENDENT_OPEN" and bar.get("open_source_id") is None:
            _fail("INDEPENDENT_OPEN_SOURCE_ID_MISSING")
        if bar["open_provenance"] == "UNKNOWN":
            _fail("OPEN_SOURCE_UNVERIFIED")
        zero_volume = math.isclose(volume, 0.0, rel_tol=0, abs_tol=1e-12)
        if volume < 0:
            _fail("NEGATIVE_VOLUME")
        if volume > 0:
            traded += 1
            if bar["open_provenance"] != "INDEPENDENT_OPEN":
                _fail("TRADED_OPEN_NOT_INDEPENDENT")
            if prior is not None and math.isclose(opened, prior, rel_tol=0, abs_tol=1e-10):
                previous_equal += 1
            elif prior is not None:
                previous_different += 1
            if math.isclose(opened, close, rel_tol=0, abs_tol=1e-10):
                close_equal += 1
            else:
                close_different += 1
        repeated_close = prior is not None and math.isclose(close, prior, rel_tol=0, abs_tol=1e-10)
        expected_flag = "ZERO_VOLUME_REPEAT_CLOSE" if zero_volume and repeated_close else "TRADED_OR_NONREPEATING"
        if bar.get("zero_volume_classification") != expected_flag:
            _fail("ZERO_VOLUME_REPEAT_CLASSIFICATION_MISMATCH")
        last_close[identity] = close
    if not traded or previous_equal == 0 or previous_different == 0 or close_equal == 0 or close_different == 0:
        _fail("OPEN_EQUALITY_AND_DIFFERENCE_COVERAGE_MISSING")


def check_corporate_actions(case: dict[str, Any]) -> None:
    """Validate split, rights, dividend factors against a pinned raw series."""
    action_types = set()
    actions_by_date = {}
    for action in case["actions"]:
        action_types.add(action["action_type"])
        multiplier = float(action["reference_price_multiplier"])
        if not multiplier > 0.0:
            _fail("INVALID_SYNTHETIC_ACTION_FACTOR")
        volume_multiplier = float(action["reference_volume_multiplier"])
        if volume_multiplier <= 0:
            _fail("INVALID_SYNTHETIC_VOLUME_FACTOR")
        if action["action_type"] == "CONSOLIDATION" and not (multiplier > 1.0 and volume_multiplier < 1.0):
            _fail("CONSOLIDATION_FACTOR_DIRECTION_INVALID")
        ex_date = _date(action["ex_date"])
        if ex_date in actions_by_date:
            _fail("DUPLICATE_ACTION_EX_DATE")
        actions_by_date[ex_date] = action
        if action.get("independent_action_factor_verified") is not True:
            _fail("ACTION_FACTOR_WITHOUT_INDEPENDENT_REFERENCE")
        if action.get("independent_volume_multiplier_verified") is not True:
            _fail("VOLUME_FACTOR_WITHOUT_INDEPENDENT_REFERENCE")
    if action_types != {"CONSOLIDATION", "RIGHTS", "SPECIAL_DIVIDEND"}:
        _fail("COMPLEX_ACTION_COVERAGE_INCOMPLETE")
    factor = math.prod(float(a["reference_price_multiplier"]) for a in case["actions"])
    if not math.isclose(factor, float(case["expected_total_price_multiplier"]), rel_tol=0, abs_tol=1e-12):
        _fail("ACTION_FACTOR_CHAIN_MISMATCH")
    if len(case["price_rows"]) < 2:
        _fail("ACTION_PRICE_ROWS_INSUFFICIENT")
    if not case.get("bridge_witnesses"):
        _fail("ACTION_EX_DATE_BRIDGES_MISSING")
    rows_by_date = {_date(r["date"]): r for r in case["price_rows"]}
    if len(rows_by_date) != len(case["price_rows"]):
        _fail("ACTION_PRICE_DATES_DUPLICATE")
    for row in case["price_rows"]:
        raw = float(row["raw_close"])
        adjusted_close = float(row["adjusted_close"])
        if not math.isclose(raw, float(row["independent_raw_close"]), rel_tol=0, abs_tol=1e-12):
            _fail("RAW_CLOSE_OVERWRITTEN_BY_ADJUSTMENT")
        immutable = f"{row['instrument_id']}|{row['date']}|{row['raw_close']}|{row['raw_volume']}"
        if row.get("raw_fingerprint_sha256") != hashlib.sha256(immutable.encode()).hexdigest():
            _fail("RAW_IMMUTABLE_FINGERPRINT_MISMATCH")
        future_actions = [a for ex, a in actions_by_date.items() if ex > _date(row["date"])]
        row_factor = math.prod(float(a["reference_price_multiplier"]) for a in future_actions)
        row_volume_factor = math.prod(float(a["reference_volume_multiplier"]) for a in future_actions)
        if not math.isclose(float(row["expected_price_factor"]), row_factor, rel_tol=0, abs_tol=1e-12):
            _fail("ACTION_DATE_PRICE_FACTOR_MISMATCH")
        if not math.isclose(float(row["expected_adjusted_close"]), raw * row_factor, rel_tol=0, abs_tol=1e-10):
            _fail("INDEPENDENT_ADJUSTED_PRICE_WITNESS_MISMATCH")
        if not math.isclose(float(row["adjusted_close"]), raw * row_factor, rel_tol=0, abs_tol=1e-10):
            _fail("ADJUSTED_PRICE_CHAIN_MISMATCH")
        adjusted_volume = float(row["adjusted_volume"])
        raw_volume = float(row["raw_volume"])
        if not math.isclose(float(row["expected_volume_factor"]), row_volume_factor, rel_tol=0, abs_tol=1e-12):
            _fail("ACTION_DATE_VOLUME_FACTOR_MISMATCH")
        if not math.isclose(adjusted_volume, raw_volume * row_volume_factor, rel_tol=0, abs_tol=1e-8):
            _fail("ADJUSTED_VOLUME_MULTIPLIER_MISMATCH")
    bridge_dates = set()
    for witness in case["bridge_witnesses"]:
        ex_date = _date(witness["ex_date"])
        before, after = _date(witness["pre_date"]), _date(witness["post_date"])
        action = actions_by_date.get(ex_date)
        if action is None or not before < ex_date <= after or before not in rows_by_date or after not in rows_by_date:
            _fail("ACTION_BRIDGE_DATE_BINDING_INVALID")
        witness_fields = [witness.get(k) for k in ("ex_date", "pre_date", "post_date", "pre_raw_close", "post_raw_close", "pre_adjusted_close", "post_adjusted_close", "independent_expected_price_bridge")]
        witness_digest = hashlib.sha256(json.dumps(witness_fields, separators=(",", ":")).encode()).hexdigest()
        if witness.get("independent_witness_verified") is not True or witness.get("witness_sha256") != witness_digest:
            _fail("ACTION_BRIDGE_INDEPENDENT_WITNESS_MISSING")
        expected = float(witness["independent_expected_price_bridge"])
        if not math.isclose(expected, float(action["reference_price_multiplier"]), rel_tol=0, abs_tol=1e-12):
            _fail("ACTION_BRIDGE_EXPECTATION_MISMATCH")
        pre_row, post_row = rows_by_date[before], rows_by_date[after]
        if not math.isclose(float(witness["pre_raw_close"]) * expected, float(witness["post_raw_close"]), rel_tol=0, abs_tol=1e-9):
            _fail("ACTION_RAW_EX_DATE_BRIDGE_MISMATCH")
        if not math.isclose(float(witness["pre_raw_close"]), float(pre_row["raw_close"]), rel_tol=0, abs_tol=1e-12) or not math.isclose(float(witness["post_raw_close"]), float(post_row["raw_close"]), rel_tol=0, abs_tol=1e-12):
            _fail("ACTION_RAW_BRIDGE_ROW_BINDING_MISMATCH")
        if not math.isclose(float(witness["pre_adjusted_close"]), float(pre_row["adjusted_close"]), rel_tol=0, abs_tol=1e-10) or not math.isclose(float(witness["post_adjusted_close"]), float(post_row["adjusted_close"]), rel_tol=0, abs_tol=1e-10):
            _fail("ACTION_ADJUSTED_BRIDGE_ROW_BINDING_MISMATCH")
        if not math.isclose(float(witness["pre_adjusted_close"]), float(witness["post_adjusted_close"]), rel_tol=0, abs_tol=1e-9):
            _fail("ACTION_BRIDGE_CONTINUITY_FAILED")
        bridge_dates.add(ex_date)
    if bridge_dates != set(actions_by_date):
        _fail("ACTION_EX_DATE_BRIDGE_COVERAGE_INCOMPLETE")


def check_membership_and_ccass(case: dict[str, Any]) -> None:
    """Compare dated buy/sell-only slices and block settlement backfills."""
    if not case["membership"] or not case["ccass"]:
        _fail("MEMBERSHIP_OR_CCASS_COVERAGE_EMPTY")
    dates = {row["date"] for row in case["membership"]}
    if tuple(sorted(dates)) != tuple(sorted(FROZEN_SAMPLE_DATES)):
        _fail("MEMBERSHIP_SAMPLE_MUST_MATCH_20_FROZEN_DATES")
    for date_text, scenario in REQUIRED_MEMBERSHIP_DATES.items():
        rows = [row for row in case["membership"] if row["date"] == date_text]
        if not rows or not all(row.get("scenario_role") == scenario for row in rows):
            _fail("REQUIRED_MEMBERSHIP_SCENARIO_MISSING")
    roles = {row["scenario_role"] for row in case["membership"]}
    if "SYNTHETIC_RANDOMIZED_DATE_SLICE" not in roles:
        _fail("RANDOMIZED_DATE_SLICE_NOT_IDENTIFIED")
    for row in case["membership"]:
        day = row["date"]
        source = row.get("source_sha256")
        if source != hashlib.sha256(row["source_payload"].encode()).hexdigest():
            _fail("MEMBERSHIP_SOURCE_HASH_MISMATCH")
        publish_time = _timestamp(row["source_publish_time"])
        first_seen = _timestamp(row["first_seen_at"])
        available = _timestamp(row["available_at"])
        if first_seen < publish_time or available < max(first_seen, publish_time):
            _fail("MEMBERSHIP_AVAILABLE_BEFORE_SOURCE_SEEN")
        if available > _timestamp(row["decision_at"]):
            _fail("MEMBERSHIP_LOOKAHEAD")
        if not row.get("expected_decision_known", False):
            if row.get("buy_eligible") is not None or row.get("sell_only") is not None:
                _fail("UNKNOWN_MEMBERSHIP_FILLED_WITH_GUESS")
        elif (row.get("buy_eligible"), row.get("sell_only")) != (row.get("expected_buy_eligible"), row.get("expected_sell_only")):
            _fail("MEMBERSHIP_SLICE_MISMATCH")
        if row.get("eligibility_policy_verified") is True:
            if row.get("expected_decision_known") is not True:
                _fail("ELIGIBILITY_POLICY_WITHOUT_INDEPENDENT_STATUS")
            if row.get("sell_only") != row.get("expected_sell_only") or row.get("buy_eligible") != row.get("expected_buy_eligible"):
                _fail("CERTIFIED_ELIGIBILITY_STATE_MISMATCH")
        elif row.get("buy_eligible") is not None or row.get("sell_only") is not None:
            _fail("UNCERTIFIED_ELIGIBILITY_INFERRED")
        if not day:
            _fail("MEMBERSHIP_DATE_MISSING")

    calendar = case.get("settlement_calendar", {})
    sessions = calendar.get("ordered_sessions", [])
    if calendar.get("status") != "CERTIFIED_SYNTHETIC_ORDERED_CALENDAR" or not sessions:
        _fail("CCASS_CERTIFIED_SESSION_CALENDAR_MISSING")
    if calendar.get("calendar_witness_sha256") != hashlib.sha256("|".join(sessions).encode()).hexdigest():
        _fail("CCASS_SESSION_CALENDAR_WITNESS_MISMATCH")
    session_dates = [_date(x) for x in sessions]
    if session_dates != sorted(set(session_dates)):
        _fail("CCASS_SESSION_CALENDAR_INVALID")
    for row in case["ccass"]:
        settlement = _date(row["settlement_date"])
        if settlement not in session_dates or session_dates.index(settlement) < 2 or _date(row["economic_trade_date"]) != session_dates[session_dates.index(settlement)-2]:
            _fail("CCASS_SETTLEMENT_DATE_TRADE_OFFSET_MISMATCH")
        effective = _date(row["feature_observation_date"])
        if effective != settlement:
            _fail("CCASS_SETTLEMENT_BACKFILLED_TO_TRADE_DATE")
        first_seen = _timestamp(row["first_seen_at"])
        available = _timestamp(row["available_at"])
        published = _timestamp(row["source_publish_time"])
        if row.get("source_sha256") != hashlib.sha256(row["source_payload"].encode()).hexdigest():
            _fail("CCASS_SOURCE_HASH_MISMATCH")
        earliest = datetime.fromisoformat(settlement.isoformat() + "T23:30:00+08:00")
        if published < earliest or first_seen < earliest or available < max(first_seen, published):
            _fail("CCASS_AVAILABLE_BEFORE_SETTLEMENT_PUBLICATION")
        if available > _timestamp(row["decision_at"]):
            _fail("CCASS_LOOKAHEAD")
        if row.get("excluded_participant_ids") != ["A00003", "A00004"]:
            _fail("SOUTHBOUND_SEAT_EXCLUSION_MISSING")


def run_suite(fixture: dict[str, Any]) -> dict[str, Any]:
    checks = [
        ("forced_voluntary_delisting_stale_tail", check_delisting_lifecycle),
        ("permanent_id_code_reuse", check_reused_code_identity),
        ("independent_open_zero_volume", check_open_and_zero_volume),
        ("corporate_actions_raw_close", check_corporate_actions),
        ("daily_membership_ccass_clock", check_membership_and_ccass),
    ]
    passed = []
    for name, check in checks:
        case = fixture[name]
        if not isinstance(case, dict) or not case:
            _fail("CASE_INPUT_EMPTY")
        check(case)
        passed.append({"test": name, "status": "PASS_SYNTHETIC_ONLY"})
    open_case = fixture["independent_open_zero_volume"]
    bars = sorted(open_case["bars"], key=lambda row: (row["instrument_id"], row["date"]))
    previous = {}
    prev_equal = prev_different = close_equal = close_different = 0
    for bar in bars:
        identity = bar["instrument_id"]
        if float(bar["volume"]) > 0:
            if identity in previous:
                if math.isclose(float(bar["open"]), previous[identity], rel_tol=0, abs_tol=1e-10):
                    prev_equal += 1
                else:
                    prev_different += 1
            if math.isclose(float(bar["open"]), float(bar["close"]), rel_tol=0, abs_tol=1e-10):
                close_equal += 1
            else:
                close_different += 1
        previous[identity] = float(bar["close"])
    return {
        "suite": "HK017_VENDOR_5TEST_DRY_RUN",
        "status": "PASS_SYNTHETIC_ONLY",
        "pass_count": len(passed),
        "test_count": len(checks),
        "live_vendor_assessment": "NOT_RUN",
        "source_authority": "SYNTHETIC_FIXTURE_ONLY",
        "network_download_bytes": 0,
        "fit": 0,
        "checks": passed,
        "open_vs_previous_close_denominator": prev_equal + prev_different,
        "open_equal_to_previous_close": prev_equal,
        "open_different_from_previous_close": prev_different,
        "open_vs_close_denominator": close_equal + close_different,
        "open_equal_to_close": close_equal,
        "open_different_from_close": close_different,
        "unverified_provider_candidates": ["RQData HK", "Wind", "Choice", "HKEX Marketplace DSSD"],
        "excluded_provider_routes": ["Norgate", "IBKR", "Futu OpenD", "EODHD standalone"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Run only the pinned local synthetic fixture")
    parser.add_argument("--fixture", type=Path, required=True, help="Local synthetic JSON fixture")
    args = parser.parse_args()
    if not args.dry_run:
        parser.error("Only --dry-run against a local fixture is implemented")
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    result = run_suite(fixture)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
