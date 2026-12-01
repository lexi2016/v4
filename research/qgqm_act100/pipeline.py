"""ACT-100 causal daily portrait and descriptive endpoint definitions."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
from math import isfinite
from statistics import mean

import numpy as np

ROUTE = "DIAGNOSTIC_AND_CONDITIONAL_STABILITY_ONLY"
INFERENCE = "INCONCLUSIVE_CONDITIONAL_STABILITY_ONLY"
ANCHOR = "002865.SZ"
GRAPH_VERSION = "V21_TEST_CLUSTER_GRAPH"
LABELS = ("BREAKOUT_FIRST", "INVALIDATION_FIRST", "HORIZON_20_COMPLETE_NO_EVENT")
PIVOT_FIELDS = ("pivot_low_0", "pivot_high_1", "pivot_low_1")
RANK_NAMES = ("retrace_depth_at_D", "leg2_volume_ratio_transformed", "leg1_peak_vol_share")
SEED = int(hashlib.sha256(b"ACT099_V21_COND_STAB_V1").hexdigest()[:32], 16)


def sha(payload):
    return hashlib.sha256(payload).hexdigest()


def stable(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def ratio(num, den):
    return num / den if finite(num) and finite(den) and den > 0 else None


def level_deviation(price, line):
    return ratio(price - line, line) if finite(line) and finite(price) else None


def indicators(parser, carrier, symbol, days):
    """Supply contiguous observed history to the exact carrier, retaining known halts."""
    carrier_bars = []
    signed_lines = None
    carrier_error = None
    if carrier:
        for b in days:
            if b.status == parser.LEGAL_HALT:
                continue
            if not b.has_price or not finite(b.vol) or b.vol < 0:
                break
            carrier_bars.append(carrier.Bar(symbol, b.day, len(carrier_bars), b.o, b.h, b.l, b.c, b.vol,
                                            *(b.raw_ohlc or (None, None, None, None)), b.vol))
        try:
            if carrier_bars:
                signed_lines = dict(zip((b.date for b in carrier_bars), carrier.indicators(carrier_bars), strict=True))
        except (ArithmeticError, ValueError, IndexError) as err:
            carrier_error = type(err).__name__
    price_gap = False
    k = d = 50.0
    ema12 = ema26 = dea = None
    traded = []
    out = {}
    for b in days:
        wire = (signed_lines or {}).get(b.day, {})
        white = wire["W"] if finite(wire.get("W")) else None
        yellow = wire["Y"] if finite(wire.get("Y")) else None
        if b.status == parser.LEGAL_HALT:
            out[b.day] = {"white": None, "yellow": None, "white_yellow_state": "LEGAL_HALT_NO_UPDATE",
                          "momentum_state": "LEGAL_HALT_NO_UPDATE", "J": None, "MACD": None}
            continue
        if not b.has_price or not finite(b.vol) or b.vol <= 0:
            price_gap = True
        j = macd = None
        state = "REQUIRED_INPUT_GAP_NO_RESEED"
        if not price_gap:
            traded.append(b)
            if ema12 is None:
                ema12 = ema26 = b.c
                dea = 0.0
            else:
                ema12 += (2 / 13) * (b.c - ema12)
                ema26 += (2 / 27) * (b.c - ema26)
            dif = ema12 - ema26
            dea += (2 / 10) * (dif - dea)
            macd = {"DIF": dif, "DEA": dea, "HIST": 2 * (dif - dea)}
            state = "KDJ_WARMUP"
            if len(traded) >= 9:
                lo = min(x.l for x in traded[-9:])
                hi = max(x.h for x in traded[-9:])
                rsv = 50 if hi == lo else (100 * (b.c - lo) / (hi - lo))
                k = (2 * k + rsv) / 3
                d = (2 * d + k) / 3
                j = 3 * k - 2 * d
                state = "ZERO_RANGE_NEUTRAL_ENGINEERING" if hi == lo else "OBSERVED"
        if carrier is None:
            line_state = "FROZEN_FORMULA_CARRIER_UNAVAILABLE"
        elif carrier_error:
            line_state = "CARRIER_EXCEPTION_" + carrier_error
        elif not wire:
            line_state = "REQUIRED_INPUT_GAP_NO_RESEED"
        else:
            line_state = "OBSERVED" if yellow is not None else "YELLOW_WARMUP"
        out[b.day] = {"white": white, "yellow": yellow, "white_yellow_state": line_state,
                      "momentum_state": state, "J": j, "MACD": macd}
    return out


@dataclass(frozen=True)
class Episode:
    key: str
    security: str
    day: str
    at: int
    start: int
    pivots: tuple
    eligible: bool
    known_at: str
    vector: tuple | None
    weekly: str
    volume_bin: str
    label: str | None
    label_known: str | None
    snapshot: dict
    outcome_audit: dict | None = None


class Graph:
    """Incremental union of same-security anchors and fixed date envelopes."""
    def __init__(self):
        self.objects = {}
        self.parent = {}
        self.members = {}

    def root(self, key):
        while self.parent[key] != key:
            key = self.parent[key]
        return key

    @staticmethod
    def edges(first, second):
        reasons = []
        if set(first.pivots).intersection(second.pivots):
            reasons.append("SHARED_PIVOT_ANCHOR")
        if max(first.start, second.start) <= min(first.at, second.at) + 20:
            reasons.append("FIXED_ENVELOPE_OVERLAP")
        return reasons

    def add(self, node):
        key = node.key
        neighbors = {self.root(other.key) for other in self.objects.values() if self.edges(node, other)}
        self.objects[key] = node
        self.parent[key] = key
        self.members[key] = {key}
        roots = {key, *neighbors}
        rep = min(roots, key=lambda k: (self.objects[k].at, k))
        for root in roots - {rep}:
            self.parent[root] = rep
            self.members[rep].update(self.members.pop(root))

    def current(self, node):
        rep = self.root(node.key)
        return {"version": GRAPH_VERSION, "representative": rep, "members": sorted(self.members[rep])}

    def exclude_current(self, node):
        rep = self.root(node.key)
        excluded = {}
        for key in sorted(self.members[rep]):
            if key == node.key:
                excluded[key] = ["CURRENT_EPISODE"]
            else:
                excluded[key] = self.edges(node, self.objects[key]) or ["TRANSITIVE_CLUSTER_LINK"]
        return excluded


def _label(outcome):
    result = outcome["primary_outcome"]
    if result in LABELS[:2]:
        return result, outcome["outcome_known_at"]
    if outcome["censor_reason"] == LABELS[2]:
        return LABELS[2], outcome["outcome_known_at"]
    return None, outcome["outcome_known_at"]


def _weekly(parser, weekly_pivots, closes, day):
    stop = bisect_right(closes, day)
    w_d = closes[stop - 1] if stop else None
    known = [p for p in weekly_pivots if w_d and p["known_at"] <= parser.stamp(w_d)
             and p["confirm_date"] <= w_d]
    lows = [p for p in known if p["pivot_side"] == "LOW"][-2:]
    highs = [p for p in known if p["pivot_side"] == "HIGH"][-2:]
    pos = parser.W_BINS[-1]
    if len(lows) < 2 or len(highs) < 2:
        return pos, (), w_d
    comparisons = [np.sign(p2["pivot_hfq"] - p1["pivot_hfq"]) for p1, p2 in (lows, highs)]
    pos = parser.W_BINS[0] if comparisons == [1, 1] else parser.W_BINS[1] if comparisons == [-1, -1] else parser.W_BINS[2]
    return pos, tuple(p["pivot_id"] for p in (*lows, *highs)), w_d


def _pre_break(parser, attempt, days, end):
    peak = attempt["pivot_high_1"]["pivot_hfq"]
    for at in range(end[1] + 1, end[3] + 1):
        bar = parser.available_bar(days[at], attempt["D"])
        if bar.has_price and bar.c > peak:
            return {"first_close_above_H1": bar.day, "sessions_before_D": end[3] - at,
                    "known_at": parser.stamp(bar.available)}
    return None


def _pullback(parser, bars, attempt, indices):
    _, h1, l1, at = indices
    terms = attempt["feature_snapshot_at_eligibility"]
    leg1_mean = ratio(terms["leg1_vol_sum"], terms["leg1_bar_cnt"])
    results = []
    for i in range(h1 + 1, l1 + 1):
        before, b = (parser.available_bar(bar, attempt["D"]) for bar in bars[i-1:i+1])
        results.append({"date": b.day, "known_at": parser.stamp(b.available), "source_state": b.status,
                        "close_open_return": ratio(b.c-b.o, b.o) if b.has_price else None,
                        "close_prev_close_return": ratio(b.c-before.c, before.c) if b.has_price and before.has_price else None,
                        "volume": b.vol, "ratio_to_leg1_mean_volume": ratio(b.vol, leg1_mean)})
    l0_price = attempt["pivot_low_0"]["pivot_hfq"]
    hi = attempt["pivot_high_1"]["pivot_hfq"]
    wick = []
    for raw in bars[h1 + 1:at + 1]:
        b = parser.available_bar(raw, attempt["D"])
        if "WICK_TOUCH_L0_HOLD" in parser.flags_for(b, l0_price, hi):
            wick.append({"date": b.day, "known_at": parser.stamp(b.available)})
    return results, wick


def build_security(parser, carrier, calendar, input_bars, security, *, as_of=None):
    """Historical parser identity is unchanged. Only the isolated module's ID namespace varies."""
    cutoff = as_of or calendar[-1]
    prior = parser.SYMBOL
    try:
        parser.SYMBOL = security
        parsed = parser.analyze(calendar, input_bars, as_of=cutoff, source_end=calendar[-1])
    finally:
        parser.SYMBOL = prior
    timeline = parser.known_rows(calendar, input_bars, cutoff)
    # All authorized source observations have the frozen bar-close availability convention.
    # A delayed replay row has parser-defined causal semantics and needs a separate replay contract.
    if any(bar.ready and bar.ready != bar.day for bar in input_bars):
        raise ValueError("ACT-100 source supplied delayed corrections outside the frozen source convention")
    by_day = {b.day: at for at, b in enumerate(timeline)}
    aux = indicators(parser, carrier, security, timeline)
    week_ends = {}
    for day in calendar:
        week_ends[parser.week_key(day)] = day
    closes = tuple(week_ends.values())
    attempt_ledger = []
    current_day = None
    day_attempts = []
    counts = Counter()
    episodes, events = [], []
    for attempt in parsed["attempts"]:
        day = attempt["D"]
        if day != current_day:
            current_day = day
            day_attempts = [a for a in parsed["attempts"] if a["D"] == day]
            counts.update(a["eligibility_status"] for a in day_attempts)
        eid = attempt["episode_id"]
        at = by_day[day]
        terms = attempt["feature_snapshot_at_eligibility"]
        indices = [by_day[attempt[p]["event_date"]] for p in PIVOT_FIELDS] + [at]
        weekly, anchors, w_d = _weekly(parser, parsed["pivots_weekly"], closes, day)
        pre = _pre_break(parser, attempt, timeline, indices) if attempt["eligibility_status"] == "TARGET_PRECEDED_ELIGIBILITY" else None
        l4, wick = _pullback(parser, timeline, attempt, indices)
        raw = aux[day]
        depth, vol_ratio, share = (terms[k] for k in
                                  ("retrace_depth_at_D", "vol_mean_ratio_leg2_to_leg1", "leg1_peak_vol_share"))
        values = (depth, vol_ratio / (1 + vol_ratio) if finite(vol_ratio) and vol_ratio >= 0 else None, share)
        vector = values if all(finite(v) for v in values) else None
        pivot_l1 = attempt["pivot_low_1"]["pivot_hfq"]
        outcome = parsed["outcome"][eid]
        snapshot = {
            "security_id": security, "episode_id": eid, "D": day,
            "t_D": parser.stamp(day), "w_D": parser.stamp(w_d) if w_d else None,
            "source_version": attempt["source_version"], "known_clock": attempt["clock_basis"],
            "V2_0_rule_version": attempt["rule_version"],
            "dimension_1": {"W_POS_AT_D": weekly, "weekly_anchor_ids": anchors, "weekly_platform_distance": None},
            "dimension_2": {"retrace_depth_at_D": depth, "known_wick": wick, "L1_HFQ": pivot_l1,
                            "deviation_from_W": level_deviation(pivot_l1, raw["white"]),
                            "deviation_from_Y": level_deviation(pivot_l1, raw["yellow"]),
                            "W": raw["white"], "Y": raw["yellow"], "white_yellow_state": raw["white_yellow_state"]},
            "dimension_3": {"leg2_leg1_mean_volume_ratio": vol_ratio, "leg1_peak_vol_share": share,
                            "LEG2_VOL_SHRINK_AT_D": terms["LEG2_VOL_SHRINK_AT_D"],
                            "J": raw["J"], "MACD": raw["MACD"], "V21_IND_INIT_E1": raw["momentum_state"]},
            "dimension_4": {"attempt_counts_asof_D": {k: counts[k] for k in parser.ELIGIBILITY},
                            "attempt_member_ids_asof_D": sorted((*attempt_ledger, *(a["episode_id"] for a in day_attempts))),
                            "L4_source_state": {"eligibility": attempt["eligibility_status"],
                                                "D_bar": timeline[at].status,
                                                "frozen_hfq_and_ohlcv_facts": True,
                                                "semantic_predicates": "UNRESOLVED"},
                            "pre_eligibility_breakout": pre, "pullback_bars": l4},
        }
        label, label_clock = _label(outcome)
        episodes.append(Episode(eid, security, day, at, indices[0], tuple(attempt[p]["pivot_id"] for p in PIVOT_FIELDS),
                                attempt["eligibility_status"] == "ELIGIBLE", attempt["known_at"], vector, weekly,
                                terms["LEG2_VOL_SHRINK_AT_D"], label, label_clock, snapshot,
                                {k: outcome[k] for k in ("observation_status", "primary_outcome", "censor_reason", "end_date")}))
        # Independent event timeline. Never consulted by reference/snapshot construction.
        for event in outcome["lifecycle_events"]:
            if event["event_type"] == "FIRST_BREAKOUT_B":
                events.append({"type": "B", **event, "B_plus_1_state": "NOT_YET_OBSERVABLE"})
        for event in outcome["counterevidence_appends"]:
            events.append({"type": "B_PLUS_1", **event})
        for b in timeline[at + 1:min(at + 21, len(timeline))]:
            if "WICK_TOUCH_L0_HOLD" in parser.flags_for(b, attempt["pivot_low_0"]["pivot_hfq"],
                                                       attempt["pivot_high_1"]["pivot_hfq"]):
                if attempt["eligibility_status"] == "ELIGIBLE":
                    events.append({"type": "POST_D_WICK", "episode_id": eid, "event_date": b.day,
                                   "known_at": parser.stamp(b.available)})
        attempt_ledger.append(eid)
    return episodes, events


