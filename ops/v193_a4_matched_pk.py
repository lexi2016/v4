"""Evaluate immutable V1 and A4 lists with a common historical open-price proxy."""

import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
import hashlib
import json
from math import isfinite
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from b1_50_sim import Holding, Intent, _money, _native, _value
from v193_a4_market_inputs import Open, SignedMarket, source


MODEL = "V192193_RANK_V1"
INCUMBENT = "A4_R1_SIM"
HORIZONS = (3, 4, 5)
FEES = (40, 60)
TOP = 5
LOT = 200
TICK = Decimal("0.01")
CAP = Decimal("1.02")
SCORE_SHA = "55031b23067607a6119c94c4ccbb0c2aa2a1a7878c9cc389d8111457f567d35f"
A4_SHA = "150fd5e95c4d9d81bd4b89364d7955963cfb24a2c60455c42167c4dfa5cd9a9e"
FOLD_SHA = "4c959790494529b4b350fd97f174132b4feac78b70d1b5b37e3264fdfd9bb3a5"
FIRST, LAST = 20230103, 20261201
BLOCK, DRAWS, SEED = 20, 10_000, 20261204
EXACT_CODE = re.compile(r"\d{6}\.(?:SH|SZ|BJ)\Z")
LATEST_FOLD = "Fold6_2026H2"


@dataclass(frozen=True)
class ListDay:
    picks: tuple[str, ...]
    fold: str
    specification: str
    breadth: float | None = None
    stress: bool = False


def _verify(path, expected):
    with path.open("rb") as handle:
        sha = hashlib.file_digest(handle, "sha256").hexdigest()
    if sha != expected:
        raise RuntimeError(f"V193_FROZEN_FILE_BYTE_MISMATCH:{path.name}")
    return {"name": path.name, "sha256": sha, "bytes": path.stat().st_size}


