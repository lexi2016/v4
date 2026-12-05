"""Synthetic-only regressions for the commercial-data blind-test skeleton."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from vendor_harness import (
    CaseRejected,
    check_corporate_actions,
    check_delisting_lifecycle,
    check_membership_and_ccass,
    check_open_and_zero_volume,
    check_reused_code_identity,
    run_suite,
)


FIXTURE = Path(__file__).with_name("synthetic_vendor_fixture.json")


@pytest.fixture
def fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_positive_five_case_dry_run(fixture):
    result = run_suite(fixture)
    assert result["status"] == "PASS_SYNTHETIC_ONLY"
    assert result["pass_count"] == result["test_count"] == 5
    assert result["live_vendor_assessment"] == "NOT_RUN"
    assert result["network_download_bytes"] == 0
    assert result["open_vs_previous_close_denominator"] == 2
    assert result["open_equal_to_previous_close"] == 1
    assert result["open_different_from_previous_close"] == 1
    assert result["open_vs_close_denominator"] == 3
    assert result["open_equal_to_close"] == 1
    assert result["open_different_from_close"] == 2


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda x: x["instruments"][0]["bars"].append({"date": "2021-04-16", "instrument_id": "SYN-ID-101", "close": 1.9}), "POST_DELIST_STALE_PRICE"),
        (lambda x: x["instruments"][1].update(delisting_reason=None), "MISSING_OR_UNKNOWN_DELISTING_REASON"),
        (lambda x: x["instruments"][1].update(delisting_reason="UNKNOWN_REASON"), "MISSING_OR_UNKNOWN_DELISTING_REASON"),
    ],
)
def test_reject_stale_post_delisting_and_missing_reason(fixture, mutate, reason):
    broken = deepcopy(fixture["forced_voluntary_delisting_stale_tail"])
    mutate(broken)
    with pytest.raises(CaseRejected, match=reason):
        check_delisting_lifecycle(broken)


def test_reject_permanent_id_reuse_across_issuers(fixture):
    broken = deepcopy(fixture["permanent_id_code_reuse"])
    broken["episodes"][1]["instrument_id"] = broken["episodes"][0]["instrument_id"]
    broken["episodes"][1]["bars"][0]["instrument_id"] = broken["episodes"][0]["instrument_id"]
    with pytest.raises(CaseRejected, match="PERMANENT_ID_REUSED_ACROSS_ISSUERS"):
        check_reused_code_identity(broken)


def test_reject_same_code_date_joined_to_two_ids(fixture):
    broken = deepcopy(fixture["permanent_id_code_reuse"])
    broken["episodes"][1]["valid_from"] = "2021-04-14"
    broken["episodes"][1]["bars"][0]["date"] = "2021-04-14"
    with pytest.raises(CaseRejected, match="CODE_VALIDITY_INTERVALS_OVERLAP"):
        check_reused_code_identity(broken)


def test_reject_overlapping_declared_identity_lifetimes_without_bar_overlap(fixture):
    broken = deepcopy(fixture["permanent_id_code_reuse"])
    broken["episodes"][1]["valid_from"] = "2021-04-14"
    with pytest.raises(CaseRejected, match="CODE_VALIDITY_INTERVALS_OVERLAP"):
        check_reused_code_identity(broken)


def test_reject_when_reused_code_vector_has_no_same_code_pair(fixture):
    broken = deepcopy(fixture["permanent_id_code_reuse"])
    broken["episodes"][1]["code"] = "54321"
    with pytest.raises(CaseRejected, match="SAME_CODE_MULTIPLE_PERMANENT_IDS_COVERAGE_MISSING"):
        check_reused_code_identity(broken)


def test_allow_equal_open_when_independent_and_flag_zero_volume(fixture):
    case = deepcopy(fixture["independent_open_zero_volume"])
    assert case["bars"][1]["open"] == case["bars"][0]["close"]
    check_open_and_zero_volume(case)
    assert case["bars"][2]["zero_volume_classification"] == "ZERO_VOLUME_REPEAT_CLOSE"


def test_reject_traded_open_marked_as_carry_forward_even_when_equal(fixture):
    case = deepcopy(fixture["independent_open_zero_volume"])
    case["bars"][1]["open_provenance"] = "CARRY_FORWARD"
    with pytest.raises(CaseRejected, match="TRADED_OPEN_NOT_INDEPENDENT"):
        check_open_and_zero_volume(case)


def test_reject_empty_open_volume_case(fixture):
    case = deepcopy(fixture["independent_open_zero_volume"])
    case["bars"] = []
    with pytest.raises(CaseRejected, match="OPEN_VOLUME_ROWS_INSUFFICIENT"):
        check_open_and_zero_volume(case)


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("independent_open_reference", 10.3, "OPEN_MISMATCH_INDEPENDENT_REFERENCE"),
        ("open_provenance", "UNKNOWN", "OPEN_SOURCE_UNVERIFIED"),
    ],
)
def test_reject_open_imputation_unknown_and_zero_volume_mislabel(fixture, field, value, reason):
    case = deepcopy(fixture["independent_open_zero_volume"])
    target_index = 2 if field == "zero_volume_classification" else 1
    case["bars"][target_index][field] = value
    with pytest.raises(CaseRejected, match=reason):
        check_open_and_zero_volume(case)


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda x: x["price_rows"][0].update(raw_close=42.75), "RAW_CLOSE_OVERWRITTEN_BY_ADJUSTMENT"),
        (lambda x: x["price_rows"][0].update(adjusted_volume=1200 * x["expected_total_price_multiplier"]), "ADJUSTED_VOLUME_MULTIPLIER_MISMATCH"),
        (lambda x: x["actions"][1].update(independent_action_factor_verified=False), "ACTION_FACTOR_WITHOUT_INDEPENDENT_REFERENCE"),
        (lambda x: x["actions"].pop(), "COMPLEX_ACTION_COVERAGE_INCOMPLETE"),
    ],
)
def test_reject_action_factor_and_raw_close_corruption(fixture, mutate, reason):
    case = deepcopy(fixture["corporate_actions_raw_close"])
    mutate(case)
    with pytest.raises(CaseRejected, match=reason):
        check_corporate_actions(case)


def test_reject_same_action_factor_applied_to_every_date(fixture):
    case = deepcopy(fixture["corporate_actions_raw_close"])
    all_factor = case["expected_total_price_multiplier"]
    for row in case["price_rows"]:
        row["adjusted_close"] = row["raw_close"] * all_factor
    with pytest.raises(CaseRejected, match="ADJUSTED_PRICE_CHAIN_MISMATCH"):
        check_corporate_actions(case)


def test_reject_ex_date_raw_discontinuity_and_raw_mutation(fixture):
    case = deepcopy(fixture["corporate_actions_raw_close"])
    case["bridge_witnesses"][0]["post_raw_close"] += 1
    with pytest.raises(CaseRejected, match="ACTION_BRIDGE_INDEPENDENT_WITNESS_MISSING"):
        check_corporate_actions(case)
    case = deepcopy(fixture["corporate_actions_raw_close"])
    case["price_rows"][0]["raw_close"] += 1
    case["price_rows"][0]["independent_raw_close"] += 1
    with pytest.raises(CaseRejected, match="RAW_IMMUTABLE_FINGERPRINT_MISMATCH"):
        check_corporate_actions(case)


def test_reject_empty_action_rows(fixture):
    case = deepcopy(fixture["corporate_actions_raw_close"])
    case["price_rows"] = []
    with pytest.raises(CaseRejected, match="ACTION_PRICE_ROWS_INSUFFICIENT"):
        check_corporate_actions(case)


def test_accept_reverse_consolidation_factor_direction_and_adjacent_witness(fixture):
    case = deepcopy(fixture["corporate_actions_raw_close"])
    consolidation = case["actions"][0]
    witness = case["bridge_witnesses"][0]
    assert consolidation["reference_price_multiplier"] > 1
    assert consolidation["reference_volume_multiplier"] < 1
    assert witness["post_date"] == "2024-01-03"
    assert witness["pre_date"] == "2024-01-02"
    check_corporate_actions(case)


def test_reject_consolidation_with_split_direction(fixture):
    case = deepcopy(fixture["corporate_actions_raw_close"])
    case["actions"][0]["reference_price_multiplier"] = .1
    case["actions"][0]["reference_volume_multiplier"] = 10
    with pytest.raises(CaseRejected, match="CONSOLIDATION_FACTOR_DIRECTION_INVALID"):
        check_corporate_actions(case)


def test_membership_twenty_distinct_frozen_date_slices_and_ccass_settlement_day(fixture):
    check_membership_and_ccass(fixture["daily_membership_ccass_clock"])
    dates = {r["date"] for r in fixture["daily_membership_ccass_clock"]["membership"]}
    assert len(dates) == 20
    row = fixture["daily_membership_ccass_clock"]["ccass"][0]
    assert row["economic_trade_date"] == "2023-06-16"
    assert row["settlement_date"] == "2023-06-20"
    unknown = next(r for r in fixture["daily_membership_ccass_clock"]["membership"] if r["instrument_id"] == "SYN-ID-UNKNOWN-LOWCAP")
    assert unknown["market_cap_hkd"] < 4_000_000_000
    assert unknown["buy_eligible"] is None and unknown["sell_only"] is None


def test_reject_unbound_ccass_calendar_witness(fixture):
    case = deepcopy(fixture["daily_membership_ccass_clock"])
    case["settlement_calendar"]["ordered_sessions"].remove("2023-06-19")
    with pytest.raises(CaseRejected, match="CCASS_SESSION_CALENDAR_WITNESS_MISMATCH"):
        check_membership_and_ccass(case)


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda x: x["membership"][0].update(buy_eligible=False), "MEMBERSHIP_SLICE_MISMATCH"),
        (lambda x: x["membership"][0].update(source_payload="future changed"), "MEMBERSHIP_SOURCE_HASH_MISMATCH"),
        (lambda x: x["membership"][0].update(available_at="2015-01-02T20:00:00+08:00"), "MEMBERSHIP_LOOKAHEAD"),
        (lambda x: x["membership"][0].update(expected_decision_known=False), "UNKNOWN_MEMBERSHIP_FILLED_WITH_GUESS"),
        (lambda x: x["membership"].__setitem__(slice(None), [r for r in x["membership"] if r["date"] != "2016-12-30"]), "MEMBERSHIP_SAMPLE_MUST_MATCH_20_FROZEN_DATES"),
        (lambda x: x["membership"][1].update(buy_eligible=True, sell_only=False), "MEMBERSHIP_SLICE_MISMATCH"),
        (lambda x: x["ccass"][0].update(feature_observation_date="2023-06-14"), "CCASS_SETTLEMENT_BACKFILLED_TO_TRADE_DATE"),
        (lambda x: x["ccass"][0].update(economic_trade_date="2023-06-15"), "CCASS_SETTLEMENT_DATE_TRADE_OFFSET_MISMATCH"),
        (lambda x: x["ccass"][0].update(first_seen_at="2023-06-20T23:20:00+08:00"), "CCASS_AVAILABLE_BEFORE_SETTLEMENT_PUBLICATION"),
        (lambda x: x["ccass"][0].update(excluded_participant_ids=[]), "SOUTHBOUND_SEAT_EXCLUSION_MISSING"),
    ],
)
def test_reject_membership_and_ccass_clock_injected_errors(fixture, mutate, reason):
    case = deepcopy(fixture["daily_membership_ccass_clock"])
    mutate(case)
    with pytest.raises(CaseRejected, match=reason):
        check_membership_and_ccass(case)


@pytest.mark.parametrize("name", ["forced_voluntary_delisting_stale_tail", "permanent_id_code_reuse", "independent_open_zero_volume", "corporate_actions_raw_close", "daily_membership_ccass_clock"])
def test_suite_rejects_each_empty_subinput(fixture, name):
    broken = deepcopy(fixture)
    case = broken[name]
    key = {"forced_voluntary_delisting_stale_tail":"instruments", "permanent_id_code_reuse":"episodes", "independent_open_zero_volume":"bars", "corporate_actions_raw_close":"price_rows", "daily_membership_ccass_clock":"ccass"}[name]
    case[key] = []
    with pytest.raises(CaseRejected):
        run_suite(broken)
