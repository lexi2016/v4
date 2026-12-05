#!/usr/bin/env python3
"""ACT-104 R9 predeclared BEAR RS5 ablation. One bounded Mac run, no fitting."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import fcntl
from fractions import Fraction
from hashlib import sha256
import importlib.util
import json
from multiprocessing import get_context
from pathlib import Path
import sys
from time import monotonic

import numpy as np

TASK = "ACT-104-R9-BEAR-RS5-ABLATION-AND-FINALIST-FREEZE-01"
EVIDENCE_SCOPE = "REAL_DEV_EXPLORATORY_NON_PIT_DISCLOSED_2022_2025_R9_SINGLE_ABLATION"
ARCHIVE = Path("/Users/lexi/Desktop/待删除文件夹")
R8_OUTPUT = ARCHIVE / "ACT104_R8_REAL_DEV_DISCLOSED_BASELINE_01/output"
R8_PATH = R8_OUTPUT / "ACT104_R8_RUN_SCRIPT.py"
R8_RESULT = R8_OUTPUT / "ACT104_R8_REAL_DEV_BASELINE_RESULT.json"
R8_SHA = "4898a121be2aff1d8bd2e7e4ccbc3a876c5360122f61e147e764e0b53a6a7afe"
R8_RESULT_SHA = "8d4e9631f40238862361df8ea2fb60c9d8ae4b8e10e2cb57add9383155f005af"
R3_SHA = "e99a97c671b2e04703aa55eb7183d312c74985d9bae0d9fc3d5f9227042b2ff0"
R6_SHA = "d7b98bb668e35a4c3f1f1533a848be76b63cf48d1794084443d3e263658c11c3"
PREDICATE_SHA = "919ef740d7be4c24ab27c1f31d4faf80ec70775baf22cb8f9558cd073f8ab522"
EXECUTION_SHA = "f16e9ad4201acb948aefc478024965bfe00d283338412e3fdc8b5b625f40bd78"
CAND_R3 = "CAND_R3_PURE_ROUTER"
CAND_OLD = "CAND_OLD31_FROZEN_BASE"
CAND_R9 = "CAND_R9_BEAR_RS5_DAMPED"
ANCHORS = (20240924, 20241008, 20250407, 20250902)
PAIRS = {
    "R9_MINUS_R3": (CAND_R9, CAND_R3),
    "R9_MINUS_OLD31": (CAND_R9, CAND_OLD),
    "R3_MINUS_OLD31": (CAND_R3, CAND_OLD),
}
VARIANT = {
    "base_router_sha256": R3_SHA, "active_regime": "BEAR",
    "stock_Dminus5": "same R8 common exchange-session axis",
    "market_5session_return": "frozen R8 matched-stock equal-weight index_momentum_5",
    "score": "round(R3_score - 100 * max(RS5, 0), 10) if observed, otherwise original score",
    "negative_delta_weight": 100, "decimals": 10, "missing_RS5": "zero_penalty_original_score",
    "sort": ["unchanged_R3_tier_ASC", "damped_score_DESC", "symbol_ASC"],
    "non_BEAR": "byte-identical original route, score and tickets",
}
FALLBACK_REASONS = (
    None, "PRIMARY_TIER_INSUFFICIENT", "LOW_CONFIDENCE_OR_UNKNOWN_STAGE",
    "FULL_POOL_REQUIRED_HARD_VETO_REVIEW_ONLY",
)
ROUTE_CONTEXT = (
    "observation_date", "signal_cutoff", "market_regime_id", "market_evidence_sha256",
    "eligible_pool_sha256", "code_sha256", "config_sha256", "recommendation_status",
)
STATE = {}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    with path.open("rb") as stream:
        hasher = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        return hasher.hexdigest()


def load_r8():
    require(digest(R8_PATH) == R8_SHA and digest(R8_RESULT) == R8_RESULT_SHA, "SHA_MISMATCH:R8")
    spec = importlib.util.spec_from_file_location("pft_act104_r9_pinned_r8", R8_PATH)
    require(spec is not None and spec.loader is not None, "R8_IMPORT_UNAVAILABLE")
    r8 = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = r8
    spec.loader.exec_module(r8)
    payload = R8_RESULT.read_bytes()
    require(sha256(payload).hexdigest() == R8_RESULT_SHA and digest(R8_PATH) == R8_SHA, "SHA_DRIFT:R8")
    return r8, json.loads(payload)


def apply_variant(base, session, *, closes=None, market_features=None, witness=False):
    r8, router = STATE["r8"], STATE["r3"]
    counters = Counter()
    if base["market_regime_id"] != VARIANT["active_regime"]:
        return base, counters, None
    config = STATE["config"]
    if closes is None:
        closes = r8.STATE["fields"]["close"]
    if market_features is None:
        market_features = r8.STATE["market_features"]
    market_return = market_features[session]["index_momentum_5"]
    ranking = []
    if witness:
        observations = {}
    else:
        observations = None
    for symbol, evidence in base["stock_evidence"].items():
        tier = router._tier("BEAR", evidence["stock_phase_id"], config["primary_phases"])
        stock = r8.STATE["stock_lookup"][symbol]
        rs5 = None
        if session >= 5 and market_return is not None:
            today, past = closes[stock, session], closes[stock, session - 5]
            if today > 0 and past > 0:
                rs5 = r8.finite_number(today / past - 1 - market_return)
        counters["eligible_stock_sessions"] += 1
        if rs5 is None:
            counters["missing_RS5_zero_penalty"] += 1
            score = evidence["score"]
        else:
            counters["observed_RS5"] += 1
            counters["positive_RS5"] += int(rs5 > 0)
            score = round(evidence["score"] - VARIANT["negative_delta_weight"] * max(rs5, 0), VARIANT["decimals"])
        ranking.append((tier, -score, symbol))
        if witness:
            observations[symbol] = (tier, evidence["stock_phase_id"], evidence["hard_veto_ids"],
                                    evidence["score"], rs5, score)
    ranking.sort()
    context = {field: base[field] for field in ROUTE_CONTEXT}
    context["code_sha256"] = STATE["r9_code_sha"]
    context["config_sha256"] = STATE["variant_sha"]
    slots = []
    for rank, (tier, negated, symbol) in enumerate(ranking[:5], 1):
        original = base["stock_evidence"][symbol]
        ticket = {
            **context, "rank": rank, "symbol": symbol, "score": -negated,
            "stock_phase_id": original["stock_phase_id"],
            "stock_evidence_sha256": router._identity(original),
            "route_branch_id": config["tiers"][tier],
            "fallback_triggered": tier != 0, "fallback_reason": FALLBACK_REASONS[tier],
        }
        slots.append({**ticket, "ticket_sha256": router._identity(ticket)})
    if len(slots) < 5:
        slots.extend(base["slots"][len(slots):])
    projected = {**base, **context, "slots": slots, "fallback_triggered": any(row["fallback_triggered"] for row in slots)}
    return projected, counters, observations


def anchor_one(day):
    r8, router = STATE["r8"], STATE["r3"]
    state = r8.STATE
    session = state["day_lookup"][day]
    iso, d = state["iso"], state["iso"][session]
    end = session + 1
    prefix_fields = {name: array[:, :end] for name, array in state["fields"].items()}
    prefix_market, prefix_features, _ = r8.market_proxy(
        state["sessions"][:end], iso[:end], prefix_fields, STATE["valid_shape"][:, :end],
    )
    require(prefix_market == [row for row in state["market"] if row["observation_date"] <= d],
            f"R9_INDEPENDENT_MARKET_PREFIX_DRIFT:{day}")
    require(prefix_features[session] == state["market_features"][session], f"R9_RS5_MARKET_WITNESS_DRIFT:{day}")
    full_r3 = r8.r3_run(session, future=True, untruncated=True)
    prefix_r3 = router.route_top5(
        prefix_market, r8.StockHistory(session, untruncated=True),
        state["codes"][state["common"][session]].tolist(), d=d, t_cut=r8.cutoff(d), code_sha256=R3_SHA,
    )
    require(prefix_r3 == full_r3, f"R9_BASE_R3_PREFIX_DRIFT:{day}")
    full, full_counts, full_witness = apply_variant(full_r3, session, witness=True)
    prefix, prefix_counts, prefix_witness = apply_variant(
        prefix_r3, session, closes=prefix_fields["close"], market_features=prefix_features, witness=True,
    )
    require(full == prefix and full_counts == prefix_counts and full_witness == prefix_witness,
            f"R9_VARIANT_PHYSICAL_PREFIX_DRIFT:{day}")
    bounded_base = r8.r3_run(session)
    bounded, bounded_counts, bounded_witness = apply_variant(bounded_base, session, witness=True)
    require(r8.phase_scores(full_r3) == r8.phase_scores(bounded_base)
            and full_counts == bounded_counts and full_witness == bounded_witness,
            f"R9_46_BAR_SCORE_PHASE_DRIFT:{day}")
    rank_fields = ("rank", "symbol", "score", "route_branch_id", "fallback_triggered", "fallback_reason", "stock_phase_id")
    require(all(all(longer[field] == shorter[field] for field in rank_fields)
                for longer, shorter in zip(full["slots"], bounded["slots"], strict=True)),
            f"R9_46_BAR_RANK_DRIFT:{day}")
    unchanged = full_r3["market_regime_id"] != "BEAR"
    if unchanged:
        require(router.canonical_bytes(full["slots"]) == router.canonical_bytes(full_r3["slots"]),
                f"R9_NONBEAR_TICKET_DRIFT:{day}")
    require(sum(slot["ticket_sha256"] is not None for slot in full["slots"]) == 5, f"R9_ANCHOR_TOP5_MISSING:{day}")
    return {
        "date": day, "regime": full["market_regime_id"], "stock_witness_count": len(full["stock_evidence"]),
        "exact_full_vs_physical_prefix_match": True, "independently_reconstructed_RS5_market_prefix_match": True,
        "observation_width_46_score_phase_route_match": True, "non_BEAR_tickets_byte_identical": True if unchanged else None,
        "full_R3_stock_evidence_sha256": r8.identity(full_r3["stock_evidence"]),
        "full_R9_RS5_score_witness_sha256": r8.identity(full_witness),
        "untruncated_R9_ticket_sha256": [slot["ticket_sha256"] for slot in full["slots"]],
        "window46_R9_ticket_sha256": [slot["ticket_sha256"] for slot in bounded["slots"]],
        "RS5_counts": dict(full_counts),
    }


def route_one(session):
    r8, router = STATE["r8"], STATE["r3"]
    base = r8.r3_run(session)
    variant, counters, _ = apply_variant(base, session)
    regime = base["market_regime_id"]
    if regime != "BEAR":
        require(router.canonical_bytes(base["slots"]) == router.canonical_bytes(variant["slots"]),
                f"R9_NONBEAR_ROUTING_DRIFT:{session}")
        counters["non_BEAR_days_exact"] = 1
        counters["non_BEAR_tickets_exact"] = sum(slot["ticket_sha256"] is not None for slot in base["slots"])
    else:
        counters["BEAR_days"] = 1
        counters["BEAR_top5_symbol_orders_changed"] = (
            [slot["symbol"] for slot in base["slots"]] != [slot["symbol"] for slot in variant["slots"]]
        )
    return ((session, regime, base["slots"]), (session, regime, variant["slots"]), dict(counters))


def bind_data(r8, r7, upstream):
    manifest_path = r7.PAIR / "generations" / (r7.GENERATION + ".json")
    lease = r7.PAIR / "leases" / (r7.GENERATION + ".lock")
    r7._regular_stamp(lease)
    with lease.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        r7._verify_pointer(manifest_path)
        manifest = r7._verify_manifest(manifest_path)
        owner = r7._verify_publisher(manifest)
        reader = r7._load_pinned_reader()
        table, blocks, receipt = r8.read_panel(r7, reader, manifest)
        r7._recheck_role(reader, manifest["roles"]["selector"], blocks)
        r7._verify_pointer(manifest_path)
    prior_source = upstream["source_binding"]
    require(owner["asof_date"] == 20261204 and not owner["pit_certified"], "R8_VINTAGE_DRIFT")
    require(prior_source["paired_generation_id"] == r7.GENERATION
            and prior_source["generation_manifest_sha256"] == r7.MANIFEST_SHA
            and prior_source["publisher_receipt_sha256"] == r7.PUBLISHER_SHA
            and prior_source["V4_reader_sha256"] == r7.READER_SHA, "R8_GENERATION_ANCESTRY_DRIFT")
    require(all(receipt[key] == prior_source[key] for key in receipt if key != "projected_columns")
            and list(receipt["projected_columns"]) == prior_source["projected_columns"], "R8_PANEL_PROJECTION_DRIFT")
    return table, receipt


def _json_shape(r8, value):
    return json.loads(json.dumps(r8.jsonable(value), allow_nan=False))


def verify_control_reproduction(r8, upstream, common_days, daily, reports, score_custody):
    previous_calendar = upstream["common_calendar"]
    require(r8.identity([day.D for day in common_days]) == previous_calendar["common_sessions_sha256"]
            and daily == previous_calendar["daily_coverage_and_pool_hash"], "R8_COMMON_CALENDAR_POOL_DRIFT")
    require(_json_shape(r8, score_custody) == upstream["OLD31_score_custody"], "R8_OLD31_FOLD_CUSTODY_DRIFT")
    checked = {}
    for candidate, old_name in ((CAND_R3, "R3"), (CAND_OLD, "OLD_31")):
        report = reports[candidate]
        previous = upstream["R3_and_OLD31"][old_name]
        strict = _json_shape(r8, report["scores"])
        settled = _json_shape(r8, r8.group_metrics(report["ledger"]))
        require(strict == previous["strict_R6"] and settled == previous["settled_and_identification_bounds"]
                and report["dispatch_slot_counts"] == previous["dispatch_slot_counts"],
                "R8_CONTROL_SCORE_OR_DENOMINATOR_DRIFT:" + old_name)
        checked[candidate] = {"strict_R6_40_60_exact": True, "settled_and_identification_bounds_exact": True,
                              "dispatch_slot_counts_exact": True, "strict_summary_sha256": r8.identity(strict)}
    return {"original_common_session_count": len(common_days), "every_daily_pool_hash_exact": True,
            "OLD31_fold_file_and_index_identity_exact": True, "controls": checked}


def fully_resolved_days(report):
    """One day is retained only when all five original slots resolve at all H."""
    r6 = STATE["r6"]
    return {
        day["session"] for day in report["ledger"]
        if all(slot["outcomes"][h]["status"] in (r6.EXECUTABLE, r6.KNOWN_MISS)
               for slot in day["slots"] for h in r6.HORIZONS)
    }


def compact_subset(report, selected):
    """R6 score projection of original outcomes, without shifting execution dates."""
    r6 = STATE["r6"]
    require(not report["off_calendar_submissions"], "R6_OFF_CALENDAR_SUBMISSION")
    market_calendar, evaluation_asof, identities = report["common_identity"]
    day_records = tuple(day for day in report["ledger"] if day["session"] in selected)
    picked_identities = tuple(row for row in identities if row[0] in selected)
    require(len(day_records) == len(selected) == len(picked_identities), "R6_SUBSET_DATE_IDENTITY_DRIFT")
    scores = {cost: r6._score(day_records, cost, 0) for cost in r6.COSTS_BPS}
    require(all(score["horizons"][h]["denominator"] == 5 * len(selected)
                for score in scores.values() for h in r6.HORIZONS), "R6_SUBSET_DENOMINATOR_DRIFT")
    return {
        "ledger": day_records, "scores": scores,
        "common_day_count": len(day_records), "common_slots_per_horizon": 5 * len(day_records),
        "common_identity": (market_calendar, evaluation_asof, picked_identities),
        "score_complete": all(score["point_score"] is not None for score in scores.values()),
        "crown_authorized": False,
    }


def pair_metrics(reports, pair):
    r6 = STATE["r6"]
    lhs_id, rhs_id = pair
    left, right = reports[lhs_id], reports[rhs_id]
    require(left["common_identity"] == right["common_identity"], "R6_PAIRED_IDENTITY_DRIFT")
    comparisons = {}
    for cost in r6.COSTS_BPS:
        left_score, right_score = left["scores"][cost], right["scores"][cost]
        differences = {}
        for horizon in r6.HORIZONS:
            lhs = left_score["horizons"][horizon]["hit_rate"]
            rhs = right_score["horizons"][horizon]["hit_rate"]
            differences[horizon] = lhs - rhs if lhs is not None and rhs is not None else None
        comparisons[cost] = {
            "horizon_hit_rate_delta": differences,
            "equal_horizon_hit_rate_difference_ci": r6.paired_block_ci(left, right, cost_bps=cost, seed=20261205),
        }
    return {"left_candidate": lhs_id, "right_candidate": rhs_id, "by_cost_bps": comparisons}


def candidate_summary(report):
    return {
        "strict_R6": report["scores"], "score_complete": report["score_complete"],
        "settled_and_identification_bounds": STATE["r8"].group_metrics(report["ledger"]),
    }


def scoped_comparison(reports, pairs=PAIRS):
    ledger = next(iter(reports.values()))["ledger"]
    ids = [day["session"] for day in ledger]
    r8 = STATE["r8"]
    require(all([day["session"] for day in report["ledger"]] == ids for report in reports.values()),
            "SCOPED_REPORT_DATE_ORDER_DRIFT")
    return {
        "day_count": len(ledger), "fixed_denominator_per_horizon": 5 * len(ledger),
        "first_day": ids[0] if ids else None, "last_day": ids[-1] if ids else None,
        "session_keys_sha256": r8.identity(ids),
        "candidates": {key: candidate_summary(report) for key, report in reports.items()},
        "pairs": {name: pair_metrics(reports, values) for name, values in pairs.items()},
    }


def _path_key(day, slot, outcome):
    ticket = slot["ticket"]
    status = outcome["status"]
    if (ticket is None or status in ("DATA_ANOMALY", "RULE_VIOLATION")
            or (outcome["attempt_session"] is None and status != "UNMATURED")):
        return None
    return (
        day["session"], ticket.security_id, status, outcome["attempt_session"],
        outcome["entry_session"], outcome["exit_session"], outcome["position_state"],
        outcome["gross_return"],
    )


def worst_best_delta(reports, pair):
    r6 = STATE["r6"]
    lhs_id, rhs_id = pair
    left, right = reports[lhs_id], reports[rhs_id]
    require(left["common_identity"] == right["common_identity"], "BOUNDS_PAIRED_IDENTITY_DRIFT")
    denominator = left["common_slots_per_horizon"]
    result = {}
    for cost in r6.COSTS_BPS:
        horizons = {}
        for h in r6.HORIZONS:
            counts = Counter()
            for lhs_day, rhs_day in zip(left["ledger"], right["ledger"], strict=True):
                uncertain_keys = []
                for side, day in (("left", lhs_day), ("right", rhs_day)):
                    path_keys = Counter()
                    for slot in day["slots"]:
                        row = slot["outcomes"][h]
                        hit = row["by_cost"][cost]["hit"]
                        if hit is None:
                            counts[side + "_unresolved"] += 1
                            path = _path_key(day, slot, row)
                            if path is not None:
                                path_keys[path] += 1
                        else:
                            counts[side + "_observed_hits"] += hit
                    uncertain_keys.append(path_keys)
                counts["shared_exact_unresolved_canceled"] += sum((uncertain_keys[0] & uncertain_keys[1]).values())
            observed = counts["left_observed_hits"] - counts["right_observed_hits"]
            cancelled = counts["shared_exact_unresolved_canceled"]
            horizons[h] = {
                **{key: counts[key] for key in ("left_observed_hits", "right_observed_hits", "left_unresolved",
                                               "right_unresolved", "shared_exact_unresolved_canceled")},
                "denominator": denominator,
                "worst_case_delta": Fraction(observed - counts["right_unresolved"] + cancelled, denominator),
                "best_case_delta": Fraction(observed + counts["left_unresolved"] - cancelled, denominator),
            }
        result[cost] = {
            "horizons": horizons,
            "equal_horizon_worst_case_delta": sum(row["worst_case_delta"] for row in horizons.values()) / 3,
            "equal_horizon_best_case_delta": sum(row["best_case_delta"] for row in horizons.values()) / 3,
        }
    return {"left_candidate": lhs_id, "right_candidate": rhs_id, "by_cost_bps": result}


def diagnostic_reports(full, covered):
    resolved = {key: fully_resolved_days(report) & covered for key, report in full.items()}
    resolved_all = set.intersection(*resolved.values())
    triple_native = {key: compact_subset(report, resolved_all) for key, report in full.items()}
    pair_sections = {}
    for name, (left, right) in PAIRS.items():
        selected = resolved[left] & resolved[right]
        pair_native = {key: compact_subset(full[key], selected) for key in (left, right)}
        pair_sections[name] = scoped_comparison(pair_native, {name: (left, right)})
    result = {
        "adjacency": "Chronological compressed retained-day sequence for R6 moving blocks. "
                     "Execution dates and 3/4/5 horizons remain on original exchange calendar.",
        "selection": "Both (or all three) candidates have all five resolved original slots "
                     "at each horizon; objective coverage still requires the frozen 359-day parent.",
        "R6_CI_configuration": {"seed": 20261205, "block_length": 5, "bootstrap_replicates": 10000},
        "pair_specific_fully_resolved": pair_sections,
        "all_three_fully_resolved": scoped_comparison(triple_native),
    }
    return result, triple_native, resolved


def bear_gate(full, resolved):
    lhs, rhs = PAIRS["R9_MINUS_R3"]
    bear = {day["session"] for day in full[lhs]["ledger"] if day["regime"] == "BEAR"}
    dates = resolved[lhs] & resolved[rhs] & bear
    compared = scoped_comparison({k: compact_subset(full[k], dates) for k in (lhs, rhs)},
                                  {"R9_MINUS_R3": (lhs, rhs)})
    values = compared["pairs"]["R9_MINUS_R3"]["by_cost_bps"]
    h5_primary = values[40]["horizon_hit_rate_delta"][5]
    h5_stress = values[60]["horizon_hit_rate_delta"][5]
    ci_lower = values[40]["equal_horizon_hit_rate_difference_ci"]["ci_low"]
    conditions = {
        "40bp_H5_strictly_positive": h5_primary is not None and h5_primary > 0,
        "60bp_H5_nonnegative": h5_stress is not None and h5_stress >= 0,
        "40bp_equal_horizon_R6_CI_lower_strictly_positive": ci_lower is not None and ci_lower > 0,
    }
    return {
        "decision": "PASS_EXPLORATORY_TRIAGE" if all(conditions.values()) else "NO_PASS",
        "conditions": conditions, "40bp_H5_delta": h5_primary, "60bp_H5_delta": h5_stress,
        "40bp_equal_horizon_ci_lower": ci_lower, "paired_fully_resolved_BEAR": compared,
    }


def compact_ledger(report):
    r6 = STATE["r6"]
    packed = []
    for day in report["ledger"]:
        slots = []
        for slot in day["slots"]:
            ticket = slot["ticket"]
            values = {
                "rank": slot["rank"],
                "symbol": ticket.security_id if ticket else None,
                "route_branch": ticket.route_branch_id if ticket else None,
                "fallback": ticket.fallback_triggered if ticket else None,
                "fallback_reason": ticket.fallback_reason if ticket else None,
                "ticket_sha256": ticket.ticket_sha256 if ticket else None,
                "dispatch_state": slot["dispatch_state"],
                "execution_H3_H4_H5": [],
            }
            for horizon in r6.HORIZONS:
                row = slot["outcomes"][horizon]
                values["execution_H3_H4_H5"].append((
                    row["status"], row["attempt_session"], row["entry_session"], row["exit_session"],
                    row["position_state"], row["by_cost"][40]["hit"], row["by_cost"][60]["hit"],
                    row["by_cost"][40]["net_return"], row["by_cost"][60]["net_return"],
                ))
            slots.append(values)
        packed.append({"D": day["session"], "regime": day["regime"],
                       "objective_data_anomaly": day["objective_data_anomaly"], "slots": slots})
    return {
        "execution_tuple_fields": ("status", "attempt_open", "entry_open_session", "exit_open_session",
                                   "position_state", "hit_40bp", "hit_60bp", "net_return_40bp", "net_return_60bp"),
        "horizon_tuple_order": r6.HORIZONS, "days": packed,
    }


def finalist(triple, bear, binding, score_custody):
    r8 = STATE["r8"]
    prior_tie_order = {CAND_OLD: 0, CAND_R3: 1, CAND_R9: 2}
    pool = [CAND_R3, CAND_OLD]
    if bear["decision"] == "PASS_EXPLORATORY_TRIAGE":
        pool.append(CAND_R9)
    scores = {key: tuple(triple[key]["scores"][cost]["point_score"] for cost in (40, 60)) for key in pool}
    require(all(value is not None for values in scores.values() for value in values),
            "FINALIST_ALL_THREE_FULLY_SETTLED_SCORE_UNAVAILABLE")
    order = sorted(pool, key=lambda key: (-scores[key][0], -scores[key][1], prior_tie_order[key]))
    winner = order[0]
    sources = {
        "R3_route": R3_SHA, "R3_route_configuration": binding["R3_route_config_sha256"],
        "R6_execution_evaluator": R6_SHA, "R8_reader_adapter": R8_SHA, "R8_machine": R8_RESULT_SHA,
        "R9_variant_and_run_script": binding["R9_run_and_variant_sha256"], "R9_variant_configuration": STATE["variant_sha"],
        "CN_A_predicate": PREDICATE_SHA, "execution_proxy_rule": EXECUTION_SHA,
        "reader_implementation": binding["V4_reader_sha256"], "paired_generation_manifest": binding["V4_manifest_sha256"],
        "publisher_receipt": binding["V4_publisher_receipt_sha256"],
    }
    if winner == CAND_OLD:
        definition = {
            "model_receipt_sha256": score_custody["ACT098_model_receipt_sha256"],
            "signed_pool_key_sha256": score_custody["ACT092_pool_key_sha256"],
            "historical_T5_score_manifest": score_custody["folds"],
            "historical_T5_score_manifest_sha256": r8.identity(score_custody["folds"]),
            "candidate_rank": score_custody["rank_policy"],
        }
        sources["evaluated_model_receipt"] = definition["model_receipt_sha256"]
        sources["evaluated_T5_score_manifest"] = definition["historical_T5_score_manifest_sha256"]
    elif winner == CAND_R3:
        definition = {"rank_code_sha256": R3_SHA, "rank_config_sha256": binding["R3_route_config_sha256"]}
    else:
        definition = {"rank_code_sha256": binding["R9_run_and_variant_sha256"], "rank_config_sha256": STATE["variant_sha"]}
    body = {
        "frozen_sole_exploratory_candidate": winner, "R10_score_readiness": "CANNOT_CONFIRM",
        "R10_status": "SEALED_UNTOUCHED", "crown_authorized": False,
        "comparison_scope": "same all-three fully settled diagnostic dates",
        "ranking_rule": "40 bp equal H mean desc, same 60 bp mean desc, fixed OLD31/R3/R9 tie priority",
        "gate_status": bear["decision"], "eligible_order": order,
        "ranked_candidate_scores_40bp_and_60bp": scores,
        "selected_candidate_definition": definition, "frozen_source_sha256": sources,
    }
    return {**body, "finalist_descriptor_sha256": r8.identity(_json_shape(r8, body))}


def run(workers):
    begin = monotonic()
    require(0 < workers <= 18, "R9_WORKERS_OUTSIDE_FROZEN_BOUND")
    r8, upstream = load_r8()
    require(r8.identity(r8.CN_A_PREDICATE) == PREDICATE_SHA
            and upstream["frozen_scope"]["CN_A_predicate_sha256"] == PREDICATE_SHA
            and r8.identity(r8.EXECUTION_RULE) == EXECUTION_SHA
            and upstream["frozen_scope"]["execution_rule_sha256"] == EXECUTION_SHA,
            "SHA_MISMATCH:R8_PREDICATE_OR_EXECUTION")
    require((r8.FIRST, r8.FIRST_EVAL, r8.LAST, r8.BAR_ENVELOPE) == (20200117, 20220104, 20251231, 46),
            "R8_SCOPE_DRIFT")
    r7 = r8.load_code("pft_act104_r9_pinned_r7", r8.R7_PATH, r8.R7_SHA)
    require(r7.ROUTER_SHA == R3_SHA and r7.EVALUATOR_SHA == R6_SHA, "SHA_MISMATCH:R3_OR_R6")
    r3 = r8.load_code("pft_act104_r9_frozen_r3", r7.ROUTER_PATH, R3_SHA)
    r6 = r8.load_code("pft_act104_r9_frozen_r6", r7.EVALUATOR_PATH, R6_SHA)
    config_source = r3.config_json_bytes()
    config = json.loads(config_source)
    require(sha256(config_source).hexdigest() == r7.ROUTE_CONFIG_SHA
            and config["stock"]["score_momentum_weight"] == VARIANT["negative_delta_weight"]
            and config["stock"]["score_decimals"] == VARIANT["decimals"], "R3_R9_VARIANT_CONFIG_DRIFT")
    require((r6.BLOCK_LENGTH, r6.BOOTSTRAP_SEED, r6.BOOTSTRAP_REPLICATES) == (5, 20261205, 10000),
            "R6_CI_CONFIGURATION_DRIFT")
    binding = {
        "R8_adapter_sha256": R8_SHA, "R8_machine_sha256": R8_RESULT_SHA, "R7_custody_helpers_sha256": r8.R7_SHA,
        "R3_sha256": R3_SHA, "R3_route_config_sha256": r7.ROUTE_CONFIG_SHA, "R6_sha256": R6_SHA,
        "R9_run_and_variant_sha256": digest(Path(__file__).resolve()), "R9_variant_config_sha256": r8.identity(VARIANT),
        "V4_reader_sha256": r7.READER_SHA, "V4_manifest_sha256": r7.MANIFEST_SHA,
        "V4_publisher_receipt_sha256": r7.PUBLISHER_SHA, "V4_pair_generation_id": r7.GENERATION,
        "CN_A_predicate_sha256": PREDICATE_SHA, "execution_rule_sha256": EXECUTION_SHA,
        "data_vintage": "QFQ_ASOF_20261204, PIT uncertified",
    }
    table, projection = bind_data(r8, r7, upstream)
    signed = r8.signed_context(r7)
    sessions, codes, fields, present, eligible, valid, _ = r8.panel_arrays(table, signed[0])
    del table
    r8.source_dates_guard(sessions)
    r8.checkpoint("source_bound", downstream_2026_plus_rows=0, elapsed=round(monotonic() - begin, 2))
    old, membership, score_custody = r8.old_scores(r7, signed, codes, sessions)
    common, daily = r8.prepare_common(sessions, codes, eligible, old, membership)
    del eligible, membership
    original = upstream["common_calendar"]["daily_coverage_and_pool_hash"]
    require(len(common) == len(daily) == len(original) == 969, "R8_969_SESSION_SCOPE_DRIFT")
    require(all(row == {key: value for key, value in prior.items() if key != "regime"}
                for row, prior in zip(daily, original, strict=True)), "R8_DAILY_COVERAGE_OR_POOL_SHA_DRIFT")
    covered_days = [row["date"] for row in daily if row["same_D_same_pool_count"] >= 5]
    require(len(covered_days) == 359 and (covered_days[0], covered_days[-1]) == (20240712, 20251231),
            "R8_359_EFFECTIVE_SCOPE_DRIFT")
    covered = set(map(r8.to_iso, covered_days))
    r8.checkpoint("pools_bound", all_common=969, covered=359, old_T5_folds=len(score_custody["folds"]),
                  elapsed=round(monotonic() - begin, 2))
    iso = tuple(map(r8.to_iso, sessions))
    market, market_features, market_summary = r8.market_proxy(sessions, iso, fields, valid)
    require(market_summary["proxy_ohlcv_sha256"] == upstream["market_proxy"]["proxy_ohlcv_sha256"],
            "R8_MARKET_PROXY_SHA_DRIFT")
    r8.STATE.update({
        "r3": r3, "r6": r6, "router_sha": R3_SHA, "sessions": sessions, "iso": iso,
        "codes": codes, "fields": fields, "present": present, "common": common, "market": market,
        "stock_lookup": {code: pos for pos, code in enumerate(codes.tolist())},
        "iso_lookup": {day: pos for pos, day in enumerate(iso)},
        "day_lookup": {int(day): pos for pos, day in enumerate(sessions)},
        "valid_per_stock": tuple(np.flatnonzero(row) for row in valid), "market_features": market_features,
    })
    STATE.update({
        "r8": r8, "r3": r3, "r6": r6, "config": config, "valid_shape": valid,
        "r9_code_sha": binding["R9_run_and_variant_sha256"], "variant_sha": binding["R9_variant_config_sha256"],
    })
    require(all(day in covered_days for day in ANCHORS), "R9_QUALIFIED_ANCHOR_DRIFT")
    counts = Counter()
    baseline_routes, variant_routes = [], []
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("fork")) as executor:
        anchors = list(executor.map(anchor_one, ANCHORS, chunksize=1, buffersize=workers * 2))
        r8.checkpoint("anchors", exact_real_prefix_pass_count=len(anchors), elapsed=round(monotonic() - begin, 2))
        for index, (base, variant, observed) in enumerate(
            executor.map(route_one, common, chunksize=2, buffersize=workers * 2), 1,
        ):
            baseline_routes.append(base)
            variant_routes.append(variant)
            counts.update(observed)
            if index % 100 == 0 or index == len(common):
                r8.checkpoint("routes", completed=index, total=len(common), elapsed=round(monotonic() - begin, 2))
    common_days, base_dispatch, base_evidence = r8.evaluator_inputs(baseline_routes, daily, old, r7)
    variant_days, variant_dispatch, variant_evidence = r8.evaluator_inputs(variant_routes, daily, old, r7)
    require(common_days == variant_days and base_dispatch["OLD_31"] == variant_dispatch["OLD_31"],
            "R9_ADAPTER_CHANGED_SHARED_POOLS_OR_OLD")
    reports = {}
    for candidate, dispatch, evidence in (
        (CAND_R3, base_dispatch["R3"], base_evidence["R3"]),
        (CAND_OLD, base_dispatch["OLD_31"], base_evidence["OLD_31"]),
        (CAND_R9, variant_dispatch["R3"], variant_evidence["R3"]),
    ):
        reports[candidate] = r6.evaluate(iso, common_days, dispatch, evidence, as_of_session=iso[-1])
        require(reports[candidate]["common_slots_per_horizon"] == 4845, "R9_969_FIXED_DENOMINATOR_DRIFT")
    reproduction = verify_control_reproduction(r8, upstream, common_days, daily, reports, score_custody)
    r8.checkpoint("R8_controls_reproduced", both_costs=True, elapsed=round(monotonic() - begin, 2))
    covered_reports = {key: compact_subset(report, covered) for key, report in reports.items()}
    diagnostics, triple, resolved = diagnostic_reports(reports, covered)
    bear = bear_gate(reports, resolved)
    choice = finalist(triple, bear, binding, score_custody)
    result = {
        "task_id": TASK, "official_project": "ACT-104", "evidence_scope": EVIDENCE_SCOPE,
        "status": "EXPLORATORY_ABLATION_COMPLETE", "dataset_status": "PARTIAL_COMMON_COVERAGE",
        "flags": {**r7.FLAGS, "STRICT_PIT": False, "pit_certified": False},
        "runnable_real_evaluation": False, "crown_authorized": False, "R10_status": "SEALED_UNTOUCHED",
        "R10_score_readiness": "CANNOT_CONFIRM",
        "downstream_2026_plus_rows": {"V4": 0, "signed_context": 0, "OLD31": 0, "router": 0,
                                      "evaluator": 0, "diagnostics": 0},
        "source_projection": projection, "upstream_bindings": binding, "variant_config": VARIANT,
        "market_proxy": market_summary, "original_R8_common_calendar_sha256": upstream["common_calendar"]["common_sessions_sha256"],
        "original_R8_OLD31_score_custody": score_custody, "R8_reproduction": reproduction,
        "common_calendar": {"reported_969_days": 969, "covered_359_days": 359, "objective_shortage_days": 610,
                            "covered_first_last": [covered_days[0], covered_days[-1]],
                            "covered_days_sha256": r8.identity(covered_days), "daily_R8_pool_witness": daily},
        "prefix_anchors": anchors, "variant_routing_counts": dict(counts),
        "candidate_ledgers": {key: compact_ledger(report) for key, report in reports.items()},
        "strict_969": scoped_comparison(reports), "strict_359": scoped_comparison(covered_reports),
        "diagnostic_intersections": diagnostics,
        "strict_359_delta_bounds": {
            "method": "Unknown hits range independently from zero to one on original 1795 slots per horizon; "
                      "cancel only matching candidate symbol in the same D with identical unresolved outcome and "
                      "execution-clock evidence. Terminal UNMATURED with the same absent attempted session "
                      "is eligible under the identical market calendar and as-of.",
            "pairs": {label: worst_best_delta(covered_reports, pair) for label, pair in PAIRS.items()},
        },
        "bear_ablation_gate": bear, "finalist_descriptor": choice,
        "configured_workers": workers, "elapsed_seconds": round(monotonic() - begin, 3),
    }
    r8.checkpoint("summary_ready", finalist=choice["frozen_sole_exploratory_candidate"],
                  gate=bear["decision"], elapsed=result["elapsed_seconds"])
    return r8.jsonable(result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    print(json.dumps(run(args.workers), ensure_ascii=False, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
