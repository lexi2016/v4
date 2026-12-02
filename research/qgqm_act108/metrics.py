"""ACT-108 frozen daily factors, ranks and two-stage estimands."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil, isfinite

import numpy as np

SEED = 107
RAND_DRAWS = 199
CI_DRAWS = 1999
SIGNALS = ("QGQM_D1", "FIP_60", "COMBO_D1_FIP")
ARMS = ("BASE_TIGHT", *SIGNALS, "RAND_199")
COSTS = (40, 20)


@dataclass(slots=True)
class Row:
    day: str
    code: str
    tactic: str
    priority: int
    rank: int
    selected: bool
    industry: str
    d1: float
    upper: float
    leg: float
    prior_entry: str
    prior_exit: str
    prior_40: float
    prior_exit_date: str = ""
    fip: float = np.nan
    fip_pairs: int = 0
    hot: bool = False
    outcome: str = "UNRESOLVED"
    gross: float = np.nan

    def scoreable(self):
        return self.outcome == "UNBUYABLE" or isfinite(self.gross)

    def net(self, bp):
        if self.outcome == "UNBUYABLE":
            return 0.0
        return self.gross - bp / 10000


def rng():
    return np.random.Generator(np.random.PCG64(SEED))


def adjacent_returns(close):
    earlier, later = close[:-1], close[1:]
    valid = np.isfinite(earlier) & np.isfinite(later) & (earlier > 0) & (later > 0)
    ratios = np.divide(later, earlier, where=valid, out=np.full(earlier.shape, np.nan))
    return ratios - 1


def fip60(close, returns, d):
    if d < 61:
        return np.nan, 0
    # returns[t-1] corresponds to the return ending on exchange session t.
    window = returns[d - 61:d - 1]
    observed = window[np.isfinite(window)]
    ends = close[[d - 61, d - 1]]
    n = len(observed)
    if n < 45 or not np.all(np.isfinite(ends) & (ends > 0)):
        return np.nan, n
    direction = np.sign(ends[1] / ends[0] - 1)
    balance = np.count_nonzero(observed > 0) - np.count_nonzero(observed < 0)
    return float(direction * balance / n), n


def percentile_rank(values):
    values = np.asarray(values)
    if len(values) == 1:
        return np.array([0.5])
    order = np.argsort(values, kind="stable")
    sorted_values = values[order]
    breaks = np.r_[0, np.flatnonzero(sorted_values[1:] != sorted_values[:-1]) + 1, len(order)]
    ranks = np.empty(len(order))
    for lo, hi in zip(breaks[:-1], breaks[1:], strict=True):
        ranks[order[lo:hi]] = (lo + hi - 1) / (2 * (len(order) - 1))
    return ranks


def combo(d1, fip):
    common = np.isfinite(d1) & np.isfinite(fip)
    result = np.full(len(d1), np.nan)
    if np.any(common):
        result[common] = (percentile_rank(d1[common]) + percentile_rank(fip[common])) / 2
    return result


def groups(rows):
    by_key = defaultdict(list)
    for row in rows:
        by_key[row.day, row.tactic].append(row)
    result = []
    for (day, tactic), members in sorted(by_key.items()):
        ordered = sorted(members, key=lambda row: row.rank)
        k = sum(row.selected for row in ordered)
        if any(row.selected != (i < k) for i, row in enumerate(ordered)):
            raise ValueError("Frozen BASE membership does not match lowest same-tier ranks")
        if 0 < k < len(ordered):
            result.append((day, tactic, ordered, k))
    return result


def orders(rows, k, generator):
    d1 = np.asarray([row.d1 for row in rows])
    fip = np.asarray([row.fip for row in rows])
    base = np.arange(k)
    picks = {"BASE_TIGHT": base}
    fallbacks = {}
    for signal, exposures in zip(SIGNALS, (d1, fip, combo(d1, fip)), strict=True):
        missing = not np.all(np.isfinite(exposures))
        picks[signal] = base if missing else np.argsort(-exposures, kind="stable")[:k]
        fallbacks[signal] = missing
    picks["RAND_199"] = np.asarray([generator.choice(len(rows), k, replace=False) for _ in range(RAND_DRAWS)])
    return picks, fallbacks


def number(value):
    return float(value) if isfinite(value) else None


def summary(values):
    a = np.asarray(values, dtype=float)
    if a.size == 0:
        return dict(n=0, mean=None, median=None, win_rate=None, ES05=None)
    n_tail = ceil(0.05 * len(a))
    return dict(n=len(a), mean=float(np.mean(a)), median=float(np.median(a)),
                win_rate=float(np.mean(a > 0)), ES05=float(np.mean(np.partition(a, n_tail - 1)[:n_tail])))


def correlation(x, y):
    if len(x) <= 1 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    return float(np.corrcoef(percentile_rank(x), percentile_rank(y))[0, 1])


def month_index(iso_dates):
    return np.asarray([(int(day[:4]) - 2020) * 12 + int(day[5:7]) - 1 for day in iso_dates], dtype=int)


def month_draws():
    starts = rng().integers(0, 46, size=(CI_DRAWS, 16))
    return (starts[..., None] + np.arange(3)).reshape(CI_DRAWS, 48)


def month_means(dates, values, draws):
    x = month_index(dates)
    d = np.bincount(x, minlength=48)[draws].sum(axis=1)
    n = np.bincount(x, weights=values, minlength=48)[draws].sum(axis=1)
    return np.divide(n, d, where=d > 0, out=np.full(CI_DRAWS, np.nan))


def interval(draws):
    valid = draws[np.isfinite(draws)]
    return dict(CI95=np.quantile(valid, [0.025, 0.975]).tolist() if valid.size else None,
                draws=CI_DRAWS, valid=len(valid))


def tail_features(rows, values):
    n = ceil(0.10 * len(rows))
    ordered = np.argsort(values, kind="stable")
    result = {}
    for key, indexes in (("top10pct", ordered[-n:] if n else []), ("bottom10pct", ordered[:n])):
        feature_means = {}
        for name, attr in (("d1_s_score", "d1"), ("FIP_60", "fip"),
                           ("current_upper_shadow", "upper"), ("parent_leg_ratio", "leg")):
            finite = [getattr(rows[i], attr) for i in indexes if isfinite(getattr(rows[i], attr))]
            feature_means[name] = {"n": len(finite), "mean": float(np.mean(finite)) if finite else None}
        result[key] = dict(n=n, features=feature_means)
    return result


def part_a(rows):
    d1 = np.asarray([row.d1 for row in rows])
    fip = np.asarray([row.fip for row in rows])
    factors = dict(zip(SIGNALS, (d1, fip, combo(d1, fip)), strict=True))
    hot = np.asarray([row.hot for row in rows])
    filled = np.asarray([isfinite(row.gross) for row in rows])
    net40 = np.asarray([row.net(40) for row in rows])
    blocks = month_draws()
    result = {}
    for label, cohort in (("ALL", np.ones(len(rows), dtype=bool)), ("L2_HOT20", hot)):
        report = {}
        for factor, values in factors.items():
            ix = np.flatnonzero(cohort & filled & np.isfinite(values))
            ix = ix[np.argsort(values[ix], kind="stable")]
            q = np.array_split(ix, 5)
            buckets = {}
            for i, batch in enumerate(q, 1):
                batch_rows = [rows[j] for j in batch]
                r40 = net40[batch]
                buckets[f"Q{i}"] = dict(
                    metrics_40bp=summary(r40), metrics_20bp=summary(r40 + 0.002),
                    Spearman_IC_40bp=correlation(values[batch], r40),
                    score_min=number(values[batch[0]]) if len(batch) else None,
                    score_max=number(values[batch[-1]]) if len(batch) else None,
                )
                if i in (1, 5):
                    buckets[f"Q{i}"]["residual_tails"] = tail_features(batch_rows, r40)
            lo, hi = q[0], q[-1]
            ldraw, hdraw = [month_means([rows[i].day for i in cut], net40[cut], blocks) for cut in (lo, hi)]
            report[factor] = dict(
                n_cohort=int(cohort.sum()), n_filled=int(np.count_nonzero(cohort & filled)),
                n_scorable=len(ix), n_filled_factor_unknown=int(np.count_nonzero(cohort & filled & ~np.isfinite(values))),
                Spearman_IC_40bp=correlation(values[ix], net40[ix]), quintiles=buckets,
                Q5_minus_Q1_40bp=float(net40[hi].mean() - net40[lo].mean()) if len(lo) and len(hi) else None,
                month_block=interval(hdraw - ldraw),
            )
        result[label] = report
    return result


def lottery_metrics(plans, bp):
    daily = {}
    slots = []
    fill = []
    switched = 0
    count = 0
    for day, rows, k, selected in plans:
        r = np.asarray([row.net(bp) for row in rows])[selected]
        traded = np.asarray([row.outcome != "UNBUYABLE" for row in rows])[selected]
        prior = daily.get(day)
        total = r.sum(axis=-1)
        daily[day] = (total, k) if prior is None else (prior[0] + total, prior[1] + k)
        slots.append(r)
        fill.append(traded)
        switched += np.count_nonzero(selected >= k)
        count += selected.size
    per_day = np.asarray([total / k for total, k in daily.values()]).T
    slot_values = np.concatenate(slots, axis=-1)
    fills = np.concatenate(fill, axis=-1)
    if per_day.ndim == 1:
        return dict(daily=summary(per_day), slots=summary(slot_values), trade=summary(slot_values[fills]),
                    swap_ratio=switched / count), per_day
    def trial_mean(dictionaries):
        return {key: float(np.mean([d[key] for d in dictionaries if d[key] is not None]))
                if any(d[key] is not None for d in dictionaries) else None for key in dictionaries[0]}
    return dict(daily=trial_mean([summary(x) for x in per_day]), slots=trial_mean([summary(x) for x in slot_values]),
                trade=trial_mean([summary(x[m]) for x, m in zip(slot_values, fills, strict=True)]),
                swap_ratio=switched / count), np.mean(per_day, axis=0)


def paired_stock(plans, arm, ref, bp):
    slots = Counter()
    for day, _, k, _ in plans:
        slots[day] += k
    totals = defaultdict(float)
    for day, rows, _, choices in plans:
        n = len(rows)
        arms = []
        for key in (arm, ref):
            pick = choices[key]
            frequency = np.bincount(pick.ravel(), minlength=n)
            arms.append(frequency / (len(pick) if pick.ndim == 2 else 1))
        for row, difference in zip(rows, arms[0] - arms[1], strict=True):
            totals[row.code] += difference * row.net(bp) / (slots[day] * len(slots))
    weights = np.asarray([totals[code] for code in sorted(totals)])
    draws = rng().integers(0, len(weights), size=(CI_DRAWS, len(weights)))
    return {**interval(weights[draws].sum(axis=1)), "stocks": len(weights)}


def part_b(boundary):
    generator = rng()
    plans = []
    missing_days = set()
    fallbacks = Counter()
    common_signal = []
    for day, _, rows, k in boundary:
        choices, fallback = orders(rows, k, generator)
        fallbacks.update(key for key, missing in fallback.items() if missing)
        plans.append((day, rows, k, choices))
        if not all(row.scoreable() for row in rows):
            missing_days.add(day)
        if not any(fallback.values()):
            common_signal.append((day, rows, k, choices))
    report = dict(
        boundary_groups=len(boundary), boundary_days=len({x[0] for x in boundary}),
        boundary_rows=sum(len(x[2]) for x in boundary), fallback_groups={key: fallbacks[key] for key in SIGNALS},
        all_signals_complete_groups=len(common_signal), unscorable_outcome_days=len(missing_days),
    )
    block_draws = month_draws()
    for key, sample in (("ALL", plans), ("ALL_SIGNALS_COMPLETE", common_signal)):
        clean = [plan for plan in sample if plan[0] not in missing_days]
        dates = list(dict.fromkeys(plan[0] for plan in clean))
        subset = dict(groups=len(clean), days=len(dates), planned_slots=sum(x[2] for x in clean))
        for bp in COSTS:
            quantities, values = {}, {}
            if not clean:
                subset[str(bp)] = dict(arms={}, contrasts={})
                continue
            for arm in ARMS:
                per_arm = [(day, rows, k, selected[arm]) for day, rows, k, selected in clean]
                quantities[arm], values[arm] = lottery_metrics(per_arm, bp)
            contrasts = {}
            for arm in ARMS:
                contrasts[arm] = {}
                for ref in ("BASE_TIGHT", "RAND_199"):
                    difference = values[arm] - values[ref]
                    contrasts[arm][ref] = dict(delta=float(np.mean(difference)),
                                               month_block=interval(month_means(dates, difference, block_draws)),
                                               whole_stock=paired_stock(clean, arm, ref, bp))
            subset[str(bp)] = dict(arms=quantities, contrasts=contrasts)
        report[key] = subset
    return report


def verdicts(a, b):
    outcomes = {}
    costs = b["ALL"]["40"]
    def sign(signal):
        if signal is None:
            return None
        if signal[0] > 0:
            return 1
        return -1 if signal[1] < 0 else 0
    for arm in SIGNALS:
        pa = sign(a["ALL"][arm]["month_block"]["CI95"])
        compares = costs["contrasts"].get(arm, {})
        signs = {ref: (sign(r["month_block"]["CI95"]), sign(r["whole_stock"]["CI95"]))
                 for ref, r in compares.items()}
        es = {ref: {basis: (costs["arms"][arm][basis]["ES05"] - costs["arms"][ref][basis]["ES05"])
                    if None not in (costs["arms"][arm][basis]["ES05"], costs["arms"][ref][basis]["ES05"]) else None
                    for basis in ("daily", "trade")} for ref in compares}
        discord = any((time == 1) != (stock == 1) for time, stock in signs.values())
        es_ok = bool(es) and all(v is not None and v >= -0.01 for pair in es.values() for v in pair.values())
        decision = "INCONCLUSIVE"
        if not discord and pa == 1 and signs and all(x == (1, 1) for x in signs.values()) and es_ok:
            decision = "PROMOTE_TO_RESEARCH_CANDIDATE"
        elif arm == "QGQM_D1" and not discord and pa in (-1, 0) and "RAND_199" in signs and signs["RAND_199"][0] != 1:
            decision = "KILL_D1_SELECTION_LINE"
        outcomes[arm] = dict(verdict=decision, Part_A_sign=pa, Part_B_signs=signs,
                             ES05_change=es, ES05_limit_pass=es_ok, dependence_conflict=discord)
    return outcomes
