"""Frozen D-day flags, ACT104R1 endpoint proxy, and within-family statistics."""
from hashlib import sha256
from math import ceil, sqrt

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from scope105 import FAMILIES, WINDOWS, require

HORIZONS = (5, 10)
FEES = {0: (0., 0.), 40: (.001, .003)}
TEMPERATURES = ("极寒", "低温黄金", "中温", "高温")
NEGATIVES = ("N1", "N2", "N3", "N_ANY")
GROUPS = (*NEGATIVES, "CLEAN", "MISSING", "ALL")
MISSING = 8
ENTRY_STATUS = ("EXECUTABLE", "D_MISSING", "D_ONE_PRICE_NO_ENTRY", "CROSS_WINDOW_D1",
                "D1_MISSING", "D1_ONE_PRICE_NO_ENTRY")
END_STATUS = ("MATURE", "NON_EXECUTABLE", "CROSS_WINDOW_ENDPOINT", "ENDPOINT_MISSING")
ROW_COLUMNS = ("D_index", "original_rank", "ticker", "N_bits_or_MISSING8", "entry_code",
               "H5_endpoint_code", "H5_gross_ratio", "H10_endpoint_code", "H10_gross_ratio",
               "adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close", "W", "J", "VR5")


def classify(opening, high, low, close, w, j, vr):
    if any(not np.isfinite(x) for x in (opening, high, low, close, w, j, vr)) or opening <= 0. or w <= 0.:
        return MISSING
    upper = (high - max(opening, close)) / max(high - low, 1e-8)
    n1 = vr >= 1.50 and upper >= .45 and close <= opening * 1.01
    n2 = (close - w) / w >= .06 and j >= 80.
    n3 = close < opening and (opening - close) / opening >= .025 and vr >= 1.25
    return int(n1) + 2 * int(n2) + 4 * int(n3)


def j_sequence(close, low, high):
    # Arithmetic and NaN-state semantics from ACT081 qa.reference_series / ACT102.
    j = np.full(len(close), np.nan)
    if len(j) < 9:
        return j
    floor = np.min(sliding_window_view(low, 9), axis=1)
    ceiling = np.max(sliding_window_view(high, 9), axis=1)
    value = np.full(len(floor), np.nan)
    np.divide(100. * (close[8:] - floor), ceiling - floor, where=ceiling != floor, out=value)
    k = d = 50.
    for i, rsv in enumerate(value, 8):
        if np.isfinite(rsv):
            k = (2. * k + rsv) / 3.
            d = (2. * d + k) / 3.
            j[i] = 3. * k - 2. * d
    return j


def observed(entry, raw, calendar, actions, src):
    bars = np.frombuffer(raw, dtype=src.NATIVE)
    slots = np.searchsorted(calendar, bars["date"])
    valid = ((slots < len(calendar)) & (calendar[np.minimum(slots, len(calendar) - 1)] == bars["date"])
             & src.price_mask(bars))
    bars, slots = bars[valid], slots[valid]
    factor, _ = src.adjustments(bars["date"], bars["close"] * .01, actions.get(entry["code"], []))
    active = bars["volume"] > 0
    quotes = bars[active]
    slots = slots[active]
    f = factor[active]
    op, hi, lo, cl = (quotes[name] * .01 * f for name in ("open", "high", "low", "close"))
    vol = quotes["volume"].astype(float)
    w = src.ema10(src.ema10(cl))
    j = j_sequence(cl, lo, hi)
    vr = vol / src.moving_mean_exact(vol, 5)

    one = (quotes["high"] == quotes["low"]) & (quotes["open"] == quotes["close"])
    good = np.isfinite(op) & np.isfinite(cl) & (op > 0.) & (cl > 0.)
    previous = np.r_[np.nan, cl[:-1]][:len(cl)]
    comparable = np.isfinite(previous) & (previous > 0.)
    change = np.divide(cl - previous, previous, where=comparable, out=np.full(len(cl), np.nan))
    code = entry["code"]
    threshold = .195 if code.endswith(".SZ") and code.startswith(("300", "301")) else .095
    # Exact ACT104R1 board proxies, including an unclassifiable one-price bar.
    no_entry = one & (~comparable | (change >= threshold - 1e-12))
    return slots, (op, hi, lo, cl, w, j, vr), good, no_entry


