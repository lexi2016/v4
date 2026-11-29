"""Frozen mother event, descriptive comparisons and 40-cell inferential family."""
from bisect import bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import math
from multiprocessing import get_context, get_start_method
import os
from pathlib import Path
import resource
from statistics import mean, median
from time import monotonic
from types import SimpleNamespace

import numpy as np

import act83_contracts
from act83_contracts import BLOCK, COMMON_START, CUTOFF, INDEX, LATE_START, REPS, SEED, require
from features import HYST, MARKET, P, Q, RANK_BINS, RAW, UNKNOWN, rank_bin

HORIZONS = (2, 5, 10, 20)
MAIN_KEYS = [(level, market, trait) for level, traits in (("L1", Q), ("L2", P))
             for market in MARKET for trait in traits]
M = len(MAIN_KEYS)
MIN_N, MIN_STOCKS = 30, 12


def label_lookup(data, chains):
    days, codes, journal, branches, axes, tracks, buckets, *_ = data
    di = {day: i for i, day in enumerate(days)}
    ci = {code: i for i, code in enumerate(codes)}

    def label(code, d, pos):
        i = di.get(d)
        j = ci[code]
        assignment = {"id": f"{code}@{d}", "security_id": code, "D": d, "pos": pos,
                      "market_pos": i}
        if i is None:
            return {**assignment, RAW: UNKNOWN, HYST: UNKNOWN, "HYST_reason": "NO_EFFECTIVE_SSE_SESSION",
                    "M5_branch": None, "P": "UNKNOWN_NO_EFFECTIVE_SSE_SESSION", "Q": UNKNOWN,
                    "Q_reason": "NO_EFFECTIVE_SSE_SESSION", "p250_bin": UNKNOWN, "p750_bin": UNKNOWN,
                    "abs_guard": -1}
        raw, _, _, confirmed, _, reason = journal[i]
        axis, track = axes[j], tracks[j]
        return {**assignment, RAW: raw, HYST: confirmed, "HYST_reason": reason, "M5_branch": branches[i],
                "P": str(buckets[i, j]), "Q": str(track["quadrant"][i]), "Q_reason": str(track["reason"][i]) or None,
                "p250_bin": rank_bin(axis["P250"][i]), "p750_bin": rank_bin(axis["P750"][i]),
                "abs_guard": int(track["abs_guard"][i])}

    return label


def prepare_events(chains, data, legacy, engine):
    label = label_lookup(data, chains)
    mothers, candidates = [], []
    independent = defaultdict(list)
    for code in data[1]:
        stock = chains[code]
        last_mother = None
        last_cell = {}
        for pos, d in enumerate(stock.days):
            row = label(code, d, pos)
            candidates.append(row)
            # Independent AUX cooldown has disjoint last-position state per layer/cell.
            if d >= COMMON_START and row[HYST] in MARKET:
                for level, key, labels in (("L1", "Q", Q), ("L2", "P", P)):
                    if row[key] not in labels:
                        continue
                    cell = (level, row[HYST], row[key])
                    if engine.cooldown_accept(pos, last_cell.get(cell)):
                        independent[cell].append(row)
                        last_cell[cell] = pos
            if engine.cooldown_accept(pos, last_mother):
                mothers.append(row)
                last_mother = pos
    for v in legacy:
        code, d = v["security_id"], v["D"]
        require(d in chains[code].positions, "V2.1 frozen event has no original effective stock bar")
    return mothers, candidates, independent, label


def _tail(r2, mae5):
    if (r2 is not None and r2 <= -0.05) or (mae5 is not None and mae5 <= -0.07):
        return True
    if r2 is not None and mae5 is not None:
        return False
    return None


