"""Frozen paired-DNA archetypes and two independent open-entry policies."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import product

import numpy as np

from research.qgqm_act107a.engine import DERANGEMENTS, settle_profile, upper_shadow
from research.qgqm_act110b.engine import FIRST_EVAL, deranged, lag_mean
from research.qgqm_act110b.evaluation import rng, stats, stock_intervals, time_intervals
from research.qgqm_act111.engine import FEATURES, plan_triggers, profile
from research.qgqm_act112.engine import month_calendar, pre_fallback_levels

ARCHETYPES = ("ARCH_1_BULLDOZER", "ARCH_2_DEEP_WASH", "ARCH_3_SPIKE_DUMPER", "ARCH_4_BLEED_FADER")
EVENTS = ("E_SURGE", "E_PULLBACK")
STRATA = ("LOW_AMOUNT", "LOW_AMOUNT_HIGH_AMPLITUDE", "FULL")
HORIZONS = (5, 10)
YEARS = ("2020", "2021", "2022", "2023")
COST = .004
COMPARISONS = {
    "BEST_VS_DUMPER": ((0, 1), (2,)),
    "A1_VS_DUMPER": ((0,), (2,)),
    "A2_VS_DUMPER": ((1,), (2,)),
    "D1_HIGH_SUPPORT": ((0,), (1,)),
    "D1_OVERNIGHT_FADER": ((3,), (2,)),
    "D2A_HIGH_VS_LOW": ((0, 1), (2, 3)),
}


def pullback_candidates(trigger, close, low, volume, trusted):
    """Attach each raw E to its first qualifying confirmation, then dedup the plan."""
    first_lag = np.zeros(trigger.shape, dtype=np.int8)
    out = np.zeros_like(trigger)
    preceding_close = np.where(trusted[:-1], close[:-1], np.nan)
    declining = np.zeros_like(trigger)
    declining[1:] = trusted[1:] & (close[1:] < preceding_close)
    for lag in range(2, 6):
        origin_lags = first_lag[:-lag]
        match = (trigger[:-lag] & (origin_lags == 0) & declining[lag:]
                 & (volume[lag:] <= .70 * volume[:-lag]) & (close[lag:] > low[:-lag]))
        origin_lags[match] = lag
        out[lag:] |= match
    plans = np.zeros_like(trigger)
    plans[1:] = out[:-1]
    return plans, out, first_lag


def build_pullbacks(tape, market):
    volume = np.where(market.trusted, tape.volume, np.nan)
    previous = np.full_like(tape.close, np.nan)
    previous[1:] = np.where(market.trusted[:-1], tape.close[:-1], np.nan)
    vol20 = lag_mean(volume, 20)
    trigger = (market.trusted & np.isfinite(tape.opening) & (tape.opening > 0)
               & np.isfinite(previous) & np.isfinite(vol20) & np.isfinite(volume)
               & (volume >= 1.5 * vol20) & (tape.close > tape.opening)
               & (tape.close >= 1.02 * previous))
    start = tape.dates.index(FIRST_EVAL)
    if int(trigger[start - 1:-1].sum()) != market.event_audit["E_SURGE"]["raw_triggers"]:
        raise ValueError("raw E drift against ACT-111 trigger oracle")
    # Origins up to six sessions before the evaluation start can generate d >= start.
    trigger[:max(0, start - 6)] = False
    raw, confirmations, first_lag = pullback_candidates(trigger, tape.close, tape.low, volume, market.trusted)
    confirmed_from = np.zeros_like(trigger)
    for lag in range(2, 6):
        confirmed_from[:-lag] |= (first_lag[:-lag] == lag) & (
            np.arange(len(trigger) - lag)[:, None] + lag + 1 >= start
        )
    raw[:start] = False
    accepted = plan_triggers(np.zeros_like(raw), raw, start)["E_SURGE"]
    filled, missing, limit = market.filled, market.missing_open, market.at_limit
    closed = int(confirmations[-1].sum())
    proposals_before_collisions = int(confirmed_from.sum())
    if proposals_before_collisions < int(raw.sum()) + closed:
        raise ValueError("pullback source-to-confirmation accounting failure")
    return accepted, {
        "planned": int(accepted.sum()),
        "proxy_open_buyable": int((filled & accepted).sum()),
        "unfilled_missing_open": int((missing & accepted).sum()),
        "unfilled_open_limit_proxy": int((limit & accepted).sum()),
        "opening_rule_unknown": int((accepted & ~(filled | missing | limit)).sum()),
        "raw_triggers": int(raw.sum()),
        "cooldown_removed": int(raw.sum() - accepted.sum()),
        "confirmed_origins_with_entry_calendar_at_or_after_evaluation": proposals_before_collisions,
        "collision_confirmation_stock_dates_deduplicated": proposals_before_collisions - int(raw.sum()) - closed,
        "confirmations_without_in_range_next_open": closed,
        "unconfirmed_origins_with_incomplete_E_plus_5_window": int((trigger[-5:] & (first_lag[-5:] == 0)).sum()),
        "first_confirmation_lag_counts": {
            str(i): int(((first_lag == i) & confirmed_from).sum()) for i in range(2, 6)
        },
    }


def check_cooldowns(plans):
    # O(10*N) and includes a prior exit at d+10, so d+11 is the first legal new entry.
    for span in range(1, 11):
        if any((matrix[span:] & matrix[:-span]).any() for matrix in plans.values()):
            raise ValueError("within-policy holding windows overlap")
    surge, pullback = (plans[event] for event in EVENTS)
    overlaps = {
        str(shift): int((surge[-shift:] & pullback[:shift]).sum()) if shift < 0 else
        int((surge[:-shift] & pullback[shift:]).sum()) if shift > 0 else
        int((surge & pullback).sum())
        for shift in range(-10, 11)
    }
    return {"inclusive_cooldown_sessions": 10, "actual_within_policy_overlap_pairs": 0,
            "independent_policy_cross_overlap_pairs": sum(overlaps.values()),
            "cross_policy_pairs_by_pullback_minus_surge_offset": overlaps}


def classify(ortho, wick, medians):
    supportive, low_wick = ortho >= medians[0], wick < medians[1]
    # A1=(H,L), A2=(H,H), A3=(L,H), A4=(L,L).
    return np.where(supportive, (~low_wick).astype(np.int8), 2 + low_wick.astype(np.int8))


def groups_by_symbol(groups, count):
    out = np.full(count, -1, dtype=np.int16)
    for position, members in enumerate(groups.values()):
        out[members] = position
    return out


def archetypes(tape, market, day, wick, amplitude):
    d2 = profile(tape, market, day)
    d1 = settle_profile(tape, wick, amplitude, day)
    ortho, wick_residual = d2.scores[FEATURES.index("D2A_ORTHO")], d1.raw - d1.baseline
    finite = np.isfinite(ortho) & np.isfinite(wick_residual)
    members = np.flatnonzero(finite)
    labels = np.full(len(finite), -1, dtype=np.int8)
    liquidity, amplitude_tier = (np.zeros(len(finite), dtype=np.int8) for _ in range(2))
    if len(members):
        medians = (np.median(ortho[members]), np.median(wick_residual[members]))
        labels[members] = classify(ortho[members], wick_residual[members], medians)
        liquidity[members], amplitude_tier[members] = pre_fallback_levels(tape, market, day, d2, members)
    code2 = groups_by_symbol(d2.groups, len(finite))
    code1 = groups_by_symbol(d1.groups, len(finite))
    cohort = np.full(len(finite), -1, dtype=np.int32)
    cohort[members] = code2[members].astype(np.int32) * (len(d1.groups) + 1) + code1[members]
    if (code1[members] < 0).any() or (code2[members] < 0).any():
        raise ValueError("dual valid prototype missing original peer cohort")
    scopes = {"FULL": finite, "LOW_AMOUNT": liquidity == 1,
              "LOW_AMOUNT_HIGH_AMPLITUDE": (liquidity == 1) & (amplitude_tier == 3)}
    return labels, cohort, scopes


def balanced_placebo(members, groups, labels, random):
    """Derange joint profiles within event recipients in both original peer groups."""
    if not len(members):
        return np.empty(0, int), np.empty((4, 0)), np.zeros(4, int), 0
    keys, inv, sizes = np.unique(groups[members], return_inverse=True, return_counts=True)
    keep = sizes[inv] > 1
    positions = np.flatnonzero(keep)
    if not len(positions):
        return positions, np.empty((4, 0)), np.zeros(4, int), 0
    own = labels[members[keep]]
    wrong = np.empty((DERANGEMENTS, len(own)), dtype=np.int8)
    used = 0
    for key in range(len(keys)):
        within = np.flatnonzero(inv[keep] == key)
        if len(within):
            perm = deranged(len(within), random)
            if not (perm != np.arange(len(within))).all():
                raise ValueError("fixed point in identity mismatch")
            wrong[:, within] = own[within][perm]
            used += 1
    counts = np.bincount(own, minlength=4)
    actual = np.stack([(wrong == label).sum(axis=1) for label in range(4)], axis=1)
    if not np.array_equal(actual, np.broadcast_to(counts, actual.shape)):
        raise ValueError("P/X archetype nominal weight support differs")
    p = np.stack([(own == label).astype(float) for label in range(4)])
    x = np.stack([(wrong == label).mean(axis=0) for label in range(4)])
    weights = np.divide(np.stack((p, x)), counts[None, :, None],
                        out=np.zeros((2, 4, len(own))), where=counts[None, :, None] > 0)
    if not np.allclose(weights.sum(axis=-1), (counts > 0)[None, :], atol=1e-14, rtol=0):
        raise ValueError("P/X equal-within-archetype nominal weights broken")
    return positions, weights, counts, used


def annual_means(days, values, dates):
    day_years = np.asarray([dates[day][:4] for day in days], dtype=str)
    values = np.asarray(values)
    return {
        year: {"mean": float(values[day_years == year].mean()) if np.any(day_years == year) else None,
               "days": int((day_years == year).sum())} for year in YEARS
    }


@dataclass
class Absolute:
    values: list = field(default_factory=list)
    days: list = field(default_factory=list)
    means: list = field(default_factory=list)
    zero_proxies: int = 0
    missing_open_proxies: int = 0
    limit_proxies: int = 0

    def add(self, day, values, missing, limit):
        if len(values):
            self.values.append(values)
            self.days.append(day)
            self.means.append(float(values.mean()))
            self.missing_open_proxies += int(missing.sum())
            self.limit_proxies += int(limit.sum())
            self.zero_proxies += int((missing | limit).sum())

    def finish(self, dates):
        result = stats(self.values, self.means)
        result["ES05_trade"] = result.pop("ES05")
        rr = np.asarray(self.means)
        tail = int(np.ceil(.05 * len(rr)))
        result["ES05_daily"] = float(np.partition(rr, tail - 1)[:tail].mean()) if tail else None
        result["days"] = len(rr)
        result["opening_proxy_no_fill_stock_dates"] = self.zero_proxies
        result["missing_open_zero_stock_dates"] = self.missing_open_proxies
        result["opening_limit_zero_stock_dates"] = self.limit_proxies
        result["annual"] = annual_means(self.days, self.means, dates)
        return result


@dataclass
class Effects:
    nstocks: int
    days: list = field(default_factory=list)
    values: list = field(default_factory=list)
    recipient_stock_dates: int = 0

    def __post_init__(self):
        self.stock = np.zeros((3, self.nstocks))
        self.eligible = np.zeros(self.nstocks, dtype=bool)

    def add(self, day, *segments):
        totals = np.zeros(3)
        for members, pair in segments:
            effect = np.concatenate((pair, (pair[0] - pair[1])[None, :]), axis=0)
            self.stock[:, members] += effect
            self.eligible[members] = True
            self.recipient_stock_dates += len(members)
            totals += effect.sum(axis=1)
        self.values.append(totals)
        self.days.append(day)

    def finish(self, dates, months, nmonths):
        values = np.array(self.values).reshape(-1, 3)
        time = time_intervals(self.days, values, months, nmonths)
        stock = stock_intervals(self.stock, self.eligible, len(self.days))
        results = {"days": len(self.days), "matched_recipient_stock_dates": self.recipient_stock_dates,
                   "stocks": int(self.eligible.sum())}
        for col, key in enumerate(("P", "X", "P_minus_X")):
            point = float(values[:, col].mean()) if self.days else None
            check = float(self.stock[col].sum() / len(self.days)) if self.days else None
            if point is not None and not np.isclose(point, check, atol=1e-14, rtol=0):
                raise ValueError("stock and daily estimates disagree")
            year = annual_means(self.days, values[:, col], dates)
            results[key] = {
                "estimate": point, "ci95": time[col] if time is not None else None,
                "stock_cluster_ci95": stock[col] if stock is not None else None,
                "annual": year, "positive_years": sum(v["mean"] is not None and v["mean"] > 0 for v in year.values()),
            }
        return results


def portfolio(pair, counts, legs):
    n = counts[list(legs)].sum()
    if not n:
        return None
    return np.einsum("ikl,k->il", pair[:, legs], counts[list(legs)] / n)


def result_view(tape, market, plans, progress):
    days = tape.dates
    names = len(tape.ids)
    first = days.index(FIRST_EVAL)
    months, nmonths = month_calendar(days)
    combinations = tuple(product(EVENTS, STRATA, HORIZONS))
    funnels = {key: Counter() for key in combinations}
    absolute = {key: [Absolute() for _ in ARCHETYPES] for key in combinations}
    effects = {key: {name: Effects(names) for name in COMPARISONS} for key in combinations}
    interactions = {(stratum, h): [Effects(names) for _ in ARCHETYPES]
                    for stratum, h in product(STRATA, HORIZONS)}
    random = rng()
    wick = upper_shadow(tape)
    amplitude = np.full_like(tape.close, np.nan)
    prior = tape.close[:-1]
    amp_ok = np.isfinite(prior) & (prior > 0)
    np.divide(tape.high[1:] - tape.low[1:], prior, out=amplitude[1:], where=amp_ok)
    nomination = Counter()
    for day in range(first, len(days)):
        if (day - first + 1) % 150 == 0:
            progress(f"ACT113_SESSION={day - first + 1}")
        union = plans[EVENTS[0]][day] | plans[EVENTS[1]][day]
        if not union.any():
            continue
        labels, group, scopes = archetypes(tape, market, day, wick, amplitude)
        entry_known = market.filled[day] | market.missing_open[day] | market.at_limit[day]
        nomination["planned_no_dual_DNA_stock_dates"] += int((union & (labels < 0)).sum())
        nomination["dual_DNA_unknown_open_rule_stock_dates"] += int((union & (labels >= 0) & ~entry_known).sum())
        daily = {}
        for event, stratum in product(EVENTS, STRATA):
            selection = plans[event][day] & scopes[stratum] & entry_known
            members = np.flatnonzero(selection)
            if not len(members):
                continue
            positions, weights, counts, cohorts = balanced_placebo(members, group, labels, random)
            matched = members[positions]
            filled = market.filled[day, members]
            missing, limit = market.missing_open[day, members], market.at_limit[day, members]
            nomination["peer_cohort_date_policy_stratum_draws"] += cohorts * DERANGEMENTS
            for horizon in HORIZONS:
                key = (event, stratum, horizon)
                flow = funnels[key]
                flow["supported_open_proxy_plans"] += len(members)
                flow["opening_proxy_missing_open_plans"] += int(missing.sum())
                flow["opening_proxy_limit_plans"] += int(limit.sum())
                if day + horizon >= len(days):
                    flow["right_censored_supported_plans"] += len(members)
                    continue
                unknown = filled & ~market.trusted[day + horizon, members]
                if unknown.any():
                    flow["dates_with_unknown_filled_exit"] += 1
                    flow["unknown_filled_exit_stock_dates"] += int(unknown.sum())
                    flow["all_stock_dates_on_excluded_unknown_exit_dates"] += len(members)
                    continue
                returns = np.zeros(len(members))
                bought = members[filled]
                returns[filled] = tape.close[day + horizon, bought] / market.opening[day, bought] - 1 - COST
                flow["scored_absolute_stock_dates"] += len(members)
                flow["scored_absolute_dates"] += 1
                flow["matched_excluded_singleton_stock_dates"] += len(members) - len(matched)
                flow["scored_matched_stock_dates"] += len(matched)
                flow["scored_matched_nonempty_dates"] += bool(len(matched))
                for i, accumulator in enumerate(absolute[key]):
                    mask = labels[members] == i
                    accumulator.add(day, returns[mask], missing[mask], limit[mask])
                pair = weights * returns[positions][None, None, :]
                daily[key] = (matched, pair, counts)
                for label, (left, right) in COMPARISONS.items():
                    positive, negative = portfolio(pair, counts, left), portfolio(pair, counts, right)
                    if positive is not None and negative is not None:
                        effects[key][label].add(day, (matched, positive - negative))
        for stratum, horizon in product(STRATA, HORIZONS):
            surge = daily.get(("E_SURGE", stratum, horizon))
            pullback = daily.get(("E_PULLBACK", stratum, horizon))
            if surge is None or pullback is None:
                continue
            for i, target in enumerate(interactions[(stratum, horizon)]):
                if surge[2][i] > 0 and pullback[2][i] > 0:
                    target.add(day, (pullback[0], pullback[1][:, i]), (surge[0], -surge[1][:, i]))
    event_cells = {event: {} for event in EVENTS}
    for event, stratum, horizon in combinations:
        key = (event, stratum, horizon)
        metrics = {name: value.finish(days) for name, value in zip(ARCHETYPES, absolute[key], strict=True)}
        flow = funnels[key]
        if (sum(x["n"] for x in metrics.values()) != flow["scored_absolute_stock_dates"]
                or flow["scored_matched_stock_dates"] + flow["matched_excluded_singleton_stock_dates"]
                != flow["scored_absolute_stock_dates"]
                or flow["scored_absolute_stock_dates"] + flow["right_censored_supported_plans"]
                + flow["all_stock_dates_on_excluded_unknown_exit_dates"] != flow["supported_open_proxy_plans"]):
            raise ValueError("outcome funnel accounting mismatch")
        event_cells[event].setdefault(stratum, {})[f"T{horizon}"] = {
            "absolute": metrics, "coverage": dict(flow),
            "contrasts": {label: value.finish(days, months, nmonths) for label, value in effects[key].items()},
        }
    cross = {stratum: {} for stratum in STRATA}
    for (stratum, horizon), targets in interactions.items():
        cross[stratum][f"T{horizon}"] = {
            label: target.finish(days, months, nmonths) for label, target in zip(ARCHETYPES, targets, strict=True)
        }
    return event_cells, cross, dict(nomination)


def confirmed(metric):
    a, b = (metric[key] for key in ("ci95", "stock_cluster_ci95"))
    return a is not None and b is not None and min(a[0], b[0]) > 0 and metric["positive_years"] >= 3


def excluded_direction(metric):
    a, b = (metric[key] for key in ("ci95", "stock_cluster_ci95"))
    return a is not None and b is not None and max(a[1], b[1]) <= 0


def verdict(event_cells):
    primary = {event: event_cells[event]["LOW_AMOUNT"]["T5"]["contrasts"] for event in EVENTS}
    inc_keys = ("D1_HIGH_SUPPORT", "D1_OVERNIGHT_FADER")
    inc_support = [{"event": event, "contrast": contrast} for event in EVENTS for contrast in inc_keys
                   if confirmed(primary[event][contrast]["P_minus_X"])]
    arch_support = [event for event in EVENTS if confirmed(primary[event]["BEST_VS_DUMPER"]["P_minus_X"])]
    d2_support = [event for event in EVENTS if confirmed(primary[event]["D2A_HIGH_VS_LOW"]["P_minus_X"])]
    # No practical equivalence margin was specified. Use positive exclusion evidence, not a null, for D2A-only.
    d2_only = bool(d2_support) and all(excluded_direction(primary[event][contrast]["P_minus_X"])
                                       for event in EVENTS for contrast in inc_keys)
    if d2_only:
        result = "D2A_ONLY_SUFFICIENT"
    elif arch_support:
        result = "CONFIRMED_2X2_ARCHETYPE"
    elif not d2_support and all(excluded_direction(primary[event]["BEST_VS_DUMPER"]["P_minus_X"]) for event in EVENTS):
        result = "REJECTED"
    else:
        result = "INCONCLUSIVE"
    return {"verdict": result, "D1_incremental_in_D2A": "YES" if inc_support else "NO",
            "best_vs_dumper_confirmed_events": arch_support, "d2a_high_vs_low_confirmed_events": d2_support,
            "incremental_support": inc_support,
            "D1_NO_meaning": "No confirmed positive increment under the frozen direction and gates; not equivalence."}
