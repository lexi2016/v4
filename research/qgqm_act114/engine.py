"""ACT-114 frozen daily asymmetry scores and matched identity tests."""
from collections import Counter
from dataclasses import dataclass
from itertools import product

import numpy as np
from scipy.stats import rankdata

from research.qgqm_act107a.engine import DERANGEMENTS, risk_groups
from research.qgqm_act107a.evaluate import contrast, mean, periods, row_means
from research.qgqm_act110b.engine import FIRST_EVAL, buckets, deranged, ranks
from research.qgqm_act110b.evaluation import rng, stock_intervals, time_intervals
from research.qgqm_act111.engine import orthogonal, profile as prior_profile, regimes_at
from research.qgqm_act111.evaluation import (
    Outcomes, empirical_forecasts, moments, placebo_scores, pooled_eb, scalar_contrast, spearman_batched,
)
from research.qgqm_act112.engine import month_calendar, pre_fallback_levels
from research.qgqm_act113.engine import EVENTS, annual_means, build_pullbacks, check_cooldowns, groups_by_symbol

TRAITS = ("D3_VOL_ASYM_ORTHO", "D8_RET_ASYM_ORTHO")
D2A = "D2A_ORTHO"
STRATA = ("FULL", "LOW_AMOUNT", "LOW_AMOUNT_HIGH_AMPLITUDE")
LAYOUT = (("FULL", 5), ("FULL", 10), ("LOW_AMOUNT", 5), ("LOW_AMOUNT_HIGH_AMPLITUDE", 5))
COST = .004


def prefix(rows):
    return np.cumsum(np.pad(rows, ((1, 0), (0, 0))), axis=0)


@dataclass
class Observations:
    valid: np.ndarray
    up: np.ndarray
    down: np.ndarray
    directional_sums: tuple

    @classmethod
    def build(cls, close, volume, trusted):
        cumulative_market = trusted & np.isfinite(close) & (close > 0)
        valid = np.zeros_like(trusted)
        valid[1:] = (cumulative_market[1:] & cumulative_market[:-1] & np.isfinite(volume[1:]) & (volume[1:] > 0))
        ret = np.zeros_like(close)
        np.divide(close[1:], close[:-1], out=ret[1:], where=valid[1:])
        ret[1:] -= 1
        up = valid & (ret > 0)
        down = valid & (ret < 0)
        directional_sums = tuple(prefix(np.where(mask, value, 0.)) for value, mask in (
            (volume, up), (volume, down), (ret, up), (-ret, down),
        ))
        return cls(*(prefix(x.astype(np.int32)) for x in (valid, up, down)), directional_sums)

    def values(self, first, stop, minimum_total, minimum_per_side):
        valid, up, down = (a[stop] - a[first] for a in (self.valid, self.up, self.down))
        total = tuple(x[stop] - x[first] for x in self.directional_sums)
        mask = (valid >= minimum_total) & (up >= minimum_per_side) & (down >= minimum_per_side)
        output = np.full((2, len(valid)), np.nan)
        for index, (up_sum, down_sum) in enumerate((total[:2], total[2:])):
            ready = mask & (up_sum > 0) & (down_sum > 0)
            output[index, ready] = np.log((up_sum[ready] / up[ready]) / (down_sum[ready] / down[ready]))
        return output, (valid, up, down)


@dataclass
class Profiles:
    scores: np.ndarray
    baseline: np.ndarray
    groups: dict
    eligible: np.ndarray
    support_counts: dict
    max_corr: float
    constant_groups: int