def mature(node, current):
    return node.at + 20 < current.at and node.known_at < current.known_at


def historical_candidates(graphs, current, admitted):
    refs = []
    rejected = {}
    for symbol in sorted(admitted):
        graph = graphs.get(symbol)
        if graph is None:
            continue
        if symbol == current.security:
            rejected.update(graph.exclude_current(current))
        for key in sorted(graph.members):
            h = graph.objects[key]
            if symbol == current.security and graph.root(current.key) == key:
                continue
            if h.eligible and mature(h, current):
                refs.append(h)
    return refs, rejected


def rank_by_security(x, refs, axis):
    if not finite(x):
        return None
    per_stock = defaultdict(list)
    for h in refs:
        value = described_vector(h)[axis]
        if finite(value):
            per_stock[h.security].append(float(value < x) + 0.5 * float(value == x))
    return {"midrank": mean(mean(v) for v in per_stock.values()), "securities": len(per_stock),
            "clusters": sum(len(v) for v in per_stock.values())} if per_stock else None


def described_vector(node):
    if node.vector is not None:
        return node.vector
    dv2 = node.snapshot.get("dimension_2", {})
    dv3 = node.snapshot.get("dimension_3", {})
    r = dv3.get("leg2_leg1_mean_volume_ratio")
    return (dv2.get("retrace_depth_at_D"), r / (1 + r) if finite(r) and r >= 0 else None,
            dv3.get("leg1_peak_vol_share"))


