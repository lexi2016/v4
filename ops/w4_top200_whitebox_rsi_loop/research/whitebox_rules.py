"""Frozen, interpretable thresholds and ordered same-close decisions."""
from __future__ import annotations

import operator

import numpy as np

from whitebox_account import SLOTS
from whitebox_features import summary

OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq}
PAINS = {
    "UNDERWATER_POS250_HIGH": [["POS250", ">", .6], ["WHITE_BIAS", "<", 0.], ["WHITE_GT_YELLOW", "==", 0.]],
    "VOLUME_UPPER_SHADOW_EXHAUSTION": [["VR20", ">=", 1.8], ["UP_SHADOW_RATIO", ">=", .4], ["CLV", "<=", .6]],
    "HIGH_RESID_CHASE": [["POS250", ">", .6], ["RESID_PCT", ">", .8]],
    "HIGH_ILLIQUID_WEAK_CLOSE": [["AMT20_PCT", "<=", 1 / 3], ["ASYM_ILLIQ", ">=", 1.], ["CLV", "<", .3]],
    "WHITE_BIAS_OVEREXTENSION": [["WHITE_BIAS", ">", .12], ["POS250", ">", .6]],
}
B_CONDITIONS = [
    {"name": "MID_LOW_POSITION_AND_RESIDUAL", "all": [["POS250", "<=", .6], ["RESID_PCT", "<=", .6]]},
    {"name": "DRY_PULLBACK", "all": [["MA3_VOL_OVER_MA20_VOL", "<=", .9],
                                     ["PULLBACK_FROM_HIGH20", "<=", -.04]]},
    {"name": "WHITE_ABOVE_YELLOW_NEAR_SUPPORT", "all": [
        ["WHITE_GT_YELLOW", "==", 1.], ["WHITE_BIAS", ">=", -.06], ["YELLOW_BIAS", ">=", -.04],
    ]},
    {"name": "LIQUIDITY_AND_ABSORPTION", "all": [["AMT20_PCT", ">", 1 / 3], ["ASYM_ILLIQ", "<=", 1.]]},
]
C_CONDITIONS = [
    {"name": "HIGH_POSITION_TREND", "all": [["POS250", ">", .6], ["WHITE_GT_YELLOW", "==", 1.]]},
    {"name": "UP_CLOSE_WITH_IMPULSE", "all": [["RET_1D", ">=", .025], ["VR20", ">=", 1.3]]},
    {"name": "STRONG_CLOSE_WITHOUT_UPPER_SHADOW", "all": [["CLV", ">=", .7], ["UP_SHADOW_RATIO", "<=", .25]]},
    {"name": "TRADEABLE_AMOUNT_PROXY", "all": [["AMT20_PCT", ">", 1 / 3]]},
]
SORTS = {
    "B": [["ASYM_ILLIQ", "asc"], ["RESID_PCT", "asc"], ["TS_CODE", "asc"]],
    "C": [["RET_1D", "desc"], ["CLV", "desc"], ["TS_CODE", "asc"]],
}
MUTATIONS = {
    "A": ("A_MANDATORY_NON_TREND_FILTER", ["UNDERWATER_POS250_HIGH", "WHITE_GT_YELLOW", "==", 0.]),
    "B": ("TIGHTEN_PULLBACK_VOLUME", ["DRY_PULLBACK", "MA3_VOL_OVER_MA20_VOL", "<=", .75]),
    "C": ("TIGHTEN_UPPER_SHADOW", ["STRONG_CLOSE_WITHOUT_UPPER_SHADOW", "UP_SHADOW_RATIO", "<=", .15]),
}


def group_mask(features, clauses, axis):
    sample = next(iter(features.values()))[axis]
    valid = np.ones(sample.shape, dtype=bool)
    for name, comparison, boundary in clauses:
        value = features[name][axis]
        valid &= np.isfinite(value) & OPS[comparison](value, boundary)
    return valid


