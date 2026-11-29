"""Causal market, personality, and trajectory calculations frozen by V1.1 + V1.1.1."""
from collections import Counter, defaultdict
from types import FunctionType

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as windows

from act83_contracts import COMMON_START, INDEX

EPS = 1e-12
FLOOR = 1e-30
MARKET = ("M1_PANIC", "M2_FREEZE", "M3_REPAIR_EVIDENCED", "M4_UPTREND", "M5_EBB")
M1, M2, M3, M4, M5 = MARKET
INVALID = "M0_INVALID"
RESIDUAL = "M3_RESIDUAL_UNCONFIRMED"
UNKNOWN = "UNKNOWN"
RAW = "STATE_RAW_5"
HYST = "STATE_HYSTERESIS_3D"
P = ("P1_HIGHVOL_TRENDY", "P2_HIGHVOL_CHOPPY", "P3_LOWVOL_TRENDY", "P4_LOWVOL_CHOPPY")
Q = ("Q1_RESILIENT_LEADER", "Q2_RESILIENT_HOLD", "Q3_NONRESIL_REBOUND", "Q4_WEAK_LAGGARD")
RANK_BINS = ("LOW_LE_35", "MIDDLE_35_TO_70", "HIGH_GT_70")


def rel(a, b):
    return (a - b) / np.maximum(np.maximum(np.abs(a), np.abs(b)), FLOOR)


def classify_market(c, w, y, d_w, gap, r20, r5, dd, vr, pc, pv):
    short = rel(w, y) < -EPS
    rising = d_w > EPS
    above = rel(c, w) >= -EPS
    if short and d_w < -EPS and (r20 <= -0.05 + EPS or dd <= -0.08 + EPS) and vr >= 0.75 - EPS:
        return M1, None
    if short and dd <= -0.06 + EPS and (vr < 0.75 - EPS or pv <= 0.25 + EPS) and r5 > -0.03 + EPS:
        return M2, None
    if not short and (not rising or not above or dd <= -0.05 + EPS):
        return M5, "A"
    if short and pc > 0.70 + EPS:
        return M5, "B"
    long = not short and rising and above
    if long and dd > -0.05 + EPS and (gap >= 0.03 - EPS or pc > 0.70 + EPS):
        return M4, None
    if (short and d_w >= -EPS and above) or (long and gap < 0.03 - EPS and pc <= 0.70 + EPS):
        return M3, None
    return RESIDUAL, None


def ema10(values):
    output = np.empty_like(values, dtype=float)
    output[0] = values[0]
    a = 2 / 11
    for i in range(1, len(values)):
        output[i] = a * values[i] + (1 - a) * output[i - 1]
    return output


def market_states(close, volume):
    n = len(close)
    w = ema10(ema10(close))
    y = np.full(n, np.nan)
    for i in range(113, n):
        y[i] = sum(sum(close[i - k + 1:i + 1]) / k for k in (14, 28, 57, 114)) / 4
    v5 = windows(volume, 5).mean(axis=1) if n >= 5 else np.empty(0)
    states, branch = [INVALID] * n, [None] * n
    for i in range(253, n):
        price = close[i]
        pc = np.count_nonzero(rel(close[i - 249:i + 1], price) <= EPS) / 250
        v5_window = v5[i - 253:i - 3]
        pv = np.count_nonzero(v5_window <= v5_window[-1] + EPS) / 250
        states[i], branch[i] = classify_market(
            price, w[i], y[i], (w[i] - w[i - 5]) / w[i - 5], (w[i] - y[i]) / y[i],
            price / close[i - 20] - 1, price / close[i - 5] - 1, price / close[i - 59:i + 1].max() - 1,
            v5_window[-1] / volume[i - 59:i + 1].mean(), pc, pv,
        )
    return states, branch, w, y


