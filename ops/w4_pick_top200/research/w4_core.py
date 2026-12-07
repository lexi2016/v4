"""Pure, deterministic calculations for the W4 daily Top200 study.

The caller supplies physically bounded IS/OOS arrays. This module has no
filesystem, network, model-fitting, or training side effects.
"""
from __future__ import annotations

from collections.abc import Mapping
import math

import numpy as np

GROUPS = ("G1_TREND_BASE", "G2_TREND_RESID_LIQ",
          "G3_UNDERWATER_RESID_LIQ", "G4_STAGE_MATRIX")
REGIME_GROUPS = {"ALL": None, "R1": "R1", "NORMAL_R2_R5": "NORMAL"}
HORIZONS = (1, 3, 5, 10, 20)
COSTS = (0.006, 0.004)


def _as_2d(values: np.ndarray, label: str) -> np.ndarray:
    matrix = np.asarray(values, dtype=np.float64)
    if matrix.ndim != 2:
        raise ValueError(f"{label}_MUST_BE_DATE_BY_SECURITY")
    return matrix


def average_percentile(values: np.ndarray, eligible: np.ndarray) -> np.ndarray:
    """Average-rank percentile across finite eligible names per day."""
    x = _as_2d(values, "values")
    mask = np.asarray(eligible, dtype=bool)
    if mask.shape != x.shape:
        raise ValueError("PERCENTILE_SHAPE_MISMATCH")
    out = np.full(x.shape, np.nan)
    for day in range(len(x)):
        idx = np.flatnonzero(mask[day] & np.isfinite(x[day]))
        if len(idx) == 0:
            continue
        order = np.argsort(x[day, idx], kind="stable")
        sorted_values = x[day, idx][order]
        starts = np.r_[0, np.flatnonzero(sorted_values[1:] != sorted_values[:-1]) + 1]
        ends = np.r_[starts[1:], len(idx)]
        average_rank = np.repeat((starts + 1 + ends) / 2, ends - starts)
        rank = np.empty(len(idx), dtype=float)
        rank[order] = average_rank
        out[day, idx] = rank / len(idx)
    return out


def residual_momentum(returns: np.ndarray, market: np.ndarray, *, exclude_latest: int = 0,
                      window: int = 60, min_pairs: int = 45) -> np.ndarray:
    """Causal rolling intercept over sample SD of OLS residuals."""
    r = _as_2d(returns, "returns")
    f = np.asarray(market, dtype=float)
    if f.ndim == 1:
        f = f[:, None]
    if f.shape[0] != r.shape[0] or f.shape[1] not in (1, r.shape[1]):
        raise ValueError("MARKET_RETURN_SHAPE_MISMATCH")
    if exclude_latest < 0 or window <= exclude_latest:
        raise ValueError("INVALID_RESIDUAL_WINDOW")
    output = np.full(r.shape, np.nan)
    offsets = np.arange(window - exclude_latest)
    for day in range(window, len(r) + 1):
        end = day - exclude_latest
        start = end - (window - exclude_latest)
        if start < 0:
            continue
        xs = f[start:end]
        ys = r[start:end]
        good = np.isfinite(ys) & np.isfinite(xs)
        n = good.sum(axis=0)
        valid = n >= min_pairs
        if not valid.any():
            continue
        x = np.broadcast_to(xs, ys.shape)
        count = n.astype(float)
        xmean = np.divide(np.where(good, x, 0).sum(axis=0), count,
                           out=np.zeros(r.shape[1]), where=count > 0)
        ymean = np.divide(np.where(good, ys, 0).sum(axis=0), count,
                           out=np.zeros(r.shape[1]), where=count > 0)
        dx = np.where(good, x - xmean, 0)
        dy = np.where(good, ys - ymean, 0)
        den = (dx * dx).sum(axis=0)
        beta = np.divide((dx * dy).sum(axis=0), den, out=np.full(r.shape[1], np.nan), where=den > 0)
        resid = np.where(good, ys - ymean - beta * (x - xmean), np.nan)
        sd = np.nanstd(resid, axis=0, ddof=1)
        intercept = ymean - beta * xmean
        output[day - 1] = np.where(valid & np.isfinite(sd),
                                   intercept / (sd + 1e-8), np.nan)
    return output


