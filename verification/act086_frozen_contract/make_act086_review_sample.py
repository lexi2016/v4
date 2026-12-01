"""Build the ACT086 sample from the already-exposed radar; no new observations."""
import argparse
from pathlib import Path

from prepare_act086 import FLAGS, PINS, TACTICS, file_pin, read, source_path, write
from export_act086_evidence import CORE, STRICT, EXIT, SSE_2026, SZSE_2026

UNKNOWN = "UNKNOWN"
T09_DISPLAY = "W/Y 重站代理，坑口结构待核"


def execution_group():
    return {
        "raw_price": UNKNOWN, "price_basis_required": "RAW",
        "raw_limit_up": UNKNOWN, "raw_limit_down": UNKNOWN,
        "rule_effective_date": "2026-07-06",
        "board_rule_source": [SSE_2026, SZSE_2026],
        "halt_state": UNKNOWN, "order_submit_time": UNKNOWN,
        "illustrative_initial_gross_target_cny": 100000,
        "executable_gross_and_100_share_lot_quantity": UNKNOWN,
        "available_auction_quantity_shares": UNKNOWN, "filled_quantity_shares": UNKNOWN,
        "fill_status": UNKNOWN, "unknown_reason": "ACT083B carries adjusted EOD 60-day data only; raw price, session status, actual advance quantity/order, bid queue and execution not certified.",
    }


def structure_group(tags, facts):
    return {
        "mechanical_hit_tags": tags,
        "confirmed_structure_evidence": UNKNOWN,
        "structure_subtype_display": T09_DISPLAY if TACTICS[4] in tags else UNKNOWN,
        "structure_confirmation_status": UNKNOWN,
        "key_K_anchor": UNKNOWN, "pit_rim_anchor": UNKNOWN, "pit_bottom_anchor": UNKNOWN,
        "invalidation_level": UNKNOWN, "pulse_width": UNKNOWN,
        "contraction_on_pullback_evidence": UNKNOWN,
        "read_only_D_candle_range_close": facts.get("shape_width_over_close"),
        "read_only_D_VR5": facts.get("VR5"),
        "read_only_candidate_low_reference_QFQ_ASOF": facts.get("R4_reference_L_D_QFQ_ASOF"),
        "reason": "Mechanical tags are recorded independently of time-stamped structure-specific verification. Known chart review is provenance only.",
    }


def risk_group():
    return {name: {"status": UNKNOWN, "source": UNKNOWN, "announcement_time": UNKNOWN,
                   "effective_or_scheduled_date": UNKNOWN, "amount_or_shares": UNKNOWN,
                   "reason": "Point-in-time issuer filing evidence was absent from the exposed radar input."}
            for name in ("profit_warning_or_revision", "regulatory_action_or_investigation",
                         "equity_pledge_freeze", "lockup_expiry_or_share_reduction")}


