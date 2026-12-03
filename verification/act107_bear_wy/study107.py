"""Causal features, executable endpoints and frozen F5 inference on signed A ranges."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from math import ceil, sqrt
from multiprocessing import get_context

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from scope107 import native
from ecology import BANDS, band, lane

DAYS, ACTIONS, KERNEL = None, None, None
HORIZONS = (3, 5, 10)
FEES = {0: (0., 0.), 40: (.001, .003)}
THRESHOLDS = {"MAIN": .095, "GEM": .195, "STAR": .195, "BJ": .295, "A_BOARD_UNRESOLVED": None}
F5 = ("F5-B1", "F5-B2", "F5-B3")
GROUPS = ("ALL_A_BENCHMARK", "C0_BEAR_WY", "C0", *F5)
TEMP = BANDS[:2]
WINDOWS = dict(discovery=(20190102, 20211231), validation=(20220104, 20231229))
LIMIT_EPS = 1e-12
STATUS = ("NO_POSITIVE_VALID_QUOTE", "ACTIONABLE", "ONE_PRICE_UP", "ONE_PRICE_UNKNOWN")
FAMILIES = ("F1", "F2", "F3", "F4", "ANY")


def initialize(calendar):
    global DAYS, ACTIONS, KERNEL
    DAYS = np.asarray(calendar, dtype=np.int32)
    ACTIONS, KERNEL = native.actions(), native.kernel()


def kdj_j(close, low, high):
    out = np.full(len(close), np.nan)
    if len(close) < 9:
        return out
    floor = sliding_window_view(low, 9).min(axis=1)
    ceiling = sliding_window_view(high, 9).max(axis=1)
    rsv = np.divide(100. * (close[8:] - floor), ceiling - floor,
                    where=ceiling > floor, out=np.full(len(floor), np.nan))
    k = d = 50.
    for i, v in enumerate(rsv, 8):
        if np.isfinite(v):
            k = (2. * k + v) / 3.
            d = (2. * d + k) / 3.
            out[i] = 3. * k - 2. * d
    return out


def lag(a, steps):
    out = np.full(len(a), np.nan)
    out[steps:] = a[:-steps]
    return out


def prototype_states(o, h, low, c, j, vr, prior5, prev_high, y):
    width = np.maximum(h - low, 1e-8)
    down_shadow = (np.minimum(o, c) - low) / width
    close_position = (c - low) / width
    drop5 = c / prior5 - 1.
    bias_y = (c - y) / y
    body = (c - o) / o
    b1 = (j < 10) & (vr < .85) & (drop5 <= -.10 + LIMIT_EPS) & ((c >= o) | (down_shadow >= .40 - LIMIT_EPS))
    b2 = (j < 15) & (vr >= 1.40 - LIMIT_EPS) & (down_shadow >= .50 - LIMIT_EPS) & (close_position >= .60 - LIMIT_EPS)
    b3 = (bias_y <= -.15 + LIMIT_EPS) & (c > o) & (body >= .03 - LIMIT_EPS) & (c > prev_high)
    return np.array([np.where(np.isfinite(j) & np.isfinite(vr) & np.isfinite(drop5), b1, -1),
                     np.where(np.isfinite(j) & np.isfinite(vr), b2, -1),
                     np.where(np.isfinite(bias_y) & np.isfinite(prev_high), b3, -1)], dtype=np.int8)


def quote_status(one, close, board):
    previous = lag(close, 1)
    change = close / previous - 1.
    known = np.isfinite(change)
    threshold = THRESHOLDS[board]
    if threshold is None:
        known = np.zeros(len(close), dtype=bool)
        threshold = float("inf")
    up = one & known & (change >= threshold - LIMIT_EPS)
    down = one & known & (change <= -threshold + LIMIT_EPS)
    unknown = one & ~known
    return np.select([up, unknown], [2, 3], default=1), down


def symbol(entry):
    b = native.numeric(entry)
    native.require(native.digest(b) == entry["subrange_sha256"], f"numeric SHA drift for {entry['code']}")
    raw = np.frombuffer(b, dtype=KERNEL.NATIVE)
    date = raw["date"]
    native.require(len(date) == entry["admitted_rows"] and date[0] == entry["first_admitted_date"]
                   and date[-1] == entry["last_signed_date"] and date[-1] <= native.END
                   and np.all(np.diff(date) > 0)
                   and native.digest(date.tobytes()) == entry["admitted_date_key_sha256"],
                   f"admitted date-key drift for {entry['code']}")
    index = np.searchsorted(DAYS, date)
    native.require(np.all(index < len(DAYS)) and np.array_equal(DAYS[index], date), "bar outside A calendar")
    valid = KERNEL.price_mask(raw)
    bars = raw[valid]
    idx = index[valid]
    factor, adj = KERNEL.adjustments(bars["date"], bars["close"].astype(float) * .01, ACTIONS.get(entry["code"], ()))
    pr = [bars[k].astype(float) * .01 * factor for k in ("open", "high", "low", "close")]
    positive = bars["volume"] > 0
    breadth, wy, _, _ = lane(pr[3], pr[1], pr[2], positive, idx, KERNEL)
    trade = positive & np.isfinite(factor) & (factor > 0.)
    slots = idx[trade]
    o, h, low, c = [x[trade] for x in pr]
    volume = bars["volume"][trade].astype(float)
    raw_amount = bars["amount"][trade].astype(float)
    raw_amount[(raw_amount <= 0.) | ~np.isfinite(raw_amount)] = np.nan
    avg = KERNEL.moving_mean_exact(raw_amount, 20)
    avg[19:][slots[19:] - slots[:-19] != 19] = np.nan
    y = sum(KERNEL.moving_mean_exact(c, k) for k in (14, 28, 57, 114)) / 4.
    j = kdj_j(c, low, h)
    vr = volume / KERNEL.moving_mean_exact(volume, 5)
    open_g = np.full(len(DAYS), np.nan)
    close_g = np.full(len(DAYS), np.nan)
    high_g = np.full(len(DAYS), np.nan)
    open_g[slots], close_g[slots], high_g[slots] = o, c, h
    states = np.full((3, len(DAYS)), -1, dtype=np.int8)
    states[:, slots] = prototype_states(o, h, low, c, j, vr, lag(close_g, 5)[slots], lag(high_g, 1)[slots], y)
    status = np.zeros(len(DAYS), dtype=np.uint8)
    down = np.zeros(len(DAYS), dtype=bool)
    active_bars = bars[trade]
    one = active_bars["high"] == active_bars["low"]
    status[slots], down[slots] = quote_status(one, c, entry["board"])
    flags = np.zeros((4, len(DAYS)), dtype=np.uint8)
    flags[0, index] = 1
    flags[1, idx] = breadth
    flags[2, idx] = wy
    flags[3, slots] = np.where(np.isfinite(avg), 1 + (avg >= 30_000_000.), 0)
    counts = dict(bytes=len(b), rows=len(raw), valid_price_rows=int(valid.sum()),
                  positive_raw_volume_rows=int(positive.sum()), adjusted_positive_quote_rows=len(slots),
                  adjustment=dict(adj))
    return counts, open_g, close_g, flags, states, status, down


def collect(entries, dates, daily, workers, canary):
    shape = len(dates), len(entries)
    opening, close = (np.full(shape, np.nan) for _ in range(2))
    flags = np.zeros((4, *shape), dtype=np.uint8)
    states = np.full((3, *shape), -1, dtype=np.int8)
    status, down = np.zeros(shape, dtype=np.uint8), np.zeros(shape, dtype=bool)
    counts, adjustments = Counter(), Counter()

    def attach(col, observation):
        line, opening[:, col], close[:, col], flags[:, :, col], states[:, :, col], status[:, col], down[:, col] = observation
        counts.update({k: v for k, v in line.items() if k != "adjustment"})
        adjustments.update(line["adjustment"])

    indices = [next(i for i, x in enumerate(entries) if x["board"] == board) for board in native.BOARDS]
    initialize(dates)
    examples = []
    for col in indices:
        observation = symbol(entries[col])
        attach(col, observation)
        examples.append(dict(code=entries[col]["code"], board=entries[col]["board"], **observation[0]))
    canary(examples)
    pending = [i for i in range(len(entries)) if i not in indices]
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                             initializer=initialize, initargs=(dates,)) as pool:
        for i, value in zip(pending, pool.map(symbol, (entries[i] for i in pending), chunksize=12), strict=True):
            attach(i, value)
    n_temp = (flags[1] > 0).sum(axis=1)
    a_temp = (flags[1] == 2).sum(axis=1)
    expected = [(row["breadth"]["above"], row["breadth"]["known"]) for row in daily]
    native.require(list(zip(a_temp.tolist(), n_temp.tolist(), strict=True)) == expected, "breadth ACT106 parity failed")
    temps = np.array([band(a/n if n else None) for a, n in expected], dtype=np.uint8)
    native.require([BANDS[t] for t in temps] == [r["market_temperature"] for r in daily], "temperature ACT106 parity failed")
    return opening, close, flags, states, status, down, temps, dict(counts, adjustment=dict(adjustments))


def legacy_masks(evidence, entries, n):
    if evidence is None:
        return None, None
    hits = np.zeros((len(FAMILIES), n, len(entries)), dtype=bool)
    for col, row in enumerate(entries):
        for d, j in evidence.get(row["code"], ()):
            hits[j, d, col] = True
    hits[-1] = hits[:-1].any(axis=0)
    rolling = hits.copy()
    for step in range(1, 5):
        rolling[:, step:] |= hits[:, :-step]
    return hits, rolling


def overlap(selected, same, recent):
    n = int(selected.sum())
    if same is None:
        return dict(denominator=n, status="CANNOT_CONFIRM", same_D=None, D_minus_4_through_D=None)
    out = []
    for matrix in (same, recent):
        hits = [int(np.count_nonzero(selected & mask)) for mask in matrix]
        out.append({fam: dict(n=hit, rate=hit / n if n else None)
                    for fam, hit in zip(FAMILIES, hits, strict=True)})
    return dict(denominator=n, status="CONFIRMED", same_D=out[0], D_minus_4_through_D=out[1])


def readiness(status):
    active = status == 1
    d1 = np.zeros_like(active)
    d1[:-1] = active[1:]
    return active & d1


def endpoint(opening, close, status, down, horizon):
    ratios = np.full_like(close, np.nan)
    ratios[:-horizon] = np.divide(close[horizon:], opening[1:len(opening)-horizon+1],
                                  where=status[horizon:] > 0,
                                  out=np.full_like(close[:-horizon], np.nan))
    one_down = np.zeros_like(down)
    one_down[:-horizon] = down[horizon:]
    return ratios, one_down


def net(ratio, fee):
    buy, sell = FEES[fee]
    return ratio * (1. - sell) / (1. + buy) - 1.


def summary(values):
    n = len(values)
    if n == 0:
        return dict(n=0, mean=None, median=None, win_rate=None, ES05=None)
    k = ceil(n * .05)
    return dict(n=n, mean=float(values.mean()), median=float(np.median(values)),
                win_rate=float((values > 0.).mean()), ES05=float(np.partition(values, k-1)[:k].mean()))


def paired(series, base, horizon):
    valid = np.isfinite(series) & np.isfinite(base)
    x = series[valid] - base[valid]
    n = len(x)
    mu = float(x.mean()) if n else None
    t = nw = None
    if n > 1:
        scores = np.zeros(len(series))
        scores[valid] = x - mu
        ss = float(scores @ scores)
        hac = ss + sum(2 * (1 - lag_i/horizon) * (scores[lag_i:] @ scores[:-lag_i])
                       for lag_i in range(1, horizon))
        scale = sqrt(n * (n - 1))
        if ss > 0.:
            t = mu * scale / sqrt(ss)
        if hac > 0. and ss > 0.:
            nw = mu * scale / sqrt(hac)
    return dict(matched_days=n, mean=mu, day_cluster_t=t, Newey_West_t=nw)


def daily_means(sessions, values, n, fee):
    counts = np.bincount(sessions, minlength=n)
    partial = np.bincount(sessions, weights=values, minlength=n)
    averages = np.divide(partial, counts, where=counts > 0, out=np.full(n, np.nan))
    return counts.tolist(), net(averages, fee)


def nan_to_none(a):
    return [float(x) if np.isfinite(x) else None for x in a]


def cohort_masks(flags, states, status, temps):
    in_temperature = temps[:, None] < 2
    native.require(flags.shape[0] == 4, "cohort feature flags missing")
    seen, _, wy, amount = flags
    basic = in_temperature & (wy == 2) & (amount == 2) & (status > 0)
    eligible_D = basic & (status == 1)
    available = readiness(status)
    hit = states == 1
    determined = (states >= 0).all(axis=0)
    no_hit = determined & ~hit.any(axis=0)
    defined = dict(ALL_A_BENCHMARK=status == 1, C0_BEAR_WY=eligible_D, C0=eligible_D & no_hit)
    defined.update({name: eligible_D & takes for name, takes in zip(F5, hit, strict=True)})
    status_counts = dict(seen=int(seen.sum()), price_valid_positive_D=int((status > 0).sum()),
                         temperature_unknown_on_valid_D=int(((status > 0) & (temps[:, None] == 4)).sum()),
                         cold_valid_D=int((in_temperature & (status > 0)).sum()),
                         WY_unknown_in_cold=int((in_temperature & (status > 0) & (wy == 0)).sum()),
                         bear_in_cold=int((in_temperature & (status > 0) & (wy == 2)).sum()),
                         amount20_unknown_in_cold_bear=int((in_temperature & (status > 0) & (wy == 2) & (amount == 0)).sum()),
                         cold_bear_amount_D=int(basic.sum()),
                         cold_bear_amount_D_oneprice_up=int((basic & (status == 2)).sum()),
                         cold_bear_amount_D_oneprice_unknown=int((basic & (status == 3)).sum()),
                         D_profile_unknown_no_positive_hit=int((eligible_D & ~determined & ~hit.any(axis=0)).sum()))
    eligible = {name: row & available for name, row in defined.items()}
    return defined, eligible, status_counts


def slice_masks(board_ids, temperatures):
    boards = {b: board_ids == i for i, b in enumerate(native.BOARDS)}
    temps = {t: temperatures == i for i, t in enumerate(TEMP)}
    slices = {"ALL": (None, None)}
    slices.update({name: (mask, None) for name, mask in boards.items()})
    slices.update({name: (None, mask) for name, mask in temps.items()})
    slices.update({f"{b}/{t}": (boards[b], temps[t]) for b, t in product(boards, temps)})
    return slices


def disaggregate(cohorts, ratios, down, board_ids, temperatures, horizon):
    n = len(temperatures)
    slices = slice_masks(board_ids, temperatures)
    positions = {name: np.nonzero(members) for name, members in cohorts.items()}
    endpoint_meta = {}
    zero_means = {}
    raw_values = {}
    for cohort, (d, col) in positions.items():
        raw = ratios[d, col]
        immature = d + horizon >= n
        observed = ~immature & np.isfinite(raw)
        for label, (board, temp) in slices.items():
            if cohort == "ALL_A_BENCHMARK" and label != "ALL":
                continue
            m = np.ones(len(d), dtype=bool)
            if board is not None:
                m &= board[col]
            if temp is not None:
                m &= temp[d]
            valid = m & observed
            day_n, zero = daily_means(d[valid], raw[valid], n, 0)
            key = label, cohort
            endpoint_meta[key] = dict(eligible_D_D1=int(m.sum()), immature=int((m & immature).sum()),
                                      target_missing=int((m & ~immature & ~observed).sum()),
                                      mature=int(valid.sum()), one_price_down_at_target=int(down[d[valid], col[valid]].sum()),
                                      daily_n=day_n, daily_zero_bp_mean=nan_to_none(zero))
            native.require(endpoint_meta[key]["eligible_D_D1"] == sum(endpoint_meta[key][k] for k in
                           ("immature", "target_missing", "mature")), "endpoint ledger does not tie")
            raw_values[key], zero_means[key] = raw[valid], zero
    fees = {}
    for fee, (buy, sell) in FEES.items():
        data = {}
        for (label, cohort), ratio in raw_values.items():
            to_fee = lambda a: (a + 1.) * (1. - sell) / (1. + buy) - 1.
            current = to_fee(zero_means[label, cohort])
            all_a = to_fee(zero_means["ALL", "ALL_A_BENCHMARK"])
            control = to_fee(zero_means[label, "C0"])
            data.setdefault(label, {})[cohort] = dict(stock_days=summary(net(ratio, fee)),
                                                       vs_all_A=paired(current, all_a, horizon),
                                                       vs_C0=paired(current, control, horizon) if cohort in F5 else None)
        fees[str(fee)] = data
    meta = {label: {k: v for (key, k), v in endpoint_meta.items() if key == label} for label in slices}
    return dict(endpoint=meta, by_fee=fees)


def run_window(local, prices, board_ids, dates, marks):
    opening, close, flags, states, status, down, temperatures, _ = prices
    same, recent = marks
    a, b = local.start, local.stop
    temp = temperatures[a:b]
    op, cl, raw_status, down = opening[a:b], close[a:b], status[a:b], down[a:b]
    defined, picked, attrition = cohort_masks(flags[:, a:b], states[:, a:b], raw_status, temp)
    side = (same[:, a:b], recent[:, a:b]) if same is not None else (None, None)
    attrition["D_plus_1"] = {}
    for name, d_only in defined.items():
        end = d_only[-1].sum()
        if len(d_only) > 1:
            d1 = [int((d_only[:-1] & (raw_status[1:] == i)).sum()) for i in range(len(STATUS))]
        else:
            d1 = [0 for _ in STATUS]
        n = int(picked[name].sum())
        native.require(n == d1[1] and int(d_only.sum()) == sum(d1) + end, "D+1 attrition ledger does not tie")
        attrition["D_plus_1"][name] = dict(D_only=int(d_only.sum()), terminal_D1=int(end), D_D1=n,
                                           D1_status=dict(zip(STATUS, d1, strict=True)))
    metrics = {}
    for h in HORIZONS:
        ratio, one_down = endpoint(op, cl, raw_status, down, h)
        metrics[str(h)] = disaggregate(picked, ratio, one_down, board_ids, temp, h)
    ovs = {name: dict(D_ONLY=overlap(defined[name], *side), D_D1=overlap(picked[name], *side)) for name in F5}
    intersections = [[int((picked[first] & picked[other]).sum()) for other in F5] for first in F5]
    group_none = picked["C0"]
    all_hits = np.logical_or.reduce([picked[name] for name in F5])
    unclassified = picked["C0_BEAR_WY"] & ~group_none & ~all_hits
    native.require(not (group_none & all_hits).any() and
                   int(group_none.sum() + all_hits.sum() + unclassified.sum()) == picked["C0_BEAR_WY"].sum(),
                   "research pool partition does not tie")
    dd, cc = np.nonzero(all_hits)
    raw_bits = np.array([picked[name][dd, cc] for name in F5], dtype=np.uint8)
    signal = np.array([1, 2, 4], dtype=np.uint8) @ raw_bits
    if same is None:
        audit = [[int(d), int(c), int(f), None, None] for d, c, f in zip(dd, cc, signal, strict=True)]
    else:
        bit_weights = np.array([1, 2, 4, 8], dtype=np.uint8)
        h0 = bit_weights @ same[:4, dd + a, cc]
        h5 = bit_weights @ recent[:4, dd + a, cc]
        audit = np.column_stack((dd, cc, signal, h0, h5)).tolist()
    return dict(dates=dates[a:b], attrition=attrition, metrics_by_horizon=metrics, overlap=ovs,
                F5_key_ledger=dict(columns=["window_D_idx", "ACT106_source_idx", "F5_bits",
                                             "legacy_same_D_bits", "legacy_trailing_5_bits"], rows=audit),
                prototype_intersections_D_D1=intersections,
                prototype_partition_D_D1=dict(pooled=int(picked["C0_BEAR_WY"].sum()), any_F5=int(all_hits.sum()),
                                               C0=int(group_none.sum()), unclassified=int(unclassified.sum())),
                temperature_sessions={BANDS[i]: int((temp == i).sum()) for i in range(len(BANDS))})


def gates(windows, g0):
    output = {}
    for name in F5:
        obs = [w["overlap"][name]["D_D1"] for w in windows.values()]
        denominator = sum(x["denominator"] for x in obs)
        if denominator and all(x["status"] == "CONFIRMED" for x in obs):
            same = sum(x["same_D"]["ANY"]["n"] for x in obs)
            recent = sum(x["D_minus_4_through_D"]["ANY"]["n"] for x in obs)
            g1 = dict(status="PASS" if same == 0 and recent / denominator < .15 else "FAIL",
                      denominator=denominator, same_D_hits=same, same_D_rate=same / denominator,
                      trailing_5_hits=recent, trailing_5_rate=recent / denominator)
        else:
            g1 = dict(status="CANNOT_CONFIRM", denominator=denominator, same_D_hits=None, same_D_rate=None,
                      trailing_5_hits=None, trailing_5_rate=None)
        by_horizon = {}
        for h in (3, 5):
            side = windows["validation"]["metrics_by_horizon"][str(h)]["by_fee"]["40"]["ALL"]
            n = side[name]["stock_days"]["n"]
            ex = side[name]["vs_all_A"]
            cc = side[name]["vs_C0"]
            e, t, c = ex["mean"], ex["day_cluster_t"], cc["mean"]
            left, bench = side[name]["stock_days"]["ES05"], side["C0"]["stock_days"]["ES05"]
            gap = left - bench if left is not None and bench is not None else None
            g2 = e is not None and e > 0 and t is not None and t > 2. and c is not None and c > 0.
            g3 = n >= 200 and gap is not None and gap >= -.015 - LIMIT_EPS
            by_horizon[str(h)] = dict(G2="PASS" if g2 else "FAIL", G3="PASS" if g3 else "FAIL", n=n,
                                      stock_day_ES05_gap_to_C0=gap, **dict(excess_vs_all_A=e, day_cluster_t=t, excess_vs_C0=c))
        admissible = [int(h) for h, x in by_horizon.items() if x["G2"] == x["G3"] == "PASS"]
        output[name] = dict(G0=g0, G1=g1, validation_40bp=by_horizon, horizons_passing_G2_G3=admissible,
                            verdict="PASS" if g0 == g1["status"] == "PASS" and admissible else "FAIL")
    return output


def evaluate(entries, dates, prices, history, g0):
    boards = np.array([native.BOARDS.index(row["board"]) for row in entries])
    marks = legacy_masks(history, entries, len(dates))
    windows = {w: run_window(slice(dates.index(a), dates.index(b) + 1), prices, boards, dates, marks)
               for w, (a, b) in WINDOWS.items()}
    return windows, gates(windows, g0)