def project(tape, market, observations, day):
    raw, (valid, up, down) = observations.values(day - 271, day - 19, 168, 40)
    pret = np.full(raw.shape[1], np.nan)
    start, end = tape.close[day - 272], tape.close[day - 20]
    known = market.trusted[day - 272] & market.trusted[day - 20]
    np.divide(end, start, out=pret, where=known)
    pret -= 1
    supported = np.isfinite(raw).all(axis=0)
    qualified = supported & np.isfinite(pret)
    regime = regimes_at(market.regime_masks, tape.dates[day])
    _, _, actual_groups, _ = risk_groups(market.ids, regime, market.amp[day], market.amount[day], qualified)
    scores, baselines = np.full_like(raw, np.nan), np.full_like(raw, np.nan)
    eligible = np.zeros(raw.shape[1], dtype=bool)
    max_corr, constant = 0., 0
    for members in actual_groups.values():
        if len(members) < 21:
            raise ValueError("ACT114 risk group below frozen support")
        eligible[members] = True
        baseline = (raw[:, members].sum(axis=1, keepdims=True) - raw[:, members]) / (len(members) - 1)
        baselines[:, members] = baseline
        for i in range(len(TRAITS)):
            scores[i, members], corr, varying = orthogonal(raw[i, members] - baseline[i], pret[members])
            constant += not varying
            max_corr = max(max_corr, corr)
    if max_corr >= 1e-10:
        raise ValueError("ACT114 PRET orthogonality violation")
    return Profiles(scores, baselines, actual_groups, eligible,
                    {"valid_days_below_168": int((valid < 168).sum()),
                     "up_below_40": int((up < 40).sum()), "down_below_40": int((down < 40).sum()),
                     "raw_supported": int(supported.sum()), "pret_supported": int(qualified.sum()),
                     "risk_supported": int(eligible.sum())}, max_corr, constant)


def stage1(tape, market, data, progress):
    pairs = [(day, first, stop) for day, first, stop in periods(tape.dates, 3) if stop > first]
    if len(pairs) != 15 or tape.dates[pairs[0][1]] != "2020-04-01" or tape.dates[pairs[-1][2] - 1] != "2023-12-29":
        raise ValueError("ACT114 target-quarter boundaries drift")
    histories = [[], []]
    rows = [[], []]
    losses = [{arm: [] for arm in ("B", "P", "X")} for _ in TRAITS]
    random = rng()
    for day, start, stop in pairs:
        stat = project(tape, market, data, day)
        target, (_, up, down) = data.values(start, stop, 0, 10)
        members = np.flatnonzero(stat.eligible & np.isfinite(target).all(axis=0))
        if len(members) < 2:
            raise ValueError("ACT114 quarter lacks analyzable matched support")
        wrong, groups, mappings = placebo_scores(stat.scores, stat.groups.values(), members, random)
        for i in range(len(TRAITS)):
            truth, signal, baseline = target[i, members], stat.scores[i, members], stat.baseline[i, members]
            ic = float(spearman_batched(signal, truth))
            placebo_ic = spearman_batched(wrong[i], truth)
            if not np.isfinite(ic) or not np.isfinite(placebo_ic).all():
                raise ValueError("ACT114 undefined matched rank IC")
            history = histories[i]
            latest = rows[i][-1]["target_last"] if history else None
            if latest is not None and (latest > tape.dates[day] or latest >= tape.dates[start]):
                raise ValueError("ACT114 EB future-quarter contamination")
            weight, weight_mode = pooled_eb(history)
            own, misplaced = empirical_forecasts(baseline, signal, wrong[i], weight)
            current = {"B": np.square(baseline - truth), "P": np.square(own - truth),
                       "X": np.square(misplaced - truth).mean(axis=0)}
            for arm, residual in current.items():
                full = np.full(len(tape.ids), np.nan)
                full[members] = residual
                losses[i][arm].append(full)
            rows[i].append({"anchor": tape.dates[day], "target_first": tape.dates[start], "target_last": tape.dates[stop - 1],
                            "stocks": len(members), "support": stat.support_counts, "target_up_days": int(up[members].sum()),
                            "target_down_days": int(down[members].sum()), "deranged_groups": groups,
                            "deranged_mappings": mappings, "max_orthogonality": stat.max_corr, "ic": ic,
                            "ic_x": float(placebo_ic.mean()), "eb_weight": weight, "eb_mode": weight_mode,
                            "eb_history_quarters": len(history), "eb_latest_mature": latest,
                            "loss": {arm: float(a.mean()) for arm, a in current.items()}})
            history.append(moments(signal, truth - baseline))
    result = {}
    for key, quarters, values in zip(TRAITS, rows, losses, strict=True):
        ic = np.array([row["ic"] for row in quarters])
        x = np.array([row["ic_x"] for row in quarters])
        matrix = {arm: np.stack(a) for arm, a in values.items()}
        effects = {f"{arm}_minus_P": contrast(matrix[arm] - matrix["P"], 2) for arm in ("B", "X")}
        result[key] = {"ic": scalar_contrast(ic), "positive_quarters": int((ic > 0).sum()),
                       "ic_x_mean": float(x.mean()), "ic_excess_x": scalar_contrast(ic - x),
                       "eb_effects": effects, "loss": {arm: mean(row_means(a)) for arm, a in matrix.items()},
                       "quarters": quarters}
        progress(f"STAGE1_{key}=15")
    return result