def day_result(d, quote_pos, fields, good, no_entry, window_end):
    p = quote_pos[d]
    features = tuple(a[p] for a in fields) if p >= 0 else (np.nan,) * len(fields)
    result = [classify(*features)]
    if p < 0 or not good[p]:
        entry = 1
    elif no_entry[p]:
        entry = 2
    elif d + 1 > window_end:
        entry = 3
    else:
        nxt = quote_pos[d + 1]
        entry = 4 if nxt < 0 or not good[nxt] else 5 if no_entry[nxt] else 0
    result.append(entry)
    opening, _, _, close, *_ = fields
    for horizon in HORIZONS:
        target = d + horizon
        ratio = None
        if entry:
            status = 1
        elif target > window_end:
            status = 2
        else:
            end = quote_pos[target]
            status = 3 if end < 0 or not good[end] else 0
            if status == 0:
                ratio = float(close[end] / opening[quote_pos[d + 1]])
                require(np.isfinite(ratio) and ratio > 0., "mature endpoint price invalid")
        result.extend((status, ratio))
    result.extend(float(x) if np.isfinite(x) else None for x in features)
    return result


def read_stock(task, calendar, actions, dates, window_end, inp, src):
    entry, expected, candidate_days = task
    raw = inp.read_prefix(entry)
    actual = len(raw)
    sha = sha256(raw).hexdigest()
    require(sha == expected and actual == entry["valid_prefix_bytes"], "historical numeric prefix SHA mismatch")
    latest = int(np.frombuffer(raw, dtype=src.NATIVE)["date"][-1])
    require(latest == entry["last_legal_date"], "native end date not the signed date")
    result = {}
    if candidate_days:
        offset = len(calendar) - len(dates)
        slots, fields, good, no_entry = observed(entry, raw, calendar, actions, src)
        quote_pos = np.full(len(dates), -1, dtype=np.int32)
        inside = slots >= offset
        quote_pos[slots[inside] - offset] = np.flatnonzero(inside)
        result = {d: day_result(d, quote_pos, fields, good, no_entry, window_end[d]) for d in candidate_days}
    return entry["code"], result, actual, latest, sha


def group_masks(bits):
    return {
        "N1": (bits & 1) != 0, "N2": (bits & 2) != 0, "N3": (bits & 4) != 0,
        "N_ANY": (bits > 0) & (bits < MISSING), "CLEAN": bits == 0,
        "MISSING": bits == MISSING, "ALL": np.ones(len(bits), dtype=bool),
    }


def fraction(n, d):
    return float(n / d) if d else None


def quantiles(x):
    require(len(x) > 0 and np.isfinite(x).all(), "missing ALL maturity for frozen quantile")
    return dict(P10=float(np.quantile(x, .10, method="linear")),
                P80=float(np.quantile(x, .80, method="linear")), ALL_mature_n=len(x))


def net_returns(ratio, fee):
    buy, sell = FEES[fee]
    return ratio * (1. - sell) / (1. + buy) - 1.


def thresholds(audits, dates):
    start, end = WINDOWS["discovery"]
    out = {}
    for family, rows in audits.items():
        out[family] = {}
        for h, status, ratio in zip(HORIZONS, (5, 7), (6, 8), strict=True):
            discovery = np.asarray([row[ratio] for row in rows if start <= dates[row[0]] <= end and row[status] == 0])
            out[family][str(h)] = {str(fee): quantiles(net_returns(discovery, fee)) for fee in FEES}
    return out


def observed_outcomes(x):
    if len(x) == 0:
        return dict(n=0, mean=None, median=None, win_rate=None, ES05=None)
    worst = ceil(.05 * len(x))
    return dict(n=len(x), mean=float(np.mean(x)), median=float(np.median(x)),
                win_rate=float(np.mean(x > 0.)), ES05=float(np.mean(np.partition(x, worst - 1)[:worst])))