def market_benchmark(out, index):
    """SSE return pins come from the same frozen field. Tail uses matched actual T2/T5 dates."""
    start = out["next_observed_stock_open_date"]
    end5 = out["horizons"]["5"]["actual_end_date"]
    left, right = index.positions.get(start), index.positions.get(end5)
    mae5 = (min(bar.low for bar in index.bars[left:right + 1]) / index.bars[left].open - 1
            if left is not None and right is not None and left <= right else None)
    index2 = out["horizons"]["2"]["index_same_actual_clock_return"]
    cash2 = 0.0 if out["horizons"]["2"]["status"] == "OBSERVED_REFERENCE" else None
    cash5 = 0.0 if out["horizons"]["5"]["status"] == "OBSERVED_REFERENCE" else None
    return _tail(index2, mae5), _tail(cash2, cash5)


def attach_live_outcomes(mothers, independent, chains, days, evaluation):
    combined = {row["id"]: row for row in mothers}
    for members in independent.values():
        combined.update((row["id"], row) for row in members)
    index = chains[INDEX]
    raw_days = {code: tuple(b.trade_date for b in s.raw) for code, s in chains.items() if code != INDEX}
    last = None
    for row in combined.values():
        code, d, pos = row["security_id"], row["D"], row["pos"]
        stock = chains[code]
        left = bisect_right(raw_days[code], d)
        actual_entry = stock.days[pos + 1] if pos + 1 < len(stock.days) else CUTOFF
        right = bisect_right(raw_days[code], actual_entry)
        view = SimpleNamespace(raw=stock.raw[left:right], bars=stock.bars, positions=stock.positions)
        # This calls only the frozen outcome function, with the same raw rows its bound selects.
        out = evaluation.outcome({"D": d, "track": "ACT083_MOTHER", "market_regime": row[HYST]}, view, index, days)
        row["evaluation"] = out
        row["index_tail"], row["cash_tail"] = market_benchmark(out, index)
        end = out["last_forward_observed_date"]
        if end is not None:
            last = max(last or end, end)
    return len(combined), last


def attach_legacy_outcomes(legacy, chains, label):
    mapped = []
    for item in legacy:
        code, d = item["security_id"], item["D"]
        row = label(code, d, chains[code].positions.get(d))
        out = item["evaluation"]
        row.update(evaluation=out, old_state=item["market_regime"], legacy_track=item["track"])
        row["index_tail"], row["cash_tail"] = market_benchmark(out, chains[INDEX])
        mapped.append(row)
    return mapped


def horizon(row, h):
    return row["evaluation"]["horizons"][str(h)]


def numeric(vals):
    seq = [v for v in vals if v is not None]
    if not seq:
        return dict(observed_n=0, mean=None, median=None, wins=0, win_rate=None)
    wins = sum(v > 0 for v in seq)
    return dict(observed_n=len(seq), mean=mean(seq), median=median(seq), wins=wins, win_rate=wins / len(seq))


def tail_bounds(values):
    total = len(values)
    positive, unknown = sum(v is True for v in values), sum(v is None for v in values)
    return dict(all_events=total, yes=positive, no=total - positive - unknown, unknown=unknown,
                lower_bound=positive / total if total else None,
                conservative_upper_bound=(positive + unknown) / total if total else None)


def quick(rows):
    rets = [horizon(row, 10)["net_return"] for row in rows]
    metrics = numeric(rets)
    return dict(total_n=len(rows), **metrics, right_censored_n=len(rows) - metrics["observed_n"],
                t10_stocks=len({r["security_id"] for r, v in zip(rows, rets) if v is not None}))