def within_events(members, group_ids, support_count):
    """Take non-singleton recipients within inherited signal-time risk cohorts."""
    local = group_ids[members]
    counts = np.bincount(local, minlength=support_count)
    keep = counts[local] >= 2
    chosen = members[keep]
    labels = local[keep]
    groups = tuple(np.flatnonzero(labels == label) for label in np.flatnonzero(counts >= 2))
    return chosen, groups


def allocations(values, members, groups, random):
    fake = np.empty((len(values), DERANGEMENTS, len(members)))
    for group in groups:
        perm = deranged(len(group), random)
        if (perm == np.arange(len(group))).any():
            raise ValueError("ACT114 fixed-point donor")
        fake[:, :, group] = values[:, group[perm]]
    real, wrong = ranks(values, members), ranks(fake, members)
    return [(buckets(p), buckets(x)) for p, x in zip(real, wrong, strict=True)]


def add_outcomes(tape, market, day, horizon, members, ranked, cells):
    if not len(members):
        return None
    filled = market.filled[day, members]
    for cell in cells:
        cell.coverage["planned_matched_stock_dates"] += len(members)
        cell.coverage["proxy_zero_stock_dates"] += int((~filled).sum())
        cell.coverage["missing_open_proxy_stock_dates"] += int(market.missing_open[day, members].sum())
    if day + horizon >= len(tape.dates):
        for cell in cells:
            cell.coverage["right_censored_stock_dates"] += len(members)
        return None
    if ranked is None:
        for cell in cells:
            cell.coverage["fewer_than_five_stock_dates"] += len(members)
        return None
    unknown = filled & ~market.trusted[day + horizon, members]
    if unknown.any():
        for cell in cells:
            cell.coverage["unknown_exit_dropped_dates"] += 1
            cell.coverage["unknown_exit_stock_dates"] += int(unknown.sum())
        return None
    returns = np.zeros(len(members))
    names = members[filled]
    returns[filled] = tape.close[day + horizon, names] / market.opening[day, names] - 1 - COST
    for cell, (own, wrong) in zip(cells, ranked, strict=True):
        cell.add(day, members, returns, own, wrong)
    return returns


def annual(cell, dates):
    delta = np.asarray(cell.spreads) - np.asarray(cell.shuffled)
    return annual_means(cell.days, delta, dates)


def finish(tape, cell, month_index, months):
    stock = stock_intervals(cell.stock, cell.eligible, len(cell.days))
    out = cell.finish(month_index, months, stock)
    out["annual_P_minus_X"] = annual(cell, tape.dates)
    out["positive_years"] = sum(row["mean"] is not None and row["mean"] > 0 for row in out["annual_P_minus_X"].values())
    return out


def group_keys(primary, secondary, size):
    a = groups_by_symbol(primary, size)
    b = groups_by_symbol(secondary, size)
    n = len(secondary) + 1
    return a * n + b, (len(primary) + 1) * n