def means_by_day(day, values, n_days):
    count = np.bincount(day, minlength=n_days)
    sums = np.bincount(day, weights=values, minlength=n_days)
    return np.divide(sums, count, out=np.full(n_days, np.nan), where=count > 0)


def paired(group, clean, h):
    matched = np.flatnonzero(np.isfinite(group) & np.isfinite(clean))
    x = group[matched] - clean[matched]
    n = len(x)
    mean = float(np.mean(x)) if n else None
    if n < 2:
        return dict(days=n, mean=mean, day_cluster_t=None, Newey_West_t=None, Newey_West_lags=h - 1)
    residual = x - mean
    scores = np.zeros(len(group))
    scores[matched] = residual
    ss = float(residual @ residual)
    hac = ss + sum(2. * (1. - lag / h) * float(scores[lag:] @ scores[:-lag]) for lag in range(1, h))
    scale = sqrt(n * (n - 1))
    return dict(days=n, mean=mean, day_cluster_t=mean * scale / sqrt(ss) if ss > 0 else None,
                Newey_West_t=mean * scale / sqrt(hac) if hac > 0 else None, Newey_West_lags=h - 1)


def hit_metrics(x, tail, top, all_tail_rate, all_top_n):
    n = len(x)
    tails = int(np.count_nonzero(tail))
    heads = int(np.count_nonzero(top))
    rate = fraction(tails, n)
    return dict(n=n, tail_hits=tails, tail_rate=rate,
                tail_lift=rate / all_tail_rate if rate is not None and all_tail_rate else None,
                top_hits=heads, top_injury=fraction(heads, all_top_n), top_rate=fraction(heads, n))


def fee_metrics(day, ratios, masks, temperatures, h, fee, cut, raw_n, n_days):
    values = net_returns(ratios, fee)
    tail, top = values <= cut["P10"], values >= cut["P80"]
    pool_tail = fraction(int(tail.sum()), len(tail))
    pool_top = int(top.sum())
    temp_d = temperatures[day]
    clean = means_by_day(day[masks["CLEAN"]], values[masks["CLEAN"]], n_days)
    temperature_baselines = {}
    temp_masks = {}
    for i, temp in enumerate(TEMPERATURES, 1):
        temp_masks[temp] = choose = temp_d == i
        temperature_baselines[temp] = (fraction(int(tail[choose].sum()), int(choose.sum())), int(top[choose].sum()))

    result = {}
    for group, mask in masks.items():
        selected = values[mask]
        a = hit_metrics(selected, tail[mask], top[mask], pool_tail, pool_top)
        side = means_by_day(day[mask], selected, n_days)
        a.update(observed_outcomes(selected), share_of_raw_family_pool=fraction(len(selected), raw_n),
                 share_of_mature_family_pool=fraction(len(selected), len(values)), paired_to_CLEAN=paired(side, clean, h))
        a["temperature"] = {}
        for temp, choose in temp_masks.items():
            use = choose & mask
            all_rate, all_top_n = temperature_baselines[temp]
            a["temperature"][temp] = hit_metrics(values[use], tail[use], top[use], all_rate, all_top_n)
        result[group] = a
    return result