def per_cell(rows, days, evaluation):
    totals = quick(rows)
    observed = [row for row in rows if horizon(row, 10)["net_return"] is not None]
    by_code = defaultdict(list)
    for row in observed:
        by_code[row["security_id"]].append(horizon(row, 10)["net_return"])
    contributions = {code: math.fsum(values) for code, values in by_code.items()}
    top = sorted(contributions, key=lambda code: (-contributions[code], code))[:3]
    excluded = set(top)
    cut = [row for row in rows if row["security_id"] not in excluded]
    returns, idx, cash, excess_idx = {}, {}, {}, {}
    cross = {}
    for h in HORIZONS:
        stock_r = [horizon(r, h)["net_return"] for r in rows]
        index_r = [horizon(r, h)["index_same_actual_clock_return"] for r in rows]
        returns[str(h)] = {**numeric(stock_r), "right_censored_n": sum(horizon(r, h)["status"] == "RIGHT_CENSORED" for r in rows)}
        idx[str(h)] = numeric(index_r)
        cash[str(h)] = numeric(0.0 if r is not None else None for r in stock_r)
        excess_idx[str(h)] = numeric(a - b if a is not None and b is not None else None for a, b in zip(stock_r, index_r))
        cross[str(h)] = sum(r["D"] < LATE_START <= (horizon(r, h)["actual_end_date"] or r["D"]) for r in rows)
    stock_tail = tail_bounds([r["evaluation"]["standard_tail_drop"] for r in rows])
    index_tail = tail_bounds([r["index_tail"] for r in rows])
    cash_tail = tail_bounds([r["cash_tail"] for r in rows])
    comparison = lambda v: {key: stock_tail[key] - v[key] if stock_tail[key] is not None and v[key] is not None else None
                            for key in ("lower_bound", "conservative_upper_bound")}
    return dict(**totals, all_event_stock_count=len({r["security_id"] for r in rows}),
                returns_net=returns, same_entry_exit_sse_returns=idx, same_matured_clock_cash_returns=cash,
                relative_to_sse=excess_idx, relative_to_cash=returns,
                standard_tail=stock_tail, same_clock_index_tail=index_tail, same_clock_cash_tail=cash_tail,
                tail_bound_differences_vs_sse=comparison(index_tail), tail_bound_differences_vs_cash=comparison(cash_tail),
                early=quick([r for r in rows if r["D"] < LATE_START]),
                late=quick([r for r in rows if r["D"] >= LATE_START]), cross_window_early_D_count=cross,
                top3_signed_stock_contributions=[{"security_id": c, "T10_net_sum": contributions[c]} for c in top],
                after_top3_exclusion=quick(cut), exposure=evaluation.overlapping_exposures(rows, days))


def compact(rows):
    total = quick(rows)
    return {**total, "standard_tail": tail_bounds([r["evaluation"]["standard_tail_drop"] for r in rows]),
            "T5": numeric(horizon(r, 5)["net_return"] for r in rows),
            "T20": numeric(horizon(r, 20)["net_return"] for r in rows)}


def form_groups(rows, mode):
    groups = defaultdict(list)
    for row in rows:
        state = row[mode]
        for level, field in (("L1", "Q"), ("L2", "P")):
            groups[level, state, row[field]].append(row)
    return groups


def make_weights(n_dates, n_stocks, reps=REPS, block=BLOCK, seed=SEED):
    require(n_dates >= block and n_stocks > 0, "bootstrap support shorter than a market block")
    stocks_rng, market_rng = (np.random.Generator(np.random.PCG64(s)) for s in np.random.SeedSequence(seed).spawn(2))
    stock_draws = stocks_rng.integers(0, n_stocks, (reps, n_stocks), dtype=np.int32)
    starts = market_rng.integers(0, n_dates - block + 1,
                                 (reps, math.ceil(n_dates / block)), dtype=np.int32)
    dated = (starts[:, :, None] + np.arange(block)).reshape(reps, -1)[:, :n_dates]
    sw = np.stack([np.bincount(arr, minlength=n_stocks) for arr in stock_draws])
    dw = np.stack([np.bincount(arr, minlength=n_dates) for arr in dated])
    return sw, dw, sha256(stock_draws.astype("<i4").tobytes() + starts.astype("<i4").tobytes()).hexdigest()