def _folds(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        all_rows = list(csv.DictReader(handle))
    result = {}
    for row in all_rows:
        if row["horizon"] != "T5":
            continue
        fold = row["fold_id"]
        start, end, train_end, exit_end = (
            int(row[key]) for key in ("test_start_date", "test_end_date", "train_end_date", "max_train_exit_date")
        )
        if fold in result or not exit_end <= train_end < start <= end:
            raise RuntimeError(f"V193_INVALID_FROZEN_FOLD_CUTOFF:{fold}")
        result[fold] = row
    if len(result) != 6 or LATEST_FOLD not in result:
        raise RuntimeError("V193_FROZEN_FOLD_CARDINALITY")
    return result


def _rank_archive(path, folds):
    fields = ["ts_code", "signal_date", "fold", "selected_spec_t5", "sel_model_t5_top5",
              "rank_model_t5", "score_selected_model_t5", "n_candidates_day"]
    frame = pq.ParquetFile(path).read(columns=fields).to_pandas()
    if (len(frame) != 82356 or frame.duplicated(["ts_code", "signal_date"]).any()
            or not frame["sel_model_t5_top5"].isin([0, 1]).all()):
        raise RuntimeError("V193_UNEXPECTED_ARCHIVED_PREDICTION_KEYS")
    result = {}
    picked_count = 0
    for date, rows in frame.groupby("signal_date", sort=True):
        selected = rows.loc[rows["sel_model_t5_top5"] == 1].sort_values("rank_model_t5")
        fold, spec = rows["fold"].unique(), rows["selected_spec_t5"].unique()
        if len(fold) != 1 or len(spec) != 1 or fold[0] not in folds:
            raise RuntimeError(f"V193_AMBIGUOUS_ARCHIVED_DATE_POLICY:{date}")
        bound = folds[fold[0]]
        if not int(bound["test_start_date"]) <= date <= int(bound["test_end_date"]):
            raise RuntimeError(f"V193_ARCHIVE_OUTSIDE_PURGED_FOLD:{date}")
        if bound["inner_val_selected_spec"] != spec[0]:
            raise RuntimeError(f"V193_ARCHIVE_FOLD_SPEC_MISMATCH:{date}")
        ranks = selected["rank_model_t5"].to_numpy(dtype=int)
        codes = tuple(selected["ts_code"])
        if (not 1 <= len(codes) <= TOP or ranks.tolist() != list(range(1, len(codes) + 1))
                or not np.isfinite(selected["score_selected_model_t5"]).all()
                or not all(EXACT_CODE.fullmatch(code) for code in codes)):
            raise RuntimeError(f"V193_UNREADABLE_PUBLISHED_TOP_FLAG_OR_RANK:{date}")
        result[int(date)] = ListDay(codes, fold[0], spec[0])
        picked_count += len(codes)
    if (len(result), picked_count, min(result), max(result)) != (672, 3340, 20240102, 20261015):
        raise RuntimeError("V193_FROZEN_RANK_COVERAGE_MISMATCH")
    return result


def _incumbent_code(raw):
    if EXACT_CODE.fullmatch(raw):
        return raw
    if len(raw) != 6 or not raw.isascii() or not raw.isdigit():
        raise RuntimeError(f"V193_UNRESOLVED_FROZEN_A4_SYMBOL:{raw}")
    if raw.startswith("6"):
        return raw + ".SH"
    if raw.startswith(("0", "3")):
        return raw + ".SZ"
    raise RuntimeError(f"V193_NO_SIGNED_EXCHANGE_FOR_FROZEN_A4_SYMBOL:{raw}")


def _a4_archive(path):
    result = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            date = int(row["date"].replace("-", ""))
            if not FIRST <= date <= LAST:
                continue
            if date in result or row["A4_R1_SIM_source_known"] != "True":
                raise RuntimeError(f"V193_A4_FROZEN_LIST_OR_POLICY_UNOBSERVED:{date}")
            picks = tuple(_incumbent_code(x) for x in row["A4_R1_SIM_picks"].split("|") if x)
            pressure = row["A4_stress_top2"] == "True"
            breadth = float(row["b60"]) if row["b60"] else None
            if (len(picks) != (2 if pressure else TOP) or len(set(picks)) != len(picks)
                    or breadth is not None and (not isfinite(breadth) or not 0 <= breadth <= 1)):
                raise RuntimeError(f"V193_UNEXPECTED_FROZEN_A4_DATE_LIST:{date}")
            result[date] = ListDay(picks, "B1_50_FROZEN_A4", row["A4_engine"], breadth, pressure)
    if (len(result), min(result), max(result)) != (947, FIRST, LAST):
        raise RuntimeError("V193_A4_FULL_RELEASE_CALENDAR_MISMATCH")
    return result


def _structure(left, right):
    if left is None:
        return "MODEL_RANK_ARCHIVE_MISSING"
    if len(left.picks) != TOP and len(right.picks) != TOP:
        return "TOP5_GATE_FAIL_BOTH_PUBLISHED_LISTS_UNDERFILL"
    if len(left.picks) != TOP:
        return "TOP5_GATE_FAIL_MODEL_PUBLISHED_LIST_UNDERFILL"
    if len(right.picks) != TOP:
        return "TOP5_GATE_FAIL_A4_FROZEN_PRESSURE_UNDERFILL"
    return "BOTH_PUBLISHED_DISTINCT_TOP5"


def _d_visible(code, tape, d):
    if tape is None:
        return "UNKNOWN_SIGNED_SYMBOL_OR_ACTIONS"
    if tape.tradeable_basic[d] == 0 and tape.opening[d] == Open.CONFIRMED_NONTRADABLE:
        return "FAIL_SIGNED_D_NONTRADABLE"
    if tape.tradeable_basic[d] != 1 or not np.isfinite(tape.normalized_close[d]):
        return "UNKNOWN_D_TRADEABILITY_OR_NATIVE_CLOSE"
    # The closing bar, rather than opening executability on D, defines D visibility.
    if Open(tape.opening[d]) == Open.CONFLICT:
        return "UNKNOWN_D_VENUE_WITNESS_CONFLICT"
    return "ELIGIBLE_D_SIGNED_CLOSE"


def _scan(tape, start, *, side):
    """Skip only signed blockers. A gap in evidence is never skipped."""
    for i in range(start, len(tape.opening)):
        open_state = Open(tape.opening[i])
        if open_state == Open.CONFIRMED_NONTRADABLE:
            continue
        if open_state in (Open.UNKNOWN, Open.CONFLICT, Open.AMBIGUOUS_ONE_PRICE):
            return "UNKNOWN", i, open_state.name
        if side == "SELL" and open_state == Open.ONE_PRICE_DOWN:
            continue
        return ("NO_FILL" if side == "BUY" and open_state == Open.ONE_PRICE_UP else "OPEN"), i, open_state.name
    return "PENDING", None, "SIGNED_CUTOFF_BEFORE_NEXT_OPEN"


def _marks(tape):
    return {"market_open": tape.normalized_open[None, :], "market_close": tape.normalized_close[None, :],
            "action_scale": tape.scale[None, :], "action_shift": tape.shift[None, :]}


def _entry(code, tape, d, calendar):
    market = _marks(tape)
    signal, _, signal_transform = _native(market, "market_close", 0, d)
    if signal is None:
        return {"state": "UNKNOWN", "reason": "MISSING_SIGNED_SIGNAL_CLOSE"}
    cap = (signal * CAP).quantize(TICK, rounding=ROUND_FLOOR)
    state, i, reason = _scan(tape, d + 1, side="BUY")
    proof = {"entry_attempt": None if i is None else int(calendar[i]), "cap": float(cap)}
    if state != "OPEN":
        return proof | {"state": state, "reason": "ENTRY_" + reason}
    opening, basis, transform = _native(market, "market_open", 0, i)
    if opening is None:
        return proof | {"state": "UNKNOWN", "reason": "ENTRY_SIGNED_NATIVE_OPEN_MISSING"}
    # No primary input establishes what happens to a frozen D-close order
    # between an effective action and this opening. Retain nominal cap evidence;
    # do not count an apparent gap produced by different price coordinates.
    if signal_transform != transform:
        return proof | {"state": "UNKNOWN", "reason": "ENTRY_AFFINE_BASIS_CHANGED_ORDER_CAP_UNATTESTED",
                        "observed_open": float(opening)}
    if opening > cap:
        return proof | {"state": "NO_FILL", "reason": "ENTRY_D_CLOSE_CAP_REJECT",
                        "observed_open": float(opening)}
    return proof | {"state": "ENTERED", "index": i, "opening": opening,
                    "basis": basis, "transform": transform, "signal": signal}


def _settle(tape, d, entry, h, calendar):
    if entry["state"] != "ENTERED":
        return entry
    i, opening = entry["index"], entry["opening"]
    scheduled = i + h
    clean = {"entry": int(calendar[i]), "entry_lag": i - d, "entry_open": float(opening),
             "cap": entry["cap"], "scheduled_exit": None if scheduled >= len(calendar) else int(calendar[scheduled]),
             "scheduled_exit_index": scheduled}
    if scheduled >= len(calendar):
        return clean | {"state": "PENDING", "reason": "ACTUAL_ENTRY_PLUS_HOLD_EXCEEDS_FROZEN_CALENDAR"}
    state, x, reason = _scan(tape, scheduled, side="SELL")
    if state != "OPEN":
        return clean | {"state": state, "reason": "EXIT_" + reason,
                        "exit_attempt": None if x is None else int(calendar[x])}
    principal = opening * LOT
    order = Intent(0, 0, d, i, LOT, entry["signal"], Decimal(str(entry["cap"])), principal)
    # Reuse exactly the B1-50 native/affine asset projection and money rounding.
    hold = Holding(order, opening, entry["basis"], entry["transform"], principal, Decimal(0), principal)
    proceeds, exit_open = _value(_marks(tape), "market_open", hold, x)
    if proceeds is None:
        return clean | {"state": "UNKNOWN", "reason": "EXIT_UNRESOLVED_AFFINE_ACTION_OR_PRICE",
                        "exit_attempt": int(calendar[x])}
    net = {}
    for fee in FEES:
        side = Decimal(fee) / Decimal(20_000)
        spent = principal + _money(principal * side)
        received = proceeds - _money(proceeds * side)
        net[str(fee)] = float((received - spent) / spent)
    return clean | {"state": "SETTLED", "exit": int(calendar[x]), "exit_open": float(exit_open),
                    "exit_lag": x - scheduled, "affine_proxy": hold.action_proxy, "net": net}


def _per_scope(scope, mask, records, calendar):
    dates = np.flatnonzero(mask)
    fill = {}
    contrasts = {}
    for h in HORIZONS:
        observed = np.zeros(len(calendar), dtype=bool)
        per_fee = {str(fee): np.zeros(len(calendar)) for fee in FEES}
        arm_slots = {MODEL: [], INCUMBENT: []}
        for idx in dates:
            record = records.get(idx)
            if record is None:
                continue
            arms = record[h]
            for arm in arm_slots:
                arm_slots[arm].extend(arms[arm])
            if all(v["state"] in ("SETTLED", "NO_FILL") for slots in arms.values() for v in slots):
                observed[idx] = True
                for fee in FEES:
                    k = str(fee)
                    hit = lambda slots: sum(s["state"] == "SETTLED" and s["net"][k] > 0 for s in slots)
                    per_fee[k][idx] = (hit(arms[MODEL]) - hit(arms[INCUMBENT])) / TOP
        stats = {}
        for fee in FEES:
            k = str(fee)
            stats[k] = _paired_result(per_fee[k], observed, calendar)
            for arm in arm_slots:
                matched = [slot for idx in np.flatnonzero(observed) for slot in records[idx][h][arm]]
                stats[k][arm] = _arm_stats(arm_slots[arm], matched, k, len(np.flatnonzero(observed)))
        fill[str(h)] = stats
        contrasts[h] = (observed, per_fee)
    all_three = np.logical_and.reduce([o for o, _ in contrasts.values()])
    primary = {}
    for fee in FEES:
        k = str(fee)
        values = np.mean([ps[k] for _, ps in contrasts.values()], axis=0)
        primary[k] = _paired_result(values, all_three, calendar)
        primary[k]["denominator_per_arm_three_horizon_slots"] = int(all_three.sum()) * TOP * len(HORIZONS)
        for arm in (MODEL, INCUMBENT):
            slots = [slot for idx in np.flatnonzero(all_three) for h in HORIZONS for slot in records[idx][h][arm]]
            hits = sum(slot["state"] == "SETTLED" and slot["net"][k] > 0 for slot in slots)
            primary[k][arm] = {"hits": hits, "slot_rate": hits / len(slots) if slots else None}
    return {"scope": scope, "planned_days": int(mask.sum()), "horizons": fill, "equal_three": primary}


def _paired_bootstrap(values, observed, *, block=BLOCK, draws=DRAWS, seed=SEED):
    if int(observed.sum()) < 2 or len(observed) < block:
        return None, 0
    generator = np.random.default_rng(seed)
    n = len(observed)
    n_blocks = (n + block - 1) // block
    offset = np.arange(block)
    samples = []
    left = draws
    while left:
        batch = min(left, 256)
        start = generator.integers(0, n, size=(batch, n_blocks))
        indices = ((start[:, :, None] + offset) % n).reshape(batch, -1)[:, :n]
        mask = observed[indices]
        count = mask.sum(axis=1)
        good = count > 0
        est = np.where(mask, values[indices], 0).sum(axis=1)[good] / count[good]
        samples.extend(est.tolist())
        left -= batch
    if not samples:
        return None, 0
    return np.quantile(samples, [.025, .975]).tolist(), len(samples)


def _paired_result(values, observed, calendar):
    count = int(observed.sum())
    ci, draws = _paired_bootstrap(values, observed)
    decision = ("CANNOT_CONFIRM" if ci is None or ci[0] <= 0 <= ci[1]
                else "MODEL_LEADS_CONDITIONAL" if ci[0] > 0 else "A4_LEADS_CONDITIONAL")
    return {"paired_days": count, "per_day_hit_difference_model_minus_a4": float(values[observed].mean()) if count else None,
            "ci95": ci, "bootstrap_valid_draws": draws, "conditional_result": decision,
            "paired_dates": calendar[observed].tolist(), "per_arm_slots_at_five": count * TOP}


def _arm_stats(all_slots, matched, fee, days):
    settled = [r for r in all_slots if r["state"] == "SETTLED"]
    matched_settled = [r for r in matched if r["state"] == "SETTLED"]
    net = np.asarray([r["net"][fee] for r in matched_settled])
    failures = Counter(r["reason"] for r in all_slots if r["state"] != "SETTLED")
    hits = int(np.count_nonzero(net > 0))
    return {
        "resolved_matched_opportunity_slots": len(matched),
        "matched_settled": len(matched_settled), "matched_hits": hits,
        "matched_opportunity_hit_rate": hits / (days * TOP) if days else None,
        "matched_executed_hit_rate": hits / len(net) if len(net) else None,
        "matched_settlement_ratio": len(matched_settled) / len(matched) if matched else None,
        "average_mature_net_return_matched": float(net.mean()) if len(net) else None,
        "mature_net_p05_matched": float(np.quantile(net, .05)) if len(net) else None,
        "mature_net_worst_matched": float(net.min()) if len(net) else None,
        "mature_net_lower_5pct_mean_matched": float(np.sort(net)[:max(1, int(np.ceil(.05 * len(net))))].mean()) if len(net) else None,
        "matched_late_entries": sum(s["entry_lag"] > 1 for s in matched_settled),
        "matched_late_exits": sum(s["exit_lag"] > 0 for s in matched_settled),
        "all_gate_eligible_settled": len(settled), "all_gate_eligible_dispositions": dict(Counter(s["state"] for s in all_slots)),
        "all_gate_eligible_unsettled_reasons": dict(failures),
    }


def _build_days(calendar, model, a4, projected, permit):
    rows, records, status = [], {}, Counter()
    eligible = set()
    unknown_lists = []
    for d, val in enumerate(calendar):
        date = int(val)
        left, right = model.get(date), a4[date]
        reason = _structure(left, right)
        row = {"date": date, "model_fold": left.fold if left else None,
               "model_frozen_head": left.specification if left else None,
               "model_pick_count": len(left.picks) if left else None,
               "model_frozen_picks": "|".join(left.picks) if left else None,
               "A4_frozen_picks": "|".join(right.picks), "A4_pick_count": len(right.picks),
               "A4_frozen_pressure": right.stress, "B60": right.breadth,
               "published_structure": reason, "D_eligible_pool_lt5": "CANNOT_CONFIRM_FROM_FROZEN_LISTS",
               "verified_D_gate": "NOT_EVALUATED", "exact_D_slot_states": None,
               "hold_3d": None, "hold_4d": None, "hold_5d": None}
        status[reason] += 1
        if reason == "MODEL_RANK_ARCHIVE_MISSING":
            unknown_lists.append(date)
        if reason == "BOTH_PUBLISHED_DISTINCT_TOP5":
            eligible.add(d)
            if date in permit:
                chosen = {MODEL: left.picks, INCUMBENT: right.picks}
                proof = {arm: {code: _d_visible(code, projected.get(code), d) for code in codes}
                         for arm, codes in chosen.items()}
                row["exact_D_slot_states"] = proof
                if any(all(state == "ELIGIBLE_D_SIGNED_CLOSE" for state in side.values())
                       for side in proof.values()):
                    row["D_eligible_pool_lt5"] = "FALSE_AT_LEAST_FIVE_VERIFIED"
                all_status = [state for side in proof.values() for state in side.values()]
                if any(state.startswith("UNKNOWN") for state in all_status):
                    row["verified_D_gate"] = "TOP5_D_ELIGIBILITY_CANNOT_CONFIRM"
                elif any(state.startswith("FAIL") for state in all_status):
                    row["verified_D_gate"] = "TOP5_GATE_FAIL_D_INELIGIBLE_FROZEN_NAME"
                else:
                    row["verified_D_gate"] = "BOTH_D_ELIGIBLE_FROZEN_TOP5"
                    seed = {code: _entry(code, projected[code], d, calendar)
                            for code in set(left.picks) | set(right.picks)}
                    records[d] = {}
                    for h in HORIZONS:
                        records[d][h] = {arm: [{"code": code} | _settle(projected[code], d, seed[code], h, calendar)
                                              for code in codes]
                                         for arm, codes in chosen.items()}
                        row[f"hold_{h}d"] = records[d][h]
            else:
                row["verified_D_gate"] = "NOT_RUN_CANARY_SCOPE"
        rows.append(row)
    return rows, records, status, unknown_lists, eligible


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                             if isinstance(value, (list, dict)) else value for key, value in row.items()})


