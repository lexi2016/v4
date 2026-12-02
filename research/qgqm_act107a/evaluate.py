"""Evaluate frozen ACT-107A hypotheses with deterministic dependent-data checks."""
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

from .engine import Drift, SEED, averages, derangements, relative_drift, settle_profile, upper_shadow, wrong_identity

RESAMPLES = 1999
L2_TAG = "STATIC_V5_80_L2_PROXY_NON_PIT"


@dataclass
class Panel:
    date: str
    profile: object
    target: np.ndarray
    target_count: np.ndarray
    valid: np.ndarray
    state: np.ndarray
    wrong: np.ndarray
    losses: dict
    audit: dict


def periods(dates, months):
    """Produce adjacent complete-period pairs and keep the final right-censored anchor."""
    keys = [(int(day[:4]), (int(day[5:7]) - 1) // months) for day in dates]
    starts = [0] + [i for i in range(1, len(keys)) if keys[i] != keys[i - 1]]
    stops = starts[1:] + [len(keys)]
    for i, stop in enumerate(stops):
        day = stop - 1
        if keys[day][0] >= 2020:
            next_stop = stops[i + 1] if i + 1 < len(stops) else stop
            yield day, stop, next_stop


def scores(target, *predictions):
    return tuple(np.square(target - pred) for pred in predictions)


def quarterly(tape, values, profiles):
    rng = np.random.default_rng(SEED)
    panels = []
    for day, first, stop in periods(tape.dates, 3):
        p = profiles[day]
        target, counts = averages(values[first:stop], 42)
        loss_b, loss_p = scores(target, p.baseline, p.prediction)
        wrong_mean, loss_x = np.full_like(target, np.nan), np.full_like(target, np.nan)
        x_sum, x_count = None, int(np.isfinite(loss_p).sum())
        permutation_audit = []
        for name, members in p.groups.items():
            donors = derangements(len(members), rng)
            predictions = wrong_identity(p, members, donors)
            wrong_mean[members] = predictions.mean(axis=0)
            trials = np.square(predictions - target[members])
            valid = np.isfinite(target[members])
            loss_x[members[valid]] = trials[:, valid].mean(axis=0)
            add = trials[:, valid].sum(axis=1)
            x_sum = add if x_sum is None else x_sum + add
            permutation_audit.append((name, len(members), len(donors)))
        audit = {"anchor_profile_grouped": int(np.isfinite(p.prediction).sum()),
                 "right_censored": stop == first, "target_first": tape.dates[first] if stop > first else None,
                 "target_last": tape.dates[stop - 1] if stop > first else None,
                 "fallback": p.group_audit, "permutation_groups": permutation_audit,
                 "identity_control_repeat_losses": (x_sum / x_count).tolist() if x_count else None}
        panels.append(Panel(tape.dates[day], p, target, counts, np.isfinite(loss_p),
                            np.full(len(target), "NOT_APPLICABLE"), wrong_mean,
                            {"B": loss_b, "P": loss_p, "X": loss_x}, audit))
    return panels


def monthly(tape, values, profiles):
    drift = Drift(len(tape.ids), np.random.default_rng(SEED))
    panels = []
    for month, (day, first, stop) in enumerate(periods(tape.dates, 1)):
        p = profiles[day]
        distance = relative_drift(values, day, p)
        alerts, recovery, shadows = drift.update(month, distance, p.groups)
        target, counts = averages(values[first:stop], 15)
        guarded = np.where(drift.active, p.baseline, p.prediction)
        random_policy = np.where(shadows, p.baseline, p.prediction)
        missing_pair = drift.active & (drift.shadow < 0)
        random_policy[missing_pair] = np.nan
        a, g, r, pooled = scores(target, p.prediction, guarded, random_policy, p.baseline)
        state = np.full(len(target), "UNKNOWN", dtype="<U40")
        state[np.isfinite(distance)] = "NORMAL"
        state[drift.active] = "DRIFT_SUSPECT"
        state[drift.active & ~np.isfinite(distance)] = "DRIFT_SUSPECT_DISTANCE_UNKNOWN"
        state[recovery] = "RECOVERED"
        matched = [[tape.ids[i], tape.ids[drift.shadow[i]], str(p.group[i])]
                   for i in np.flatnonzero(alerts & ~missing_pair)]
        audit = {
            "anchor_profile_grouped": int(np.isfinite(p.prediction).sum()),
            "target_first": tape.dates[first] if stop > first else None,
            "target_last": tape.dates[stop - 1] if stop > first else None,
            "right_censored": first == stop, "fallback": p.group_audit,
            "alert_starts": int(alerts.sum()), "recovered": int(recovery.sum()),
            "active_alerts": int(drift.active.sum()), "assessable_distances": int(np.isfinite(distance).sum()),
            "active_unknown_distance": int((drift.active & ~np.isfinite(distance)).sum()),
            "active_assessable_distance": int((drift.active & np.isfinite(distance)).sum()),
            "shadow_active": int(shadows.sum()), "onset_matched": len(matched),
            "scored_shadow_active": int((shadows & np.isfinite(r)).sum()),
            "scored_active_on_common_random_panel": int((drift.active & np.isfinite(r)).sum()),
            "shadow_current_profile_unavailable": int((shadows & ~np.isfinite(p.prediction)).sum()),
            "shadow_next_target_unavailable": int((shadows & ~np.isfinite(target)).sum()),
            "onset_unmatched": int((alerts & missing_pair).sum()), "onset_pairs": matched,
            "onset_unmatched_ids": [tape.ids[i] for i in np.flatnonzero(alerts & missing_pair)],
            "scoreable_unmatched": int((missing_pair & np.isfinite(a)).sum()),
            "scoreable_random_common": int((np.isfinite(r) & np.isfinite(g)).sum()),
            "evaluated_active": int((drift.active & np.isfinite(a)).sum()),
            "evaluated_while_normal": int((~drift.active & np.isfinite(a)).sum()),
            "mean_always_loss_while_normal": mean(a[~drift.active]),
        }
        panels.append(Panel(tape.dates[day], p, target, counts, np.isfinite(a), state,
                            np.full(len(target), np.nan), {"A": a, "G": g, "R": r, "pooled": pooled}, audit))
    active = [(int(i), int(drift.onset[i]), None, int(drift.shadow[i])) for i in np.flatnonzero(drift.active)]
    episodes = [{"stock_id": tape.ids[i], "start": panels[start].date,
                 "recovered": panels[end].date if end is not None else None,
                 "duration_checks": end - start if end is not None else len(panels) - start,
                 "shadow_id": tape.ids[shadow] if shadow >= 0 else None}
                for i, start, end, shadow in drift.episodes + active]
    return panels, episodes


def mean(values):
    clean = np.asarray(values)[np.isfinite(values)]
    return float(clean.mean()) if len(clean) else None


def interval(values):
    valid = np.asarray(values)[np.isfinite(values)]
    return [float(v) for v in np.percentile(valid, [2.5, 97.5])] if len(valid) else None


def row_means(matrix):
    return averages(matrix.T, 1)[0]


def time_bootstrap(period_means, width):
    n = len(period_means)
    starts = np.array([i for i in range(n - width + 1) if np.isfinite(period_means[i:i + width]).all()])
    complete = int(np.isfinite(period_means).sum())
    if len(starts) < 2 or complete < 2 * width:
        return None, len(starts)
    rng = np.random.default_rng(SEED)
    sample = rng.choice(starts, size=(RESAMPLES, (complete + width - 1) // width))
    indices = (sample[:, :, None] + np.arange(width)).reshape(RESAMPLES, -1)[:, :complete]
    return interval(period_means[indices].mean(axis=1)), len(starts)


def cluster_bootstrap(matrix):
    supported = np.isfinite(matrix).any(axis=0)
    matrix = matrix[:, supported]
    if matrix.shape[1] < 2:
        return None
    finite = np.isfinite(matrix)
    values = np.where(finite, matrix, 0)
    n = matrix.shape[1]
    rng = np.random.default_rng(SEED)
    samples = []
    for first in range(0, RESAMPLES, 128):
        draws = min(128, RESAMPLES - first)
        counts = rng.multinomial(n, np.full(n, 1 / n), size=draws).astype(float)
        support = counts @ finite.T
        numer = counts @ values.T
        by_period = np.divide(numer, support, out=np.full_like(numer, np.nan), where=support > 0)
        samples.extend(row_means(by_period))
    return interval(samples)


def contrast(matrix, width):
    by_period = row_means(matrix)
    point = mean(by_period)
    ci, starts = time_bootstrap(by_period, width)
    finite = np.isfinite(matrix)
    n = finite.sum(axis=1)
    z = np.where(finite, matrix, 0)
    sums = z.sum(axis=1)
    support = n[:, None] - finite
    without_stock = np.divide(sums[:, None] - z, support,
                              out=np.full_like(matrix, np.nan), where=support > 0)
    individual = averages(without_stock, 1)[0]
    clean = by_period[np.isfinite(by_period)]
    without_period = (clean.sum() - clean) / (len(clean) - 1) if len(clean) >= 2 else []
    effects = finite & (z != 0)
    return {"estimate": point, "ci95": ci, "stock_cluster_ci95": cluster_bootstrap(matrix),
            "movable_blocks": starts, "evaluated_periods": len(clean), "scored_stock_periods": int(finite.sum()),
            "changed_periods": int(effects.any(axis=1).sum()),
            "changed_stocks": int(effects.any(axis=0).sum()),
            "leave_one_period_min": float(np.min(without_period)) if len(without_period) else None,
            "leave_one_stock_min": float(np.nanmin(individual)) if np.isfinite(individual).any() else None}


def verdict(contrasts):
    ranges = [c["ci95"] for c in contrasts]
    if any(ci is not None and ci[1] <= 0 for ci in ranges):
        return "REJECTED", "至少一个主置信区间上界小于或等于零"
    if any(ci is None or ci[0] <= 0 for ci in ranges):
        return "INCONCLUSIVE", "时间依赖区间跨零或评价块不足"
    for c in contrasts:
        clustered = c["stock_cluster_ci95"]
        bounds = (c["leave_one_period_min"], c["leave_one_stock_min"])
        if clustered is None or clustered[0] < 0 or any(value is None or value <= 0 for value in bounds):
            return "INCONCLUSIVE", "同股聚类或剔除单期、单股敏感性未达到支持要求"
    return "SUPPORT_RESEARCH_ONLY", "两项主区间下界均大于零且依赖性核查一致"


def assess(panels, comparisons, width):
    scoring = [panel for panel in panels if not panel.audit["right_censored"]]
    matrices = {k: np.stack([p.losses[k] for p in scoring]) for k in panels[0].losses}
    contrasts = {key: contrast(matrices[a] - matrices[b], width) for key, (a, b) in comparisons.items()}
    decision, reason = verdict(tuple(contrasts.values()))
    details = []
    for p in panels:
        detail = {"anchor_date": p.date, "scored_stocks": int(p.valid.sum()),
                  "target_supported": int(np.isfinite(p.target).sum()), "loss": {k: mean(v) for k, v in p.losses.items()},
                  "contrasts": {name: mean(p.losses[a] - p.losses[b]) for name, (a, b) in comparisons.items()},
                  "fallback_stock_counts": dict(Counter(map(str, p.profile.fallback))), **p.audit}
        details.append(detail)
    return {
        "verdict": decision, "verdict_basis": reason,
        "loss_equal_weight_period_then_stock": {k: mean(row_means(v)) for k, v in matrices.items()},
        "contrasts": contrasts, "details": details,
        "bootstrap": {"seed": SEED, "replicates": RESAMPLES, "block_length": width, "method": "non-circular moving blocks",
                      "stock_sensitivity": "draw stocks with replacement together with their full time series"}
    }


def drift_audit(panels, episodes):
    scoreable = [p for p in panels if not p.audit["right_censored"]]
    exposure = sum(p.audit["evaluated_active"] for p in scoreable)
    stock_periods = sum(int(p.valid.sum()) for p in scoreable)
    recovered = Counter(str(ep["duration_checks"]) for ep in episodes if ep["recovered"])
    censored = Counter(str(ep["duration_checks"]) for ep in episodes if ep["recovered"] is None)
    assessable = sum(p.audit["assessable_distances"] for p in panels)
    active_assessable = sum(p.audit["active_assessable_distance"] for p in panels)
    normal_loss = [p.audit["mean_always_loss_while_normal"] for p in scoreable]
    return {"alert_ratio": active_assessable / assessable if assessable else None,
            "active_assessable_stock_checks": active_assessable, "assessable_stock_checks": assessable,
            "evaluated_alert_ratio": exposure / stock_periods if stock_periods else None,
            "evaluated_stock_months": stock_periods, "evaluated_alert_stock_months": exposure,
            "matched_alert_onsets": sum(p.audit["onset_matched"] for p in panels),
            "unmatched_alert_onsets": sum(p.audit["onset_unmatched"] for p in panels),
            "scoreable_unmatched_stock_months": sum(p.audit["scoreable_unmatched"] for p in scoreable),
            "normal_periods_always_prediction_mse": mean([x for x in normal_loss if x is not None]),
            "scored_random_shadow_exposure": sum(p.audit["scored_shadow_active"] for p in scoreable),
            "scored_real_guard_exposure_on_random_common_panel": sum(
                p.audit["scored_active_on_common_random_panel"] for p in scoreable),
            "shadow_current_profile_unavailable": sum(p.audit["shadow_current_profile_unavailable"] for p in scoreable),
            "shadow_next_target_unavailable": sum(p.audit["shadow_next_target_unavailable"] for p in scoreable),
            "true_false_alarm_rate": "UNKNOWN_NO_LABELED_DRIFT_TRUTH",
            "exp2_opportunity_cost": "NOT_RUN_OUTSIDE_ACT107A_SCOPE",
            "disable_duration_recovered_checks": dict(recovered), "disable_duration_censored_checks": dict(censored),
            "recovery_lag_monthly_checks": dict(recovered), "episodes": episodes}


def industry_sensitivity(labels, panels, comparisons):
    industries = defaultdict(list)
    for i, label in enumerate(labels):
        if label is not None:
            industries[label].append(i)
    output = {}
    for name, members in sorted(industries.items()):
        output[name] = {
            key: {"evaluation_stock_periods": int(np.isfinite(delta).sum()),
                  "evaluation_periods": int(np.isfinite(row_means(delta)).sum()),
                  "estimate": mean(row_means(delta))}
            for key, (left, right) in comparisons.items()
            for delta in [np.stack([p.losses[left][members] - p.losses[right][members] for p in panels])]
        }
    return {"tag": L2_TAG, "method": "slice predictions already locked in the price-volume ledger; period-equal losses",
            "mapped": sum(map(len, industries.values())), "unknown": sum(label is None for label in labels),
            "L2": output}


EXP1 = {"Delta_L1": ("B", "P"), "Delta_L_XP": ("X", "P")}
EXP3 = {"Delta_L3": ("A", "G"), "Delta_L_RG": ("R", "G")}


def evaluate(tape):
    u = upper_shadow(tape)
    amp = np.full_like(tape.close, np.nan)
    prior = tape.close[:-1]
    amp[1:] = np.divide(tape.high[1:] - tape.low[1:], prior,
                        out=amp[1:], where=np.isfinite(prior) & (prior > 0))
    profiles = {day: settle_profile(tape, u, amp, day) for day, _, _ in periods(tape.dates, 1)}
    exp1 = quarterly(tape, u, profiles)
    exp3, episodes = monthly(tape, u, profiles)
    stats1 = assess(exp1, EXP1, 2)
    stats3 = assess(exp3, EXP3, 3)
    stats3.update(drift_audit(exp3, episodes))
    if (not stats3["evaluated_alert_stock_months"] or not stats3["scored_random_shadow_exposure"]
            or not stats3["contrasts"]["Delta_L_RG"]["changed_periods"]):
        stats3["verdict"], stats3["verdict_basis"] = "INCONCLUSIVE", "没有可评分的报警配对差异"
    if stats3["verdict"] == "SUPPORT_RESEARCH_ONLY" and (
            stats3["scoreable_unmatched_stock_months"] or stats1["verdict"] != "SUPPORT_RESEARCH_ONLY"):
        stats3["descriptive_verdict"] = stats3["verdict"]
        stats3["verdict"], stats3["verdict_basis"] = (
            "INCONCLUSIVE", "固定检验顺序或随机配对缺证仅支持工程描述")
    return exp1, exp3, stats1, stats3, {
        "tag": L2_TAG, "EXP1": industry_sensitivity(tape.l2, exp1, EXP1),
        "EXP3": industry_sensitivity(tape.l2, exp3, EXP3),
    }