def worker(task):
    shard_id, sw, dw, cell, stock, date, value = task
    start = monotonic()
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    out = np.full((len(sw), M), np.nan)
    for i, (s, d) in enumerate(zip(sw, dw)):
        weights = s[stock] * d[date]
        denominator = np.bincount(cell, weights=weights, minlength=M)
        numerator = np.bincount(cell, weights=weights * value, minlength=M)
        np.divide(numerator, denominator, out=out[i], where=denominator > 0)
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    info = dict(shard=shard_id, pid=os.getpid(), reps=len(sw), wall_seconds=monotonic() - start,
                user_seconds=r1.ru_utime - r0.ru_utime, system_seconds=r1.ru_stime - r0.ru_stime,
                peak_RSS_raw=r1.ru_maxrss, process_start_method=get_start_method(),
                worker_module=str(Path(__file__).resolve()),
                contracts_module=str(Path(act83_contracts.__file__).resolve()))
    return out, info


def launch_worker_shards(tasks, workers):
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"), max_tasks_per_child=1) as pool:
        return list(pool.map(worker, tasks, chunksize=1))


def cross_resample(groups, days, codes, workers):
    cutoff_days = tuple(d for d in days if d >= COMMON_START)
    date_map = {d: i for i, d in enumerate(cutoff_days)}
    stock_map = {code: i for i, code in enumerate(codes)}
    rows = [(i, stock_map[r["security_id"]], date_map[r["D"]], horizon(r, 10)["net_return"])
            for i, key in enumerate(MAIN_KEYS) for r in groups[key] if horizon(r, 10)["net_return"] is not None]
    values = np.array(rows, dtype=float).reshape(-1, 4)
    cell, stock, date = (values[:, i].astype(np.intp) for i in range(3))
    value = values[:, 3]
    sw, dw, identity = make_weights(len(cutoff_days), len(codes))
    require(np.all(sw.sum(axis=1) == len(codes)) and np.all(dw.sum(axis=1) == len(cutoff_days)),
            "resampling weights do not conserve stock/session draws")
    shards = [np.array_split(a, workers) for a in (sw, dw)]
    tasks = [(i, s, d, cell, stock, date, value) for i, (s, d) in enumerate(zip(*shards, strict=True))]
    returned = launch_worker_shards(tasks, workers)
    values = np.concatenate([r[0] for r in returned], axis=0)
    require(values.shape == (REPS, M), "main resamples missing registered cells")
    evidence = dict(B=REPS, block_sessions=BLOCK, seed=SEED, stock_draw_n=len(codes),
                    common_market_dates=len(cutoff_days), unique_indices_sha256=identity,
                    stocks_and_date_blocks_independent=True, all_40_cells_share_indices=True,
                    moving_block="uniform overlapping non-circular starts; ceil(T/20) draws per repetition; concatenate and truncate to T",
                    draw_order="NumPy SeedSequence.spawn separate PCG64 stock/date streams",
                    percentile_method="NumPy linear quantile at 0.025 and 0.975")
    return values, evidence, [r[1] for r in returned]


def multipletests(p, by=False):
    m = len(p)
    h = math.fsum(1 / i for i in range(1, m + 1)) if by else 1
    order = np.argsort(p, kind="stable")
    q = np.minimum(1.0, np.minimum.accumulate((p[order] * m * h / np.arange(1, m + 1))[::-1])[::-1])
    actual = np.empty_like(q)
    actual[order] = q
    return actual


def inference(rows, boot):
    p = np.ones(M)
    for i, row in enumerate(rows):
        b = boot[:, i]
        valid = int(np.isfinite(b).sum())
        reasons = []
        if row["observed_n"] < MIN_N:
            reasons.append("N_LT30")
        if row["t10_stocks"] < MIN_STOCKS:
            reasons.append("STOCKS_LT12")
        if valid != REPS:
            reasons.append("INCOMPLETE_RESAMPLES")
        row["cross_resampling"] = dict(status="NOT_TESTABLE" if reasons else "TESTABLE", valid_B=valid,
                                       B=REPS, not_testable_reasons=reasons, CI95=None, p=1.0)
        if not reasons:
            p[i] = (1 + int(np.count_nonzero(b - row["mean"] >= row["mean"]))) / (REPS + 1)
            row["cross_resampling"].update(CI95=np.quantile(b, [0.025, 0.975]).tolist(), p=float(p[i]))
    for row, bh, by in zip(rows, multipletests(p), multipletests(p, by=True), strict=True):
        row["cross_resampling"].update(BH_q=float(bh), BY_q=float(by))