def ranks(current, refs):
    same = [h for h in refs if h.weekly == current.weekly and h.volume_bin == current.volume_bin]
    group = [h for h in same if h.security != current.security]
    self = [h for h in same if h.security == current.security]
    return {name: {"other_securities": rank_by_security(x, group, i), "same_security": rank_by_security(x, self, i)}
            for i, (name, x) in enumerate(zip(RANK_NAMES, described_vector(current), strict=True))}


def shape_distance(a, b):
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / 3


def supported_groups(current, refs, endpoint):
    by_year = defaultdict(lambda: defaultdict(list))
    broad = defaultdict(lambda: defaultdict(list))
    for h in refs:
        if endpoint == 1:
            if h.weekly == current.weekly and h.vector is not None:
                by_year[h.day[:4]][h.security].append(h)
        elif h.label in LABELS and h.label_known is not None and h.label_known < current.known_at:
            broad[h.day[:4]][h.security].append(h)
            if h.weekly == current.weekly and h.volume_bin == current.volume_bin:
                by_year[h.day[:4]][h.security].append(h)
    years = sorted(y for y, group in by_year.items()
                   if current.security in group and len(set(group) - {current.security}) >= 2)
    self_count = sum(len(by_year[y][current.security]) for y in years)
    evidence = {
        "H": {y: {s: [h.key for h in members] for s, members in sorted(group.items())}
              for y, group in sorted(by_year.items())},
        "J": {y: sorted(set(group) - {current.security}) for y, group in sorted(by_year.items())},
        "Y": years, "n_self": self_count,
        "noncommon_years": sorted(set(by_year) - set(years)),
    }
    return by_year, broad, years, self_count, evidence


