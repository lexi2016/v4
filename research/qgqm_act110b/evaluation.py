"""Paired D2 persistence and event inference with frozen research-only gates."""
from collections import Counter
from dataclasses import dataclass, field
from itertools import product

import numpy as np

from research.qgqm_act107a.engine import DERANGEMENTS, SEED, averages
from research.qgqm_act107a.evaluate import RESAMPLES, contrast, interval, mean, periods, row_means

from .engine import DIRECTION, EVENTS, FIRST_EVAL, HORIZONS, TRAITS, buckets, deranged, predict, profiles, ranks

STRATA = ("FULL", "SMALL_HIGH_ELASTIC")
METRICS = ("Q5_minus_Q1", "Delta_Spread_XP")


def rng():
    return np.random.Generator(np.random.PCG64(SEED))


def classify_stage1(contrasts):
    time = [value["ci95"] for value in contrasts.values()]
    if any(ci is not None and ci[1] <= 0 for ci in time):
        return "REJECTED"
    if any(ci is None or ci[0] <= 0 for ci in time):
        return "INCONCLUSIVE"
    return "SUPPORT_RESEARCH_ONLY"


def stage1(tape, signals, progress):
    pairs = [(day, first, stop) for day, first, stop in periods(tape.dates, 3) if stop > first]
    if len(pairs) != 15 or tape.dates[pairs[0][1]] != "2020-04-01" or tape.dates[pairs[-1][2] - 1] != "2023-12-29":
        raise ValueError("wrong frozen quarterly targets")
    result = {}
    for trait in TRAITS:
        losses = {arm: [] for arm in ("B", "P", "X")}
        details = []
        random = rng()
        for day, first, stop in pairs:
            stat = profiles(tape, signals, day, trait)
            target, counts = averages(signals.values[trait][first:stop], 42 if trait == "D2A" else 3)
            supported = np.isfinite(target) & np.isfinite(stat.prediction)
            loss_x = np.full(len(tape.ids), np.nan)
            for members in stat.groups.values():
                donors = deranged(len(members), random)
                predictions = predict(stat.baseline[members], stat.residual[members][donors], trait)
                p_loss = np.square(predictions - target[members]).mean(axis=0)
                loss_x[members] = p_loss
            local = {"B": np.square(stat.baseline - target),
                     "P": np.square(stat.prediction - target), "X": loss_x}
            for arm, loss in local.items():
                losses[arm].append(np.where(supported, loss, np.nan))
            details.append({"anchor": tape.dates[day], "target_first": tape.dates[first],
                            "target_last": tape.dates[stop - 1], "target_sessions": stop - first,
                            "target_supported": int(np.isfinite(target).sum()),
                            "target_valid_observations": int(counts[supported].sum()),
                            "raw_profile_supported": stat.raw_qualified, "peer_groups": len(stat.groups),
                            "peer_fallback": dict(Counter(map(str, stat.fallback))),
                            "scored_stocks": int(supported.sum()),
                            "loss": {arm: mean(loss) for arm, loss in local.items()}})
        matrices = {arm: np.stack(rows) for arm, rows in losses.items()}
        effects = {key: contrast(matrices[arm] - matrices["P"], 2)
                   for key, arm in (("Delta_L1", "B"), ("Delta_L_XP", "X"))}
        result[trait] = {"verdict": classify_stage1(effects),
                         "loss": {arm: mean(row_means(value)) for arm, value in matrices.items()},
                         "contrasts": effects, "quarters": details}
        progress(f"STAGE1_{trait}_COMPLETE")
    return result


