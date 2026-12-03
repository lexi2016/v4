"""Causal stock facts, signed family membership, and paired stock-day statistics."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from math import ceil, sqrt
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from scope104 import A099, A100, A101, A102, A103, BUDGET, LIMIT, board, require
import cohort097
from family099 import F3_20, F4_2, isolated_plans
from hist_inputs import tape_metadata
from inputs import FROZEN_DTYPE
import native_evo as native
from partition102 import feature as frozen_feature
from retest099 import freeze_digest

FAMILIES = ("F1", "F2", "F3", "F4")
PROTOTYPES = ("P1", "P2", "P3")
GROUPS = ("C0", *PROTOTYPES)
WINDOWS = dict(discovery=(20190102, 20211231), validation=(20220104, LIMIT))
TEMPERATURES = ("极寒", "低温黄金", "中温", "高温")
HORIZONS = (5, 10)
FEES = {0: (0., 0.), 40: (.001, .003)}
RISK_UNKNOWN, RISK_CLEAR, RISK_HIT = 2, 0, 1


def source_rows(state, entries, examples=False):
    """Open only selected members of the signed feature tape, including in canary."""
    keys = {entry["code"]: (entry, digest) for entry, digest in entries}
    if examples:
        keys = {code: keys[code] for code in examples}
    with ZipFile(state["act082_feature_path"]) as z:
        meta = tape_metadata(z, state)
        for item in meta["source_ledger"]:
            code = item["code"]
            if code not in keys:
                continue
            entry, expected = keys.pop(code)
            require(item["bytes"] == entry["valid_prefix_bytes"] and item["raw_sha256"] == expected,
                    "signed tape payload and admitted prefix identity disagree")
            payload = z.read(code + ".NPY")
            require(sha256(payload).hexdigest() == item["member_sha256"], "signed tape member changed")
            tape = np.load(BytesIO(payload), allow_pickle=False)
            require(tape.dtype == FROZEN_DTYPE and np.all(tape["d"] < len(state["dates"]))
                    and np.all(tape["rank"] <= 4) and np.all(tape["daily"] <= 3) and np.all(tape["flags"] <= 2)
                    and np.all(tape["d"][1:] > tape["d"][:-1]), "frozen tape encoding changed")
            yield entry, tape, expected
    require(not keys, "missing tape members")


def risk_gate(close, opening, high, low, vr):
    """ACT082 V01 branch with explicit UNKNOWN and identical zero-width treatment."""
    n = len(close)
    status = np.full(n, RISK_UNKNOWN, np.uint8)
    if n < 60:
        return status
    hh = np.max(sliding_window_view(high, 60), axis=1)
    ll = np.min(sliding_window_view(low, 60), axis=1)
    o, h, l, c, v = (a[59:] for a in (opening, high, low, close, vr))
    known = (hh > ll) & np.isfinite(v) & np.isfinite(close[58:-1]) & (close[58:-1] > 0.)
    width = h - l
    upper = np.divide(h - np.maximum(o, c), width, where=width != 0., out=np.zeros(len(c)))
    relative = np.divide(c - ll, hh - ll, where=known, out=np.zeros(len(c)))
    trap = (relative >= .75) & (v >= 2.) & ((c < o) | (upper >= .45))
    status[59:][known] = trap[known]
    return status


def one_price_proxies(single, adjusted_close, threshold):
    previous = np.r_[np.nan, adjusted_close[:-1]]
    comparable = np.isfinite(previous) & (previous > 0.)
    change = np.divide(adjusted_close - previous, previous, where=comparable, out=np.full(len(previous), np.nan))
    # A 1e-12 tolerance makes inclusive thresholds stable under forward-price units.
    return (single & comparable & (change >= threshold - 1e-12),
            single & comparable & (change <= -threshold + 1e-12),
            single & ~comparable)


def classify(close, opening, w, y, j, vr, prior_max, five_above):
    bullish = w >= y
    p1 = bullish & (j < 20.) & (vr < .85) & ((w-y)/y <= .03) & (close >= y)
    p2 = (bullish & (j >= 20.) & (j <= 75.) & five_above & ((close-w)/w >= 0.)
          & ((close-w)/w <= .04) & (vr >= .70) & (vr <= 1.25))
    p3 = bullish & (j >= 40.) & (j <= 80.) & (vr >= 1.35) & (close > opening) & (close >= prior_max)
    return p1.astype(np.uint8) | (p2.astype(np.uint8) << 1) | (p3.astype(np.uint8) << 2)


def feature(entry, tape, state, cal, offset, prices, raw, quote, eligible, above):
    signed = frozen_feature(entry, tape, state, cal, offset, prices, raw, quote, eligible, above)
    close, opening, low, slots, mean = quote
    _, src = native.act092.module_refs()
    records = np.frombuffer(raw, dtype=src.NATIVE)
    ix = np.searchsorted(cal, records["date"])
    well = ((ix < len(cal)) & (cal[np.minimum(ix, len(cal)-1)] == records["date"]) & src.price_mask(records))
    bounded = records[well]
    idx = ix[well]
    factor, _ = src.adjustments(bounded["date"], bounded["close"] * .01, state["actions"].get(entry["code"], []))
    active = bounded["volume"] > 0
    positive = bounded[active]
    require(np.array_equal(slots, idx[active]), "frozen stock session clock changed")
    high = positive["high"] * .01 * factor[active]
    vol = positive["volume"].astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        vr = vol / mean(vol, 5)
    gate = risk_gate(close, opening, high, low, vr)
    inside = slots >= offset
    d = slots[inside] - offset
    n = len(state["dates"])
    by_d = np.full(n, RISK_UNKNOWN, np.uint8)
    by_d[d] = gate[inside]
    require(np.array_equal(by_d[tape["d"]], tape["flags"][:, 10]), "V01 sealed tape parity differs")

    raw_one = (positive["high"] == positive["low"]) & (positive["open"] == positive["close"])
    threshold = .195 if board(entry["code"]) in ("CHINEXT", "STAR") else .095
    up, down, unknown = one_price_proxies(raw_one, close, threshold)
    risk_price = np.zeros((3, n), dtype=bool)
    risk_price[:, d] = (up[inside], down[inside], unknown[inside])
    w, y = signed["W"], signed["Y"]
    amount, _ = native.act092.aligned_amount_shape(raw, state, cal, offset)
    amp = prices["amplitude"]
    reach = ((amount >= native.act092.MIN_AMOUNT_SUM) & (amount < native.act092.MAX_AMOUNT_SUM)
             & (w >= y) & (y > 0.) & (amp >= .022) & (amp <= .065) & (by_d == RISK_CLEAR))
    above_w = np.zeros(len(slots), dtype=bool)
    # Include the preceding historical sessions at the opening of the discovery window.
    warm_w, _ = native.white_yellow(close, mean, native.source.emastep)
    require(np.array_equal(warm_w[inside], w[d], equal_nan=True), "signed W clock changed")
    above_w[:] = close >= warm_w
    five = np.zeros(n, dtype=bool)
    prior_max = np.full(n, np.nan)
    if len(slots) >= 5:
        good = (slots[4:] - slots[:-4] == 4) & inside[4:]
        five[slots[4:][good] - offset] = np.all(sliding_window_view(above_w, 5)[good], axis=1)
    if len(slots) > 10:
        good = (slots[10:] - slots[:-10] == 10) & inside[10:]
        prior_max[slots[10:][good] - offset] = np.max(sliding_window_view(close, 10)[:-1][good], axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        mask = classify(prices["close"], prices["open"], w, y, signed["J"], signed["vr5"], prior_max, five)
    signed.update(type4_reach=reach, proto=mask, no_entry=risk_price[0] | risk_price[2],
                  one_up=risk_price[0], one_down=risk_price[1], one_unknown=risk_price[2],
                  v01_rows=len(tape))
    return signed


def scan(state, entries, candidates, workers):
    """Keep the inherited one-prefix reader/ledger and only extend causal facts."""
    watch = native.act092.shadow(cohort097.watch, HORIZONS=(10,), ground_native=feature)
    market = SimpleNamespace(approved_source=source_rows)
    scanner = native.act092.shadow(native.collect, HORIZONS=(10,), watch=watch, act092=market)
    return scanner(state, entries, candidates, workers)


def exact_families(state, candidates, prices, facts, mapping, reports):
    a99, a100, a101, a102, a103 = reports.values()
    b = state["breadth"]
    dates = state["dates"]
    regimes, _ = cohort097.assign_temperature(b)
    require(regimes.tolist() == a100["source_regimes"] == a101["regimes"], "signed temperature differs")
    pools, proof = A102.prepare_pools(candidates, prices, facts, b, mapping, regimes, (a99, a100, a101))
    _, hot, _ = A103.CODE.heat_state(prices, facts, mapping, len(b))
    f3, f4, _ = isolated_plans(facts, prices, b, hot, regimes)
    require(f3 == pools["F3"], "F3 ranked pool regeneration differs")
    f4_sha = freeze_digest(f4)
    require(f4_sha == a99["H1"]["F4_fixed_horizon_controls_pool_sha256"]
            and sum(map(len, f4)) == a99["H1"]["F4_eligible_extreme_FB_triggers"], "signed F4 ranked source differs")
    pools["F4"] = f4
    proof["F4"] = dict(raw_D_count=sum(map(len, f4)), raw_D_sha256=f4_sha, ACT099_exact=True)
    layout = a102["event_audit"]
    for family in FAMILIES[:3]:
        expected = [(d, code) for batch in pools[family] for d, code, _, _ in batch]
        actual = []
        for item in layout["occurrence"][family]:
            r = layout["events"][item[0]]
            actual.append((r[0], layout["tickers"][r[1]]))
        require(expected == actual, "ACT102 same-day ranked membership differs: " + family)
        if family in FAMILIES[:2]:
            p103 = a103["G1_identity"]["raw_flag_coverage"][family]
            matches = [(d, code) for d, rank, code, *_ in a103["candidate_audit"]["rows"][family]]
            require(matches == expected and p103["raw_D_sha256"] == proof[family]["raw_D_sha256"]
                    and p103["original_count"] == len(expected), "ACT103 same-day ranked membership differs: " + family)
            proof[family]["ACT103_exact"] = True
        proof[family]["ACT102_exact"] = True
    k10_proof = {}
    for fee in ("20", "40"):
        book = a99["account_traces"][fee][F3_20]
        other = a100["account_audits"][fee]["F3-K10"]["signed_format_cash"]
        actual = a101["account_audits"][fee]["F3-K10"]["cash"]
        require(book == other == actual, "signed F3-K10 actual cash identity differs")
        exact_approvals = book["approvals"]
        exact_fills = book["entry_rows"]
        k10_proof[fee] = dict(approval_count=sum(len(r[3]) for r in exact_approvals), fill_count=len(exact_fills),
                              approval_sha256=freeze_digest(exact_approvals), entry_sha256=freeze_digest(exact_fills),
                              signed_ACT099_ACT100_ACT101_exact=True)
    membership = defaultdict(list)
    for j, family in enumerate(FAMILIES):
        for batch in pools[family]:
            for d, code, _, _ in batch:
                membership[code].append((d, j))
    return membership, proof, k10_proof, np.minimum(regimes, 4)


def rate(n, d):
    return float(n / d) if d else None


def union_recent(hits):
    recent = hits.copy()
    for lag in range(1, 5):
        recent[lag:] |= hits[:-lag]
    return recent


def overlap_record(totals, seconds):
    return dict(denominator=totals, counts=seconds.tolist(),
                rates=[rate(n, totals) for n in seconds])


def values(x):
    if len(x) == 0:
        return dict(n=0, mean=None, median=None, win_rate=None, ES05=None)
    i = ceil(.05 * len(x))
    return dict(n=len(x), mean=float(np.mean(x)), median=float(np.median(x)),
                win_rate=float(np.mean(x > 0.)), ES05=float(np.mean(np.partition(x, i-1)[:i])))


def paired(day_series, base, mask, horizon):
    d = np.flatnonzero(mask & np.isfinite(day_series) & np.isfinite(base))
    xs = day_series[d] - base[d]
    n = len(xs)
    if n == 0:
        return dict(matched_days=0, mean=None, day_cluster_t=None, Newey_West_t=None)
    mu = float(np.mean(xs))
    residual = xs - mu
    scores = np.zeros(len(mask), dtype=float)
    scores[d] = residual
    ss = residual @ residual
    if n < 2 or ss == 0.:
        return dict(matched_days=n, mean=mu, day_cluster_t=None, Newey_West_t=None)
    hac = ss
    for lag in range(1, horizon):
        hac += 2. * (1. - lag/horizon) * (scores[lag:] @ scores[:-lag])
    scale = sqrt(n * (n-1))
    return dict(matched_days=n, mean=mu, day_cluster_t=float(mu * scale / sqrt(ss)),
                Newey_West_t=float(mu * scale / sqrt(hac)) if hac > 0. else None)


def groups_for(reach, prototype, hits, executable_D, window_mask):
    raw = reach & executable_D & window_mask
    output = np.zeros((4, len(raw)), dtype=bool)
    reach_d = raw & ~np.any(hits, axis=1)
    output[0] = reach_d & (prototype == 0)
    for j in range(3):
        output[j+1] = reach_d & ((prototype & (1 << j)) != 0)
    return raw, output


def mean_by_day(sum_values, counts):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.divide(sum_values, counts, where=counts > 0, out=np.full(len(counts), np.nan))


def endpoint_sample(day, close, opening, executable, good, h, last):
    mature = day + h <= last
    d = day[mature & executable[day]]
    has_target = good[d + h]
    d = d[has_target]
    return d, close[d + h] / opening[d + 1]


def analysis_window(prices, facts, membership, dates, regime, first, last):
    a, b = dates.index(first), dates.index(last)
    n = len(dates)
    days = np.arange(n)
    within = (days >= a) & (days <= b)
    windows = np.unique(np.array(dates[a:b+1]) // 100)
    daily = np.zeros((4, n), dtype=np.int32)
    causal_d = np.zeros((4, n), dtype=np.int32)
    pre_n = np.zeros(3, dtype=np.int64)
    pre_same = np.zeros((3, 5), dtype=np.int64)
    eligible_overlap = np.zeros((3, 5, 2), dtype=np.int64)
    intersection = np.zeros((3, 3), dtype=np.int64)
    losses = {h: np.zeros((5, 3), dtype=np.int64) for h in HORIZONS}
    daily_h = {h: np.zeros((5, n), dtype=np.int32) for h in HORIZONS}
    gross_h = {h: np.zeros((5, n), dtype=float) for h in HORIZONS}
    stock_day_h = {(h, g): [] for h in HORIZONS for g in range(1, 5)}
    stage = np.zeros(8, dtype=np.int64)
    for code in sorted(prices):
        q = prices[code]
        f = facts[code]
        close, opening, good = (q[k] for k in ("close", "open", "good"))
        same = np.zeros((n, 4), dtype=bool)
        for d, j in membership.get(code, ()):
            same[d, j] = True
        hit = np.column_stack((same, same.any(axis=1)))
        recent = union_recent(hit)
        actionable = good & ~f["no_entry"]
        executable = actionable & np.r_[actionable[1:], False] & (days < b)
        stage += (int(np.count_nonzero(good & within)), int(np.count_nonzero(f["one_up"] & within)),
                  int(np.count_nonzero(f["one_unknown"] & within)),
                  int(np.count_nonzero(executable & within)),
                  int(np.count_nonzero(f["type4_reach"] & within)),
                  int(np.count_nonzero(f["type4_reach"] & executable & within)),
                  int(np.count_nonzero(f["type4_reach"] & executable & within & hit[:, -1])),
                  int(np.count_nonzero(executable & within & hit[:, -1])))
        reach_raw, causal = groups_for(f["type4_reach"], f["proto"], same, actionable, within)
        intake = causal & executable
        daily += intake
        causal_d += causal
        for j in range(3):
            before = reach_raw & ((f["proto"] & (1 << j)) != 0) & executable
            pre_n[j] += np.count_nonzero(before)
            pre_same[j] += hit[before].sum(axis=0)
            eligible_overlap[j, :, 0] += hit[intake[j+1]].sum(axis=0)
            eligible_overlap[j, :, 1] += recent[intake[j+1]].sum(axis=0)
            intersection[j] += (intake[j+1] & intake[1:]).sum(axis=1)
        all_benchmark = within & executable
        group_mask = np.vstack((all_benchmark, intake))
        for h in HORIZONS:
            for g, included in enumerate(group_mask):
                waiting = np.flatnonzero(included)
                d, ratio = endpoint_sample(waiting, close, opening, executable, good, h, b)
                losses[h][g, 0] += np.count_nonzero(waiting + h > b)
                losses[h][g, 1] += len(waiting) - len(d) - np.count_nonzero(waiting + h > b)
                losses[h][g, 2] += np.count_nonzero(f["one_down"][d + h])
                daily_h[h][g, d] += 1
                gross_h[h][g, d] += ratio
                if g and len(d):
                    stock_day_h[h, g].append((d, ratio))
    require(np.all(eligible_overlap[:, :, 0] == 0), "post-exclusion same-D hit leaked")
    require(np.array_equal(intersection.diagonal(), daily[1:].sum(axis=1)), "prototype overlap diagonal differs")
    require(np.all(daily <= causal_d) and int(daily[0].sum()) + int(daily[1:].sum())
            - int(sum(intersection[i, j] for i in range(3) for j in range(i+1, 3)))
            == stage[5] - stage[6],
            "selection flow reconciliation failed")
    tab = {}
    for h in HORIZONS:
        require((daily_h[h][:, b-h+1:] == 0).all()
                and (daily_h[h][:, :a] == 0).all()
                and np.array_equal(daily_h[h][1:].sum(axis=1) + losses[h][1:, :2].sum(axis=1), daily.sum(axis=1))
                and daily_h[h][0].sum() + losses[h][0, :2].sum() == stage[3]
                and np.all(daily_h[h][1:] <= daily_h[h][0]), "maturity and benchmark membership failed")
        for g in range(1, 5):
            if stock_day_h[h, g]:
                ds, xs = (np.concatenate(i) for i in zip(*stock_day_h[h, g], strict=True))
            else:
                ds, xs = np.array([], dtype=int), np.array([], dtype=float)
            stock_day_h[h, g] = (ds, xs)
        table = {}
        for fee, (buy, sell) in FEES.items():
            multiplier = (1.0-sell)/(1.0+buy)
            means = [mean_by_day(x, k)*multiplier - 1.0 for x, k in zip(gross_h[h], daily_h[h], strict=True)]
            rows = {}
            for g, name in enumerate(GROUPS, 1):
                ds, rs = stock_day_h[h, g]
                net = rs*multiplier - 1.0
                by_temp = {}
                masks = {"ALL": within, **{label: within & (regime == i) for i, label in enumerate(TEMPERATURES, 1)}}
                for label, observed in masks.items():
                    row = values(net[observed[ds]])
                    row.update(D_D1_eligible=int(daily[g-1, observed].sum()),
                        D_only=int(causal_d[g-1, observed].sum()),
                        monthly_triggers=rate(int(daily[g-1, observed].sum()), len(windows)),
                        monthly_mature=rate(row["n"], len(windows)),
                        all_4451=paired(means[g], means[0], observed, h),
                        C0=paired(means[g], means[1], observed, h) if g>1 else None,
                        C0_common_day_ES05=None)
                    if g>1:
                        cd, cr = stock_day_h[h, 1]
                        matched = observed & np.isfinite(means[g]) & np.isfinite(means[1])
                        row["C0_common_day_ES05"] = values(cr[matched[cd]]*multiplier - 1.0)["ES05"]
                    if label == "ALL":
                        rows[name] = row
                    else:
                        by_temp[label] = row
                rows[name]["temperature"] = by_temp
            table[str(fee)] = rows
        tab[str(h)] = table
    daily_rows = {}
    for h in HORIZONS:
        pairs = daily_h[h]
        sums = gross_h[h]
        daily_rows[str(h)] = {"group_order": ["ALL_4451_ELIGIBLE", *GROUPS],
                              "endpoint_status_columns": ["IMMATURE", "MISSING_TARGET", "OBSERVED_ONE_DOWN_DIAGNOSTIC"],
                              "endpoint_status_counts": losses[h].tolist(),
                              "dates": dates[a:b+1], "mature_counts": pairs[:, a:b+1].tolist(),
                              "gross_ratio_sums": np.round(sums[:, a:b+1], 13).tolist()}
    overlap = dict(order=[*FAMILIES, "UNION"], before_D_exclusion={}, after_D_exclusion={})
    for j, p in enumerate(PROTOTYPES):
        total = int(daily[j+1].sum())
        overlap["before_D_exclusion"][p] = overlap_record(int(pre_n[j]), pre_same[j])
        overlap["after_D_exclusion"][p] = {
            "same_D": overlap_record(total, eligible_overlap[j, :, 0]),
            "rolling_5": overlap_record(total, eligible_overlap[j, :, 1]),
        }
        require(total + pre_same[j, -1] == pre_n[j], "before/after overlap did not reconcile")
    return dict(start=first, end=last, session_count=b-a+1, months=len(windows), metrics=tab,
                overlap=overlap, prototype_intersection=intersection.tolist(),
                stage_count_columns=["D_observed", "D_one_price_up", "D_one_price_unknown", "D_D1_executable",
                    "D_reach_before_execution", "reach_and_D_D1_executable", "reach_executable_family_union_D",
                    "full_benchmark_candidate_family_union_D"],
                stage_counts=stage.tolist(), daily_endpoints=daily_rows,
                daily_trigger_group_order=GROUPS, D_only_counts=causal_d[:, a:b+1].tolist(),
                D_D1_eligible_counts=daily[:, a:b+1].tolist())


def gates(result):
    decisions = {}
    for p in PROTOTYPES:
        overlap = result["overlap"]["after_D_exclusion"][p]
        d, w = (overlap[tag]["rates"][-1] for tag in ("same_D", "rolling_5"))
        g1 = d is not None and w is not None and d < .2 and w < .25
        horizon = {}
        for h in HORIZONS:
            rows = result["metrics"][str(h)]["40"]
            v = rows[p]
            all_a, c0 = v["all_4451"], v["C0"]
            g2 = (all_a["mean"] is not None and all_a["mean"] > 0. and all_a["day_cluster_t"] is not None
                  and all_a["day_cluster_t"] > 2. and c0["mean"] is not None and c0["mean"] > 0.)
            tail = rows["C0"]["ES05"]
            g3 = v["n"] >= 200 and v["ES05"] is not None and tail is not None and v["ES05"] >= tail - .015
            horizon[str(h)] = dict(G2=bool(g2), G3=bool(g3), n=v["n"],
                                   ES05_minus_C0=None if tail is None or v["ES05"] is None else v["ES05"]-tail)
        matching = [h for h, v in horizon.items() if v["G2"] and v["G3"]]
        yes = bool(g1 and matching)
        decisions[p] = dict(G1=bool(g1), by_horizon=horizon, joint_G2_G3_horizons=matching,
                            status="PASS" if yes else "FAIL", disposition="RESEARCH_PROTOTYPE" if yes else "GRAVEYARD")
    return decisions
