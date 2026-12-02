"""Paired ACT-105 research metrics and fixed month-block uncertainty estimates."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import product

import numpy as np

from .engine import ARMS, net_return

WINDOWS = {"2019-2023": 2019, "2020-2023": 2020}
COSTS = (20, 40)
METRICS = ("mean_net", "median_net", "mean_excess_pool_ew", "mean_daily_capital_efficiency",
           "win_rate", "ES05")
BOOTSTRAP_DRAWS, BOOTSTRAP_SEED = 1_999, 105
BENCHMARK_FIELDS = ("benchmark_gross_return", "gross_return", "holding_sessions")


@dataclass(frozen=True)
class Sample:
    years: np.ndarray
    months: np.ndarray
    labels: np.ndarray
    gross: np.ndarray
    baseline: np.ndarray
    holding: np.ndarray


def event_outcomes(tape, event, benchmark):
    if event.entry_status != "FILLED":
        return ()
    open_index, close_index = benchmark
    entry = event.day + 1
    buy_open = tape.opening[entry, event.col]
    result = []
    for outcome in event.exits:
        if outcome.status != "EXIT_FILLED":
            result.append((None,) * 3)
            continue
        price_series = open_index if outcome.phase == "OPEN" else close_index
        ew = price_series[outcome.day] / open_index[entry] - 1
        result.append((float(ew) if np.isfinite(ew) else None, float(outcome.price / buy_open - 1),
                       outcome.day - entry + 1))
    return tuple(result)


def build_sample(tape, events, benchmark):
    reasons = Counter()
    valid = []
    for event in events:
        if event.entry_status != "FILLED":
            reasons[event.entry_status] += 1
            continue
        invalid = {x.status for x in event.exits if x.status != "EXIT_FILLED"}
        if invalid:
            for reason in invalid:
                reasons[reason] += 1
            continue
        out = event_outcomes(tape, event, benchmark)
        if any(leg[0] is None for leg in out):
            reasons["POOL_EW_UNAVAILABLE"] += 1
            continue
        valid.append((event, np.asarray(out)))
    if not valid:
        return None, dict(reasons)
    events, values = zip(*valid, strict=True)
    array = np.stack(values)
    return Sample(np.asarray([int(tape.dates[e.day][:4]) for e in events]),
                  np.asarray([tape.dates[e.day + 1][:7] for e in events]),
                  np.asarray([(e.regime, e.season, e.amp) for e in events]),
                  array[:, :, 1], array[:, :, 0], array[:, :, 2]), dict(reasons)


def _metrics(net, baseline, holding):
    count = len(net)
    if not count:
        return dict(n=0, **dict.fromkeys(METRICS))
    tail = max(1, (count + 19) // 20)
    return {
        "n": count,
        "mean_net": float(np.mean(net)),
        "median_net": float(np.median(net)),
        "mean_excess_pool_ew": float(np.mean(net - baseline)),
        "mean_daily_capital_efficiency": float(np.mean(net / holding)),
        "win_rate": float(np.mean(net > 0)),
        "ES05": float(np.partition(net, tail - 1)[:tail].mean()),
    }


def _bootstrap_arm(net, baseline, holding, columns, counts):
    # Multinomial month frequencies are identical across arms, preserving pairing.
    n_months = counts.shape[1]
    linear = np.vstack((net, net - baseline, net / holding, (net > 0).astype(float)))
    sums = np.column_stack([np.bincount(columns, weights=field, minlength=n_months) for field in linear])
    totals = counts @ np.bincount(columns, minlength=n_months)
    fixed = (counts @ sums) / totals[:, None]
    ranks = np.argsort(net, kind="stable")
    sorted_net, sorted_cols = net[ranks], columns[ranks]
    out = np.empty((len(counts), len(METRICS)))
    out[:, (0, 2, 3, 4)] = fixed
    for i in range(0, len(counts), 32):
        j = min(i + 32, len(counts))
        weights = counts[i:j, sorted_cols]
        cumulative = np.cumsum(weights, axis=1)
        left = (totals[i:j] - 1) // 2
        right = totals[i:j] // 2
        out[i:j, 1] = (sorted_net[(cumulative > left[:, None]).argmax(axis=1)]
                       + sorted_net[(cumulative > right[:, None]).argmax(axis=1)]) / 2
        cutoff = ((totals[i:j] + 19) // 20)[:, None]
        take = np.maximum(0, np.minimum(weights, cutoff - cumulative + weights))
        out[i:j, 5] = (take * sorted_net).sum(axis=1) / cutoff[:, 0]
    return out


def bootstrap(net, baseline, holding, months):
    month_names, columns = np.unique(months, return_inverse=True)
    comparators = [(i, 0) for i in range(1, 6)] + [(i, 1) for i in range(2, 6)]
    audit = {"unit": "entry calendar month", "seed": BOOTSTRAP_SEED, "draws": BOOTSTRAP_DRAWS,
             "months": month_names.tolist(), "paired": True, "comparisons": {}}
    sampled = None
    if len(month_names) >= 2:
        generator = np.random.default_rng(BOOTSTRAP_SEED)
        bag = generator.multinomial(len(month_names), np.full(len(month_names), 1 / len(month_names)),
                                    size=BOOTSTRAP_DRAWS)
        sampled = [_bootstrap_arm(net[:, i], baseline[:, i], holding[:, i], columns, bag) for i in range(6)]
    for i, j in comparators:
        name = f"E{i}_minus_E{j}"
        if sampled is None:
            audit["comparisons"][name] = dict.fromkeys(METRICS)
        else:
            lower, upper = np.percentile(sampled[i] - sampled[j], [2.5, 97.5], axis=0)
            audit["comparisons"][name] = {metric: [float(lo), float(hi)] for metric, lo, hi in
                                          zip(METRICS, lower, upper, strict=True)}
    return audit


def assess(sample):
    windows = {}
    if sample is None:
        return windows
    for name, first in WINDOWS.items():
        include = sample.years >= first
        years = sample.years[include]
        months, labels = sample.months[include], sample.labels[include]
        baseline, hold = sample.baseline[include], sample.holding[include]
        by_cost = {}
        for bps in COSTS:
            net = net_return(sample.gross[include], bps)
            overview = {key: _metrics(net[:, idx], baseline[:, idx], hold[:, idx]) for idx, key in enumerate(ARMS)}
            annual = {}
            for year in range(first, 2024):
                this_year = years == year
                annual[str(year)] = {
                    key: {**_metrics(net[this_year, idx], baseline[this_year, idx], hold[this_year, idx]),
                          "wins": int(np.count_nonzero(net[this_year, idx] > 0)),
                          "losses": int(np.count_nonzero(net[this_year, idx] < 0)),
                          "flat": int(np.count_nonzero(net[this_year, idx] == 0))}
                    for idx, key in enumerate(ARMS)
                }
            strata = {}
            for cell in product(("LOW", "MID"), ("HOT", "COLD"), ("LOW", "MID", "HIGH")):
                subset = (labels == np.asarray(cell)).all(axis=1)
                strata["/".join(cell)] = {ARMS[idx]: _metrics(net[subset, idx], baseline[subset, idx], hold[subset, idx])
                                          for idx in (0, 1, 5)}
            by_cost[str(bps)] = {"overview": overview, "annual": annual, "strata": strata,
                                 "month_bootstrap_95ci": bootstrap(net, baseline, hold, months)}
        windows[name] = {"paired_count": int(include.sum()), "by_cost_bps": by_cost}
    return windows
