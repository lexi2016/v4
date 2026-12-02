"""Spectrum of fixed-quota comparisons on the exact eligible parent tape."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil, fsum
import re

import numpy as np


FIRST, LAST = 20200102, 20231229
SEED, RAND_DRAWS, RESAMPLES = 107, 199, 1999
NO_FILL = {"ONE_PRICE_UP", "CONFIRMED_HALT", "PARENT_NO_SPENDABLE_CASH"}
LEGAL = re.compile(r"(?:60[0-9]{4}\.SH|(?:00|30)[0-9]{4}\.SZ)")


@dataclass
class Candidate:
    date: int
    code: str
    mask: int
    priority: int
    tight: float
    base_rank: int
    selected_parent: bool
    entry: str
    exit: str
    exit_date: int | None
    ratio: float | None
    s1_recent: bool
    leg_ratio: float | None
    score: float | None = None
    upper: float | None = None
    l2: str | None = None
    fallback: int = -1


def legal(code, approved):
    return code in approved and LEGAL.fullmatch(code) is not None


def groups(candidates):
    result = defaultdict(list)
    for item in candidates:
        result[item.date, item.priority, item.tight].append(item)
    for rows in result.values():
        rows.sort(key=lambda row: row.base_rank)
    return result


def select_group(scores, quota, rng):
    n = len(scores)
    base = tuple(range(quota))
    if not 0 <= quota <= n:
        raise ValueError("invalid frozen group quota")
    boundary = 0 < quota < n
    unknown = boundary and any(score is None for score in scores)
    if not boundary or unknown:
        return tuple(range(n)), base, [base] * RAND_DRAWS, unknown
    ranked = tuple(sorted(range(n), key=lambda i: (-scores[i], i)))
    random = [tuple(rng.permutation(n)[:quota]) for _ in range(RAND_DRAWS)]
    return ranked, ranked[:quota], random, unknown


def returns(row, bp):
    if row.exit.startswith("RIGHT_CENSORED"):
        return None
    if row.entry in NO_FILL:
        return 0.0
    if row.ratio is None:
        return None
    return row.ratio - 1 - bp / 10000


def original_cost_return(row):
    if row.exit.startswith("RIGHT_CENSORED"):
        return None
    if row.entry in NO_FILL:
        return 0.0
    if row.ratio is None:
        return None
    return row.ratio * 0.997 / 1.001 - 1


def day_value(rows, k, bp):
    values = [returns(row, bp) for row in rows]
    if k <= 0 or len(values) != k or any(x is None for x in values):
        return None
    return fsum(values) / k


def stats(values):
    if not values:
        return dict(n=0, mean=None, ES05=None, win_rate=None, median=None)
    a = np.asarray(values)
    tail = ceil(.05 * len(a))
    return dict(n=len(values), mean=float(np.mean(a)), ES05=float(np.mean(np.partition(a, tail - 1)[:tail])),
                win_rate=float(np.mean(a > 0)), median=float(np.median(a)))


def score_arms(cases, bp):
    result = {arm: [] for arm in ("BASE", "DNA", "RAND")}
    values = {}
    for trial in range(RAND_DRAWS):
        daily = {arm: [] for arm in result}
        slots = {arm: [] for arm in result}
        trades = {arm: [] for arm in result}
        for date, k, base, dna, rand in cases:
            rows = {"BASE": base, "DNA": dna, "RAND": rand[trial]}
            for arm in rows if trial == 0 else ("RAND",):
                selected = rows[arm]
                daily[arm].append(day_value(selected, k, bp))
                for row in selected:
                    value = returns(row, bp)
                    slots[arm].append(value)
                    if row.entry not in NO_FILL:
                        trades[arm].append(value)
        if trial == 0:
            values["BASE"], values["DNA"] = daily["BASE"], daily["DNA"]
        for arm in daily:
            if daily[arm]:
                result[arm].append(dict(daily=stats(daily[arm]), slots=stats(slots[arm]), trade=stats(trades[arm])))
        values.setdefault("RAND", []).append(daily["RAND"])

    def aggregate(multi, label):
        return {metric: (int(fsum(x[label][metric] for x in multi) / len(multi)) if metric == "n" and len(multi) == 1
                         else fsum(x[label][metric] for x in multi) / len(multi))
                if multi and all(x[label][metric] is not None for x in multi)
                else None for metric in ("n", "mean", "ES05", "win_rate", "median")}

    return {arm: {label: aggregate(multi, label) for label in ("daily", "slots", "trade")}
            for arm, multi in result.items()}, values


def percentile(values):
    return [float(x) for x in np.quantile(values, (.025, .975), method="linear")]


def month_bootstrap(dates, differences):
    # There are 48 chronological natural months, including empty months.
    months = [year * 100 + month for year in range(2020, 2024) for month in range(1, 13)]
    month_index = {month: i for i, month in enumerate(months)}
    sums = np.zeros(48)
    counts = np.zeros(48, dtype=int)
    for date, difference in zip(dates, differences, strict=True):
        loc = month_index[date // 100]
        sums[loc] += difference
        counts[loc] += 1
    rng = np.random.Generator(np.random.PCG64(SEED))
    starts = rng.integers(0, len(months) - 3 + 1, size=(RESAMPLES, len(months) // 3))
    draws = (starts[..., None] + np.arange(3)).reshape(RESAMPLES, len(months))
    denom = counts[draws].sum(axis=1)
    valid = denom > 0
    sample = sums[draws[valid]].sum(axis=1) / denom[valid]
    return dict(ci=percentile(sample) if len(sample) else None, draws=RESAMPLES, valid=int(valid.sum()),
                months_with_coverage=int(np.count_nonzero(counts)), width=3, method="NON_CIRCULAR_MOVING_MONTH_BLOCK")


def stock_bootstrap(cases, compare):
    # Resample stock identities as whole vectors of date/plan-weighted contributions.
    all_codes = sorted({row.code for _, _, base, dna, rand in cases
                        for rows in (base, dna, *(rand if compare == "RAND" else ())) for row in rows})
    totals = dict.fromkeys(all_codes, 0.0)
    slots = dict.fromkeys(all_codes, 0)
    for _, k, base, dna, rand in cases:
        rhs = [base] if compare == "BASE" else rand
        left_counts = Counter(row.code for row in dna)
        right_counts = Counter(row.code for rows in rhs for row in rows)
        members = {row.code: row for rows in (dna, *rhs) for row in rows}
        for code, row in members.items():
            signed = left_counts[code] * len(rhs) - right_counts[code]
            totals[code] += signed * returns(row, 40) / (len(rhs) * k * len(cases))
            slots[code] += 1
    if not all_codes:
        return dict(ci=None, draws=RESAMPLES, stocks=0, valid=0), totals, slots
    vector = np.array([totals[code] for code in all_codes])
    rng = np.random.Generator(np.random.PCG64(SEED))
    draws = rng.integers(0, len(all_codes), size=(RESAMPLES, len(all_codes)))
    values = vector[draws].sum(axis=1)
    return dict(ci=percentile(values), draws=RESAMPLES, stocks=len(all_codes), valid=RESAMPLES,
                method="WHOLE_SECURITY_DAY_WEIGHTED_CONTRIBUTION"), totals, slots


def sensitivities(dates, differences, totals, primary):
    quarterly = defaultdict(list)
    for date, difference in zip(dates, differences, strict=True):
        quarterly[date // 10000, ((date // 100) % 100 - 1) // 3 + 1].append(difference)
    omitted = {f"{y}Q{q}": fsum(v for date, v in zip(dates, differences, strict=True)
                                if (date // 10000, ((date // 100) % 100 - 1) // 3 + 1) != (y, q))
               / (len(dates) - len(items))
               for (y, q), items in quarterly.items() if len(dates) > len(items)}
    # Remove the whole signed, fixed- denominator contribution of each stock.
    without_stock = [primary - value for value in totals.values()]
    cut = ceil(.01 * len(differences))
    tail = sorted(differences)[:-cut] if cut else []
    return dict(remove_single_quarter=omitted, remove_single_stock=dict(
                count=len(without_stock), min=min(without_stock, default=None), max=max(without_stock, default=None),
                method="REMOVE_SIGNED_FIXED_PLAN_DENOMINATOR_CONTRIBUTION"),
                remove_top_1pct_positive_delta_days=dict(dropped=cut, mean=fsum(tail) / len(tail) if tail else None),
                nonzero_difference_days=sum(v != 0 for v in differences),
                nonzero_contribution_stocks=sum(v != 0 for v in totals.values()))


def delta_report(cases, values):
    result = {}
    dates = [c[0] for c in cases]
    for other in ("BASE", "RAND"):
        rhs = (values["BASE"] if other == "BASE" else [xs[0] if all(x == xs[0] for x in xs) else fsum(xs) / RAND_DRAWS
                 for xs in zip(*values["RAND"])])
        differences = [a - b for a, b in zip(values.get("DNA", []), rhs, strict=True)]
        primary = fsum(differences) / len(differences) if differences else None
        time = month_bootstrap(dates, differences)
        stock, totals, _ = stock_bootstrap(cases, other)
        if primary is not None and abs(fsum(totals.values()) - primary) > 1e-14:
            raise ValueError("daily/stock contributions fail to reconcile")
        result[other] = dict(delta40=primary, time_block_CI95=time, whole_stock_CI95=stock,
                             sensitivity=sensitivities(dates, differences, totals, primary) if cases else None)
    return result


def pearson(rows, field):
    good = [(row.score, getattr(row, field)) for row in rows
            if row.score is not None and getattr(row, field) is not None]
    if len(good) < 2:
        return dict(n=len(good), pearson=None, status="INSUFFICIENT_SUPPORT")
    a, b = np.asarray(good, dtype=float).T
    if np.min(a) == np.max(a) or np.min(b) == np.max(b):
        return dict(n=len(good), pearson=None, status="CONSTANT_INPUT")
    return dict(n=len(good), pearson=float(np.corrcoef(a, b)[0, 1]), status="DESCRIPTIVE_ONLY")