def hysteresis(raw):
    candidate, streak, confirmed = None, 0, UNKNOWN
    journal = []
    for state in raw:
        if state not in MARKET:
            candidate, streak, confirmed = None, 0, UNKNOWN
            reason = "RESIDUAL_RAW" if state == RESIDUAL else "INVALID_RAW"
        else:
            streak = streak + 1 if state == candidate else 1
            candidate = state
            if streak == 3:
                confirmed = state
            reason = "PENDING_3D" if confirmed == UNKNOWN else None
        journal.append((state, candidate, streak, confirmed,
                        state in MARKET and state != confirmed, reason))
    return journal


def switch_receipts(days, journal, first, old, w, y, close):
    old_raw = {d: old.state(float(c), float(a), float(b) if np.isfinite(b) else None)
               for d, c, a, b in zip(days, close, w, y)}
    previous_modes = {old.RAW: old_raw, old.CONFIRM: old.confirmed(old_raw)}
    new_modes = {
        RAW: {d: r[0] for d, r in zip(days, journal)},
        HYST: {d: r[3] for d, r in zip(days, journal)},
    }
    # Reuse the old counter unchanged with only the new registered mode and state sets.
    original = old.switch_diagnostics
    configured = FunctionType(original.__code__, {**original.__globals__, "STATES": MARKET,
                              "SWITCHES": (RAW, HYST), "CONFIRM": HYST})
    scopes = {}
    for name, start in (("old_comparable_full_history", first), ("common_window", COMMON_START)):
        interval = [d for d in days if d >= start]
        if not interval:
            raise ValueError("empty frozen switch scope")
        new = configured(days, new_modes, dict.fromkeys(days), start, {})
        legacy = original(days, previous_modes, old.episodes(old_raw), start, {})
        for mode, values in ((mode, dct[mode]) for dct, keys in
                             ((new, (RAW, HYST)), (legacy, old.SWITCHES)) for mode in keys):
            n = values["effective_regime_switches_ignoring_pause_but_reset_at_missing"]
            k = values["effective_regime_round_trips_within_5_market_sessions"]
            labels = (new_modes if mode in new_modes else previous_modes)[mode]
            transitions = defaultdict(Counter)
            dwell = defaultdict(list)
            prev, duration = None, 0
            for day in interval:
                label = labels[day]
                if label == prev:
                    duration += 1
                    continue
                if prev is not None:
                    transitions[prev][label] += 1
                    dwell[prev].append(duration)
                prev, duration = label, 1
            dwell[prev].append(duration)
            values["transition_matrix_changes"] = {src: dict(dst) for src, dst in transitions.items()}
            values["dwell"] = {k: {"runs": len(v), "total_days": sum(v), "mean_days": sum(v) / len(v),
                                   "max_days": max(v)} for k, v in dwell.items()}
            values["short_round_trip_ratio"] = k / n if n else None
            values["short_round_trip_state"] = "DECIDABLE" if n else "UNDECIDABLE"

        # Count first confirmations of distinct candidate streaks, including return-to-held
        # streaks only when the confirmed state actually changes.
        transitions = Counter()
        stale = unknown = 0
        previous = UNKNOWN
        for d, row in zip(days, journal):
            if d < start:
                previous = row[3]
                continue
            if row[3] in MARKET and row[3] != previous and row[2] == 3:
                transitions[row[2] - 1] += 1
            previous = row[3]
            stale += row[4]
            unknown += row[3] == UNKNOWN
        new[HYST].update(stale_days=stale, unknown_days=unknown,
                         confirmed_confirmation_delay_sessions=dict(transitions),
                         valid_state_coverage=(len(interval) - unknown) / len(interval))
        new[RAW]["valid_state_coverage"] = sum(new[RAW]["state_days"].get(s, 0) for s in MARKET) / len(interval)
        new.pop("confirmation_delay_market_sessions")
        scopes[name] = dict(first_session=interval[0], last_session=interval[-1],
                            market_sessions=len(interval), new=new, old_on_effective_sse_calendar=legacy)
    return scopes