def decide(table, ratio):
    enough = [r for r in table if r["observed_n"] >= MIN_N and r["t10_stocks"] >= MIN_STOCKS]
    weak = bool(enough) and all(r["after_top3_exclusion"]["mean"] is not None
                                and r["after_top3_exclusion"]["mean"] <= 0 for r in enough)
    short = ratio is not None and ratio > 0.25
    promoted = []
    for row in table:
        check = row["cross_resampling"]
        tail = row["standard_tail"]["conservative_upper_bound"]
        passes = (
            row["observed_n"] >= MIN_N,
            row["t10_stocks"] >= MIN_STOCKS,
            row["mean"] is not None and row["mean"] > 0,
            row["after_top3_exclusion"]["mean"] is not None and row["after_top3_exclusion"]["mean"] > 0,
            all(row[k]["observed_n"] > 0 and row[k]["mean"] > 0 for k in ("early", "late")),
            check["CI95"] is not None and check["CI95"][0] > 0,
            check["BY_q"] <= 0.20,
            tail is not None and tail <= 0.20,
        )
        row["eight_gate_flags_in_frozen_order"] = dict(zip(
            ("n_ge_30", "stocks_ge_12", "net_mean_positive", "after_top3_mean_positive",
             "both_half_windows_positive", "ci_lower_positive", "BY_q_le_020", "tail_upper_le_020"), passes, strict=True))
        if all(passes):
            promoted.append(row["cell_id"])
    if short or weak:
        status = "REJECT_FRAMEWORK"
    elif ratio is not None and ratio <= 0.25 and promoted:
        status = "CONTINUE_TO_PREREG_VALIDATION"
    else:
        status = "INCONCLUSIVE_HOLD"
    return dict(status=status, status_order=["REJECT_FRAMEWORK", "CONTINUE_TO_PREREG_VALIDATION", "INCONCLUSIVE_HOLD"],
                short_round_trip_scope="common_window", short_round_trip_ratio=ratio,
                short_round_trip_gt_25pct=short, enough_cells_n=len(enough),
                all_enough_post_exclusion_nonpositive_and_decidable=weak, all_eight_cells=promoted)


def cell_id(key):
    return "/".join(key)


def _support(mothers, legacy):
    out = {}
    keys = {
        "stock": lambda r: r["security_id"],
        "D": lambda r: r["D"],
        "HYST_state": lambda r: r[HYST],
        "RAW_state": lambda r: r[RAW],
        "stock_D_HYST_state": lambda r: (r["security_id"], r["D"], r[HYST]),
    }
    for label, key in keys.items():
        first, second = {key(r) for r in mothers}, {key(r) for r in legacy}
        shared = first & second
        both1 = [r for r in mothers if key(r) in shared]
        both2 = [r for r in legacy if key(r) in shared]
        m1, m2 = quick(both1), quick(both2)
        out[label] = dict(mother_keys=len(first), V21_keys=len(second), shared_keys=len(shared),
                          mother_on_support=m1, legacy_on_support=m2,
                          status="DESCRIPTIVE_COMPARISON_AVAILABLE" if m1["observed_n"] and m2["observed_n"]
                          else "COMPARISON_INSUFFICIENT")
    return out


def _compare_groups(legacy, keys, days, evaluation):
    out = defaultdict(list)
    for row in legacy:
        out[tuple(row[key] for key in keys)].append(row)
    return {"/".join(group): per_cell(rows, days, evaluation) for group, rows in sorted(out.items())}


