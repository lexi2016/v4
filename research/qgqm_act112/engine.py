"""Replay the frozen ORTHO cohort, then compare evaluation horizons and entry times."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import product

import numpy as np

from research.qgqm_act105.engine import HALT
from research.qgqm_act107a.engine import DERANGEMENTS, terciles
from research.qgqm_act107a.evaluate import interval, mean
from research.qgqm_act110b.engine import FIRST_EVAL, buckets, ranks
from research.qgqm_act110b.evaluation import rng, stats, stock_intervals, time_intervals
from research.qgqm_act111.engine import FEATURES, profile, regimes_at
from research.qgqm_act111.evaluation import Outcomes, placebo_scores, selected_groups

ORTHO = FEATURES.index("D2A_ORTHO")
HORIZONS = (1, 3, 5)
LEVELS = ("Low", "Mid", "High")
COST = .004
ARMS = ("ALL_OPEN", "ALL_CLOSE", "STYLE_MATCHED", "MISMATCH_X_199")
TIMING_CONTRASTS = ("Delta_Match_vs_X", "Interaction", "Match_vs_Open", "Match_vs_Close",
                    "Q1_Close_minus_Open", "Q5_Close_minus_Open")
INTRADAY_METRICS = ("Q1_negative_intraday", "Q5_negative_intraday", "Interaction")


@dataclass
class Cohort:
    day: int
    members: np.ndarray
    own: np.ndarray | None
    wrong: np.ndarray | None
    amount_tercile: np.ndarray
    amplitude_tercile: np.ndarray


def pre_fallback_levels(tape, market, day, stat, members):
    """Original risk-group membership covers the qualified regime before any merge."""
    eligible = np.sort(np.concatenate(tuple(stat.groups.values())))
    regimes = regimes_at(market.regime_masks, tape.dates[day])
    amount = np.empty(len(members), dtype=np.int8)
    amplitude = np.empty_like(amount)
    assigned = np.zeros(len(members), dtype=bool)
    for regime in ("L10", "L20"):
        positions = regimes[members] == regime
        if positions.any():
            qualified = eligible[regimes[eligible] == regime]
            amount[positions] = terciles(market.amount[day], qualified, market.ids)[members[positions]]
            amplitude[positions] = terciles(market.amp[day], qualified, market.ids)[members[positions]]
            assigned |= positions
    expected_small = (amount <= 2) & (amplitude == 3)
    if not assigned.all() or not np.array_equal(expected_small, stat.small[members]):
        raise ValueError("pre-fallback liquidity/amplitude classification drift")
    return amount, amplitude


def replay_cohorts(tape, market, progress):
    """Preserve ACT-111 union selection, cohort traversal and RNG state exactly."""
    random = rng()
    first = tape.dates.index(FIRST_EVAL)
    cohorts, audit = [], Counter()
    for day in range(first, len(tape.dates)):
        if (day - first + 1) % 200 == 0:
            progress(f"ACT111_REPLAY_SESSION={day - first + 1}")
        union = market.plans["E_GAP"][day] | market.plans["E_SURGE"][day]
        if not union.any():
            continue
        stat = profile(tape, market, day)
        groups = selected_groups(stat, len(FEATURES))
        signal_known = np.zeros(len(tape.ids), dtype=bool)
        for group in groups:
            signal_known[group] = True
        entry_known = market.filled[day] | market.missing_open[day] | market.at_limit[day]
        audit["unsupported_four_signal_group_plans"] += int((union & ~signal_known).sum())
        audit["unknown_open_rule_in_four_signal_plans"] += int((union & signal_known & ~entry_known).sum())
        selected = np.flatnonzero(union & signal_known & entry_known)
        fake = None
        # On E_GAP-only days this still advances the frozen donor RNG.
        if len(selected) >= 5:
            fake, used, mapped = placebo_scores(stat.scores[[ORTHO]], groups, selected, random)
            audit["deranged_cohort_dates"] += used
            audit["deranged_mappings"] += mapped
        surge = market.plans["E_SURGE"][day, selected]
        members = selected[surge]
        if len(members):
            amount, amplitude = pre_fallback_levels(tape, market, day, stat, members)
            own = stat.scores[ORTHO, members] if len(members) >= 5 else None
            wrong = fake[0][:, surge] if len(members) >= 5 else None
            cohorts.append(Cohort(day, members, own, wrong, amount, amplitude))
    return cohorts, dict(audit)


def open_outcomes(tape, market, cohort, horizon, cell):
    """Use frozen ACT-111 exit observability and structural no-fill treatment."""
    day, members = cohort.day, cohort.members
    filled = market.filled[day, members]
    coverage = cell.coverage
    coverage["planned_supported_stock_dates"] += len(members)
    coverage["opening_proxy_no_fill_stock_dates"] += int((~filled).sum())
    if day + horizon >= len(tape.dates):
        coverage["right_censored_stock_dates"] += len(members)
        return None
    if len(members) < 5:
        coverage["stock_dates_on_days_below_five"] += len(members)
        return None
    unknown = filled & ~market.trusted[day + horizon, members]
    if unknown.any():
        coverage["dates_with_unknown_filled_exit"] += 1
        coverage["unknown_filled_exit_stock_dates"] += int(unknown.sum())
        coverage["stock_dates_on_dates_with_unknown_filled_exit"] += len(members)
        return None
    returns = np.zeros(len(members))
    matched = members[filled]
    returns[filled] = tape.close[day + horizon, matched] / market.opening[day, matched] - 1 - COST
    return returns


def month_calendar(dates):
    month = np.array([(int(d[:4]) - 2020) * 12 + int(d[5:7]) - 1 for d in dates])
    return month, int(month.max()) + 1


def complete_cell(tape, cell):
    months, count = month_calendar(tape.dates)
    stock = stock_intervals(cell.stock, cell.eligible, len(cell.days))
    return cell.finish(months, count, stock)


def outcome_cell(tape, market, cohorts, horizon):
    cell = Outcomes(len(tape.ids))
    for cohort in cohorts:
        values = open_outcomes(tape, market, cohort, horizon, cell)
        if values is not None:
            own = buckets(ranks(cohort.own, cohort.members))
            wrong = buckets(ranks(cohort.wrong, cohort.members))
            cell.add(cohort.day, cohort.members, values, own, wrong)
    return cell


def years(tape, cell):
    annual = {str(year): {"P_minus_X": None, "scored_days": 0} for year in range(2020, 2024)}
    labels = np.asarray([tape.dates[day][:4] for day in cell.days], dtype=str)
    values = np.asarray(cell.spreads) - np.asarray(cell.shuffled)
    for year, row in annual.items():
        keep = labels == year
        row.update(P_minus_X=mean(values[keep]), scored_days=int(keep.sum()))
    return {"years": annual, "positive_years": sum(
        row["P_minus_X"] is not None and row["P_minus_X"] > 0 for row in annual.values())}


def heatmap(tape, market, cohorts):
    cells = {}
    for amount, amplitude in product(range(1, 4), repeat=2):
        subset = []
        for cohort in cohorts:
            keep = (cohort.amount_tercile == amount) & (cohort.amplitude_tercile == amplitude)
            if keep.any():
                members = cohort.members[keep]
                subset.append(Cohort(cohort.day, members, cohort.own[keep] if len(members) >= 5 else None,
                                     cohort.wrong[:, keep] if len(members) >= 5 else None,
                                     cohort.amount_tercile[keep], cohort.amplitude_tercile[keep]))
        cells[f"Amount_{LEVELS[amount-1]}__Amplitude_{LEVELS[amplitude-1]}"] = complete_cell(
            tape, outcome_cell(tape, market, subset, 5))
    defined = [key for key, row in cells.items() if row["contrasts"]["P_minus_X"]["estimate"] is not None]
    best = max(defined, key=lambda key: cells[key]["contrasts"]["P_minus_X"]["estimate"], default=None)
    return {"cells": cells, "best_cell": best}


def closing_policy(tape, market, day, members):
    """Closing-time-only return proxy. A missing candle is not evidence of non-fill."""
    regime = regimes_at(market.regime_masks, tape.dates[day])[members]
    prior = tape.close[day - 1, members]
    close = tape.close[day, members]
    comparable = np.isin(regime, ("L10", "L20")) & market.trusted[day - 1, members]
    observed = comparable & market.trusted[day, members]
    limit = observed & (close >= prior * (1 + np.where(regime == "L20", .195, .095)))
    locked = observed & (tape.high[day, members] == tape.low[day, members]) & (close > prior)
    halt = comparable & (tape.state[day, members] == HALT)
    return observed & ~(limit | locked), limit, locked, halt, observed | halt


def allocation(own, wrong, members):
    """Literal STYLE median, fixed count under every X, and two equal capital sleeves."""
    actual_open = own >= np.median(own)
    n_open = int(actual_open.sum())
    n_close = len(members) - n_open
    if not n_open or not n_close:
        return None
    selected = ranks(wrong, members)[:, :n_open]
    random_open = np.zeros(wrong.shape, dtype=bool)
    np.put_along_axis(random_open, selected, True, axis=1)
    shares = (.5 / n_open, .5 / n_close)
    random_close_counts = (~random_open).sum(axis=1)
    open_counts = random_open.sum(axis=1)
    errors = (abs(n_open * shares[0] - .5), abs(n_close * shares[1] - .5),
              np.max(np.abs(open_counts * shares[0] - .5)), np.max(np.abs(random_close_counts * shares[1] - .5)))
    if not (np.all(open_counts == n_open) and np.all(random_close_counts == n_close) and max(errors) < 1e-13):
        raise ValueError("timing arm identity changed physical count or nominal capital balance")
    return actual_open, random_open, shares, float(max(errors))


def descriptive(samples, values):
    measure = stats(samples, values)
    worst = max(1, int(np.ceil(.05 * len(values))))
    measure["ES05_daily"] = float(np.partition(values, worst - 1)[:worst].mean()) if len(values) else None
    measure["ES05_per_trade"] = measure.pop("ES05")
    return measure


@dataclass
class Paired:
    names: tuple
    nstocks: int
    days: list = field(default_factory=list)
    values: list = field(default_factory=list)

    def __post_init__(self):
        self.stock = np.zeros((len(self.names), self.nstocks))
        self.eligible = np.zeros(self.nstocks, dtype=bool)

    def add(self, day, members, effects):
        self.days.append(day)
        self.values.append(effects.sum(axis=1))
        self.stock[:, members] += effects
        self.eligible[members] = True

    def finish(self, tape):
        months, nmonths = month_calendar(tape.dates)
        values = np.asarray(self.values)
        time = time_intervals(self.days, values, months, nmonths)
        stock = stock_intervals(self.stock, self.eligible, len(self.days))
        result = {}
        for i, name in enumerate(self.names):
            estimate = mean(values[:, i]) if self.days else None
            check = float(self.stock[i].sum() / len(self.days)) if self.days else None
            if estimate is not None and not np.isclose(estimate, check, atol=1e-14, rtol=0):
                raise ValueError("timing daily and stock contribution estimates disagree")
            result[name] = {"estimate": estimate, "ci95": time[i] if time is not None else None,
                            "stock_cluster_ci95": stock[i] if stock is not None else None,
                            "stock_fixed_rank_estimate": check}
        return result


def tail_effects(difference, order):
    best, *_, worst = buckets(order)
    bottom, top = np.zeros_like(difference), np.zeros_like(difference)
    bottom[worst] = difference[worst] / len(worst)
    top[best] = difference[best] / len(best)
    return bottom, top, best, worst


def timing(tape, market, cohorts):
    nstocks = len(tape.ids)
    paired = Paired(TIMING_CONTRASTS, nstocks)
    proxy = Paired(INTRADAY_METRICS, nstocks)
    samples = {mode: [] for mode in (*ARMS, "Q5_OPEN", "Q1_CLOSE")}
    averages = {key: [] for key in samples}
    trials = np.zeros(DERANGEMENTS)
    coverage = Counter()
    max_error = 0.
    for cohort in cohorts:
        day, members = cohort.day, cohort.members
        n = len(members)
        coverage["planned_stock_dates"] += n
        if day + 5 >= len(tape.dates):
            coverage["right_censored_stock_dates"] += n
            continue
        if n < 5:
            coverage["stock_dates_on_days_below_five"] += n
            continue
        # Identity assignment happens before same-day close or fixed-exit availability.
        choice = allocation(cohort.own, cohort.wrong, members)
        if choice is None:
            coverage["stock_dates_on_days_without_both_sleeves"] += n
            continue
        real_open, wrong_open, (weight_open, weight_close), balance_error = choice
        filled_open = market.filled[day, members]
        filled_close, close_limit, close_locked, close_halt, close_known = closing_policy(tape, market, day, members)
        if not close_known.all():
            coverage["dates_with_unknown_closing_proxy"] += 1
            coverage["unknown_closing_proxy_stock_dates"] += int((~close_known).sum())
            coverage["stock_dates_on_dates_with_unknown_closing_proxy"] += n
            continue
        unknown_exit = (filled_open | filled_close) & ~market.trusted[day + 5, members]
        if unknown_exit.any():
            coverage["dates_with_unknown_filled_exit"] += 1
            coverage["unknown_filled_exit_stock_dates"] += int(unknown_exit.sum())
            coverage["stock_dates_on_dates_with_unknown_filled_exit"] += n
            continue
        max_error = max(max_error, balance_error)
        coverage["scored_stock_dates"] += n
        coverage["odd_scored_days"] += int(n % 2)
        coverage["tied_median_scored_days"] += int(np.count_nonzero(cohort.own == np.median(cohort.own)) > 1)
        coverage["scored_days_with_unequal_physical_sleeve_counts"] += int(real_open.sum() * 2 != n)
        coverage["observed_open_assignments_per_policy"] += int(real_open.sum())
        coverage["observed_close_assignments_per_policy"] += int((~real_open).sum())
        coverage["scored_days_with_all_199_balance_checks"] += 1
        coverage["scored_open_proxy_no_fill"] += int((~filled_open).sum())
        coverage["scored_close_proxy_no_fill"] += int((~filled_close).sum())
        coverage["scored_close_proxy_limit"] += int(close_limit.sum())
        coverage["scored_close_proxy_directional_one_price"] += int(close_locked.sum())
        coverage["scored_known_close_halt"] += int(close_halt.sum())
        exit_close = tape.close[day + 5, members]
        at_open, at_close = np.zeros(n), np.zeros(n)
        at_open[filled_open] = exit_close[filled_open] / market.opening[day, members[filled_open]] - 1 - COST
        at_close[filled_close] = exit_close[filled_close] / tape.close[day, members[filled_close]] - 1 - COST
        probability_open = wrong_open.mean(axis=0)
        style = np.where(real_open, at_open * weight_open, at_close * weight_close)
        random = probability_open * at_open * weight_open + (1 - probability_open) * at_close * weight_close
        trial = wrong_open @ (at_open * weight_open - at_close * weight_close) + at_close.sum() * weight_close
        if not np.isclose(trial.mean(), random.sum(), atol=1e-14, rtol=0):
            raise ValueError("timing mismatch trial and paired weights disagree")
        trials += trial
        order = ranks(cohort.own, members)
        bottom, top, best, worst = tail_effects(at_close - at_open, order)
        effects = np.stack((style - random, bottom - top, style - at_open / n, style - at_close / n, bottom, top))
        paired.add(day, members, effects)
        rows = (at_open, at_close, np.where(real_open, at_open, at_close),
                probability_open * at_open + (1 - probability_open) * at_close, at_open[best], at_close[worst])
        daily = (at_open.mean(), at_close.mean(), style.sum(), random.sum(), at_open[best].mean(), at_close[worst].mean())
        for key, returns, result in zip(samples, rows, daily, strict=True):
            samples[key].append(returns)
            averages[key].append(result)
        # Diagnostic with valid both-side proxy entries only; no synthetic same-day quotes.
        comparable = filled_open & filled_close
        if comparable[best].any() and comparable[worst].any():
            intraday = np.zeros(n)
            intraday[comparable] = -(tape.close[day, members[comparable]]
                                     / market.opening[day, members[comparable]] - 1)
            bottom, top = np.zeros(n), np.zeros(n)
            diagnostic_q1, diagnostic_q5 = worst[comparable[worst]], best[comparable[best]]
            bottom[diagnostic_q1] = intraday[diagnostic_q1] / len(diagnostic_q1)
            top[diagnostic_q5] = intraday[diagnostic_q5] / len(diagnostic_q5)
            coverage["intraday_diagnostic_Q1_stock_dates"] += len(diagnostic_q1)
            coverage["intraday_diagnostic_Q5_stock_dates"] += len(diagnostic_q5)
            proxy.add(day, members, np.stack((bottom, top, bottom - top)))
    coverage.update(scored_days=len(paired.days), stocks_scored=int(paired.eligible.sum()),
                    intraday_diagnostic_days=len(proxy.days))
    classified = sum(coverage[k] for k in ("scored_stock_dates", "right_censored_stock_dates",
                     "stock_dates_on_days_below_five", "stock_dates_on_days_without_both_sleeves",
                     "stock_dates_on_dates_with_unknown_closing_proxy", "stock_dates_on_dates_with_unknown_filled_exit"))
    if classified != coverage["planned_stock_dates"]:
        raise ValueError("timing planned denominator did not close")
    arm_metrics = {key: descriptive(samples[key], np.array(averages[key])) for key in ARMS}
    if paired.days and not np.isclose(trials.mean() / len(paired.days),
                                     arm_metrics["MISMATCH_X_199"]["mean_daily"], atol=1e-14, rtol=0):
        raise ValueError("199 timing strategy aggregate parity")
    return {"arms": arm_metrics, "contrasts": paired.finish(tape), "coverage": dict(coverage),
            "X_daily_mean_trial_quantiles": interval(trials / len(paired.days)) if paired.days else None,
            "extreme_descriptive": {key: descriptive(samples[key], np.array(averages[key]))
                                    for key in ("Q5_OPEN", "Q1_CLOSE")},
            "negative_intraday_diagnostic": proxy.finish(tape),
            "nominal_share": [0.5, 0.5] if paired.days else None,
            "max_nominal_share_error": max_error if paired.days else None}


def decide(curve, part_b):
    positive_years = curve["T5"]["annual"]["positive_years"]
    contrasts = part_b["contrasts"]

    def lower_positive(name):
        item = contrasts[name]
        return all(item[ci] is not None and item[ci][0] > 0 for ci in ("ci95", "stock_cluster_ci95"))

    def spans_zero(name):
        item = contrasts[name]
        return any(item[ci] is not None and item[ci][0] <= 0 <= item[ci][1]
                   for ci in ("ci95", "stock_cluster_ci95"))

    supported = lower_positive("Delta_Match_vs_X") and lower_positive("Interaction")
    time = contrasts["Interaction"]["ci95"]
    stock = contrasts["Interaction"]["stock_cluster_ci95"]
    contradiction = time is not None and stock is not None and time[1] < 0 and stock[1] < 0
    if positive_years >= 3 and supported:
        verdict = "CONFIRMED_STYLE_MATCHED_TIMING"
    elif positive_years >= 3 and spans_zero("Interaction"):
        verdict = "T5_SELECTION_ONLY"
    elif positive_years < 3 and contradiction:
        verdict = "REJECTED"
    else:
        verdict = "INCONCLUSIVE"
    return {"verdict": verdict, "T5_pos_yrs": positive_years, "timing_joint_lower_bounds_positive": supported}