def deciles(scores: np.ndarray, eligible: np.ndarray, *, decile_count: int = 10) -> np.ndarray:
    """Assign low-to-high equal-count score groups using average ranks."""
    pct = average_percentile(scores, eligible)
    result = np.full(pct.shape, -1, dtype=np.int8)
    finite = np.isfinite(pct)
    result[finite] = np.minimum(np.ceil(pct[finite] * decile_count).astype(int) - 1,
                                decile_count - 1)
    return result


def group_masks(features: Mapping[str, np.ndarray], common_pool: np.ndarray,
                resid_score: np.ndarray, *, residual_top_cut: float,
                asym_high_reject_cut: float = 0.20) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    """Build the dispatch's four pre-registered candidate structures."""
    pool = np.asarray(common_pool, dtype=bool)
    raw_trend = np.asarray(features["WHITE_GT_YELLOW"], dtype=float)
    trend = np.isfinite(raw_trend) & (raw_trend > 0.5)
    underwater = np.isfinite(raw_trend) & (raw_trend <= 0.5)
    residual_pct = average_percentile(resid_score, pool)
    asym_pct = average_percentile(features["ASYM_ILLIQ"], pool)
    high_resid = np.isfinite(residual_pct) & (residual_pct > residual_top_cut)
    low_asym = np.isfinite(asym_pct) & (asym_pct <= 1.0 - asym_high_reject_cut)
    groups = {
        "G1_TREND_BASE": pool & trend,
        "G2_TREND_RESID_LIQ": pool & trend & high_resid & low_asym,
        "G3_UNDERWATER_RESID_LIQ": pool & underwater & high_resid & low_asym,
    }
    pos = np.asarray(features["POS250"], dtype=float)
    pos_bucket = np.full(pos.shape, -1, dtype=np.int8)
    known_pos = np.isfinite(pos)
    pos_bucket[known_pos & (pos < .20)] = 0
    pos_bucket[known_pos & (pos >= .20) & (pos <= .60)] = 1
    pos_bucket[known_pos & (pos > .60)] = 2
    matrix = {}
    for label, trend_flag in (("TREND", True), ("UNDERWATER", False)):
        state_mask = trend if trend_flag else underwater
        for bucket, bucket_name in enumerate(("LOW", "MID", "HIGH")):
            key = f"{label}_POS250_{bucket_name}"
            mask = pool & state_mask & (pos_bucket == bucket) & high_resid & low_asym
            groups["G4_STAGE_MATRIX"] = groups.get("G4_STAGE_MATRIX", np.zeros(pool.shape, bool)) | mask
            matrix[key] = mask
    return groups, matrix


def top_codes(mask: np.ndarray, score: np.ndarray, codes: np.ndarray, k: int) -> np.ndarray:
    selected = np.asarray(mask, dtype=bool) & np.isfinite(score)
    idx = np.flatnonzero(selected)
    order = np.lexsort((np.asarray(codes)[idx], -np.asarray(score)[idx]))
    return idx[order[:k]]


def net_open_returns(opening: np.ndarray, future_close: np.ndarray,
                     usable: np.ndarray, round_trip_cost: float) -> np.ndarray:
    op = _as_2d(opening, "opening")
    close = _as_2d(future_close, "future_close")
    valid = np.asarray(usable, dtype=bool)
    if op.shape != close.shape or valid.shape != op.shape:
        raise ValueError("RETURN_INPUT_SHAPE_MISMATCH")
    result = np.full(op.shape, np.nan)
    good = valid & np.isfinite(op) & np.isfinite(close) & (op > 0) & (close > 0)
    side_cost = round_trip_cost / 2
    result[good] = close[good] * (1 - side_cost) / (op[good] * (1 + side_cost)) - 1
    return result