def _aligned(chains, days, code, breaks=()):
    prices, volume = np.full(len(days), np.nan), np.full(len(days), np.nan)
    observed = {b.trade_date: b for b in chains[code].raw}
    reason = np.full(len(days), "SUSPENSION_OR_MISSING_BAR", dtype="<U28")
    for i, d in enumerate(days):
        bar = observed.get(d)
        if d in breaks:
            reason[i] = "ADJ_BREAK"
        elif bar is not None and not bar.positive_ohlc:
            reason[i] = "INVALID_PRICE"
        elif bar is not None and bar.volume > 0:
            prices[i], volume[i], reason[i] = bar.close, bar.volume, ""
    return prices, volume, reason


def aligned_axes(prices, volume, market):
    n = len(prices)
    features = {f: np.full(n, np.nan) for f in
                ("Vol120", "ER120", "Beta120", "Impulse60", "VolCV60", "P250", "P750")}
    if n >= 121:
        arr = windows(prices, 121)
        good = np.isfinite(arr).all(axis=1)
        stock_returns = np.diff(np.log(arr[good]), axis=1)
        market_returns = np.diff(np.log(windows(market, 121)[good]), axis=1)
        if len(stock_returns):
            features["Vol120"][120:][good] = stock_returns.std(axis=1, ddof=1) * np.sqrt(252)
            v = arr[good]
            path = np.abs(np.diff(v, axis=1)).sum(axis=1)
            features["ER120"][120:][good] = np.divide(np.abs(v[:, -1] - v[:, 0]), path,
                out=np.full(len(path), np.nan), where=path > 0)
            mean_s = stock_returns.mean(axis=1, keepdims=True)
            mean_m = market_returns.mean(axis=1, keepdims=True)
            variance = ((market_returns - mean_m) ** 2).sum(axis=1)
            covar = ((stock_returns - mean_s) * (market_returns - mean_m)).sum(axis=1)
            features["Beta120"][120:][good] = np.divide(covar, variance,
                out=np.full(len(variance), np.nan), where=variance > 0)
    if n >= 61:
        arr = windows(prices, 61)
        good = np.isfinite(arr).all(axis=1)
        v = arr[good]
        moves = v[:, 1:] / v[:, :-1] - 1
        features["Impulse60"][60:][good] = (moves >= 0.05 - EPS).mean(axis=1)
    if n >= 60:
        # V1.1 defines volume CV over the last 60 valid individual bars.
        valid_index = np.flatnonzero(np.isfinite(volume))
        if len(valid_index) >= 60:
            v = windows(volume[valid_index], 60)
            features["VolCV60"][valid_index[59:]] = v.std(axis=1, ddof=1) / v.mean(axis=1)
    for width in (250, 750):
        if n >= width:
            arr = windows(prices, width)
            good = np.isfinite(arr).all(axis=1)
            subset = arr[good]
            features[f"P{width}"][width - 1:][good] = (rel(subset, subset[:, -1:]) <= EPS).mean(axis=1)
    return features


def _max_drawdown(arr):
    return np.min(arr / np.maximum.accumulate(arr, axis=-1) - 1, axis=-1)