def panels(rows, dates, regimes, frozen, window):
    start, end = WINDOWS[window]
    first, last = np.searchsorted(dates, (start, end))
    require(dates[first] == start and dates[last] == end, "window endpoint absent from market grid")
    selected = [row for row in rows if start <= dates[row[0]] <= end]
    day = np.asarray([row[0] for row in selected], dtype=int)
    bits = np.asarray([row[3] for row in selected], dtype=np.uint8)
    masks = group_masks(bits)
    entry = np.asarray([row[4] for row in selected], dtype=int)
    raw_n = len(day)
    require(int(masks["N_ANY"].sum() + masks["CLEAN"].sum() + masks["MISSING"].sum()) == raw_n,
            "feature group accounting did not reconcile")
    joint = {str(i): int(np.count_nonzero(bits == i)) for i in range(9)}
    raw_counts = dict(raw=raw_n, executable=int(np.count_nonzero(entry == 0)),
                      non_executable=int(np.count_nonzero(entry != 0)), entry_codes=counts(entry, ENTRY_STATUS),
                      raw_D1_cross_window=int(np.count_nonzero(day + 1 > last)), joint_feature_counts=joint)
    result = dict(first_market_index=int(first), last_market_index=int(last), family=raw_counts, horizons={})
    for h, status_i, ratio_i in zip(HORIZONS, (5, 7), (6, 8), strict=True):
        status = np.asarray([row[status_i] for row in selected], dtype=int)
        mature = status == 0
        executable = entry == 0
        require(np.array_equal(status == 1, ~executable)
                and np.array_equal(status == 2, executable & (day + h > last))
                and np.all(day[mature] + h <= last), "horizon status conservation or cross window violated")
        ratio = np.asarray([row[ratio_i] for row in selected if row[status_i] == 0])
        keys = {group: mask[mature] for group, mask in masks.items()}
        table = {}
        for group, mask in masks.items():
            table[group] = dict(raw=int(mask.sum()), executable=int((mask & executable).sum()),
                                feature_missing=int((mask & masks["MISSING"]).sum()),
                                endpoint_counts=counts(status[mask], END_STATUS),
                                raw_endpoint_cross_window=int((mask & (day + h > last)).sum()))
        by_fee = {}
        for fee in FEES:
            cut = frozen[str(h)][str(fee)]
            own = quantiles(net_returns(ratio, fee)) if window == "validation" else None
            by_fee[str(fee)] = dict(discovery_thresholds_applied=cut, validation_own_thresholds_descriptive=own,
                                    labels=fee_metrics(day[mature], ratio, keys, regimes, h, fee, cut, raw_n, len(dates)))
        result["horizons"][str(h)] = dict(counts=table, by_fee_bp=by_fee)
    return result


def counts(array, labels):
    return {label: int(np.count_nonzero(array == key)) for key, label in enumerate(labels)}


def gates(validation):
    result = {}
    for family in FAMILIES:
        report = validation[family]["horizons"]
        result[family] = {}
        for group in NEGATIVES:
            trials = {}
            for h in HORIZONS:
                metrics = report[str(h)]["by_fee_bp"]["40"]["labels"]
                label, clean = metrics[group], metrics["CLEAN"]
                pair = label["paired_to_CLEAN"]
                es = label["ES05"] - clean["ES05"] if label["ES05"] is not None and clean["ES05"] is not None else None
                g1 = label["n"] >= 100 and label["tail_lift"] is not None and label["tail_lift"] >= 1.50
                g2 = (label["top_injury"] is not None and label["top_injury"] < .15
                      and label["top_rate"] is not None and clean["top_rate"] is not None
                      and label["top_rate"] < clean["top_rate"])
                g3 = (pair["mean"] is not None and pair["mean"] < 0. and pair["day_cluster_t"] is not None
                      and pair["day_cluster_t"] < -2. and es is not None and es <= -.015)
                trials[str(h)] = dict(G0="PASS", G1=bool(g1), G2=bool(g2), G3=bool(g3), n=label["n"],
                                      tail_lift=label["tail_lift"], top_injury=label["top_injury"],
                                      label_top_rate=label["top_rate"], CLEAN_top_rate=clean["top_rate"],
                                      paired_CLEAN_delta=pair["mean"], day_cluster_t=pair["day_cluster_t"],
                                      ES05_minus_CLEAN=es)
            passed = [h for h, g in trials.items() if g["G1"] and g["G2"] and g["G3"]]
            result[family][group] = dict(status="RISK_TAG_ELIGIBLE" if passed else "TOMBSTONE",
                                         qualifying_horizons=passed, validation_40bp=trials)
    return result
