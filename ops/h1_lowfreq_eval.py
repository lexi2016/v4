"""Fixed H1 experiment metrics and gates on the signed B1-50 calendar."""

import csv
import hashlib
import io
import json
from pathlib import Path

import numpy as np

from b1_47_eval import BOOTSTRAP_BLOCK, BOOTSTRAP_SEED, BOOTSTRAP_TRIALS
from b1_50_eval import A4, CAP, FIRST, FULL, LAST, SESSION_COUNT, _decode, _portfolio_stats, _scope_metrics
from b1_50_eval import a4_picks, day_text, short_code
from b1_50_sim import FEES, replay


HORIZONS = (3, 5)
ARMS = ("H1", "C1", "C2", A4, "CASH")
BEAR = "BEAR_B60_LT35"
ICE = "ICE_B60_LT20"
A4_TURNOVER_H5_40 = 94.37964507348127
A4_MAX_DD_H5_40 = -0.41494185490627444
A4_PIN = "f74c772bbc4528cbdf91956e62618a01780e4d8b86c5189f6811fa38c5162d5b"
A4_DAILY_PIN = "150fd5e95c4d9d81bd4b89364d7955963cfb24a2c60455c42167c4dfa5cd9a9e"
A4_40BP_DAILY_CURVE_PIN = "cbd8045b948fa6bb4cc3eb57179d7016d21327c3c4d1f32ecdf3523c716543c6"
E4_PIN = "2772c544c9c287026e5d75ff4917a7eb9f6d37d10052fe238c09c06ac9b2633b"
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
A4_PATH = ARCHIVE / "B1_50_20261205/output/B1_50_VS_192_193_PK_VERDICT_20261205.json"
A4_DAILY_PATH = A4_PATH.with_name("B1_50_VS_192_193_DAILY_OVERLAP_AND_NOV_SAMPLE_20261205.csv")
E4_PATH = ARCHIVE / "B1_46_20261204/output/B1_46_SPLIT_TARGET_AND_BOOK_BLEND_VERDICT.json"


def _signed_bytes(path, pin):
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != pin:
        raise RuntimeError(f"H1_ARCHIVE_SHA_MISMATCH:{path.name}")
    return payload


def _curve_digest(values):
    return hashlib.sha256(np.asarray(values, dtype="<f8").tobytes()).hexdigest()


def _trim_returns(returns, dates, keep):
    indices = np.flatnonzero(keep)
    best = indices[np.lexsort((indices, -returns[indices]))]
    best = best[returns[best] > 0]
    out = {}
    for count in (1, 3):
        deleted = best[:count]
        retained = keep.copy()
        retained[deleted] = False
        out[str(count)] = {
            "removed_dates": [day_text(dates[i]) for i in deleted],
            "removed_daily_returns": returns[deleted].tolist(),
            "remaining_sessions": int(retained.sum()),
            "cagr": _portfolio_stats(returns[retained])["cagr"],
        }
    return out


def _block_totals(values, count):
    extended = np.concatenate((values, values[:count]), axis=0)
    cumulative = np.concatenate((np.zeros_like(values[:1]), np.cumsum(extended, axis=0)), axis=0)
    starts = np.arange(len(values))
    return cumulative[starts + count] - cumulative[starts]


def _bootstrap(log_paths, keep, starts):
    """One-sided basic bound from paired circular calendar blocks and a sampled regime mask."""
    if not keep.any():
        raise RuntimeError("H1_EMPTY_BOOTSTRAP_SCOPE")
    observed = log_paths[keep].mean(axis=0)
    paths = np.column_stack(((log_paths - observed) * keep[:, None], keep.astype(float)))
    count, tail = divmod(len(log_paths), BOOTSTRAP_BLOCK)
    block_totals = _block_totals(paths, BOOTSTRAP_BLOCK)
    tail_totals = _block_totals(paths, tail) if tail else None
    samples = np.empty((len(starts), log_paths.shape[1]))
    for lo in range(0, len(starts), 250):
        hi = lo + 250
        sampled = starts[lo:hi]
        sums = block_totals[sampled[:, :count]].sum(axis=1)
        if tail:
            sums += tail_totals[sampled[:, -1]]
        totals = sums[:, -1, None]
        np.divide(sums[:, :-1], totals, out=samples[lo:hi], where=totals > 0)
        samples[lo:hi][totals[:, 0] <= 0] = np.nan
    usable = np.isfinite(samples).all(axis=1)
    if not usable.any():
        raise RuntimeError("H1_NO_VALID_BOOTSTRAP_BLOCK_DRAW")
    samples = samples[usable]
    lower = observed - np.quantile(samples, .95, axis=0)
    p_values = ((samples >= observed).sum(axis=0) + 1) / (len(samples) + 1)
    return [{
        "annualized_log_growth": float(np.expm1(252 * point)),
        "lower_95": float(np.expm1(252 * bound)),
        "one_sided_p": float(p),
        "observed_scope_sessions": int(keep.sum()),
        "valid_resamples": int(usable.sum()),
    } for point, bound, p in zip(observed, lower, p_values, strict=True)]


