"""Frozen V2.2 cooldown, reference, scoring, and descriptive aggregation."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from statistics import mean

import numpy as np

from market import AXES, K, breadth_at, sha, strata, valid

PROTOCOL = "DIAGNOSTIC_AND_CONDITIONAL_STABILITY_ONLY"
INFERENCE = "INCONCLUSIVE_CONDITIONAL_STABILITY_ONLY"
AGE_BINS = ("AGE_SHORT", "AGE_MID", "AGE_LONG")
PRIOR = dict(zip(AGE_BINS, (1.0, 0.5, 0.25), strict=True))
SEED_TEXT = "ACT101_V22_COND_STAB_V1"
SEED = int(sha(SEED_TEXT.encode("utf-8"))[:32], 16)
YEARS = ("2019", "2020", "2021", "2022", "2023")
SUPPORT_CODES = ("CURRENT_REQUIRED_FIELD_UNKNOWN", "NO_SELF_IN_AGE_WINDOW",
                 "NO_COMMON_AGE_BIN_PEER_LT_2", "N_SELF_LT_2", "SUPPORTED")


def overlapping(first, second):
    return max(first.start, second.start) <= min(first.at + 20, second.at + 20)


def shared_anchor(first, second):
    return not set(first.anchors).isdisjoint(second.anchors)


def causal_acceptance(episodes):
    accepted = defaultdict(list)
    ledger = {}
    for node in sorted(episodes, key=lambda e: (e.at, e.key)):
        row = {"state": "NOT_ELIGIBLE", "primary_E": False, "blocking_accepted_episode_id": None,
               "envelope_overlap": False, "shared_anchor": False, "reason": node.eligibility,
               "envelope_closed": [node.start, node.at + 20]}
        if node.eligible:
            for parent in accepted[node.security]:
                overlap, shared = overlapping(node, parent), shared_anchor(node, parent)
                if overlap or shared:
                    row.update(state="COOLDOWN_REJECTED", blocking_accepted_episode_id=parent.key,
                               envelope_overlap=overlap, shared_anchor=shared,
                               reason="BOTH" if overlap and shared else "ENVELOPE_OVERLAP" if overlap else "SHARED_ANCHOR")
                    break
            else:
                accepted[node.security].append(node)
                row.update(state="ACCEPTED_UNIT", primary_E=True, reason="NO_DIRECT_CONFLICT")
        ledger[node.key] = row
    return ledger


def legacy_diagnostic(episodes, graph_class):
    groups = defaultdict(list)
    for e in episodes:
        groups[e.security].append(e)
    totals = Counter()
    by_security = {}
    for security, rows in groups.items():
        graph = graph_class()
        for e in sorted(rows, key=lambda e: (e.at, e.key)):
            # The frozen comparison graph works on the same physical keys and includes ineligible rows.
            graph.add(_legacy_node(e))
        root_to_rows = defaultdict(list)
        for e in rows:
            root_to_rows[graph.root(e.key)].append(e)
        c = Counter(attempts=len(rows), components=len(root_to_rows))
        for component in root_to_rows.values():
            representative = min(component, key=lambda e: (e.at, e.key))
            n_eligible = sum(e.eligible for e in component)
            c["eligible"] += n_eligible
            c["eligible_representatives"] += int(representative.eligible)
            c["eligible_suppressed_by_ineligible_representative"] += n_eligible if not representative.eligible else 0
            c["cross_year_components"] += int(len({e.day[:4] for e in component}) > 1)
        totals.update(c)
        by_security[security] = dict(c)
    return {"scope": "U_V22 only, offline V2.1 transitive comparison; no reference veto",
            "total": dict(totals), "by_security": by_security}


class _legacy_node:
    """Bridge only the physical anchor attribute to the unchanged V2.1 comparison graph."""
    def __init__(self, node):
        self.key = node.key
        self.pivots = node.anchors
        self.start = node.start
        self.at = node.at


def age_bin(age):
    if 21 <= age <= 250:
        return AGE_BINS[0]
    if 251 <= age <= 500:
        return AGE_BINS[1]
    if 501 <= age <= 750:
        return AGE_BINS[2]
    return None


def history_window(current, accepted, ordered_days):
    lower = bisect_left(ordered_days, current.at - 750)
    upper = bisect_right(ordered_days, current.at - 21)
    clock = current.snapshot["t_D"]
    refs = [e for e in accepted[lower:upper] if e.snapshot["t_D"] < clock]
    return refs, lower


def _same_bin(i, h):
    return i.vol_bin != "UNKNOWN" and h.vol_bin == i.vol_bin


def _known_label(h, clock):
    return h.label in K and h.outcome["known_at"] is not None and h.outcome["known_at"] < clock


def _to_ids(groups):
    return {a: {s: [h.key for h in rows] for s, rows in by_stock.items()} for a, by_stock in groups.items()}


def groups(i, refs, endpoint):
    clock = i.snapshot["t_D"]
    by_bin = {a: defaultdict(list) for a in AGE_BINS}
    for h in refs:
        if i.weekly != h.weekly:
            continue
        if endpoint == 1:
            matched = all(valid(v) for v in h.vector)
        else:
            matched = _same_bin(i, h) and _known_label(h, clock)
        if matched:
            by_bin[age_bin(i.at - h.at)][h.security].append(h)
    j = {a: sorted(s for s in by_bin[a] if s != i.security) for a in AGE_BINS}
    bins = [a for a in AGE_BINS if by_bin[a].get(i.security) and len(j[a]) >= 2]
    own_total = sum(len(by_bin[a].get(i.security, ())) for a in AGE_BINS)
    n_self = sum(len(by_bin[a][i.security]) for a in bins)
    missing = (not all(valid(v) for v in i.vector)) if endpoint == 1 else i.vol_bin == "UNKNOWN"
    if missing:
        reason = SUPPORT_CODES[0]
    elif own_total == 0:
        reason = SUPPORT_CODES[1]
    elif not bins:
        reason = SUPPORT_CODES[2]
    elif n_self < 2:
        reason = SUPPORT_CODES[3]
    else:
        reason = SUPPORT_CODES[4]
    weight_total = sum(PRIOR[a] for a in bins)
    weights = {a: PRIOR[a] / weight_total for a in bins}
    return {"H": _to_ids(by_bin), "J": j, "A_bins": bins, "n_self": n_self, "reason": reason,
            "weights": weights, "own_age_window_count": own_total}, by_bin


def _distance(a, b):
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / 3


def _prob(rows):
    counts = Counter(h.label for h in rows)
    return [counts[k] / len(rows) for k in K]


def _mean_probs(vectors):
    return [mean(column) for column in zip(*vectors, strict=True)]


def _weighted_probs(weights, by_bin):
    return [sum(weights[a] * by_bin[a][k] for a in weights) for k in range(len(K))]


def predictions(i, refs):
    first, by_one = groups(i, refs, 1)
    second, by_two = groups(i, refs, 2)
    if first["reason"] == "SUPPORTED":
        parts = {}
        for a in first["A_bins"]:
            own = mean(_distance(i.vector, h.vector) for h in by_one[a][i.security])
            peer = mean(mean(_distance(i.vector, h.vector) for h in by_one[a][s]) for s in first["J"][a])
            parts[a] = {"d_self": own, "d_peer": peer, "delta1": peer - own}
        own = sum(w * parts[a]["d_self"] for a, w in first["weights"].items())
        peer = sum(w * parts[a]["d_peer"] for a, w in first["weights"].items())
        first.update(d_self=own, d_peer=peer, delta1=peer - own, by_age_bin=parts,
                     equal_age_weight_delta1=mean(v["delta1"] for v in parts.values()))
    if second["reason"] == "SUPPORTED":
        bins = second["A_bins"]
        clock = i.snapshot["t_D"]
        h0 = {a: defaultdict(list) for a in bins}
        for h in refs:
            a = age_bin(i.at - h.at)
            if a in h0 and h.security != i.security and _known_label(h, clock):
                h0[a][h.security].append(h)
        j0 = {a: sorted(h0[a]) for a in bins}
        p = {a: _prob(by_two[a][i.security]) for a in bins}
        b1 = {a: _mean_probs([_prob(by_two[a][s]) for s in second["J"][a]]) for a in bins}
        b0 = {a: _mean_probs([_prob(h0[a][s]) for s in j0[a]]) for a in bins}
        second.update(P=_weighted_probs(second["weights"], p), B1=_weighted_probs(second["weights"], b1),
                      B0=_weighted_probs(second["weights"], b0), H0=_to_ids(h0), J0=j0,
                      by_age_bin={a: {"P": p[a], "B1": b1[a], "B0": b0[a]} for a in bins},
                      equal_age_weight={"P": _mean_probs(list(p.values())), "B1": _mean_probs(list(b1.values())),
                                        "B0": _mean_probs(list(b0.values()))})
    return first, second


def _midrank(value, values):
    return mean((x < value) + 0.5 * (x == value) for x in values) if values else None


def ranks(i, refs):
    result = {}
    for column, name in enumerate(AXES):
        value = i.vector[column]
        rows = defaultdict(list)
        if valid(value):
            for h in refs:
                if i.weekly == h.weekly and _same_bin(i, h) and valid(h.vector[column]):
                    rows[h.security].append(h.vector[column])
        peers = [_midrank(value, vals) for s, vals in rows.items() if s != i.security]
        result[f"peer_rank_{name}"] = mean(peers) if peers else None
        result[f"self_rank_{name}"] = _midrank(value, rows.get(i.security, ()))
    return result


def freeze(episodes, universe, level_rows=None):
    """Freeze D-only cards, predictions, and cohort membership before outcome scoring."""
    domain = set(universe)
    if any(n.security not in domain for n in episodes):
        raise ValueError("episode outside admitted universe")
    causal = causal_acceptance(episodes)
    accepted = sorted((e for e in episodes if causal[e.key]["primary_E"]), key=lambda e: (e.at, e.key))
    ordered_days = [e.at for e in accepted]
    table = {}
    breadth = {}
    for i in sorted(episodes, key=lambda e: (e.at, e.key)):
        refs, too_old = history_window(i, accepted, ordered_days)
        card = {**i.snapshot, "dimension_5": ranks(i, refs)}
        if level_rows is not None:
            if i.at not in breadth:
                breadth[i.at] = breadth_at(level_rows, i.at)
            card["descriptive_strata"] = strata(level_rows[i.security][i.at], breadth[i.at])
        decision = causal[i.key]
        first, second = predictions(i, refs) if decision["primary_E"] else (None, None)
        table[i.key] = {"D_card": card, "acceptance": decision, "delta1": first, "delta2_prediction": second,
                        "excluded_by_max_age_count": too_old,
                        "A1": first is not None and first["reason"] == "SUPPORTED",
                        "A2_pred": second is not None and second["reason"] == "SUPPORTED"}
    return table


def brier(probs, actual):
    if actual not in K:
        raise ValueError("Brier target must belong to K")
    return sum((p - (code == actual)) ** 2 for p, code in zip(probs, K, strict=True))


def score(episodes, ledger):
    output = []
    for node in sorted(episodes, key=lambda e: (e.at, e.key)):
        frozen = ledger[node.key]
        if not frozen["acceptance"]["primary_E"]:
            continue
        first = frozen["delta1"]
        second = frozen["delta2_prediction"]
        a2 = frozen["A2_pred"] and node.label in K
        row = {
            "episode": node.key, "security": node.security, "D": node.day,
            "A1": frozen["A1"], "A2_pred": frozen["A2_pred"], "A2": a2,
            "delta1": first.get("delta1"), "delta1_age_equal": first.get("equal_age_weight_delta1"),
            "delta1_by_age_bin": {a: p["delta1"] for a, p in first.get("by_age_bin", {}).items()},
            "delta2": None, "delta2_age_equal": None, "delta2_by_age_bin": {},
            "support_reason_1": first["reason"], "support_reason_2": second["reason"],
            "post_D_Y_status": "SCORABLE_IN_K" if node.label in K else node.label,
            "descriptive_strata": frozen["D_card"].get("descriptive_strata", {}),
        }
        if a2:
            row["delta2"] = brier(second["B1"], node.label) - brier(second["P"], node.label)
            row["delta2_weak_B0_minus_P"] = brier(second["B0"], node.label) - brier(second["P"], node.label)
            eq = second["equal_age_weight"]
            row["delta2_age_equal"] = brier(eq["B1"], node.label) - brier(eq["P"], node.label)
            row["delta2_by_age_bin"] = {
                a: brier(p["B1"], node.label) - brier(p["P"], node.label)
                for a, p in second["by_age_bin"].items()
            }
        output.append(row)
    return output


def _aggregate(rows, key, base):
    groups_s, groups_d = defaultdict(list), defaultdict(list)
    for row in rows:
        value = row.get(key)
        if value is not None:
            groups_s[row["security"]].append(value)
            groups_d[row["D"]].append(value)
    ordered = {s: mean(groups_s[s]) for s in sorted(groups_s)}
    scored = sum(map(len, groups_s.values()))
    return {
        "security_equal_weight_mean": mean(ordered.values()) if ordered else None,
        "daily_equal_weight_mean": mean(map(mean, groups_d.values())) if groups_d else None,
        "valid_trigger_days": len(groups_d),
        "max_single_day_object_share": max(map(len, groups_d.values())) / scored if scored else None,
        "objects_scored": scored, "support_securities": len(ordered), "coverage": scored / base if base else None,
        "security_means": ordered,
    }


def stability(rng, aggregate, slices, reference):
    point = aggregate["security_equal_weight_mean"]
    scores = list(aggregate["security_means"].values())
    n = len(scores)
    coverage = aggregate["coverage"]
    q = None
    draws = []
    if point is None or n < 20 or coverage < 0.30:
        state = "INCONCLUSIVE"
    else:
        values = np.asarray(scores, dtype=np.float64)
        for _ in range(2_000):
            idx = rng.integers(low=0, high=n, size=n, dtype=np.int64, endpoint=False)
            draws.append(float(np.mean(values[idx])))
        ranked = sorted(draws)
        q = 0.025 * ranked[49] + 0.975 * ranked[50]
        if point <= 0:
            state = "NOT_SUPPORTED_IN_THIS_SAMPLE"
        elif point < reference:
            state = "POSITIVE_BELOW_REFERENCE_INCREMENT"
        elif any(x is None for x in slices):
            state = "INCONCLUSIVE_SENSITIVITY_UNDEFINED"
        elif any(x <= 0 for x in slices):
            state = "SINGLE_ENTITY_OR_YEAR_DRIVEN_NOT_SUPPORTED"
        else:
            state = "DESCRIPTIVE_SUPPORT_ONLY"
    return {"diagnostic_support_status": state, "rng_calls": len(draws), "q_0_025": q,
            "sampling_distribution_run_order": draws}


BREADTH = ("BREADTH_LOW", "BREADTH_MID", "BREADTH_HIGH", "UNKNOWN")
AMOUNT = ("AMT_LT_50M", "AMT_50M_200M", "AMT_200M_500M", "AMT_GT_500M", "UNKNOWN")
TREND = ("W_GT_Y", "W_LE_Y", "UNKNOWN")


def bucket_members(ledger, scored):
    stratified = defaultdict(list)
    for row in scored:
        values = ledger[row["episode"]]["D_card"]["descriptive_strata"]
        breadth = values["CTRL_POOL_MA60_BREADTH_PROXY_AT_D"]["bucket"]
        amount = values["AMOUNT20_TIER_AT_D"]
        trend = values["WY_TREND_REGIME_AT_D"]
        stratified[("breadth", breadth)].append(row)
        stratified[("amount", amount)].append(row)
        stratified[("trend", trend)].append(row)
        if trend == "W_GT_Y" and amount == "AMT_50M_200M":
            stratified[("trend_amount", "W_GT_Y_x_AMT_50M_200M")].append(row)
            stratified[("trend_amount_breadth", breadth)].append(row)
    dimensions = {"breadth": BREADTH, "amount": AMOUNT, "trend": TREND,
                  "trend_amount": ("W_GT_Y_x_AMT_50M_200M",), "trend_amount_breadth": BREADTH}
    return {
        dim: {label: stratified[(dim, label)] for label in labels}
        for dim, labels in dimensions.items()
    }


def diagnose(episodes, ledger, universe):
    scored = score(episodes, ledger)
    e_ids = [x["episode"] for x in scored]
    a1 = [x["episode"] for x in scored if x["A1"]]
    a2_pred = [x["episode"] for x in scored if x["A2_pred"]]
    a2 = [x["episode"] for x in scored if x["A2"]]
    intersect = sorted(set(a1).intersection(a2))
    result = {"E_V22": len(e_ids), "E_ids": e_ids, "A1": len(a1), "A1_ids": a1, "A2_pred": len(a2_pred),
              "A2_pred_ids": a2_pred, "A2": len(a2), "A2_ids": a2, "A1_intersect_A2": len(intersect),
              "A1_intersect_A2_ids": intersect, "pred_coverage_2": len(a2_pred) / len(e_ids) if e_ids else None,
              "eligible_total": sum(e.eligible for e in episodes), "attempt_total": len(episodes),
              "inference_status": INFERENCE, "seed_value": SEED, "seed_utf8": SEED_TEXT}
    rng = np.random.Generator(np.random.PCG64(SEED))
    member_buckets = bucket_members(ledger, scored)
    for num, name, ref in ((1, "delta1", 0.01), (2, "delta2", 0.005)):
        loso = {s: _aggregate([r for r in scored if r["security"] != s], name, 0)["security_equal_weight_mean"]
                for s in sorted(universe)}
        loyo = {y: _aggregate([r for r in scored if r["D"][:4] != y], name, 0)["security_equal_weight_mean"]
                for y in YEARS}
        years = {}
        for y in YEARS:
            year_rows = [r for r in scored if r["D"][:4] == y]
            years[y] = _aggregate(year_rows, name, len(year_rows))
        aggregate = _aggregate(scored, name, len(e_ids))
        state = stability(rng, aggregate, [*loso.values(), *loyo.values()], ref)
        codes = Counter(x[f"support_reason_{num}"] for x in scored)
        ages = {}
        for a in AGE_BINS:
            age_rows = [{**row, "age_value": row[name + "_by_age_bin"].get(a)} for row in scored]
            ages[a] = _aggregate(age_rows, "age_value", len(e_ids))
        strata = {}
        for dimension, buckets in member_buckets.items():
            strata[dimension] = {bucket: {"E_g": len(rows), **_aggregate(rows, name, len(rows))}
                                for bucket, rows in buckets.items()}
        result[name] = {**aggregate, **state, "support_reasons": {k: codes[k] for k in SUPPORT_CODES},
                        "LOSO": loso, "LOYO": loyo, "year_slices": years, "by_age_bin": ages, "strata": strata,
                        "equal_age_weights": _aggregate(scored, name + "_age_equal", len(e_ids))}
        if num == 2:
            result[name]["weak_B0_minus_P"] = _aggregate(scored, "delta2_weak_B0_minus_P", len(e_ids))
            result[name]["current_label_states"] = dict(Counter(x["post_D_Y_status"] for x in scored))
    return result, scored
