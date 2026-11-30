"""Independent sampled-date reference for X and same-day T+5 control outcomes."""
from collections import defaultdict
import math
import random

import numpy as np

from bound import COST, QA_SEED, module_refs


def schedule(dates):
    end = {year: max(i for i, d in enumerate(dates) if d // 10000 == year) for year in range(2019, 2024)}
    rnd = sorted(random.Random(QA_SEED).sample([i for i in range(len(dates)) if i not in end.values()], 24))
    return rnd, list(end.values())


def benchmark_adjust(days, close, actions):
    """Rebuild the forward factor with independent date indexing and arithmetic."""
    unique = defaultdict(set)
    for d, *event in actions:
        unique[d].add(tuple(event))
    pending = defaultdict(list)
    for d, terms in sorted(unique.items()):
        p = int(np.searchsorted(days, d))
        if 0 < p < len(days):
            pending[p].append(terms)
    factors = np.ones(len(days))
    for p, groups in pending.items():
        raw_previous = close[p - 1]
        ex_previous = raw_previous
        for identities in groups:
            if len(identities) != 1:
                ex_previous = np.nan
                break
            cash, quote, bonus, offered = next(iter(identities))
            value = (ex_previous - cash / 10 + quote * offered / 10) / (1 + (offered + bonus) / 10)
            if not np.isfinite(value) or value <= 0:
                ex_previous = np.nan
                break
            ex_previous = value
        factors[p] = raw_previous / ex_previous
    return np.cumprod(factors)


def reference_series(prices, lows, highs):
    """Window-wise numpy reference, independent of A's live rolling state."""
    _, inherited = module_refs()
    w = inherited.ema10(inherited.ema10(prices))
    y = (sum(inherited.moving_mean_exact(prices, x) for x in (14, 28, 57, 114)) / 4.)
    bbi = (sum(inherited.moving_mean_exact(prices, x) for x in (3, 6, 12, 24)) / 4.)
    j = np.full(len(prices), np.nan)
    if len(j) >= 9:
        window = np.lib.stride_tricks.sliding_window_view
        floor = np.min(window(lows, 9), axis=1)
        ceiling = np.max(window(highs, 9), axis=1)
        valid = ceiling != floor
        spread = ceiling - floor
        value = np.full(len(floor), np.nan)
        np.divide(100. * (prices[8:] - floor), spread, where=valid, out=value)
        k = d = 50.
        for i, rsv in enumerate(value, 8):
            if np.isfinite(rsv):
                k = (2. * k + rsv) / 3.
                d = (2. * d + k) / 3.
                j[i] = 3. * k - 2. * d
    return w, y, bbi, j


def wy(w, y):
    if not np.isfinite(y) or not np.isfinite(w):
        return 0
    return 1 if w > y else 2 if w == y else 3


def get_number(v):
    return float(v) if np.isfinite(v) else float("nan")


def matches(row, scalars, categorical):
    return (all(np.isclose(row[name], value, equal_nan=True, atol=2e-9, rtol=2e-9) for name, value in scalars.items())
            and all(row[name] == value for name, value in categorical.items()))


def scalar_endpoint(ordinal, n, get, ad, raw, ix):
    outcome_day = ordinal + 5
    if outcome_day >= n:
        return 1, np.nan, False
    d, entry, end = [get.get(k) for k in (ordinal, ordinal + 1, outcome_day)]
    if entry is None or raw["open"][entry] <= 0:
        return 2, np.nan, False
    if end is None or raw["close"][end] <= 0:
        return 3, np.nan, False
    if any(j is None or not math.isfinite(ad[j]) for j in [d, entry, end]):
        return 4, np.nan, False
    bought = int(raw["open"][entry]) * .01 * ad[entry]
    sold = int(raw["close"][end]) * .01 * ad[end]
    held_proxy = (raw["high"][entry] == raw["low"][entry] or raw["high"][end] == raw["low"][end])
    return 0, sold / bought - 1. - COST, held_proxy


def recompute(work, frozen, raw, ix, action_basis, positive, action_rows, actual):
    """Reconstruct membership over every stock for every selected QA date."""
    _, inherited = module_refs()
    audit_dates = work["audit_dates"]
    matrix = np.zeros((len(audit_dates), 5, 7))
    n = work["n"]
    start = work["start_offset"]
    valid_ix = ix[positive]
    valid_raw = raw[positive]
    frozen_by_day = {int(row["d"]): i for i, row in enumerate(frozen)}
    paired_pos = []
    for rr, d in enumerate(audit_dates):
        k = int(np.searchsorted(valid_ix, d + start))
        exists = False
        liq = np.nan
        if 19 <= k < len(valid_ix) and valid_ix[k] == d + start and valid_ix[k-19] == d + start - 19:
            amounts = valid_raw["amount"][k-19:k+1].astype(float)
            if np.all(np.isfinite(amounts) & (amounts > 0)):
                liq = float(np.mean(amounts))
                exists = liq >= 50_000_000.
        if exists != (d in frozen_by_day):
            raise ValueError(f"QA sampled Stage A independent BASE mismatch on index {d}")
        if exists:
            paired_pos.append((rr, d, k, liq))
    if not paired_pos:
        return {"members": 0, "compares": len(audit_dates), "control_totals": matrix}
    raw_close = raw["close"].astype(float) * .01
    ad = benchmark_adjust(raw["date"], raw_close, action_rows)
    if not np.allclose(ad, action_basis, equal_nan=True, rtol=2e-12, atol=2e-12):
        raise ValueError("QA independent GBBQ adjustment differs")
    prices = raw_close[positive] * ad[positive]
    highs = valid_raw["high"].astype(float) * .01 * ad[positive]
    lows = valid_raw["low"].astype(float) * .01 * ad[positive]
    w, y, bbi, j = reference_series(prices, lows, highs)
    weekly = inherited.week_facts(valid_raw["date"], prices, work["ordinals"])[0]
    all_d = {int(i - start): k for k, i in enumerate(ix) if i >= start}
    cause, net, _, entry_p, exit_p = actual
    for rr, d, k, liq in paired_pos:
        raw_vol = float(valid_raw["volume"][k])
        prior = j[max(0, k-3):k]
        min_j = float(np.min(prior[np.isfinite(prior)])) if len(prior) == 3 and np.isfinite(prior).any() else np.nan
        v4 = float(np.mean(valid_raw["volume"][k-4:k].astype(float))) if k >= 4 else np.nan
        change = (prices[k] / prices[k-1] - 1.) * 100 if k > 0 and prices[k-1] > 0 else np.nan
        daily = wy(w[k], y[k])
        p750 = np.nan
        if k < 749:
            rank_bucket = 3
        elif not (np.isfinite(prices[k]) and np.isfinite(highs[k-749:k+1]).all()
                   and np.isfinite(lows[k-749:k+1]).all()):
            rank_bucket = 4
        else:
            cs = prices[k-749:k+1]
            p750 = (np.count_nonzero(cs < prices[k]) + .5*np.count_nonzero(cs == prices[k])) / 750.
            rank_bucket = np.digitize(p750, [1/3, 2/3])
        first_known = daily != 0 and np.isfinite([bbi[k], j[k]]).all()
        h1 = first_known and bbi[k] > w[k] and daily == 1 and j[k] <= 13.
        second_known = rank_bucket <= 2 and (rank_bucket != 0 or first_known)
        h2 = h1 and rank_bucket == 0
        b2_known = daily != 0 and np.isfinite([min_j, v4, change, j[k]]).all()
        b2 = b2_known and min_j < 13. and raw_vol > v4*1.25 and change > 4. and j[k] < 70. and daily == 1
        ctrl1, ctrl2 = first_known and not h1, second_known and not h2
        fidx = frozen_by_day[d]
        scalars = dict(liquidity20=liq, bbi=bbi[k], daily_w=w[k], daily_y=y[k], daily_kdj_j=j[k],
                       daily_j_min_previous3=min_j, daily_volume=raw_vol, previous4_volume_mean=v4,
                       causal_d_price_change_pct=change, p750=p750)
        flags = dict(daily_wy_relation=daily, weekly_wy_relation=weekly[k], p750_bucket=rank_bucket,
                     h1=h1, h2=h2, b2=b2, h1_known=first_known, h2_known=second_known, b2_known=b2_known,
                     h1_control=ctrl1, h2_control=ctrl2)
        if not matches(frozen[fidx], scalars, flags):
            differences = [key for key, value in flags.items() if frozen[fidx][key] != value]
            differences.extend(key for key, value in scalars.items()
                               if not np.isclose(frozen[fidx][key], value, equal_nan=True, atol=2e-9, rtol=2e-9))
            raise ValueError(f"QA sampled causal features differ at index {d}: {differences}")
        c, yv, proxy = scalar_endpoint(d, n, all_d, ad, raw, ix)
        if c != cause[fidx] or not np.isclose(net[fidx], yv, equal_nan=True, rtol=2e-12, atol=2e-12) or proxy != (entry_p[fidx] or exit_p[fidx]):
            raise ValueError(f"QA sampled T+5 outcome differs on index {d}")
        for g, keep in enumerate([h1, ctrl1, h2, ctrl2, b2]):
            if keep:
                matrix[rr, g, c] += 1
                if c == 0:
                    matrix[rr, g, 5] += yv
                    matrix[rr, g, 6] += proxy
    return {"members": len(paired_pos), "compares": len(audit_dates), "control_totals": matrix}