def _scope_row(book, days, dates, ref, keep):
    metrics = _scope_metrics(book, days, keep)
    n = metrics["sessions"]
    metrics["actual_pick_coverage"] = metrics["signal_nonempty_days"] / n
    metrics["entry_fill_signal_day_coverage"] = int(np.count_nonzero(book["filled"][keep])) / n
    own, other = book["returns"][keep], ref[keep]
    correlation = float(np.corrcoef(own, other)[0, 1]) if n >= 3 and own.std() > 0 and other.std() > 0 else None
    return {
        **metrics,
        "trim": _trim_returns(book["returns"], dates, keep),
        "pearson_E4": correlation,
        "E4_matched_sessions": n,
    }


def _a4_reference(document, dates, reports, books):
    if document["base_commit"] != "09306e66508bb4734fedb6d2c98e7fd48e4c0be7":
        raise RuntimeError("H1_B150_ORIGINAL_BASE_PIN")
    text = _signed_bytes(A4_DAILY_PATH, A4_DAILY_PIN).decode("utf-8-sig")
    daily = [row for row in csv.DictReader(io.StringIO(text)) if row["table_section"] != "20261203_SIGNAL_ONLY"]
    if [row["date"] for row in daily] != [day_text(day) for day in dates]:
        raise RuntimeError("H1_B150_A4_DAILY_AXIS_MISMATCH")
    archived_40 = np.array([row[f"{A4}_h5_40bp_capped_return"] for row in daily], dtype=float)
    replayed_40 = books[A4, 5, 40]["returns"]
    if (_curve_digest(archived_40) != A4_40BP_DAILY_CURVE_PIN
            or not np.array_equal(archived_40, replayed_40)):
        raise RuntimeError(f"H1_B150_A4_SIGNED_DAILY_PARITY:{np.max(np.abs(archived_40 - replayed_40))}")
    references = {(int(row["horizon"]), int(row["fee_bp"])): row["slices"][FULL]
                  for row in document["results"] if row["arm"] == A4 and row["execution_mode"] == CAP}
    fields = ("cagr", "max_drawdown", "annual_two_way_turnover", "matured_n", "calmar")
    for horizon in HORIZONS:
        for fee in FEES:
            expected = references[horizon, fee]
            actual = reports[A4, horizon, fee]["slices"][FULL]
            if any(actual[field] != expected[field] for field in fields):
                raise RuntimeError(f"H1_B150_A4_FOUR_CASE_PARITY:H{horizon}:{fee}")
    expected = references[5, 40]
    if expected["annual_two_way_turnover"] != A4_TURNOVER_H5_40 or expected["max_drawdown"] != A4_MAX_DD_H5_40:
        raise RuntimeError("H1_B150_A4_HARD_GATE_ANCHOR_MISMATCH")
    return {"file": A4_PATH.name, "sha256": A4_PIN, "daily_file": A4_DAILY_PATH.name,
            "daily_file_sha256": A4_DAILY_PIN, "H5_40bp_daily_returns_sha256": _curve_digest(archived_40),
            "H5_40bp_bitwise_daily_parity": True, "full_metrics_parity_cases": len(references),
            "anchored_40bp_annual_turnover_multiple": A4_TURNOVER_H5_40,
            "anchored_40bp_max_drawdown": A4_MAX_DD_H5_40}