def autopsy(stage, features, result, pure, split):
    import pandas as pd

    indexes, symbols = pure["signal"], pure["code"]
    local = indexes - stage.start
    strict, legacy = result.strict[local, symbols], result.legacy[local, symbols]
    h5, h10 = result.h5[local, symbols], result.h10[local, symbols]
    pool = stage.tape.common_pool[stage.start:stage.stop]
    observed_daily = (np.isfinite(result.strict) & pool).sum(axis=1)
    winners_daily = np.nansum(result.strict, axis=1)
    base_daily = np.divide(winners_daily, observed_daily, out=np.full(len(pool), np.nan),
                           where=observed_daily > 0)
    regime = stage.raw_regimes[indexes]
    axis = (indexes, symbols)
    white = features["WHITE_GT_YELLOW"][axis]
    pos = features["POS250"][axis]
    amount, resid = features["AMT20_PCT"][axis], features["RESID_PCT"][axis]
    volume = features["VR20"][axis]
    categories = {
        "WHITE_YELLOW": np.select([white == 1, white == 0], ["TREND", "UNDERWATER"], default="UNKNOWN"),
        "POS250": np.select([pos < .2, pos <= .6, pos > .6], ["LOW", "MID", "HIGH"], default="UNKNOWN"),
        "VOLUME_VR20": np.select([volume <= .8, volume < 1.5, volume >= 1.5],
                                 ["CONTRACTED", "NORMAL", "EXPANDED"], default="UNKNOWN"),
        "AMT20": np.select([amount <= 1 / 3, amount <= 2 / 3, amount > 2 / 3],
                           ["SMALL", "MID", "LARGE"], default="UNKNOWN"),
        "RESID_MOM_60": np.select([resid <= .2, resid <= .8, resid > .8],
                                  ["LOW", "MID", "HIGH"], default="UNKNOWN"),
    }
    profiles = {"ALL": np.full(len(indexes), "ALL", dtype="<U7"), **categories}
    composite = pd.DataFrame(categories).agg("|".join, axis=1).to_numpy()
    profiles["FIVE_DIMENSION_CELL"] = composite
    shot_totals = {(arm, rs): int(((pure["arm"] == arm) & (regime == rs)).sum())
                   for arm in np.unique(pure["arm"]) for rs in ("R1", "R2", "R3", "R4", "R5")}
    rows, candidates = [], []
    for dimension, bucket in profiles.items():
        grouped = pd.DataFrame({"arm": pure["arm"], "regime": regime, "bucket": bucket})
        for (arm, rs, name), take in grouped.groupby(["arm", "regime", "bucket"], sort=True).indices.items():
            total = shot_totals[(arm, rs)]
            rows.append(account_cell(split, arm, rs, dimension, name, take, total, strict,
                                     legacy, h5, h10, base_daily[local]))
    for name, clauses in PAINS.items():
        selected = group_mask(features, clauses, axis)
        selected_index = np.flatnonzero(selected)
        if selected_index.size:
            candidates.append(account_cell(split, "BOTH_PURE_TOP5", "ALL", "PREDECLARED_PAIN", name,
                                           selected_index, len(indexes), strict, legacy, h5, h10,
                                           base_daily[local]))
        for arm in np.unique(pure["arm"]):
            for rs in ("R1", "R2", "R3", "R4", "R5"):
                total = shot_totals[(arm, rs)]
                take = np.flatnonzero(selected & (pure["arm"] == arm) & (regime == rs))
                if total and take.size:
                    rows.append(account_cell(split, arm, rs, "PREDECLARED_PAIN", name, take, total,
                                             strict, legacy, h5, h10, base_daily[local]))
    control = account_cell(split, "BOTH_PURE_TOP5", "ALL", "ALL", "ALL", np.arange(len(indexes)),
                           len(indexes), strict, legacy, h5, h10, base_daily[local])
    return rows + candidates + [control], candidates, control


def account_cell(split, arm, regime, dimension, bucket, take, total, strict, legacy, h5, h10, baseline):
    observed = np.isfinite(strict[take])
    expected = baseline[take][observed]
    observed_num = int(observed.sum())
    hit_count = int(np.nansum(strict[take]))
    precision = hit_count / observed_num if observed_num else None
    null_precision = float(expected.mean()) if len(expected) else None
    cell = {"split": split, "arm": arm, "regime": regime, "profile_dimension": dimension,
            "profile_bucket": bucket, "selected": len(take), "shot_share": len(take) / total if total else None,
            "top200_observed": observed_num, "top200_hits": hit_count, "top200_hit_rate": precision,
            "top200_expected_rate": null_precision,
            "top200_lift": precision / null_precision if null_precision else None,
            "legacy_top200_observed": int(np.isfinite(legacy[take]).sum()),
            "legacy_top200_hits": int(np.nansum(legacy[take]))}
    for key, value in (("H5", h5), ("H10", h10)):
        stats = summary(value[take])
        for metric in ("n", "mean", "win_rate", "p5"):
            cell[f"{key}_{metric}"] = stats[metric]
    return cell


