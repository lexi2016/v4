"""Outcome-independent cohorts and paired dependent-data inference for ACT-111."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import product

import numpy as np
from scipy.stats import rankdata

from research.qgqm_act107a.engine import DERANGEMENTS, averages
from research.qgqm_act107a.evaluate import contrast, interval, mean, periods, row_means, time_bootstrap
from research.qgqm_act110b.engine import EVENTS, FIRST_EVAL, buckets, deranged, ranks
from research.qgqm_act110b.evaluation import (STRATA, classify_stage1, rng, stats, stock_intervals, time_intervals)

from .engine import FEATURES, profile

HORIZONS = (5, 10)
COMPARISONS = ("Q5_minus_Q1", "P_minus_X")


def pooled_eb(history):
    """Equal-weight prior evaluated-quarter moments. The caller appends after scoring."""
    if not history:
        return .10, "FIRST_QUARTER_FROZEN"
    sx, sy, sxx, sxy = np.mean(history, axis=0)
    variance = sxx - sx ** 2
    if variance <= 0:
        return .10, "DEGENERATE_PRIOR_VARIANCE_FROZEN"
    return float(np.clip((sxy - sx * sy) / variance, .02, .50)), "PRIOR_QUARTERS_ONLY"


def moments(x, y):
    return float(x.mean()), float(y.mean()), float(np.square(x).mean()), float((x * y).mean())


def empirical_forecasts(baseline, identity, misplaced, weight):
    return baseline + weight * identity, baseline + weight * misplaced


def spearman_batched(points, target):
    y = rankdata(target)
    y -= y.mean()
    x = rankdata(points, axis=-1)
    x -= x.mean(axis=-1, keepdims=True)
    norm = np.linalg.norm(x, axis=-1) * np.linalg.norm(y)
    return np.divide(np.einsum("...j,j->...", x, y), norm,
                     out=np.full(norm.shape, np.nan), where=norm > 0)


def selected_groups(stat, feature_count):
    common = np.isfinite(stat.scores[:feature_count]).all(axis=0)
    # Keep original G and its already-calculated raw B. There is no data-driven rebinning.
    return tuple(group for members in stat.groups.values()
                 if len(group := members[common[members]]) >= 21)


def placebo_scores(scores, groups, recipients, random):
    lookup = np.full(scores.shape[1], -1, dtype=np.int32)
    lookup[recipients] = np.arange(len(recipients))
    fake = np.full((len(scores), DERANGEMENTS, len(recipients)), np.nan)
    used = mapped = 0
    for group in groups:
        indices = lookup[group]
        relevant = indices >= 0
        if relevant.any():
            permutations = deranged(len(group), random)
            chosen = group[permutations[:, relevant]]
            fake[:, :, indices[relevant]] = scores[:, chosen]
            used += 1
            mapped += DERANGEMENTS * len(group)
    if not np.isfinite(fake).all():
        raise ValueError("identity-mismatch mapping not fully assigned in pre-event cohorts")
    return fake, used, mapped


def scalar_contrast(values):
    ci, starts = time_bootstrap(np.asarray(values), 2)
    return {"estimate": mean(values), "ci95": ci, "movable_blocks": starts}


def evaluate_identity(tape, market, progress):
    pairs = [(day, start, stop) for day, start, stop in periods(tape.dates, 3) if stop > start]
    if len(pairs) != 15 or tape.dates[pairs[0][1]] != "2020-04-01" or tape.dates[pairs[-1][2] - 1] != "2023-12-29":
        raise ValueError("invalid frozen 15 quarterly targets")
    rows = {key: [] for key in FEATURES[:2]}
    matrices = {key: {arm: [] for arm in ("B", "P", "X")} for key in FEATURES[:2]}
    history = {key: [] for key in FEATURES[:2]}
    random = rng()
    for day, start, stop in pairs:
        stat = profile(tape, market, day)
        observed, counts = averages(market.intra[start:stop], 42)
        groups = selected_groups(stat, 2)
        supporters = np.sort(np.concatenate(groups)) if groups else np.array([], dtype=np.int32)
        selected = supporters[np.isfinite(observed[supporters])]
        if len(selected) < 2:
            raise ValueError("frozen identity quarter has no paired stock support")
        baseline, target = stat.baseline[selected], observed[selected]
        fake, group_count, mapped = placebo_scores(stat.scores[:2], groups, selected, random)
        for i, key in enumerate(FEATURES[:2]):
            residual = stat.scores[i, selected]
            ordered_ic = float(spearman_batched(residual, target))
            all_x = spearman_batched(fake[i], target)
            if not np.isfinite(ordered_ic) or not np.isfinite(all_x).all():
                raise ValueError("undefined Spearman within paired permutation set")
            weight, weight_mode = pooled_eb(history[key])
            own, wrong = empirical_forecasts(baseline, residual, fake[i], weight)
            losses = {"B": (baseline - target) ** 2, "P": (own - target) ** 2,
                      "X": np.square(wrong - target).mean(axis=0)}
            for arm, loss in losses.items():
                padded = np.full(len(tape.ids), np.nan)
                padded[selected] = loss
                matrices[key][arm].append(padded)
            rows[key].append({"anchor": tape.dates[day], "target_first": tape.dates[start],
                              "target_last": tape.dates[stop - 1], "stock_count": len(selected),
                              "target_observations": int(counts[selected].sum()),
                              "raw_profile_qualified": stat.raw_qualified,
                              "paired_pre_target_cohort_stocks": len(supporters),
                              "deranged_groups": group_count, "deranged_mappings": mapped,
                              "orthogonality_max_abs_r": stat.max_orthogonality,
                              "ic": ordered_ic, "ic_x": float(all_x.mean()), "ic_x_replicate_ci95": interval(all_x),
                              "weight": weight, "weight_mode": weight_mode, "weight_history_quarters": len(history[key]),
                              "weight_history_latest_maturity": rows[key][-1]["target_last"] if rows[key] else None,
                              "loss": {arm: float(values.mean()) for arm, values in losses.items()}})
            # The target quarter is only available to the next anchor after this point.
            history[key].append(moments(residual, target - baseline))
    result = {}
    for key, quarters in rows.items():
        ic = np.asarray([row["ic"] for row in quarters])
        ic_x = np.asarray([row["ic_x"] for row in quarters])
        losses = {arm: np.stack(values) for arm, values in matrices[key].items()}
        effects = {label: contrast(losses[arm] - losses["P"], 2)
                   for label, arm in (("Delta_L1", "B"), ("Delta_L_XP", "X"))}
        result[key] = {"ic": {**scalar_contrast(ic), "positive_quarters": int((ic > 0).sum()),
                               "X_mean": float(ic_x.mean()), "excess_over_X": scalar_contrast(ic - ic_x)},
                       "eb": {"verdict": classify_stage1(effects), "contrasts": effects,
                              "loss": {arm: mean(row_means(values)) for arm, values in losses.items()}},
                       "quarters": quarters}
        progress(f"TEST1_{key}_COMPLETE")
    return result


@dataclass
class Outcomes:
    nstocks: int
    days: list = field(default_factory=list)
    spreads: list = field(default_factory=list)
    shuffled: list = field(default_factory=list)
    samples: dict = field(default_factory=lambda: {x: [] for x in ("Q5", "ALL", "Q1")})
    coverage: Counter = field(default_factory=Counter)

    def __post_init__(self):
        self.stock = np.zeros((2, self.nstocks))
        self.eligible = np.zeros(self.nstocks, dtype=bool)
        self.trials = np.zeros(DERANGEMENTS)

    def add(self, day, members, returns, real, fake):
        rank_coefs, fake_coefs = np.zeros(len(members)), np.zeros(len(members))
        for side, sign, label in ((0, 1, "Q5"), (4, -1, "Q1")):
            self.samples[label].append(returns[real[side]])
            rank_coefs[real[side]] = sign / len(real[side])
            fake_coefs += sign * np.bincount(fake[side].ravel(), minlength=len(members)) / fake[side].size
        self.samples["ALL"].append(returns)
        real_sum = returns * rank_coefs
        fake_sum = returns * fake_coefs
        trial = returns[fake[0]].mean(axis=1) - returns[fake[4]].mean(axis=1)
        if not np.isclose(trial.mean(), fake_sum.sum(), atol=1e-14):
            raise ValueError("wrong-identity trial parity")
        self.days.append(day)
        self.spreads.append(real_sum.sum())
        self.shuffled.append(trial.mean())
        self.stock[0, members] += real_sum
        self.stock[1, members] += real_sum - fake_sum
        self.eligible[members] = True
        self.trials += trial
        self.coverage["scored_stock_dates"] += len(members)

    def finish(self, month_index, months, stock_ci):
        spread, wrong = np.asarray(self.spreads), np.asarray(self.shuffled)
        delta = spread - wrong
        monthly = time_intervals(self.days, np.column_stack((spread, delta)), month_index, months)
        arms = {}
        for key, returns in self.samples.items():
            averages_by_day = np.asarray([r.mean() for r in returns])
            measure = stats(returns, averages_by_day) if returns else stats([], [])
            worst = max(1, int(np.ceil(.05 * len(averages_by_day))))
            measure["ES05_daily"] = (float(np.partition(averages_by_day, worst - 1)[:worst].mean())
                                     if len(averages_by_day) else None)
            measure["ES05_per_trade"] = measure.pop("ES05")
            arms[key] = measure
        effects = {label: {"estimate": mean(values), "ci95": None if monthly is None else monthly[i],
                           "stock_cluster_ci95": stock_ci[i] if stock_ci is not None else None,
                           "stock_fixed_rank_estimate": float(self.stock[i].sum() / len(self.days)) if self.days else None}
                   for i, (label, values) in enumerate(zip(COMPARISONS, (spread, delta), strict=True))}
        if self.days:
            x = float(wrong.mean())
            if not (np.isclose(x, self.trials.mean() / len(self.days), atol=1e-14)
                    and np.isclose(arms["Q5"]["mean_daily"] - arms["Q1"]["mean_daily"], spread.mean(), atol=1e-14)
                    and np.allclose(self.stock.sum(axis=1) / len(self.days), [spread.mean(), delta.mean()], atol=1e-14)):
                raise ValueError("day, trade, stock or trial summary parity")
        else:
            x = None
        return {"absolute_40bp": arms, "contrasts": effects, "X_Q5_minus_Q1": x,
                "X_replicate_quantiles": interval(self.trials / len(self.days)) if self.days else None,
                "coverage": {**self.coverage, "days_scored": len(self.days), "stocks_scored": int(self.eligible.sum())}}


def count_view(cells, key, field_name, count=1):
    for feature in FEATURES:
        cells[(feature, *key)].coverage[field_name] += count


def event_windows(tape, market, progress):
    start = tape.dates.index(FIRST_EVAL)
    month_index = np.asarray([(int(date[:4]) - 2020) * 12 + int(date[5:7]) - 1 for date in tape.dates])
    months = int(month_index.max()) + 1
    nstocks = len(tape.ids)
    cells = {key: Outcomes(nstocks) for key in product(FEATURES, EVENTS, HORIZONS, STRATA)}
    audit = Counter()
    random = rng()
    max_ortho = 0.
    for day in range(start, len(tape.dates)):
        if (day - start + 1) % 150 == 0:
            progress(f"TEST2_SESSION={day - start + 1}")
        union = np.logical_or.reduce(tuple(flags[day] for flags in market.plans.values()))
        if not union.any():
            continue
        stat = profile(tape, market, day)
        max_ortho = max(max_ortho, stat.max_orthogonality)
        groups = selected_groups(stat, len(FEATURES))
        signal_known = np.zeros(nstocks, dtype=bool)
        for group in groups:
            signal_known[group] = True
        entry_known = market.filled[day] | market.missing_open[day] | market.at_limit[day]
        audit["unsupported_four_signal_group_plans"] += int((union & ~signal_known).sum())
        audit["unknown_open_rule_in_four_signal_plans"] += int((union & signal_known & ~entry_known).sum())
        selected = np.flatnonzero(union & signal_known & entry_known)
        if len(selected) >= 5:
            fake, groups_used, mapped = placebo_scores(stat.scores, groups, selected, random)
            audit["deranged_cohort_dates"] += groups_used
            audit["deranged_mappings"] += mapped
        for event, pool in product(EVENTS, STRATA):
            support = market.plans[event][day, selected].copy()
            if pool == "SMALL_HIGH_ELASTIC":
                support &= stat.small[selected]
            members = selected[support]
            if not len(members):
                continue
            filled = market.filled[day, members]
            # Ranks and donor maps are shared across horizons and constructed pre-outcome.
            if len(members) >= 5:
                own_rank = ranks(stat.scores[:, members], members)
                fake_rank = ranks(fake[:, :, support], members)
                own = [buckets(row) for row in own_rank]
                wrong = [buckets(row) for row in fake_rank]
            for h in HORIZONS:
                key = (event, h, pool)
                count_view(cells, key, "planned_supported_stock_dates", len(members))
                count_view(cells, key, "opening_proxy_no_fill_stock_dates", int((~filled).sum()))
                if day + h >= len(tape.dates):
                    count_view(cells, key, "right_censored_stock_dates", len(members))
                    continue
                if len(members) < 5:
                    count_view(cells, key, "stock_dates_on_days_below_five", len(members))
                    continue
                close_supported = market.trusted[day + h, members]
                if (filled & ~close_supported).any():
                    count_view(cells, key, "dates_with_unknown_filled_exit")
                    count_view(cells, key, "unknown_filled_exit_stock_dates", int((filled & ~close_supported).sum()))
                    count_view(cells, key, "stock_dates_on_dates_with_unknown_filled_exit", len(members))
                    continue
                returns = np.zeros(len(members))
                matched = members[filled]
                returns[filled] = tape.close[day + h, matched] / market.opening[day, matched] - 1 - .004
                for i, feature in enumerate(FEATURES):
                    cells[(feature, *key)].add(day, members, returns, own[i], wrong[i])
    views, years = {}, {}
    for event, h, pool in product(EVENTS, HORIZONS, STRATA):
        group = [cells[feature, event, h, pool] for feature in FEATURES]
        if not all(c.days == group[0].days and np.array_equal(c.eligible, group[0].eligible) for c in group):
            raise ValueError("four-signal matched inference support drift")
        bootstrap = stock_intervals(np.concatenate([c.stock for c in group]), group[0].eligible, len(group[0].days))
        views.setdefault(event, {}).setdefault(f"T{h}", {})[pool] = {
            feature: cell.finish(month_index, months, None if bootstrap is None else bootstrap[i * 2:i * 2 + 2])
            for i, (feature, cell) in enumerate(zip(FEATURES, group, strict=True))
        }
        if h == 10 and pool == "SMALL_HIGH_ELASTIC":
            ortho = group[1]
            actual_years = np.asarray([int(tape.dates[d][:4]) for d in ortho.days], dtype=int)
            delta = np.asarray(ortho.spreads) - np.asarray(ortho.shuffled)
            slices = {str(year): {"P_minus_X": mean(delta[actual_years == year]),
                                  "scored_days": int((actual_years == year).sum())} for year in range(2020, 2024)}
            years[event] = {"years": slices, "positive_years": sum(row["P_minus_X"] is not None and row["P_minus_X"] > 0
                                                                  for row in slices.values())}
    return {"events": views, "opening_plan_audit": market.event_audit,
            "allocation_audit": dict(audit), "maximum_orthogonality_abs_corr": max_ortho}, years


def decision(identity, windows, years):
    ortho = identity["D2A_ORTHO"]
    ic = ortho["ic"]["ci95"]
    eb = ortho["eb"]["contrasts"]
    identity_gate = ic is not None and ic[0] > 0 and all(row["estimate"] is not None and row["estimate"] > 0
                                                       for row in eb.values())

    def robust(metric):
        t, s = metric["ci95"], metric["stock_cluster_ci95"]
        point = metric["stock_fixed_rank_estimate"]
        return t is not None and t[0] > 0 and point is not None and point > 0 and s is not None and s[1] > 0

    gates = {}
    for event in EVENTS:
        cells = windows["events"][event]["T10"]["FULL"]
        raw = cells["D2A_RAW"]["contrasts"]["P_minus_X"]
        pure = cells["D2A_ORTHO"]["contrasts"]["P_minus_X"]
        ci = pure["ci95"]
        gates[event] = {"raw_supported": robust(raw), "ortho_supported": robust(pure),
                        "ortho_spans_zero": ci is not None and ci[0] <= 0 <= ci[1],
                        "ortho_upper_nonpositive": ci is not None and ci[1] <= 0,
                        "positive_small_slice_years": years[event]["positive_years"]}
    if identity_gate and any(g["ortho_supported"] and g["positive_small_slice_years"] >= 3 for g in gates.values()):
        final = "CONFIRMED_PURE_OPERATOR_DNA"
    elif any(g["raw_supported"] and g["ortho_spans_zero"] for g in gates.values()):
        final = "CONFOUNDED_BY_MOMENTUM_KILL"
    elif all(g["ortho_upper_nonpositive"] for g in gates.values()):
        final = "REJECTED"
    else:
        final = "INCONCLUSIVE"
    return {"verdict": final, "identity_gate": identity_gate, "T10_by_event": gates,
            "EB_report_verdict_ORTHO": ortho["eb"]["verdict"]}