def _gate(reports, pairs, horizon):
    candidate_40 = reports["H1", horizon, 40]
    metrics = candidate_40["slices"][FULL]
    checks = {
        "turnover_reduction_at_least_60pct": candidate_40["full_turnover_reduction_vs_fixed_A4_H5_40bp"] >= .60,
        "lower_95_positive_40bp_full_vs_cash": metrics["bootstrap_40bp_vs_cash"]["lower_95"] > 0,
        "max_drawdown_better_than_fixed_A4_H5_40bp": metrics["max_drawdown"] > A4_MAX_DD_H5_40,
    }
    for fee in FEES:
        for scope in (FULL, BEAR):
            row = reports["H1", horizon, fee]["slices"][scope]
            checks[f"{fee}bp__{scope}__cagr_positive"] = row["cagr"] > 0
            checks[f"{fee}bp__{scope}__top3_trim_cagr_positive"] = row["trim"]["3"]["cagr"] > 0
    for scope in (FULL, BEAR):
        for arm in ("C1", "C2"):
            checks[f"40bp__{scope}__paired_lower_95_above_{arm}"] = pairs[scope][arm]["lower_95"] > 0
    return {"status": "CANDIDATE_FOR_PROSPECTIVE_CONTRACT" if all(checks.values()) else "FALSIFIED_STOP",
            "horizon": horizon, "passed": sum(checks.values()), "total": len(checks),
            "failed": [key for key, passed in checks.items() if not passed], "checks": checks}