def frequency(nodes):
    return tuple(mean(int(h.label == label) for h in nodes) for label in LABELS)


def mean_frequency(vectors):
    return tuple(mean(v) for v in zip(*vectors, strict=True))


def predict(current, refs):
    g1, _, years1, n1, e1 = supported_groups(current, refs, 1)
    if current.vector is None:
        d1 = {"status": "CURRENT_VECTOR_UNKNOWN"}
    elif not years1 or n1 < 2:
        d1 = {"status": "INSUFFICIENT_SUPPORT"}
    else:
        def d_to(nodes):
            return mean(shape_distance(current.vector, h.vector) for h in nodes)

        ds = mean(d_to(g1[y][current.security]) for y in years1)
        dp = mean(mean(d_to(nodes) for s, nodes in g1[y].items() if s != current.security) for y in years1)
        d1 = {"status": "DEFINED", "d_self": ds, "d_peer": dp, "delta": dp - ds}
    g2, broad, years2, n2, e2 = supported_groups(current, refs, 2)
    if not years2 or n2 < 2:
        d2 = {"status": "INSUFFICIENT_SUPPORT"}
    else:
        p = mean_frequency(frequency(g2[y][current.security]) for y in years2)
        b1 = mean_frequency(mean_frequency(frequency(nodes) for s, nodes in g2[y].items() if s != current.security)
                            for y in years2)
        b0 = mean_frequency(mean_frequency(frequency(nodes) for s, nodes in broad[y].items() if s != current.security)
                            for y in years2)
        d2 = {"status": "DEFINED", "P": p, "B1": b1, "B0": b0,
              "B0_history": {y: {s: [h.key for h in nodes] for s, nodes in sorted(broad[y].items())
                                 if s != current.security} for y in years2}}
    return {"delta1": {**d1, "reference_rules": e1}, "delta2": {**d2, "reference_rules": e2}}