def legacy_comparison(legacy, common, days, evaluation):
    t10_n = sum(horizon(r, 10)["status"] == "OBSERVED_REFERENCE" for r in legacy)
    require((len(legacy), t10_n) == (209, 207), "V2.1 mapping lost original 209/207")
    cross = {}
    for mode in (RAW, HYST):
        old_keys = ("BULL", "TRANSITION", "BEAR")
        require(all(r["old_state"] in old_keys for r in legacy), "unexpected legacy state")
        from features import INVALID, RESIDUAL

        by = {s: {new: dict(all_n=0, T10_visible_n=0) for new in (*MARKET, RESIDUAL, INVALID, UNKNOWN)}
              for s in old_keys}
        for row in legacy:
            cell = by[row["old_state"]][row[mode]]
            cell["all_n"] += 1
            cell["T10_visible_n"] += horizon(row, 10)["status"] == "OBSERVED_REFERENCE"
        cross[mode] = by
    mapping = []
    for r in legacy:
        mapping.append({k: r[k] for k in ("id", "D", "security_id", "old_state", RAW, HYST, "HYST_reason",
                                          "M5_branch", "P", "Q", "Q_reason", "legacy_track")}
                       | {"same_frozen_entry": r["evaluation"]["next_observed_stock_open_date"],
                          "same_frozen_label_status_and_end": {str(h): {k: horizon(r, h)[k]
                            for k in ("status", "actual_end_date")} for h in HORIZONS}})
    by_cell_support = {}
    mother_by, legacy_by = form_groups(common, HYST), form_groups(legacy, HYST)
    for key in MAIN_KEYS:
        a, b = mother_by[key], legacy_by[key]
        a1, b1 = {(r["security_id"], r["D"]) for r in a}, {(r["security_id"], r["D"]) for r in b}
        paired_coverage = a1 & b1
        ta, tb = quick(a), quick(b)
        by_cell_support[cell_id(key)] = dict(mother=ta, V21=tb,
            common_exact_stock_date_keys=len(paired_coverage), common_stock_count=len({s for s, _ in a1} & {s for s, _ in b1}),
            common_date_count=len({d for _, d in a1} & {d for _, d in b1}),
            status="DESCRIPTIVE_COMPARISON_AVAILABLE" if ta["observed_n"] and tb["observed_n"] and paired_coverage
                   else "COMPARISON_INSUFFICIENT")
    return dict(status="MAPPED_WITH_ORIGINAL_EVENT_PATHS", operator="LEGACY_UNVERIFIABLE_OPERATOR",
                original_all_n=len(legacy), original_T10_visible_n=t10_n, distinct_stocks=len({r["security_id"] for r in legacy}),
                conservation="PASS", mapping=mapping, original_three_state_cross_tabs=cross,
                frozen_overall=per_cell(legacy, days, evaluation),
                frozen_by_original_state=_compare_groups(legacy, ("old_state",), days, evaluation),
                frozen_by_new_state=_compare_groups(legacy, (HYST,), days, evaluation),
                frozen_by_new_personality=_compare_groups(legacy, (HYST, "P"), days, evaluation),
                frozen_by_new_trajectory=_compare_groups(legacy, (HYST, "Q"), days, evaluation),
                common_support=_support(common, legacy), common_support_by_main_cell=by_cell_support,
                path_definition="Original entry/exit/stock outcomes and S2B-07 matched SSE returns read only. Cash 0 when matured at the same event horizon.",
                descriptive_only=True)