def run(args):
    if os.environ.get("TDX_WORK") != "FORBIDDEN":
        raise RuntimeError("V193_TDX_WORK_FENCE_NOT_SET")
    files = {"V1_archive": _verify(args.scores, SCORE_SHA), "A4_archive": _verify(args.a4, A4_SHA),
             "purged_fold_receipt": _verify(args.folds, FOLD_SHA)}
    folds = _folds(args.folds)
    model, a4 = _rank_archive(args.scores, folds), _a4_archive(args.a4)
    common = [day for day in sorted(a4) if _structure(model.get(day), a4[day]) == "BOTH_PUBLISHED_DISTINCT_TOP5"]
    if len(common) != 622:
        raise RuntimeError("V193_PRE_ELIGIBILITY_FROZEN_LIST_PAIR_COUNT")
    permit = common[:args.canary] if args.canary else common
    desired = sorted({code for day in permit for listing in (model[day], a4[day]) for code in listing.picks})
    calendar, projected, proof = SignedMarket().project(desired, workers=args.workers)
    if set(calendar) != set(a4):
        raise RuntimeError("V193_AUTHORITY_AND_A4_CALENDAR_MISMATCH")
    rows, records, base, gaps, structural = _build_days(calendar, model, a4, projected, set(permit))
    b60 = np.asarray([row["B60"] if row["B60"] is not None else np.nan for row in rows])
    holdout = np.asarray([row["model_fold"] == LATEST_FOLD for row in rows])
    masks = {"PLANNED_947": np.ones(len(calendar), dtype=bool),
             "WEAK_B60_LT_035": np.isfinite(b60) & (b60 < .35),
             "LATEST_ARCHIVED_FOLD6_EXPOSED": holdout}
    scopes = {scope: _per_scope(scope, mask, records, calendar) for scope, mask in masks.items()}
    conditions = Counter(row["verified_D_gate"] for row in rows)
    results = {"task": "V193_A4_MATCHED_PK", "decision": "CANNOT_CONFIRM",
               "decision_basis": "overall planned sample and strict execution/PIT identity not completely evidenced",
               "research_only": True, "simulation": "COMMON_DAILY_BAR_OPENING_PROXY_ONLY",
               "strict_execution_certified": False, "formulas_evaluated": 0,
               "FIT": 0, "orders": 0, "TDX_WORK": "FORBIDDEN", "production_allowed": False,
               "files": files, "authority": proof, "folds": folds,
               "model": {"id": MODEL, "release_type": "HISTORICAL_EXPOSED_PURGED_OOF",
                         "head": "published T5 selection flag only, no rerank", "archived_days": len(model),
                         "archived_picks": sum(len(day.picks) for day in model.values()),
                         "BJ_published_picks": sum(code.endswith(".BJ") for day in model.values() for code in day.picks)},
               "baseline": {"id": INCUMBENT, "original_policy_pressure_top2": True,
                            "source_days": len(a4), "dec03_signal_only_omitted": True},
               "quantity_for_return_and_fee_rounding": LOT, "roundtrip_fee_bps": FEES,
               "entry_cap_action_boundary": "Preserve frozen D-close cap; unknown if affine basis changes before actual opening.",
               "retained_calendar_days": len(rows), "structural_counts": dict(base),
               "missing_rank_archive_dates": gaps, "D_gate_counts": dict(conditions),
               "structural_both_top5_days": len(structural),
               "D_eligible_both_top5_days": len(records), "canary_dates": permit if args.canary else [],
               "bootstrap": {"draws": DRAWS, "block_exchange_sessions": BLOCK, "seed": SEED,
                             "interval": "two-sided percentile 95%, retained exchange-calendar gaps and common masks"},
               "results": scopes, "holdout": "Fold6 already-exposed historical validation, no untouched new OOT",
               "raw_A4_and_TDX_V193_rule_not_substituted": True}
    _write_csv(args.daily_output, rows)
    with args.output.open("w", encoding="utf-8") as handle:
        json.dump(results, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    print(json.dumps({"phase": "V193_FINISHED", "both_top5_D": len(records),
                      "planned_days": len(rows), "missing_model_days": len(gaps)}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scores", required=True, type=Path)
    parser.add_argument("--folds", required=True, type=Path)
    parser.add_argument("--a4", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--daily-output", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--canary", type=int, default=0)
    args = parser.parse_args()
    if not (1 <= args.workers <= 18 and 0 <= args.canary <= 622):
        parser.error("workers must be 1–18 and canary 0–622")
    run(args)


if __name__ == "__main__":
    main()