def freeze(episodes, controls):
    """Freeze rows when their own chronological D has been processed."""
    by_day = defaultdict(list)
    for node in episodes:
        by_day[node.day].append(node)
    graphs = defaultdict(Graph)
    rows = {}
    control_set = set(controls)
    for day, nodes in sorted(by_day.items()):
        group = sorted(nodes, key=lambda n: n.key)
        for n in group:
            graphs[n.security].add(n)
        for n in group:
            current_cluster = graphs[n.security].current(n)
            admitted = control_set | {n.security}
            refs, excluded = historical_candidates(graphs, n, admitted)
            d_snapshot = {**n.snapshot, "dimension_5": ranks(n, refs)}
            membership = {
                "eligible": n.eligible, "is_current_representative": current_cluster["representative"] == n.key,
                "primary_E": n.security in control_set and n.eligible and current_cluster["representative"] == n.key,
            }
            predictions = predict(n, refs) if membership["primary_E"] else None
            rows[n.key] = {
                "snapshot": d_snapshot,
                "cluster_asof_D": current_cluster,
                "reference_set_asof_D": [{ "id": h.key, "security": h.security, "D": h.day,
                                           "age_sessions": n.at - h.at } for h in refs],
                "current_cluster_exclusion": excluded, "membership": membership,
                "prediction_asof_D": predictions,
                "B_plus_1_state_asof_D": "NOT_YET_OBSERVABLE",
            }
    final_graph = {s: {rep: sorted(m) for rep, m in graph.members.items()} for s, graph in sorted(graphs.items())}
    return rows, final_graph