def sample(artifacts, out):
    p = source_path(artifacts, "ACT083B")
    digest, size = PINS["ACT083B"][-2:]
    pin = file_pin(p, digest, size)
    radar = read(p)
    assert radar["D"] == 20261130 and radar["outcome_calculations"] == 0
    arms = {}
    for arm in (CORE, STRICT):
        cards = []
        rejects = []
        for facts in radar["all_hits_sorted_for_TDX"]:
            c, amount, j = (facts[k] for k in ("code", "amount20", "daily_J"))
            tags = list(facts["all_confirmed_tactics"])
            original_tags = tags.copy()
            if not 50_000_000 <= amount < 200_000_000 or c.startswith(("688", "689")) and c.endswith(".SH"):
                rejects.append({"code": c, "source_tags": tags, "amount20": amount, "reason": "AMOUNT20_OR_STAR"})
                continue
            if TACTICS[4] in tags and (j is None or j > 85):
                tags.remove(TACTICS[4])
            if arm == STRICT and TACTICS[3] in tags and (j is None or j >= 55):
                tags.remove(TACTICS[3])
            if not tags:
                rejects.append({"code": c, "source_tags": original_tags, "amount20": amount, "reason": "J_TAG_FILTER"})
                continue
            tags.sort(key=TACTICS.index)
            assert len(facts["recent_60_daily_OHLCV_W_Y_J"]) == 60
            cards.append({
                "code": c, "original_signal_D": radar["D"], "tracking_trading_age": 0,
                "arm": arm, "exit": EXIT,
                "execution_capacity": execution_group(),
                "structure_invalidation": structure_group(tags, facts),
                "announcement_and_equity_risk": risk_group(),
                "primary_mechanical_tag": tags[0],
                "fixed_band_context": {"amount20_cny": amount, "qualified_mother_set_percentile": UNKNOWN},
                "mechanical_sort_tightness": facts["shape_width_over_close"],
                "60_date_kline_QFQ_ASOF": facts["recent_60_daily_OHLCV_W_Y_J"],
            })
        cards.sort(key=lambda x: (TACTICS.index(x["primary_mechanical_tag"]), x["mechanical_sort_tightness"], x["code"]))
        arms[arm] = {"cards": cards, "exposed_source_hits_rejected": rejects}
    assert {r["code"] for r in arms[CORE]["cards"]} == {"000543.SZ", "600993.SH", "300154.SZ", "603279.SH", "600960.SH"}
    assert {r["code"] for r in arms[STRICT]["cards"]} == {"000543.SZ", "600993.SH", "300154.SZ"}
    tracker_synthetic = {
        "status": "SYNTHETIC_NOT_MARKET_SIGNALS",
        "asof_session_ordinal": 102,
        "CORE": [
            {"fixture_symbol": "FIXTURE_X", "signal_session_ordinal": 100, "age": 2,
             "frozen_eligible_at_original_D": True, "status_now": "UNCONFIRMED_PULLBACK"},
            {"fixture_symbol": "FIXTURE_Y", "signal_session_ordinal": 101, "age": 1,
             "frozen_eligible_at_original_D": True, "status_now": UNKNOWN},
            {"fixture_symbol": "FIXTURE_Z", "signal_session_ordinal": 102, "age": 0,
             "frozen_eligible_at_original_D": True, "status_now": "FRESH_SIGNAL"},
        ],
        "STRICT": [
            {"fixture_symbol": "FIXTURE_X", "signal_session_ordinal": 100, "age": 2,
             "frozen_eligible_at_original_D": True, "status_now": "UNCONFIRMED_PULLBACK"},
            {"fixture_symbol": "FIXTURE_Z", "signal_session_ordinal": 102, "age": 0,
             "frozen_eligible_at_original_D": True, "status_now": "FRESH_SIGNAL"},
        ],
    }
    result = {
        "status": "PASS_RECORDING_ONLY", "guards": FLAGS,
        "source": {"file_id": PINS["ACT083B"][2], "source_kind": "EXPOSED_FEATURE_ONLY", **pin},
        "sample_signal_day": radar["D"], "arm_outputs": arms,
        "tracking_sample_exposed": {"sample_has_only_original_day_of_D_qualification": True,
                                    "age0_codes_by_arm": {arm: [c["code"] for c in v["cards"]] for arm, v in arms.items()},
                                    "ages_1_2": UNKNOWN,
                                    "reason": "Original signed D-1 and D-2 arm eligibility was not supplied. Illustrations below are synthetic."},
        "tracking_sample_synthetic": tracker_synthetic,
        "read_only_diagnostics": {
            "market_breadth": radar["market_breadth"],
            "fixed_amount_band": {"observed_band_hits_in_already_exposed_all_golden_hit_list": 5,
                                  "observed_all_golden_hit_list_denominator": 11, "known_fraction": 5/11,
                                  "full_same_qualification_mother_set_fixed_band_coverage": UNKNOWN,
                                  "same_qualified_mother_set_percentile_required": UNKNOWN,
                                  "why": "Underlying amount20 values for the full mother set were not carried in ACT083B. Full breadth and BASE50 denominators are separately disclosed."},
            "full_market_base50": radar["BASE_50M_classification"],
            "high_sample": {"11_30_current_is_HIGH": False, "consecutive_HIGH_session_count_current_D": 0,
                            "blocked_candidates_under_HIGH_on_D": 0, "actual_residual_exposure": UNKNOWN},
            "synthetic_high_streak": {"high_run_length": 2, "blocked_candidates": 3,
                                      "marked_residual_value_cny": 12345, "source": "SYNTHETIC_DONT_JOIN_TO_MARKET"},
        },
        "tracker_rule": "Original D eligibility, original tag and rank are immutable. Attach age over exchange trading sessions and current status for display only.",
        "no_mechanical_influence": ["tracking_pool", "amount_cross_section_percentile", "coverage",
                                    "high_duration_reporting", "risk_review", "market_microstructure_diagnostics"],
    }
    write(out / "ACT086_REVIEW_CARD_AND_TRACKER_SAMPLE.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sample(args.artifacts, args.output)