def _mean(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None


def _quantile(values: list[float], p: float) -> float | None:
    return float(np.quantile(values, p)) if values else None


def paired_pvalue(differences: np.ndarray, *, slots: np.ndarray | None = None,
                  max_lag: int = 20) -> float | None:
    """Two-sided paired-mean p-value with Newey-West HAC variance."""
    x = np.asarray(differences, dtype=float)
    positions = np.arange(len(x)) if slots is None else np.asarray(slots, dtype=int)
    if positions.shape != x.shape:
        raise ValueError("PAIRED_SLOT_SHAPE_MISMATCH")
    valid = np.isfinite(x)
    x, positions = x[valid], positions[valid]
    if len(x) < 2:
        return None
    centered = x - x.mean()
    n = len(x)
    lag_count = min(max_lag, n - 1)
    variance_of_mean = float(centered @ centered) / (n * (n - 1))
    for lag in range(1, lag_count + 1):
        left = np.searchsorted(positions, positions[:-1] + lag)
        pair_i = np.arange(n - 1)
        exists = (left < n) & (positions[np.minimum(left, n-1)] == positions[pair_i] + lag)
        if not exists.any():
            continue
        covariance = float(centered[pair_i[exists]] @ centered[left[exists]]) / n
        weight = 1 - lag / (lag_count + 1)
        variance_of_mean += 2 * weight * covariance / n
    if variance_of_mean <= 0:
        return 1.0 if x.mean() == 0 else 0.0
    z = abs(x.mean()) / np.sqrt(variance_of_mean)
    return float(math.erfc(z / np.sqrt(2)))


def topk_metrics(candidate: np.ndarray, rank_score: np.ndarray, codes: np.ndarray,
                 hit: np.ndarray, returns: Mapping[tuple[int, float], np.ndarray],
                 *, k: int, costs: tuple[float, ...] = COSTS,
                 horizons: tuple[int, ...] = HORIZONS,
                 random_pool: np.ndarray | None = None,
                 paired_benchmarks: Mapping[tuple[int, float], np.ndarray] | None = None) -> dict:
    """Aggregate selected Top-k diagnostics across daily surfaces."""
    candidates = np.asarray(candidate, dtype=bool)
    scores = _as_2d(rank_score, "rank_score")
    hits = _as_2d(hit, "hit")
    if candidates.shape != scores.shape or candidates.shape != hits.shape:
        raise ValueError("TOPK_METRIC_SHAPE_MISMATCH")
    random_members = candidates if random_pool is None else np.asarray(random_pool, dtype=bool)
    if random_members.shape != candidates.shape:
        raise ValueError("RANDOM_POOL_SHAPE_MISMATCH")
    day_rows = []
    daily_candidate_counts = candidates.sum(axis=1).astype(int)
    for d in range(len(candidates)):
        idx = top_codes(candidates[d], scores[d], codes, k)
        if not len(idx):
            continue
        day_rows.append((d, idx))
    selected_returns: dict[tuple[int, float], list[float]] = {key: [] for key in returns}
    selected_hits = []
    miss_returns: dict[tuple[int, float], list[float]] = {key: [] for key in returns}
    daily_precision, daily_random_precision = [], []
    for day, idx in day_rows:
        hit_observed = np.isfinite(hits[day, idx])
        observed_hits = hits[day, idx][hit_observed]
        selected_hits.extend(observed_hits.astype(int).tolist())
        if len(observed_hits):
            daily_precision.append(float(np.mean(observed_hits)))
        pool_idx = random_members[day] & np.isfinite(hits[day])
        if pool_idx.any():
            daily_random_precision.append(float(np.mean(hits[day, pool_idx])))
    random_precision = _mean(daily_random_precision)
    precision = _mean(daily_precision)
    paired_differences: dict[tuple[int, float], list[tuple[int, float]]] = {key: [] for key in returns}
    for day, idx in day_rows:
        for key, values in returns.items():
            observed = values[day, idx]
            selected_returns[key].extend(observed[np.isfinite(observed)].tolist())
            miss = (hits[day, idx] == 0) & np.isfinite(observed)
            miss_returns[key].extend(observed[miss].tolist())
            benchmark = None if paired_benchmarks is None else paired_benchmarks.get(key)
            if benchmark is not None and np.isfinite(benchmark[day]) and np.isfinite(observed).any():
                paired_differences[key].append((day, float(np.nanmean(observed) - benchmark[day])))
    output = {"days_with_candidates": len(day_rows),
              "total_evaluation_days": len(candidates),
              "active_evaluation_days": int(np.count_nonzero(daily_candidate_counts)),
              "mean_daily_candidate_count": float(daily_candidate_counts.mean()) if len(daily_candidate_counts) else 0.0,
              "active_day_mean_candidate_count": (float(daily_candidate_counts[daily_candidate_counts > 0].mean())
                                                  if np.any(daily_candidate_counts > 0) else 0.0),
              "topk_selected": int(len(selected_hits)),
              "topk_hits": int(sum(selected_hits)),
              "topk_precision": precision,
              "same_day_candidate_precision": random_precision,
              "topk_lift": (precision / random_precision
                            if precision is not None and random_precision else None)}
    for horizon in horizons:
        for cost in costs:
            values = selected_returns.get((horizon, cost), [])
            output[f"H{horizon}_NET_{int(cost*10000)}BP_MEAN"] = _mean(values)
            output[f"H{horizon}_NET_{int(cost*10000)}BP_MEDIAN"] = _quantile(values, .5)
            output[f"H{horizon}_NET_{int(cost*10000)}BP_P5"] = _quantile(values, .05)
            key = (horizon, cost)
            diffs = paired_differences.get(key, [])
            difference_values = np.asarray([value for _, value in diffs])
            output[f"H{horizon}_NET_{int(cost*10000)}BP_EXCESS_VS_EW"] = _mean(difference_values.tolist())
            output[f"H{horizon}_NET_{int(cost*10000)}BP_PAIRED_P"] = paired_pvalue(
                difference_values, slots=np.asarray([day for day, _ in diffs])
            )
            misses = miss_returns.get((horizon, cost), [])
            output[f"H{horizon}_NET_{int(cost*10000)}BP_MISS_MEAN"] = _mean(misses)
            output[f"H{horizon}_NET_{int(cost*10000)}BP_MISS_P5"] = _quantile(misses, .05)
    return output


def scorecard(groups: Mapping[str, np.ndarray], scores: np.ndarray, codes: np.ndarray,
              regimes: np.ndarray, buyable_h3_hit: np.ndarray,
              returns: Mapping[tuple[int, float], np.ndarray], *, k_values=(5, 10),
              random_pool: np.ndarray | None = None,
              paired_benchmarks: Mapping[tuple[int, float], np.ndarray] | None = None) -> list[dict]:
    """Report each candidate structure by caller-supplied split and regime."""
    state = np.asarray(regimes).astype(str)
    rank = _as_2d(scores, "scores")
    hits = _as_2d(buyable_h3_hit, "buyable_h3_hit")
    result = []
    for group_name, candidate in groups.items():
        mask = np.asarray(candidate, dtype=bool)
        for regime_name, condition in (("ALL", np.ones(len(state), bool)),
                                       ("R1", state == "R1"),
                                       ("NORMAL_R2_R5", np.isin(state, ("R2", "R3", "R4", "R5")))):
            if not condition.any():
                continue
            scoped_returns = {key: _as_2d(value, "returns")[condition] for key, value in returns.items()}
            scoped_pool = None if random_pool is None else np.asarray(random_pool, bool)[condition]
            scoped_benchmarks = (None if paired_benchmarks is None else
                                 {key: np.asarray(value, float)[condition]
                                  for key, value in paired_benchmarks.items()})
            for k in k_values:
                row = topk_metrics(mask[condition], rank[condition], codes, hits[condition],
                                   scoped_returns, k=k, random_pool=scoped_pool,
                                   paired_benchmarks=scoped_benchmarks)
                row.update(group=group_name, regime=regime_name, top_k=k)
                result.append(row)
    return result


def decile_scorecard(decile_id: np.ndarray, hit: np.ndarray,
                     returns: Mapping[tuple[int, float], np.ndarray],
                     regimes: np.ndarray, *, split: str,
                     paired_benchmarks: Mapping[tuple[int, float], np.ndarray] | None = None) -> list[dict]:
    """Pool daily within-date decile results without ranking future outcomes."""
    bins = np.asarray(decile_id, dtype=int)
    hits = _as_2d(hit, "hit")
    states = np.asarray(regimes).astype(str)
    if bins.shape != hits.shape or len(states) != len(bins):
        raise ValueError("DECILE_SCORECARD_SHAPE_MISMATCH")
    output = []
    for regime_name, dates in (("ALL", np.ones(len(states), bool)),
                               ("R1", states == "R1"),
                               ("NORMAL_R2_R5", np.isin(states, ("R2", "R3", "R4", "R5")))):
        if not dates.any():
            continue
        for decile in range(10):
            base = dates[:, None] & (bins == decile)
            observed_hit = base & np.isfinite(hits)
            observations = int(observed_hit.sum())
            candidates = int(base.sum())
            date_hit_rate = []
            date_support = []
            for day in np.flatnonzero(dates):
                selected_day = observed_hit[day]
                selected_n = int(selected_day.sum())
                universe_day = (bins[day] >= 0) & np.isfinite(hits[day])
                if selected_n and universe_day.any():
                    date_hit_rate.append(float(np.mean(hits[day, universe_day])) * selected_n)
                    date_support.append(selected_n)
            baseline_rate = (sum(date_hit_rate) / sum(date_support)) if date_support else None
            if not base.any():
                output.append({"split": split, "regime": regime_name, "decile": decile + 1,
                               "candidate_stock_days": 0, "observations": 0, "hits": 0,
                               "hit_rate": None, "matched_baseline_hit_rate": None, "lift": None})
                continue
            hit_count = int(np.nansum(np.where(observed_hit, hits, np.nan)))
            row = {"split": split, "regime": regime_name, "decile": decile + 1,
                   "candidate_stock_days": candidates, "observations": observations,
                   "hit_unknown_stock_days": candidates - observations, "hits": hit_count,
                   "hit_rate": hit_count / observations if observations else None,
                   "matched_baseline_hit_rate": baseline_rate,
                   "lift": ((hit_count / observations) / baseline_rate
                            if observations and baseline_rate else None)}
            for (horizon, cost), matrix in returns.items():
                values = _as_2d(matrix, "returns")
                scope = base & np.isfinite(values)
                finite = values[scope]
                suffix = f"H{horizon}_{int(cost * 10000)}BP"
                row[f"{suffix}_N"] = len(finite)
                row[f"{suffix}_MEAN"] = float(finite.mean()) if len(finite) else None
                row[f"{suffix}_MEDIAN"] = float(np.median(finite)) if len(finite) else None
                row[f"{suffix}_P5"] = float(np.quantile(finite, .05)) if len(finite) else None
                benchmark = None if paired_benchmarks is None else paired_benchmarks.get((horizon, cost))
                differences = []
                if benchmark is not None:
                    for day in np.flatnonzero(dates):
                        day_selected = base[day] & np.isfinite(values[day])
                        if day_selected.any() and np.isfinite(benchmark[day]):
                            differences.append((day, float(values[day, day_selected].mean() - benchmark[day])))
                diff_values = np.asarray([value for _, value in differences])
                row[f"{suffix}_EXCESS_VS_EW"] = _mean(diff_values.tolist())
                row[f"{suffix}_PAIRED_P_HAC20"] = paired_pvalue(
                    diff_values, slots=np.asarray([day for day, _ in differences])
                )
            output.append(row)
    return output


def paired_selection_rows(left_mask: np.ndarray, right_mask: np.ndarray,
                          left_score: np.ndarray, right_score: np.ndarray,
                          codes: np.ndarray, hit: np.ndarray,
                          returns: Mapping[tuple[int, float], np.ndarray], *, k: int = 5) -> list[dict]:
    """Date-aligned Jaccard, exclusive winner counts and mean-return deltas."""
    left_mask = np.asarray(left_mask, dtype=bool)
    right_mask = np.asarray(right_mask, dtype=bool)
    hits = _as_2d(hit, "hit")
    output = []
    for day in range(len(hits)):
        left = top_codes(left_mask[day], left_score[day], codes, k)
        right = top_codes(right_mask[day], right_score[day], codes, k)
        left_set, right_set = set(left), set(right)
        union = left_set | right_set
        left_only = sorted(left_set - right_set)
        right_only = sorted(right_set - left_set)
        row = {"day_index": day, "left_selected": len(left), "right_selected": len(right),
               "intersection": len(left_set & right_set), "union": len(union),
               "jaccard": len(left_set & right_set) / len(union) if union else None,
               "left_only_hits": int(np.nansum(hits[day, left_only])) if left_only else 0,
               "right_only_hits": int(np.nansum(hits[day, right_only])) if right_only else 0}
        for (horizon, cost), matrix in returns.items():
            values = _as_2d(matrix, "returns")
            lret, rret = values[day, left], values[day, right]
            lret, rret = lret[np.isfinite(lret)], rret[np.isfinite(rret)]
            row[f"left_h{horizon}_{int(cost*10000)}bp"] = _mean(lret.tolist())
            row[f"right_h{horizon}_{int(cost*10000)}bp"] = _mean(rret.tolist())
            row[f"delta_h{horizon}_{int(cost*10000)}bp"] = (
                float(rret.mean() - lret.mean()) if len(lret) and len(rret) else None)
        output.append(row)
    return output