def cross_correlation(scores):
    support = np.isfinite(scores).all(axis=0)
    selected = scores[:, support]
    if int(support.sum()) < 2:
        return int(support.sum()), None
    order = rankdata(selected, axis=1)
    order -= order.mean(axis=1, keepdims=True)
    norm = np.linalg.norm(order, axis=1)
    if np.any(norm == 0):
        return int(support.sum()), None
    normalized = order / norm[:, None]
    return int(support.sum()), np.clip(normalized @ normalized.T, -1, 1)


def inherited_levels(tape, market, day, old, members):
    qualified = np.isfinite(old.scores[0, members])
    amount = np.zeros(len(members), dtype=np.int8)
    amp = np.zeros_like(amount)
    if qualified.any():
        amount[qualified], amp[qualified] = pre_fallback_levels(tape, market, day, old, members[qualified])
    return amount, amp


def stage2(tape, market, data, plans, progress):
    start = tape.dates.index(FIRST_EVAL)
    month_index, months = month_calendar(tape.dates)
    cells = {(trait, event, scope, h): Outcomes(len(tape.ids))
             for trait, event, (scope, h) in product(TRAITS, EVENTS, LAYOUT)}
    skipped, audit, correlation = Counter(), Counter(), []
    random = rng()
    for day in range(start, len(tape.dates)):
        if (day - start + 1) % 150 == 0:
            progress(f"STAGE2_SESSION={day - start + 1}")
        new = project(tape, market, data, day)
        old = prior_profile(tape, market, day)
        n, matrix = cross_correlation(np.vstack((new.scores, old.scores[1])))
        correlation.append({"date": tape.dates[day], "stocks": n, "matrix": None if matrix is None else matrix.tolist()})
        audit["constant_group_projections"] += new.constant_groups
        audit["max_abs_group_pret_corr"] = max(audit["max_abs_group_pret_corr"], new.max_corr)
        audit["authorised_profile_stock_days"] += int(new.eligible.sum())
        if not any(plan[day].any() for plan in plans.values()):
            continue
        entry = market.filled[day] | market.missing_open[day] | market.at_limit[day]
        group_ids = groups_by_symbol(new.groups, len(tape.ids))
        for event in EVENTS:
            event_members = np.flatnonzero(plans[event][day] & new.eligible & entry)
            if not len(event_members):
                continue
            amount, amp = inherited_levels(tape, market, day, old, event_members)
            for scope, mask in zip(STRATA, (np.ones(len(amount), bool), amount == 1, (amount == 1) & (amp == 3)), strict=True):
                planned = event_members[mask]
                members, cohorts = within_events(planned, group_ids, len(new.groups))
                skipped[f"{event}/{scope}"] += len(planned) - len(members)
                ranked = None
                if len(members) >= 5:
                    ranked = allocations(new.scores[:, members], members, cohorts, random)
                    audit["deranged_cohort_draws"] += len(cohorts) * DERANGEMENTS
                for h in (5, 10) if scope == "FULL" else (5,):
                    pair = [cells[trait, event, scope, h] for trait in TRAITS]
                    add_outcomes(tape, market, day, h, members, ranked, pair)
    view = {trait: {event: {} for event in EVENTS} for trait in TRAITS}
    for (trait, event, scope, h), cell in cells.items():
        view[trait][event].setdefault(scope, {})[f"T{h}"] = finish(tape, cell, month_index, months)
    valid = [row for row in correlation if row["matrix"] is not None]
    matrix_mean = np.mean([row["matrix"] for row in valid], axis=0).tolist() if valid else None
    return view, {"axes": (*TRAITS, D2A), "scored_days": len(valid), "stock_dates": sum(row["stocks"] for row in valid),
                  "mean_matrix": matrix_mean, "daily": correlation}, dict(audit), dict(skipped)


def positive_lower(interval):
    return interval is not None and interval[0] > 0