def evaluate(data, predictions, inputs_days, signals, *, progress=None):
    calendar = np.asarray(data["calendar"])
    days = np.flatnonzero((calendar >= FIRST) & (calendar <= LAST))
    dates = calendar[days]
    if (len(days) != SESSION_COUNT or calendar[-1] != LAST or dates[0] != FIRST
            or not np.array_equal(days, np.asarray(inputs_days)) or np.any(np.diff(days) != 1)):
        raise RuntimeError("H1_FROZEN_CALENDAR_MISMATCH")
    original = json.loads(_signed_bytes(A4_PATH, A4_PIN))
    e4 = json.loads(_signed_bytes(E4_PATH, E4_PIN))["oos_daily_paired_input"]
    if not np.array_equal(dates, e4["calendar_dates"]):
        raise RuntimeError("H1_E4_SIGNED_AXIS_MISMATCH")
    ref = np.asarray(e4["return_paths"]["E4"], dtype=float)
    if ref.shape != (SESSION_COUNT,) or not np.isfinite(ref).all():
        raise RuntimeError("H1_E4_DAILY_RETURN_NOT_FINITE")
    breadth = np.asarray(data["market"])[days, 2]
    if not np.isfinite(breadth).all():
        raise RuntimeError("H1_B60_UNKNOWN")
    masks = {FULL: np.ones(len(days), dtype=bool), BEAR: breadth < .35, ICE: breadth < .20}
    codes = {short_code(value): index for index, value in enumerate(data["codes"])}
    if len(codes) != len(data["codes"]):
        raise RuntimeError("H1_DUPLICATE_SIGNED_SYMBOL_AXIS")
    a4, _ = a4_picks(data, predictions, days)
    if len(a4) != SESSION_COUNT:
        raise RuntimeError("H1_A4_SOURCE_COVERAGE")
    ranking = {**signals, A4: [_decode(a4[day_text(day)], codes) for day in dates], "CASH": [()] * len(days)}
    if set(ranking) != set(ARMS):
        raise RuntimeError("H1_WRONG_ARM_SET")
    for arm in ("H1", "C1", "C2"):
        if len(ranking[arm]) != len(days) or any(
            picks and (not masks[BEAR][i] or len(picks) > 3) for i, picks in enumerate(ranking[arm])
        ):
            raise RuntimeError(f"H1_RULE_SCOPE_VIOLATION:{arm}")

    books, reports = {}, {}
    for arm in ARMS:
        for horizon in HORIZONS:
            for fee in FEES:
                opt_in = {"pooled_nav_cap_divisor": 6} if arm in ("H1", "C1", "C2") else {}
                book = replay(data, days, ranking[arm], horizon=horizon, fee_bp=fee, mode=CAP, **opt_in)
                books[arm, horizon, fee] = book
                reports[arm, horizon, fee] = {
                    "arm": arm, "horizon": horizon, "overnights": horizon - 1, "fee_bp": fee,
                    "execution_mode": CAP, "allocation": book.get("allocation"),
                    "slices": {scope: _scope_row(book, days, dates, ref, mask) for scope, mask in masks.items()},
                    "net_daily_returns_sha256": _curve_digest(book["returns"]),
                    "remaining_open_lots": len(book["open_signal_idx"]),
                    "reject_reasons": book["reject_reasons"], "sell_defer_reasons": book["sell_defer_reasons"],
                }
        if progress:
            progress({"phase": "H1_ARM_COMPLETE", "arm": arm})

    a4_proof = _a4_reference(original, dates, reports, books)
    count, tail = divmod(len(days), BOOTSTRAP_BLOCK)
    starts = np.random.default_rng(BOOTSTRAP_SEED).integers(0, len(days), size=(BOOTSTRAP_TRIALS, count + bool(tail)))
    pairs = {}
    gates = {}
    for horizon in HORIZONS:
        paths = np.column_stack([np.log1p(books[arm, horizon, 40]["returns"]) for arm in ARMS])
        contrasts = paths[:, [0, 0]] - paths[:, [1, 2]]
        pairs[horizon] = {}
        for scope, mask in masks.items():
            results = _bootstrap(np.column_stack((paths, contrasts)), mask, starts)
            for pos, arm in enumerate(ARMS):
                reports[arm, horizon, 40]["slices"][scope]["bootstrap_40bp_vs_cash"] = results[pos]
            pairs[horizon][scope] = dict(zip(("C1", "C2"), results[len(ARMS):], strict=True))
        for fee in FEES:
            comparator = reports[A4, horizon, fee]["slices"][FULL]["annual_two_way_turnover"]
            for arm in ARMS:
                row = reports[arm, horizon, fee]
                turnover = row["slices"][FULL]["annual_two_way_turnover"]
                row["full_turnover_reduction_vs_same_horizon_fee_A4"] = 1 - turnover / comparator
                row["full_turnover_reduction_vs_fixed_A4_H5_40bp"] = 1 - turnover / A4_TURNOVER_H5_40
        gates[horizon] = _gate(reports, pairs[horizon], horizon)

    return {
        "decision": gates[3]["status"], "primary_horizon": 3, "sensitivity_horizon": 5,
        "first": day_text(dates[0]), "last": day_text(dates[-1]), "sessions": len(dates),
        "scope_sessions": {key: int(mask.sum()) for key, mask in masks.items()},
        "allocation_basis": "H1/C1/C2 pooled pre-open cash, equal quotas by actual names, prior-close held name marks plus fee-inclusive reservation capped at NAV_previous/6. At most three names and half of NAV reserved. Existing scheduled lots remain subject to unchanged exit and defer. A4 uses frozen default sleeves.",
        "turnover_basis": "252 * mean((gross_buy + gross_sell) / NAV_previous) on marked return dates",
        "slice_basis": "Existing B1-50 realized daily marks and portfolio returns on the current B60 date mask. Matured trades and actual pick coverage grouped by their signal date.",
        "trim_basis": "Remove up to the top 1 or 3 positive account return dates within each scope, earlier date wins ties, annualize remaining sessions without resimulating after removal.",
        "bootstrap_basis": {"block": BOOTSTRAP_BLOCK, "trials": BOOTSTRAP_TRIALS, "seed": BOOTSTRAP_SEED,
                            "scope_sampling": "Sample paired common circular blocks across the complete calendar, then apply the sampled regime mask and divide by sampled kept count.",
                            "bound": "One-sided 95% basic lower bound on annualized log growth vs Cash or H1 minus counterexample log growth.",
                            "gate": "All four H3 full/bear H1-v-C1/C2 contrast lower bounds must be positive."},
        "A4_frozen_reference": a4_proof,
        "E4_reference": {"file": E4_PATH.name, "sha256": E4_PIN, "scope": "Date-aligned signed B1-46 T+30, 40bp, reference only.",
                         "net_daily_returns_sha256": _curve_digest(ref)},
        "results": list(reports.values()), "paired_40bp_H1_relative_log_growth": pairs, "gates": gates,
        "daily_paths": {
            "date": [day_text(day) for day in dates], "B60": breadth.tolist(),
            **{f"{arm}_H{horizon}_{fee}bp": books[arm, horizon, fee]["returns"].tolist()
               for arm in ARMS for horizon in HORIZONS for fee in FEES},
            "E4_reference": ref.tolist(),
        },
    }