def brier(p, actual):
    return sum((prob - int(actual == label)) ** 2 for prob, label in zip(p, LABELS, strict=True))


def score_ledger(episodes, frozen):
    scores = []
    for n in episodes:
        row = frozen[n.key]
        if not row["membership"]["primary_E"]:
            continue
        predicted = row["prediction_asof_D"]
        d1, d2 = predicted["delta1"], predicted["delta2"]
        d2_score = {"status": d2["status"], "delta": None}
        if d2["status"] == "DEFINED" and n.label in LABELS:
            scores_by_model = {name: brier(d2[name], n.label) for name in ("P", "B1", "B0")}
            d2_score = {"status": "SCORED", "delta": scores_by_model["B1"] - scores_by_model["P"],
                        "brier": scores_by_model}
        elif d2["status"] == "DEFINED":
            d2_score["status"] = "CURRENT_LABEL_UNSCORABLE"
        scores.append({"episode_id": n.key, "security": n.security, "year": n.day[:4],
                       "label": n.label, "label_known_at": n.label_known,
                       "delta1": {"status": d1["status"], "delta": d1.get("delta")},
                       "delta2": d2_score})
    return scores


def estimates(rows, ep):
    values = defaultdict(list)
    for row in rows:
        v = row[ep]["delta"]
        if v is not None:
            values[row["security"]].append(v)
    by_stock = {s: mean(v) for s, v in sorted(values.items())}
    grand = mean(by_stock.values()) if by_stock else None
    return grand, by_stock