def _axis_disclosure(data):
    days, codes, _, _, axes, tracks, _, xs, *_ = data
    j = np.array(xs, dtype=int)
    common = sum(d < COMMON_START for d in days)
    cut = j[common:]
    fields = ("active_dual_axis", "Vol120_median_ties", "ER120_median_ties", "P1", "P2", "P3", "P4")
    coverage = {}
    for b, matrix in (("common_window", cut), ("full_history", j)):
        eligible = matrix[:, 0] >= 20
        coverage[b] = dict(eligible_days=int(eligible.sum()), UNKNOWN_XS_LT20_days=int((~eligible).sum()),
                           median_tie_events_totals=dict(zip(fields[1:3], matrix[:, 1:3].sum(axis=0).tolist())),
                           bucket_daily_size_histogram={field: dict(Counter(matrix[eligible, k].tolist()))
                                                        for k, field in enumerate(fields[3:], start=3)})
    def distribution(vals):
        vec = vals[np.isfinite(vals)]
        return dict(observed_n=len(vec), missing_n=len(vals) - len(vec),
                    median=float(np.median(vec)) if len(vec) else None,
                    quantiles_05_95=np.quantile(vec, [.05, .95]).tolist() if len(vec) else None)

    series = {}
    for f in axes[0]:
        values = np.concatenate([r[f][common:] for r in axes])
        series[f] = distribution(values)
    split_unknown = {}
    for width in (250, 750):
        split_unknown[f"UNKNOWN_LT{width}_active_stock_dates"] = sum(
            int((np.isnan(axis[f"P{width}"][common:]) & (track["point_is_valid"][common:])).sum())
            for axis, track in zip(axes, tracks))
    return dict(window_scope="SSE valid trading dates, exact same-day active prices; no forward fill",
                audit_fields=fields, daily_counts_aligned_to_market_journal=j.tolist(), scope_summary=coverage,
                common_axis_distributions=series, active_history_missing=split_unknown,
                Vol120_annualization_factor=252, VolCV60_standard_deviation_ddof=1)


def _trajectory_disclosure(data):
    days, codes, _, _, _, tracks, *_ = data
    start = sum(d < COMMON_START for d in days)
    counts, defects = Counter(), Counter()
    tails = []
    proxy_count = clamped_count = recover_valid = resil_valid = 0
    for code, r in zip(codes, tracks):
        active = r["point_is_valid"][start:]
        counts.update(r["quadrant"][start:][active].tolist())
        for item in r["reason"][start:][active & (r["quadrant"][start:] == UNKNOWN)].tolist():
            defects.update(item.split(";"))
        proxy_count += int(np.isfinite(r["DDRatio20"][start:]).sum())
        clamped_count += int(r["DD_DENOM_CLAMPED"][start:].sum())
        recover_valid += int(r["recovery_valid"][start:].sum())
        resil_valid += int(r["resilient_valid"][start:].sum())
        excess = r["max_abs_down_day_excess"][start:]
        if np.isfinite(excess).any():
            i = int(np.nanargmax(np.abs(excess)))
            tails.append((float(excess[i]), code, days[start + i]))
    proxy = np.concatenate([r["DDRatio20"][start:] for r in tracks])
    proxy = proxy[np.isfinite(proxy)]
    return dict(scope="common window; active stock-days on effective market dates",
                quadrant_counts=dict(counts), unknown_reason_counts=dict(defects),
                RESIL_VALID_n=resil_valid, RECOV_VALID_n=recover_valid,
                RESILIENCE_PROXY_n=proxy_count, DD_DENOM_CLAMPED_n=clamped_count,
                RESILIENCE_PROXY_quantiles_05_50_95=np.quantile(proxy,[.05,.5,.95]).tolist() if len(proxy) else None,
                single_down_day_excess_extreme_examples=[{"individual_down_day_excess": v, "security_id": c,
                  "trajectory_D": d} for v,c,d in sorted(tails, key=lambda k: -abs(k[0]))[:5]],
                adjustment_break_observability="CANNOT_CONFIRM: pinned VOL2 QFQ data contain no independently dated factor-break series; no inferred break filter.",
                Q1_Q2="relative resilience, including cases with absolute loss",
                Q3="relative nonresilience followed by lead recovery")