def trajectory(prices, market, gap_reason):
    n = len(prices)
    quadrants = np.full(n, UNKNOWN, dtype="<U24")
    reason = np.full(n, "WINDOW_LT21", dtype="<U46")
    result = {f: np.full(n, np.nan) for f in ("Resil20", "LeadBounce", "DDRatio20", "max_abs_down_day_excess")}
    result.update(DD_DENOM_CLAMPED=np.zeros(n, dtype=bool), abs_guard=np.full(n, -1, dtype=np.int8),
                  resilient_valid=np.zeros(n, dtype=bool), recovery_valid=np.zeros(n, dtype=bool))
    if n >= 6:
        arr = windows(prices, 6)
        good = np.isfinite(arr).all(axis=1)
        result["abs_guard"][5:][good] = (arr[good, -1] / arr[good, 0] - 1 > -0.03 + EPS)
    for i in range(20, n):
        v = prices[i - 20:i + 1]
        if not np.isfinite(v).all():
            invalid = set(gap_reason[i - 20:i + 1])
            reason[i] = next(k for k in ("ADJ_BREAK", "INVALID_PRICE", "SUSPENSION_OR_MISSING_BAR") if k in invalid)
            continue
        m = market[i - 20:i + 1]
        stock_moves, market_moves = v[1:] / v[:-1] - 1, m[1:] / m[:-1] - 1
        down = market_moves < -EPS
        trough = np.flatnonzero(np.abs(rel(m[1:], m[1:].min())) <= EPS)[-1] + 1
        if down.sum() >= 5:
            excess = stock_moves[down] - market_moves[down]
            result["Resil20"][i] = excess.mean()
            result["max_abs_down_day_excess"][i] = excess[np.argmax(np.abs(excess))]
            result["resilient_valid"][i] = True
        else:
            dd_mkt = _max_drawdown(m[1:])
            result["DDRatio20"][i] = _max_drawdown(v[1:]) / min(dd_mkt, -0.005)
            result["DD_DENOM_CLAMPED"][i] = dd_mkt > -0.005
        if trough == 20:
            reason[i] = "RECOVERY_UNOBSERVABLE" if result["resilient_valid"][i] else "FEW_DOWN_DAYS;RECOVERY_UNOBSERVABLE"
            continue
        result["recovery_valid"][i] = True
        result["LeadBounce"][i] = v[-1] / v[trough] - m[-1] / m[trough]
        if not result["resilient_valid"][i]:
            reason[i] = "FEW_DOWN_DAYS"
            continue
        rs = v / m
        lead = result["LeadBounce"][i] > EPS and rel(rs[-1], rs[-10:].mean()) > EPS and rel(rs[-1], rs[-6]) > EPS
        resilient = result["Resil20"][i] > EPS
        quadrants[i] = Q[2 * (not resilient) + (not lead)]
        reason[i] = ""
    result["quadrant"] = quadrants
    result["reason"] = reason
    return result


def bucket_cross_section(axes):
    vol, er = (np.column_stack([a[k] for a in axes]) for k in ("Vol120", "ER120"))
    good = np.isfinite(vol) & np.isfinite(er)
    buckets = np.full(vol.shape, "UNKNOWN_AXIS", dtype="<U20")
    journal = []
    for i in range(len(vol)):
        active = good[i]
        count = int(active.sum())
        if count < 20:
            buckets[i, :] = "UNKNOWN_XS_LT20"
            journal.append((count, 0, 0, 0, 0, 0, 0))
            continue
        a, b = vol[i, active], er[i, active]
        x, y = rel(a, np.median(a)), rel(b, np.median(b))
        ia, ib = x >= -EPS, y >= -EPS
        buckets[i, active] = np.array(P)[2 * (~ia) + (~ib)]
        journal.append((count, int((np.abs(x) <= EPS).sum()), int((np.abs(y) <= EPS).sum()),
                        int((ia & ib).sum()), int((ia & ~ib).sum()), int((~ia & ib).sum()), int((~ia & ~ib).sum())))
    return buckets, journal


def build_features(chains, engine):
    index = chains[INDEX]
    days = index.days
    close, volume = (np.array([getattr(b, k) for b in index.bars]) for k in ("close", "volume"))
    states, branch, w, y = market_states(close, volume)
    state_journal = hysteresis(states)
    codes = sorted(set(chains) - {INDEX})
    axes, tracks = [], []
    for code in codes:
        prices, vol, gap = _aligned(chains, days, code)
        axes.append(aligned_axes(prices, vol, close))
        tracks.append({**trajectory(prices, close, gap), "point_is_valid": np.isfinite(prices)})
    buckets, xs_journal = bucket_cross_section(axes)
    return days, codes, state_journal, branch, axes, tracks, buckets, xs_journal, w, y, close


def rank_bin(value):
    if not np.isfinite(value):
        return UNKNOWN
    return RANK_BINS[0 if value <= 0.35 + EPS else 1 if value <= 0.70 + EPS else 2]