def contribution_slice(rows, endpoint):
    grand, by_stock = estimates(rows, endpoint)
    status = ("INCONCLUSIVE" if grand is None else
              "SINGLE_ENTITY_OR_YEAR_DRIVEN_NOT_SUPPORTED" if grand <= 0 else "POSITIVE_DESCRIPTIVE")
    return {"point": grand, "support_securities": len(by_stock),
            "score_rows": sum(r[endpoint]["delta"] is not None for r in rows), "status": status}


def diagnose(episodes, frozen, controls, diagnostic_years):
    ledger = score_ledger(episodes, frozen)
    endpoint_results = {}
    n = len(ledger)
    both = [r["episode_id"] for r in ledger if r["delta1"]["delta"] is not None and r["delta2"]["delta"] is not None]
    rng = np.random.Generator(np.random.PCG64(SEED))
    for ep, threshold in (("delta1", 0.01), ("delta2", 0.005)):
        grand, by_stock = estimates(ledger, ep)
        scored = [r["episode_id"] for r in ledger if r[ep]["delta"] is not None]
        coverage = len(scored) / n if n else None
        enough = coverage is not None and coverage >= 0.30 and len(by_stock) >= 10
        stability = {"status": "INCONCLUSIVE", "draw_calls": 0, "values": [], "q_0_025": None, "reason": None}
        if not enough:
            status = "INCONCLUSIVE"
            stability["reason"] = "EMPTY_E" if n == 0 else "ENDPOINT_UNDEFINED" if grand is None else "SUPPORT_OR_COVERAGE_GATE"
        elif grand <= 0:
            status = "NOT_SUPPORTED_IN_THIS_SAMPLE"
        elif grand < threshold:
            status = "POSITIVE_BELOW_REFERENCE_INCREMENT"
        else:
            status = "AT_OR_ABOVE_REFERENCE_INCREMENT_DESCRIPTIVE"
        loso = {s: contribution_slice([r for r in ledger if r["security"] != s], ep) for s in sorted(controls)}
        loyo = {y: contribution_slice([r for r in ledger if r["year"] != y], ep) for y in diagnostic_years}
        years = {y: contribution_slice([r for r in ledger if r["year"] == y], ep) for y in diagnostic_years}
        sensitivity_not_supported = any(r["status"] == "SINGLE_ENTITY_OR_YEAR_DRIVEN_NOT_SUPPORTED"
                                        for tbl in (loso, loyo) for r in tbl.values())
        if enough:
            if grand > 0 and sensitivity_not_supported:
                status = "SINGLE_ENTITY_OR_YEAR_DRIVEN_NOT_SUPPORTED"
            vector = np.array(list(by_stock.values()), dtype=np.float64)
            draws = []
            for _ in range(2000):
                idx = rng.integers(low=0, high=len(vector), size=len(vector), dtype=np.int64, endpoint=False)
                draws.append(float(vector[idx].mean()))
            ordered = sorted(draws)
            stability = {"status": INFERENCE, "draw_calls": len(draws), "integer_count": len(vector) * len(draws),
                         "securities_in_index_order": list(by_stock), "values": draws,
                         "q_0_025": 0.025 * ordered[49] + 0.975 * ordered[50], "reason": None}
        endpoint_results[ep] = {"point": grand, "scores_by_security": by_stock, "support_securities": len(by_stock),
                                "A_j": len(scored), "A_j_ids": scored, "coverage": coverage,
                                "support_gate_passed": enough, "diagnostic_support_status": status,
                                "n_undefined_by_reason": dict(Counter(r[ep]["status"] for r in ledger if r[ep]["delta"] is None)),
                                "conditional_stability": stability, "year": years, "LOSO": loso, "LOYO": loyo}
    return {"protocol_mode": ROUTE, "inference_status": INFERENCE,
            "E": n, "E_ids": [r["episode_id"] for r in ledger], "eligible_total": sum(n.eligible for n in episodes if n.security in controls),
            "A1_intersect_A2": len(both), "A1_intersect_A2_ids": both,
            "intersection_coverage": len(both) / n if n else None,
            "E2_seed": SEED, **endpoint_results}, ledger