def decisions(identity, outcomes):
    result = {}
    for key in TRAITS:
        row = identity[key]
        stage_1 = (row["positive_quarters"] >= 12 and positive_lower(row["ic"]["ci95"])
                   and all(positive_lower(item["ci95"]) for item in row["eb_effects"].values()))
        stage2_pass = []
        for event in EVENTS:
            cell = outcomes[key][event]["FULL"]["T5"]
            effect = cell["contrasts"]["P_minus_X"]
            if (positive_lower(effect["ci95"]) and positive_lower(effect["stock_cluster_ci95"])
                    and cell["positive_years"] >= 3):
                stage2_pass.append(event)
        result[key] = {"stage1_pass": stage_1, "stage2_pass_events": stage2_pass,
                       "verdict": "SUPPORT_SECOND_DNA" if stage_1 and stage2_pass else "KILL_NO_OUTCOME"}
    return result


def zscore(x):
    scale = x.std()
    return (x - x.mean()) / scale if scale > 0 else np.zeros_like(x)


def combination(tape, market, data, plans, winners):
    if not winners:
        return {"status": "NOT_RUN", "reason": "No trait cleared both frozen gates."}
    start = tape.dates.index(FIRST_EVAL)
    month_index, months = month_calendar(tape.dates)
    random = rng()
    cells = {(name, scope): (Outcomes(len(tape.ids)), Outcomes(len(tape.ids))) for name, scope in product(winners, STRATA[:2])}
    for day in range(start, len(tape.dates)):
        if not plans["E_SURGE"][day].any():
            continue
        new, old = project(tape, market, data, day), prior_profile(tape, market, day)
        groups, count = group_keys(new.groups, old.groups, len(tape.ids))
        entry = market.filled[day] | market.missing_open[day] | market.at_limit[day]
        event = np.flatnonzero(plans["E_SURGE"][day] & new.eligible & np.isfinite(old.scores[1]) & entry)
        amount, _ = inherited_levels(tape, market, day, old, event)
        common = new.eligible & np.isfinite(old.scores[1])
        for name in winners:
            z_prior, z_new = np.full(len(tape.ids), np.nan), np.full(len(tape.ids), np.nan)
            z_prior[common] = zscore(old.scores[1, common])
            z_new[common] = zscore(new.scores[TRAITS.index(name), common])
            for scope, planned in (("FULL", event), ("LOW_AMOUNT", event[amount == 1])):
                members, peers = within_events(planned, groups, count)
                own = np.stack((z_prior, .5 * z_prior + .5 * z_new))[:, members]
                ranked = allocations(own, members, peers, random) if len(members) >= 5 else None
                add_outcomes(tape, market, day, 5, members, ranked, cells[name, scope])
    details = {}
    for (name, scope), (baseline, merged) in cells.items():
        base, combo = (finish(tape, cell, month_index, months) for cell in (baseline, merged))
        if baseline.days != merged.days:
            raise ValueError("ACT114 composite matched-day divergence")
        stock_vector = merged.stock[1] - baseline.stock[1]
        delta = (np.asarray(merged.spreads) - np.asarray(merged.shuffled)
                 - np.asarray(baseline.spreads) + np.asarray(baseline.shuffled))
        time = time_intervals(merged.days, delta[:, None], month_index, months)
        stock = stock_intervals(stock_vector[None, :], merged.eligible, len(merged.days))
        details.setdefault(name, {})[scope] = {"D2A": base, "COMPOSITE": combo, "delta_P_minus_X": mean(delta),
                                             "ci95": time[0] if time is not None else None,
                                             "stock_ci95": stock[0] if stock is not None else None}
    return {"status": "COMPLETE", "E_SURGE_T5": details}


def plan(tape, market):
    pullback, audit = build_pullbacks(tape, market)
    plans = {"E_SURGE": market.plans["E_SURGE"], "E_PULLBACK": pullback}
    return plans, {"E_SURGE": market.event_audit["E_SURGE"], "E_PULLBACK": audit}, check_cooldowns(plans)