def time_intervals(days, values, month_index, nmonths):
    if not len(days):
        return None
    months = month_index[days]
    support = np.bincount(months, minlength=nmonths)
    sums = np.stack([np.bincount(months, weights=col, minlength=nmonths) for col in values.T])
    if len(np.flatnonzero(support)) < 6:
        return None
    starts = rng().integers(0, nmonths - 2, size=(RESAMPLES, (nmonths + 2) // 3))
    indices = (starts[:, :, None] + np.arange(3)).reshape(RESAMPLES, -1)[:, :nmonths]
    counts = support[indices].sum(axis=1)
    totals = sums[:, indices].sum(axis=-1)
    sample = np.divide(totals, counts, out=np.full_like(totals, np.nan), where=counts > 0)
    return [interval(row) for row in sample]


def stock_intervals(contributions, eligible, days):
    stocks = np.flatnonzero(eligible)
    if len(stocks) < 2 or not days:
        return None
    weights = contributions[:, stocks] / days
    samples = []
    random = rng()
    probability = np.full(len(stocks), 1 / len(stocks))
    for start in range(0, RESAMPLES, 128):
        draws = min(128, RESAMPLES - start)
        counts = random.multinomial(len(stocks), probability, size=draws)
        samples.append(counts @ weights.T)
    return [interval(col) for col in np.concatenate(samples).T]


def stats(table_returns, table_means):
    if not table_returns:
        return {key: None for key in ("mean_daily", "mean_pooled", "win_rate", "median", "ES05")} | {"n": 0}
    returns = np.concatenate(table_returns)
    worst = max(1, int(np.ceil(.05 * len(returns))))
    return {"mean_daily": float(np.mean(table_means)), "mean_pooled": float(returns.mean()),
            "win_rate": float(np.mean(returns > 0)), "median": float(np.median(returns)),
            "ES05": float(np.partition(returns, worst - 1)[:worst].mean()), "n": len(returns)}


@dataclass
class EventCell:
    nstocks: int
    days: list = field(default_factory=list)
    spread: list = field(default_factory=list)
    random_spread: list = field(default_factory=list)
    quintiles: list = field(default_factory=lambda: [[] for _ in range(5)])
    quintile_means: list = field(default_factory=lambda: [[] for _ in range(5)])
    coverage: Counter = field(default_factory=Counter)

    def __post_init__(self):
        self.stock = np.zeros((2, self.nstocks))
        self.eligible = np.zeros(self.nstocks, dtype=bool)
        self.trials = np.zeros(DERANGEMENTS)

    def add(self, day, members, returns, identity, random_identity):
        self.coverage["eligible_events"] += len(members)
        if len(members) < 5:
            self.coverage["fewer_than_5_events"] += len(members)
            self.coverage["nonempty_days_fewer_than_5"] += 1
            return
        real = buckets(ranks(identity, members))
        fake = buckets(ranks(random_identity, members))
        real_coefs = np.zeros(len(members))
        fake_coefs = np.zeros(len(members))
        for q, ordered in enumerate(real):
            dt = returns[ordered]
            self.quintiles[q].append(dt)
            self.quintile_means[q].append(dt.mean())
        for target, sign in ((0, 1), (4, -1)):
            real_coefs[real[target]] = sign / len(real[target])
            fake_coefs += sign * np.bincount(fake[target].ravel(), minlength=len(members)) / fake[target].size
        contributions = returns * real_coefs
        paired = returns * (real_coefs - fake_coefs)
        per_trial = returns[fake[0]].mean(axis=1) - returns[fake[4]].mean(axis=1)
        if not np.isclose(per_trial.mean(), (returns * fake_coefs).sum(), rtol=1e-11, atol=1e-14):
            raise ValueError("X replicate spread/contribution mismatch")
        self.days.append(day)
        self.spread.append(float(contributions.sum()))
        self.random_spread.append(float(per_trial.mean()))
        self.eligible[members] = True
        self.stock[0, members] += contributions
        self.stock[1, members] += paired
        self.trials += per_trial
        self.coverage["scored_events"] += len(members)

    def summarize(self, month_index, nmonths):
        spread, shuffled = np.asarray(self.spread), np.asarray(self.random_spread)
        delta = spread - shuffled
        monthly = time_intervals(self.days, np.column_stack((spread, delta)), month_index, nmonths)
        stock = stock_intervals(self.stock, self.eligible, len(self.days))
        q = {f"Q{5-i}": stats(returns, self.quintile_means[i]) for i, returns in enumerate(self.quintiles)}
        effects = {key: {"estimate": mean(vals), "ci95": None if monthly is None else monthly[i],
                         "stock_cluster_ci95": None if stock is None else stock[i]}
                   for i, (key, vals) in enumerate(zip(METRICS, (spread, delta), strict=True))}
        if self.days:
            p = effects[METRICS[0]]["estimate"]
            x = float(self.trials.mean() / len(self.days))
            if not (np.isclose(x, shuffled.mean(), atol=1e-14) and
                    np.isclose(p, q["Q5"]["mean_daily"] - q["Q1"]["mean_daily"], atol=1e-14) and
                    np.allclose(self.stock.sum(axis=1) / len(self.days), [p, delta.mean()], atol=1e-14)):
                raise ValueError("day, trial, quintile, and stock estimates disagree")
        else:
            x = None
        return {"quintiles": q, "contrasts": effects, "X_Q5_minus_Q1": x,
                "X_replicate_quantiles": interval(self.trials / len(self.days)) if self.days else None,
                "coverage": {"eligible_events": 0, "fewer_than_5_events": 0, "nonempty_days_fewer_than_5": 0,
                             "scored_events": 0, **self.coverage, "scored_days": len(self.days),
                             "scored_stocks": int(self.eligible.sum())}}


def event_coverage(tape, signals, first):
    output = {}
    for event in EVENTS:
        triggered = signals.triggers[event].copy()
        triggered[:first] = False
        entered = triggered & signals.buyable
        eligible = signals.gap_coverage if event == "E_GAP" else signals.surge_coverage
        output[event] = {"signal_input_unknown_stock_dates": int((~eligible[first:]).sum()),
                         "deduplicated_triggers": int(triggered.sum()),
                         "known_no_buy": int((triggered & signals.traded & ~signals.buyable).sum()),
                         "entry_unknown": int((triggered & ~signals.traded).sum()),
                         "eligible_at_entry": int(entered.sum()), "horizons": {}}
        for h in HORIZONS:
            status = "intra" if h == 0 else f"T{h}_40bp"
            mature = entered if h == 0 else entered[:-h]
            closing = signals.traded if h == 0 else signals.traded[h:]
            output[event]["horizons"][status] = {
                "right_censored": 0 if h == 0 else int(entered[-h:].sum()),
                "exit_unknown": int((mature & ~closing).sum()),
                "observed_exit": int((mature & closing).sum()),
            }
    return output


def keyed_horizon(h):
    return "intra" if h == 0 else f"T{h}_40bp"


def stage2(tape, signals, progress):
    start = tape.dates.index(FIRST_EVAL)
    months = np.asarray([(int(date[:4]) - 2020) * 12 + int(date[5:7]) - 1 for date in tape.dates])
    nmonths = int(months.max()) + 1
    nstocks = len(tape.ids)
    output = {"events": event_coverage(tape, signals, start), "traits": {}}
    for trait in TRAITS:
        random = rng()
        direction = DIRECTION[trait]
        cells = {key: EventCell(nstocks) for key in product(EVENTS, HORIZONS, STRATA)}
        audit = Counter()
        for day in range(start, len(tape.dates)):
            triggers = {event: signals.triggers[event][day] & signals.buyable[day] for event in EVENTS}
            if not any(flag.any() for flag in triggers.values()):
                continue
            stat = profiles(tape, signals, day, trait)
            finite = np.isfinite(stat.residual)
            any_event = np.logical_or.reduce(tuple(triggers.values()))
            selected = np.flatnonzero(finite & any_event)
            audit["event_days_with_entry"] += 1
            audit["profile_unknown_event_stock_days"] += int((any_event & ~finite).sum())
            if len(selected) < 5:
                # No slice/horizon can reach five if the union does not.
                for (event, h, pool), cell in cells.items():
                    if day + h >= len(tape.dates):
                        continue
                    support = triggers[event] & signals.traded[day + h] & finite
                    if pool == "SMALL_HIGH_ELASTIC":
                        support &= stat.slice_small_elastic
                    n = int(support.sum())
                    if n:
                        cell.coverage.update(eligible_events=n, fewer_than_5_events=n, nonempty_days_fewer_than_5=1)
                continue
            mapping = np.full(nstocks, -1, dtype=np.int32)
            mapping[selected] = np.arange(len(selected))
            wrong = np.full((DERANGEMENTS, len(selected)), np.nan)
            for members in stat.groups.values():
                recipient = mapping[members]
                hit = recipient >= 0
                if hit.any():
                    donors = deranged(len(members), random)
                    wrong[:, recipient[hit]] = direction * stat.residual[members[donors[:, hit]]]
                    audit["deranged_group_dates"] += 1
                    audit["total_deranged_mappings"] += DERANGEMENTS * len(members)
            if not np.isfinite(wrong).all():
                raise ValueError("incomplete identity mismatch scores")
            for (event, h, pool), cell in cells.items():
                if day + h >= len(tape.dates):
                    continue
                support = triggers[event][selected] & signals.traded[day + h, selected]
                if pool == "SMALL_HIGH_ELASTIC":
                    support &= stat.slice_small_elastic[selected]
                members = selected[support]
                if not len(members):
                    continue
                returns = tape.close[day + h, members] / tape.opening[day, members] - 1 - (.004 if h else 0)
                cell.add(day, members, returns, direction * stat.residual[members], wrong[:, support])
            if (day - start + 1) % 200 == 0:
                progress(f"STAGE2_{trait}_DAY={day - start + 1}")
        # Stable independent event/horizon reports make decisions and re-rendering inspectable.
        output["traits"][trait] = {"audit": dict(audit), "events": {
            event: {keyed_horizon(h): {pool: cells[event, h, pool].summarize(months, nmonths) for pool in STRATA}
                    for h in HORIZONS} for event in EVENTS}}
        progress(f"STAGE2_{trait}_COMPLETE")
    return output


def outcome_support(stage):
    def qualifies(cell):
        for effect in cell["contrasts"].values():
            t, s = effect["ci95"], effect["stock_cluster_ci95"]
            if t is None or t[0] <= 0 or s is None or s[0] < 0:
                return False
        return True

    keys = [(event, keyed_horizon(h)) for event, h in product(EVENTS, HORIZONS)]
    return [f"{event}/{key}" for event, key in keys if qualifies(stage["events"][event][key]["FULL"])]


def verdicts(stage_1, stage_2):
    result = {}
    for trait in TRAITS:
        passed = outcome_support(stage_2["traits"][trait])
        outcome = stage_1[trait]["verdict"]
        if outcome == "SUPPORT_RESEARCH_ONLY":
            outcome = "SUPPORT_RESEARCH_ONLY" if passed else "IDENTITY_ONLY_NO_OUTCOME"
        result[trait] = {"verdict": outcome, "stage2_qualified_outcomes_full_only": passed}
    return result