def r1_rules(candidates, control):
    enough = [x for x in candidates if min(x["H5_n"], x["H10_n"]) >= 30]
    ranked = sorted(enough, key=lambda x: (x["H10_p5"], x["H5_p5"], x["profile_bucket"]))
    if len(ranked) < 3:
        raise ValueError("R1_FEWER_THAN_THREE_SUPPORTED_RESIDUALS")
    pains = [
        {**row, "rank_by_adverse_h10_p5": rank,
         "h10_p5_delta_vs_incumbent_top5": row["H10_p5"] - control["H10_p5"],
         "h5_p5_delta_vs_incumbent_top5": row["H5_p5"] - control["H5_p5"]}
        for rank, row in enumerate(ranked[:3], 1)
    ]
    a = [{"name": row["profile_bucket"], "reject_all": PAINS[row["profile_bucket"]]}
         for row in pains[:2] if row["h10_p5_delta_vs_incumbent_top5"] < 0.]
    if not a:
        # Selection here is an explicitly weaker hypothesis, so it is tested
        # as a challenger rather than attributed to incumbent harm.
        a = [{"name": pains[0]["profile_bucket"], "reject_all": PAINS[pains[0]["profile_bucket"]]}]
    return {"A": a, "B": B_CONDITIONS, "C": C_CONDITIONS}, pains


def gate_a(stage, features, rules):
    gate = stage.tape.common_pool.copy()
    axis = slice(stage.start, stage.stop)
    for rule in rules:
        gate[axis] &= ~group_mask(features, rule["reject_all"], axis)
    return gate


def pick_whitebox(stage, features, rules, kind):
    axis = slice(stage.start, stage.stop)
    candidates = stage.tape.common_pool[axis].copy()
    for rule in rules:
        candidates &= group_mask(features, rule["all"], axis)
    keys = SORTS[kind]
    plans = []
    for row, accepts in enumerate(candidates):
        ids = np.flatnonzero(accepts)
        d = row + stage.start
        sort_keys = [ids]
        for name, direction in reversed(keys[:-1]):
            value = features[name][d, ids]
            sort_keys.append(value if direction == "asc" else -value)
        order = np.lexsort(sort_keys)
        plans.append((tuple(map(int, ids[order[:SLOTS]])),))
    return tuple(plans), int(candidates.sum())


def mutate(specs, left_tail):
    from copy import deepcopy

    # Compare only executed R2 exits. A single change is selected by worst
    # verified P5 in the missed-Top200 cohort, with code order as stable tie.
    available = [x for x in left_tail if x["miss_p5"] is not None and x["miss_n"] >= 20]
    if not available:
        raise ValueError("R2_INSUFFICIENT_MISSED_TOP200_EXIT_EVIDENCE")
    winner = min(available, key=lambda x: (x["miss_p5"], x["arm"]))
    kind = winner["arm"][0]
    method, change = MUTATIONS[kind]
    proposed = deepcopy(specs[kind])
    name, clause, comparator, threshold = change
    before = deepcopy(proposed)
    if kind == "A":
        exists = next((x for x in proposed if x["name"] == name), None)
        if exists is None:
            proposed.append({"name": name, "reject_all": PAINS[name]})
        else:
            method = "BROADER_HIGH_POSITION_WEAK_WHITE_LINE_REJECTION"
            exists["reject_all"] = [item for item in exists["reject_all"] if item[0] != clause]
    else:
        group = next(x for x in proposed if x["name"] == name)
        condition = next(x for x in group["all"] if x[0] == clause)
        condition[:] = [clause, comparator, threshold]
    if len(proposed) > 4 or proposed == before:
        raise ValueError("RULE_MUTATION_NOT_SINGLE_EFFECTIVE_CHANGE")
    return kind, proposed, {"mutation": method, "source_r2_result": winner,
                            "before": before, "after": proposed}