def diagnostics(mothers, common, candidates_n, independent, mapped, data, days, codes, evaluation, table):
    common_groups = form_groups(common, HYST)
    raw, full = form_groups(common, RAW), form_groups(mothers, HYST)
    l3 = defaultdict(list)
    for r in common:
        if r[HYST] in MARKET and r["P"] in P and r["Q"] in Q:
            l3[r[HYST], r["P"], "RESILIENT" if r["Q"] in Q[:2] else "NONRESILIENT"].append(r)
    l3_grid = {"/".join((s, p, q)): compact(l3[s, p, q]) for s in MARKET for p in P
               for q in ("RESILIENT", "NONRESILIENT")}
    l4 = {k: {f"{s}/{rank}": compact([r for r in common if r[HYST] == s and r[k] == rank])
              for s in MARKET for rank in (*RANK_BINS, UNKNOWN)} for k in ("p250_bin", "p750_bin")}
    guard = {}
    for key in MAIN_KEYS:
        guard[cell_id(key)] = {name: compact([r for r in common_groups[key] if r["abs_guard"] == n])
                               for name, n in (("PASS", 1), ("FAIL", 0), ("UNKNOWN", -1))}
    idx = {key: compact(rows) for key, rows in
           ((s, [r for r in common if r["M5_branch"] == s]) for s in ("A", "B"))}
    for branch in idx:
        idx[branch]["raw_hit_days_common"] = sum(
            d >= COMMON_START and b == branch for d, b in zip(data[0], data[3]))
        idx[branch]["raw_hit_days_full"] = data[3].count(branch)
        idx[branch]["full_history"] = compact([r for r in mothers if r["M5_branch"] == branch])
    digest = lambda rows: sha256(("".join(r["id"] + "\n" for r in rows)).encode()).hexdigest()
    coverage = {mode: compact([r for r in common if r[mode] not in MARKET]) for mode in (RAW, HYST)}
    coverage.update({f"{mode}_allstate_reason_counts": dict(Counter(r[mode] for r in common)) for mode in (RAW, HYST)})
    for mode in (RAW, HYST):
        coverage[f"{mode}_non_economic_by_label"] = {
            str(state): compact([r for r in common if r[mode] == state])
            for state in sorted({r[mode] for r in common if r[mode] not in MARKET})}
    coverage["HYST_unknown_reason_counts"] = dict(Counter(r["HYST_reason"] for r in common if r[HYST] == UNKNOWN))
    coverage["P_unknown_reason_counts"] = dict(Counter(r["P"] for r in common if r["P"] not in P))
    coverage["Q_unknown_reason_counts"] = dict(Counter(
        code for r in common if r["Q"] not in Q for code in (r["Q_reason"] or "UNCLASSIFIED").split(";")))
    return dict(
        mother_event_registry=dict(construction="each stock's first valid bar and then strict gap > 5 on valid stock-bar positions across full data history, before features/outcomes; common is D-only projection",
            candidate_stock_valid_D_n=candidates_n, full_history_n=len(mothers), full_history_id_sha256=digest(mothers),
            common_window_n=len(common), common_window_id_sha256=digest(common),
            L1_and_L2_same_frozen_ids=True, coverage=coverage),
        L1_L2_main=table, legacy_V21=legacy_comparison(mapped, common, days, evaluation),
        auxiliary=dict(raw_common={cell_id(key): compact(raw[key]) for key in MAIN_KEYS},
                       hyst_full_history={cell_id(key): compact(full[key]) for key in MAIN_KEYS},
                       full_history_overall=compact(mothers), M5_raw_branches=idx,
                       L3=dict(descriptive_only=True, inherited_shape="state × P × Q1/2 or Q3/4",
                               original_sample_adequacy_reference="n >= 25 and >=10 stocks; no auxiliary inference in ACT083-02",
                               cells=l3_grid),
                       L4=dict(descriptive_only=True, inherited_edges="≤0.35 / >0.35 and ≤0.70 / >0.70", cells=l4),
                       ABS_DOWN_GUARD=guard,
                       independent_cooldown=dict(
                         status="AUXILIARY_COLD_START_AT_COMMON_WINDOW_PER_CELL_NOT_S2B_TRIGGER_PATH",
                         state_and_layers="HYST × L1 or L2 separately; never reused by main",
                         rows={cell_id(key): {**compact(independent[key]), "ids_sha256": digest(independent[key])}
                               for key in MAIN_KEYS}),
                       personality=_axis_disclosure(data), trajectory=_trajectory_disclosure(data)),
    )
