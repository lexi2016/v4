"""B1-47 source isolation, causal OHLCV projection, and short holding labels."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import file_digest, sha256
import json
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import re
import time

import numpy as np
import pandas as pd
from scipy.stats import rankdata
from threadpoolctl import threadpool_limits

import b1_44_source as signed


HORIZONS = (2, 3, 5)
WORKERS = 18
SHARDS = 54
HISTORY_END = 20261201
LIVE_DATES = (20261202, 20261203)
SECURITY = (
    "ret_1d", "ret_3d", "ret_5d", "ret_10d", "ret_20d", "ret_60d", "ret_252d",
    "dist_low_20d", "dist_high_60d", "ret_20d_volnorm",
    "overnight_1d", "intraday_1d", "overnight_5d", "intraday_5d",
    "clv", "body_p", "lo_p", "up_p", "tr_atr20", "overlap5",
    "rv20", "effort_result_div", "log_amount20", "peer_ret5_spread",
)
MARKET = ("B20", "dB20", "B60", "dB60", "Mret5", "Mrv", "Mclv", "limit_scissors")
FEATURES = SECURITY + MARKET
D2_D3 = {
    20261202: (
        "8b9d8f8c542e8bcd60272b40e6a056a3462a0eee278ed2cbb98445566b9568ca",
        "29000e46dd8bec70d08d9642435d747e3b7012762d67d2f557f14fafb5cbc218",
    ),
    20261203: (
        "73f5c12882175c8340678d0595442c4a71e67fba63b7c9e4810e6bb95578f16a",
        "fa91a1074dcbad6868a949890b76a9c4e5bfe0a0811036e54582c6b0b8e10431",
    ),
}
PEER_LOOKBACK = 60
PEER_COUNT = 10
TAIL = 272
STATIC_VINTAGE = 20260812
STATIC_ST_LABEL = re.compile(r"^(?:S)?[*＊]?ST(?:$|[^A-Z])", re.IGNORECASE)
PATH_KEYS = ("market_open", "market_high", "market_low", "market_close", "action_scale", "action_shift")
FLAG_KEYS = ("buy_open", "sell_open", "sell_close")
ROUND_TRIP_40 = (1 - .002) / (1 + .002)
_NATIVE = None
_PEER = None


def _lag(values, period):
    out = np.full(len(values), np.nan)
    if period < len(values):
        out[period:] = values[:-period]
    return out


def _divide(a, b):
    return np.divide(a, b, out=np.full(np.broadcast_shapes(np.shape(a), np.shape(b)), np.nan),
                     where=np.isfinite(a) & np.isfinite(b) & (b > 0))


def _roll(x, n, method):
    return getattr(pd.Series(x).rolling(n, min_periods=n), method)().to_numpy()


def _field(flags, name):
    if name not in flags:
        return np.full(len(flags), np.nan)
    return pd.to_numeric(flags[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def board_of(code):
    if code.endswith(".BJ"):
        return 3
    if code.startswith(("688", "689")) and code.endswith(".SH"):
        return 2
    if code.startswith("30") and code.endswith(".SZ"):
        return 1
    if (code.startswith("60") and code.endswith(".SH")) or (code.startswith("00") and code.endswith(".SZ")):
        return 0
    return 4


def instrument_features(normalized, vol, amount, scale, shift):
    """Re-express all historical price endpoints in the effective D coordinate."""
    o, h, low, c = normalized.T
    raw_o, raw_h, raw_l, raw_c = (v * scale + shift for v in (o, h, low, c))
    lagged = [_divide(raw_c, _lag(c, n) * scale + shift) - 1 for n in (1, 3, 5, 10, 20, 60, 252)]
    daily, ret20 = lagged[0], lagged[4]
    dist_low = _divide(raw_c, _roll(low, 20, "min") * scale + shift) - 1
    dist_high = _divide(raw_c, _roll(h, 60, "max") * scale + shift) - 1
    vol20 = _roll(daily, 20, "std")
    ret_vol = _divide(ret20, vol20 * np.sqrt(20))
    previous = _lag(c, 1)
    overnight = _divide(raw_o, previous * scale + shift) - 1
    intraday = _divide(raw_c, raw_o) - 1
    overnight5 = np.expm1(_roll(np.log1p(overnight), 5, "sum"))
    intraday5 = np.expm1(_roll(np.log1p(intraday), 5, "sum"))

    span = raw_h - raw_l
    span_safe = np.maximum(span, 1e-12)
    clv = np.where(span == 0, .5, (raw_c - raw_l) / span_safe)
    body = np.abs(raw_c - raw_o) / span_safe
    lower = (np.minimum(raw_c, raw_o) - raw_l) / span_safe
    upper = (raw_h - np.maximum(raw_c, raw_o)) / span_safe
    # Store the true-range path in invariant units so D applies one basis
    # to all prior true ranges, including action boundaries.
    true_range = np.maximum.reduce([h - low, np.abs(h - previous), np.abs(low - previous)])
    tr_atr = _divide(true_range, _roll(true_range, 20, "mean"))
    ph, pl = _lag(h, 1), _lag(low, 1)
    overlap = np.maximum(0, np.minimum(h, ph) - np.maximum(low, pl))
    width = np.maximum(np.minimum(h - low, ph - pl), 1e-12 / scale)
    overlap5 = _roll(overlap / width, 5, "mean")
    rv20 = _divide(vol, _roll(vol, 20, "mean"))
    effort = _divide(rv20, tr_atr + .1)
    observations = np.where(np.isfinite(vol) & (vol > 0) & np.isfinite(amount) & (amount > 0), amount, np.nan)
    amount20 = _roll(observations, 20, "mean")
    return np.column_stack((*lagged, dist_low, dist_high, ret_vol, overnight, intraday,
                            overnight5, intraday5, clv, body, lower, upper, tr_atr,
                            overlap5, rv20, effort, np.log(amount20))), amount20


def _known_prior_close(norm):
    good = np.flatnonzero(np.isfinite(norm[:, 3]))
    match = np.searchsorted(good, np.arange(len(norm)), side="left") - 1
    if not len(good):
        return np.full(len(norm), np.nan)
    return np.where(match >= 0, norm[good[np.maximum(match, 0)], 3], np.nan)


def _aggregates(kb, day, index, normalized, raw, volume, scale, shift, flags, board, warmup):
    """Exact B142 member sums with separately constructed B147 execution masks."""
    current = normalized[index]
    volume = volume[index]
    trade = np.isfinite(volume) & np.isfinite(current).all(axis=1)
    last = _known_prior_close(normalized)[index] * scale[index] + shift[index]

    def field(name):
        return _field(flags, name)

    st = field("is_st_snapshot")
    local_st = pd.Series(st).ffill().to_numpy()
    same = (raw == raw[:, 3, None]).all(axis=1) & trade
    if board == 0:
        nominal = np.where((day < 20260706) & (local_st == 1), .05, .10)
        known_band = (day >= 20260706) | np.isfinite(local_st)
    elif board == 1:
        nominal = np.where(day < 20200824, .10, .20)
        known_band = np.ones(len(day), bool)
    else:
        nominal = np.full(len(day), .20 if board == 2 else .30)
        known_band = np.full(len(day), board in (2, 3), bool)
    listed = field("list_date")
    actual_listing = np.isfinite(listed) & (listed >= warmup[0]) & (listed <= day)
    offset = np.searchsorted(warmup, np.where(actual_listing, listed, 0))
    listing_start = actual_listing & (np.searchsorted(warmup, day) - offset < np.where(
        (board == 2) | ((board == 1) & (listed >= 20200824)) | ((board == 0) & (listed >= 20230410)), 5, 1))
    rate_ok = known_band & np.isfinite(last) & (last > 0) & ~listing_start
    cents = kb.pinned._round_cents_half_up
    provider_up = (field("is_one_word_limit_up_est") == 1) | (field("limit_up_approx") == 1)
    provider_down = (field("is_limit_down_est") == 1) | (field("limit_down_approx") == 1)
    lower = cents(raw[:, 0]) == cents(last * (1 - nominal))
    upper = cents(raw[:, 0]) == cents(last * (1 + nominal))
    flags_explicit = np.isin(field("limit_up_approx"), (0, 1)) & np.isin(field("limit_down_approx"), (0, 1))
    ambiguous = same & ~rate_ok & ~flags_explicit & ~provider_up & ~provider_down & ~listing_start
    locked_up = same & np.where(rate_ok, upper, provider_up & ~listing_start)
    locked_down = same & np.where(rate_ok, lower, provider_down & ~listing_start)
    can_buy = trade & ~locked_up & ~ambiguous
    can_sell = trade & ~locked_down & ~ambiguous
    if board == 3:
        can_buy &= day >= 20211115
        can_sell &= day >= 20211115

    daily = {k: np.zeros(len(day), dtype=float) for k in kb.TOTAL_FIELDS}
    if board != 3:
        adjacent = _lag(normalized[:, 3], 1)[index] * scale[index] + shift[index]
        rel = _divide(raw, adjacent[:, None])
        good = trade & np.isfinite(rel).all(axis=1)
        for name, column in zip(kb.TOTAL_FIELDS[:4], rel.T, strict=True):
            daily[name] = np.where(good, column, 0)
        daily["volume"] = np.where(good, volume, 0)
        daily["ohlcv_members"] = good
        daily["tradeable_members"] = trade
        for window in (20, 60):
            means = _roll(normalized[:, 3], window, "mean")[index]
            usable = trade & np.isfinite(means)
            daily[f"b{window}_members"] = usable
            daily[f"b{window}_above"] = usable & (current[:, 3] > means)
        bands = kb._limit_touches(last, day, raw, field, board, trade, warmup)
        for key, column in zip(("limit_members", "limit_up", "limit_down", "limit_provider_both_known",
                                "limit_provider_both_agree", "limit_excluded_listing"), bands, strict=True):
            daily[key] = column
        daily["excluded_unknown_band"] = trade & ~bands[0] & ~bands[-1]
    return (can_buy, can_sell, can_sell.copy()), daily, local_st


def _raw_timeline(frame, flags, calendar, basis, *, require_after=None):
    native_index = np.asarray(frame.index, dtype=np.int64)
    if native_index[-1] > calendar[-1] or (require_after is not None and native_index[-1] != require_after):
        raise RuntimeError("B147_NATIVE_OUTSIDE_DATE_FENCE")
    raw_prices = frame[["open", "high", "low", "close"]].to_numpy(dtype=float)
    raw_volume = frame["vol"].to_numpy(dtype=float)
    raw_amount = frame["amount"].to_numpy(dtype=float)
    times = np.searchsorted(calendar, native_index)
    good = ((times < len(calendar)) & (calendar[np.minimum(times, len(calendar) - 1)] == native_index)
            & np.isfinite(raw_prices).all(axis=1) & (raw_prices > 0).all(axis=1)
            & (raw_prices[:, 2] <= np.minimum(raw_prices[:, 0], raw_prices[:, 3]))
            & (raw_prices[:, 1] >= np.maximum(raw_prices[:, 0], raw_prices[:, 3]))
            & np.isfinite(raw_volume) & (raw_volume > 0))
    research_at = calendar >= 20191231
    good &= ~research_at[np.minimum(times, len(calendar) - 1)] | (
        pd.Series(native_index).map(flags["tradeable_basic"]).fillna(0).to_numpy() == 1)
    take = times[good]
    normalized = np.full((len(calendar), 4), np.nan)
    volume, amount = np.full((2, len(calendar)), np.nan)
    scale, shift = basis
    normalized[take] = (raw_prices[good] - shift[take, None]) / scale[take, None]
    volume[take], amount[take] = raw_volume[good], raw_amount[good]
    return normalized, volume, amount


def _assemble_stock(kb, code, normalized, volume, amount, scale, shift, warmup, flags, ix, static_name,
                    live_delimit=None, previous_static=np.nan):
    board = board_of(code)
    observed_flags = flags.reindex(warmup[ix])
    raw = normalized[ix] * scale[ix, None] + shift[ix, None]
    st = pd.Series(_field(observed_flags, "is_st_snapshot")).ffill().fillna(previous_static).to_numpy()
    audited_flags = observed_flags.copy()
    if live_delimit is not None:
        # Same-date selector is authoritative for the B142 market definition.
        # Use the signed older flag only to exclude candidates and adjudicate limits.
        exec_flags = observed_flags.assign(is_st_snapshot=st)
        _, daily, _ = _aggregates(kb, warmup[ix], ix, normalized, raw, volume, scale, shift, observed_flags, board, warmup)
        conditions, _, local_st = _aggregates(kb, warmup[ix], ix, normalized, raw, volume, scale, shift, exec_flags, board, warmup)
    else:
        conditions, daily, local_st = _aggregates(kb, warmup[ix], ix, normalized, raw, volume, scale, shift, audited_flags, board, warmup)
    if board <= 1:
        paths, mean_amount = instrument_features(normalized, volume, amount, scale, shift)
        pool = ((mean_amount[ix] >= 50_000_000) & (mean_amount[ix] <= 500_000_000)
                & np.isfinite(paths[ix, 4]) & (paths[ix, 4] >= -.35)
                & np.isfinite(normalized[ix]).all(axis=1) & (local_st != 1))
        offset = np.flatnonzero(pool)
        features = paths[ix[offset]].astype(np.float32)
        turned = mean_amount[ix[offset]]
        peer_daily = _divide(normalized[:, 3] * scale + shift, _lag(normalized[:, 3], 1) * scale + shift) - 1
        latest_features = (normalized[-TAIL:].copy(), volume[-TAIL:].copy(), amount[-TAIL:].copy(),
                           scale[-TAIL:].copy(), shift[-TAIL:].copy())
        unknown = int(np.count_nonzero(pool & ~np.isfinite(local_st)))
        static = float(local_st[-1])
    else:
        offset = np.empty(0, dtype=np.int32)
        features = np.empty((0, len(SECURITY) - 1), dtype=np.float32)
        turned = np.empty(0, dtype=float)
        peer_daily = np.full(len(warmup), np.nan)
        latest_features = (normalized[-TAIL:].copy(), volume[-TAIL:].copy(), amount[-TAIL:].copy(),
                           scale[-TAIL:].copy(), shift[-TAIL:].copy())
        unknown, static = 0, float(local_st[-1])
    marks = (*normalized[ix].T, scale[ix], shift[ix])
    return (offset, features, turned, peer_daily[ix[0] - PEER_LOOKBACK:ix[-1] + 1], marks, conditions,
            daily, static, unknown, latest_features, static_name)


def _native_init(warmup, axis, live_end=None):
    global _NATIVE
    kb = signed.dependencies()
    panel = kb.owner.base.B130.panel
    owner = panel.owner()
    if live_end is not None:
        owner.END = int(live_end)
        owner._codec.cache_clear()
    _NATIVE = (kb, panel, warmup, axis, live_end)


def _historical_worker(task):
    kb, panel, warmup, axis, _ = _NATIVE
    number, rows = task
    ix = np.searchsorted(warmup, axis)
    old = kb.owner.base.OLD
    results, missing = [], Counter()
    read_bytes = 0
    for code_id, code, flags, source in rows:
        native, actions, _, nbytes = panel.load_native(code, source)
        read_bytes += nbytes
        if native is None or native.empty or actions is None:
            missing[code[-2:]] += 1
            continue
        if any(int(action[0]) > HISTORY_END for action in actions):
            raise RuntimeError(f"B147_HISTORY_ACTION_AFTER_CUTOFF:{code}")
        scale, shift = old._basis(warmup, actions)
        normalized, volume, amount = _raw_timeline(native, flags, warmup, (scale, shift))
        results.append((code_id, _assemble_stock(kb, code, normalized, volume, amount, scale, shift,
                                                 warmup, flags, ix, "")))
    return results, {"shard": number, "pid": os.getpid(), "bytes": read_bytes, "missing": dict(missing)}


def _peer_init(name, shape):
    global _PEER
    block = shared_memory.SharedMemory(name=name, track=False)
    view = np.ndarray(shape, dtype=np.float64, buffer=block.buf)
    view.flags.writeable = False
    _PEER = (block, view)


def peer_spread(lag_window, recent5, pool):
    """Use the as-of D−1 Pearson sample and median same-D return of ten peers."""
    out = np.full(len(pool), np.nan)
    windows = lag_window[pool]
    valid = np.flatnonzero(np.isfinite(windows).all(axis=1) & (np.ptp(windows, axis=1) > 0)
                           & np.isfinite(recent5[pool]))
    if len(valid) <= PEER_COUNT:
        return out
    histories = windows[valid]
    centered = histories - histories.mean(axis=1, keepdims=True)
    unit = centered / np.linalg.norm(centered, axis=1, keepdims=True)
    corr = np.clip(unit @ unit.T, -1, 1)
    np.fill_diagonal(corr, -np.inf)
    partition = np.argpartition(-corr, PEER_COUNT - 1, axis=1)[:, :PEER_COUNT]
    cutoff = np.min(np.take_along_axis(corr, partition, axis=1), axis=1)
    tie_rows = np.flatnonzero((corr == cutoff[:, None]).sum(axis=1) >
                             (np.take_along_axis(corr, partition, axis=1) == cutoff[:, None]).sum(axis=1))
    for row in tie_rows:
        higher = np.flatnonzero(corr[row] > cutoff[row])
        exact = np.flatnonzero(corr[row] == cutoff[row])
        partition[row] = np.r_[higher, exact[:PEER_COUNT - len(higher)]]
    values = recent5[pool[valid]]
    out[valid] = np.median(values[partition], axis=1) - values
    return out


def _peer_shard(job):
    recent = _PEER[1]
    results = []
    with threadpool_limits(1):
        for day, start, pool in job:
            lag = recent[:, day: day + PEER_LOOKBACK]
            # Each input retains both the full signed calendar and D's
            # return at index day+LOOKBACK. NO D value enters correlation.
            trailing = recent[:, day + PEER_LOOKBACK - 4:day + PEER_LOOKBACK + 1]
            ret5 = np.prod(1 + trailing, axis=1) - 1
            results.append((start, peer_spread(lag, ret5, pool)))
    return os.getpid(), results


def _peer_values(daily, signal, code, periods, *, workers):
    if not len(signal):
        return np.empty(0), {"shm_bytes": 0, "workers": 0}
    blk = shared_memory.SharedMemory(create=True, size=daily.nbytes)
    arr = np.ndarray(daily.shape, dtype=daily.dtype, buffer=blk.buf)
    arr[:] = daily
    jobs = [[] for _ in range(SHARDS)]
    cuts = np.searchsorted(signal, np.arange(periods + 1))
    values = np.full(len(signal), np.nan)
    try:
        for day in np.flatnonzero(np.diff(cuts)):
            start, end = cuts[day:day + 2]
            jobs[day % SHARDS].append((int(day), int(start), code[start:end]))
        with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_peer_init,
                                 initargs=(blk.name, daily.shape)) as pool:
            pids = set()
            for pid, results in pool.map(_peer_shard, [job for job in jobs if job]):
                pids.add(pid)
                for start, out in results:
                    values[start:start + len(out)] = out
    finally:
        del arr
        blk.close()
        blk.unlink()
    return values, {"shm_bytes": daily.nbytes, "workers": len(pids), "window": "60 sessions ending D-1",
                    "peer_return": "median of 10 eligible peers t-5 to t close, less own; ties by code"}


def rank_block(values):
    counts = np.isfinite(values).sum(axis=0)
    ranks = rankdata(values, method="average", axis=0, nan_policy="omit")
    return np.where(counts == 1, np.where(np.isfinite(values), .5, np.nan),
                    (ranks - 1.) / np.maximum(counts - 1, 1))


def _ranked_rows(calendar, code_ids, stocks, peer_daily, market, *, workers, minimum_signal=0):
    signal, code, rows, amount = [], [], [], []
    for i in code_ids:
        positions, inputs, turnovers = stocks[i]
        include = positions >= minimum_signal
        if np.any(include):
            signal.append(positions[include])
            code.append(np.full(np.count_nonzero(include), i, np.int32))
            rows.append(inputs[include])
            amount.append(turnovers[include])
    dates = np.concatenate(signal).astype(np.int32)
    symbols = np.concatenate(code).astype(np.int32)
    order = np.lexsort((symbols, dates))
    dates, symbols = dates[order], symbols[order]
    values, amounts = np.concatenate(rows)[order], np.concatenate(amount)[order]
    peer, receipt = _peer_values(peer_daily, dates, symbols, len(calendar), workers=workers)
    values = np.column_stack((values, peer.astype(np.float32)))
    x = np.empty((len(dates), len(FEATURES)), dtype=np.float32)
    starts = np.searchsorted(dates, np.arange(len(calendar) + 1))
    for d in np.flatnonzero(np.diff(starts)):
        section = slice(starts[d], starts[d + 1])
        x[section, :len(SECURITY)] = rank_block(values[section])
        x[section, len(SECURITY):] = market[d]
    return dates, symbols, amounts, x, receipt


def _defer(openable):
    size = len(openable)
    return np.minimum.accumulate(np.where(openable, np.arange(size), size)[::-1])[::-1]


def _net_label(opened, close, scale, shift, buy, sell_open, sell_close, signal, scheduled, use_open):
    size = len(opened)
    t = np.asarray(scheduled, dtype=int)
    initial = np.minimum(t, size - 1)
    possible = (signal + 1 < size) & (t < size)
    entry = np.minimum(signal + 1, size - 1)
    okay = np.where(use_open, sell_open[initial], sell_close[initial])
    deferred = _defer(sell_open)
    next_ = np.r_[deferred, size]
    post = next_[np.minimum(t + 1, size)]
    actual = np.where(okay, t, post)
    possible &= buy[entry] & (actual < size)
    price_idx = np.minimum(actual, size - 1)
    raw_exit = np.where(np.asarray(use_open) | ~okay, opened[price_idx], close[price_idx])
    restored_exit = raw_exit * scale[price_idx] + shift[price_idx]
    entry_in_basis = opened[entry] * scale[price_idx] + shift[price_idx]
    net = _divide(restored_exit, entry_in_basis) * ROUND_TRIP_40 - 1
    possible &= np.isfinite(net)
    return np.where(possible, net, np.nan), np.where(possible, actual, -1).astype(np.int32), np.where(possible, raw_exit, np.nan)


def _labels(data, *, make_benchmark=True):
    calendar, code_ids = data["calendar"], data["codes"]
    day, code = (data[k] for k in ("signal", "code"))
    n = len(calendar)
    names = ("returns", "exit", "exit_price", "early_returns", "early_exit", "early_exit_price")
    payload = {k: {} for k in (*names, "benchmark", "benchmark_exit", "benchmark_count")}
    by_code = np.argsort(code, kind="stable")
    intervals = np.searchsorted(code[by_code], np.arange(len(code_ids) + 1))
    row_trigger = np.zeros(len(day), dtype=bool)
    all_days = np.arange(n)
    one_pass = None
    baseline = {"members_by_exchange": Counter(), "candidate_count": int(len(day))}
    for h in HORIZONS:
        expected = (
            np.full(len(day), np.nan), np.full(len(day), -1, np.int32), np.full(len(day), np.nan),
            np.full(len(day), np.nan), np.full(len(day), -1, np.int32), np.full(len(day), np.nan),
        )
        sums, counts = np.zeros(n), np.zeros(n, dtype=np.int32)
        max_exit = np.full(n, -1, np.int32)
        first_early_call = one_pass is None
        if first_early_call:
            one_pass = (np.zeros(n), np.zeros(n, dtype=np.int32), np.full(n, -1, dtype=np.int32))
        for i, symbol in enumerate(code_ids):
            left, right = intervals[i:i + 2]
            rows = by_code[left:right]
            if not make_benchmark and not len(rows):
                continue
            o, low, c, scale, shift = (data[key][i] for key in (
                "market_open", "market_low", "market_close", "action_scale", "action_shift"))
            buy, sell_open, sell_close = (data[key][i] for key in FLAG_KEYS)
            args = (o, c, scale, shift, buy, sell_open, sell_close)
            if make_benchmark:
                b, e, _ = _net_label(*args, all_days, all_days + h, False)
                b_known = np.isfinite(b) & np.isfinite(c)
                if first_early_call and np.any(b_known):
                    baseline["members_by_exchange"][symbol[-2:]] += 1
                sums += np.where(b_known, b, 0.)
                counts += b_known
                max_exit = np.maximum(max_exit, np.where(b_known, e, -1))
                if first_early_call:
                    be, ee, _ = _net_label(*args, all_days, all_days + 2, True)
                    earned = np.isfinite(be) & np.isfinite(c)
                    one_pass[0][:] += np.where(earned, be, 0)
                    one_pass[1][:] += earned
                    one_pass[2][:] = np.maximum(one_pass[2], np.where(earned, ee, -1))
            if not len(rows):
                continue
            selected = day[rows]
            early = ((selected + 1 < n) & (c[np.minimum(selected + 1, n - 1)] < low[selected]))
            row_trigger[rows] = early
            literal = _net_label(*args, selected, selected + h, False)
            with_stop = _net_label(*args, selected, selected + np.where(early, 2, h), early)
            for field, value in zip(expected, (*literal, *with_stop), strict=True):
                field[rows] = value
        for key, value in zip(names, expected, strict=True):
            payload[key][h] = value
        payload["benchmark"][h] = _divide(sums, counts)
        payload["benchmark_count"][h] = counts
        payload["benchmark_exit"][h] = max_exit
    payload["early_trigger"] = row_trigger
    payload["benchmark_early"] = _divide(one_pass[0], one_pass[1])
    payload["benchmark_early_exit"] = one_pass[2]
    payload["benchmark_members"] = dict(baseline["members_by_exchange"])
    return payload


def _partition(records):
    return [(i, records[i::SHARDS]) for i in range(SHARDS)]


def _reduce_totals(daily, increment):
    for key, contents in increment.items():
        daily[key] += contents


def _market(kb, totals):
    daily, states = kb._market_state(totals)
    data = np.column_stack([daily[name] for name in (*MARKET[:-1], "SCISSOR")])
    return data, states, daily


def _flags(group):
    frame = group.drop(columns="ts_code").set_index("trade_date", verify_integrity=True)
    frame["list_date"] = pd.to_numeric(frame["list_date"].astype("string").str.replace("-", "", regex=False),
                                       errors="coerce")
    return frame


def _display_names():
    path = (Path.home() / "Library/Application Support/com.lexi.research.shared/security/"
            "a_share_security_master_20260812.parquet")
    expected = "b2534b37fcd71a002acadf2aee9a2cf091e572949239c2982ba305b511ba31d2"
    if not path.is_file():
        return {}, {"status": "MISSING"}
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise RuntimeError("B147_DISPLAY_STATIC_MASTER_HASH_MISMATCH")
    file = pd.read_parquet(path, columns=["trade_date", "ts_code", "name"])
    if len(file) != 5541 or file["ts_code"].duplicated().any() or set(file["trade_date"].astype(str).str.replace("-", "")) != {"20260812"}:
        raise RuntimeError("B147_DISPLAY_STATIC_MASTER_SCOPE_MISMATCH")
    return file.set_index("ts_code")["name"].dropna().to_dict(), {"sha256": expected, "vintage": 20260812,
                                                                "purpose": "display only"}


def _projection(minimum_date, store_for_live, *, workers, retain_static_context=False):
    kb = signed.dependencies()
    panel = kb.owner.base.B130.panel
    files, native, calendar, warmup, proof = panel.manifest()
    if len(calendar) != 1675 or tuple(calendar[[0, -1]]) != (20200102, HISTORY_END):
        raise RuntimeError("B147_HISTORICAL_CALENDAR_MISMATCH")
    axis = np.r_[20191231, calendar]
    if not np.array_equal(warmup[-len(axis):], axis):
        raise RuntimeError("B147_HISTORICAL_MARKET_AXIS_MISMATCH")
    frame, panel_proof = panel.panel_rows(files, axis)
    universe_ids = frame["ts_code"].unique()
    codes = np.asarray(sorted(c for c in universe_ids if board_of(c) < 4))
    lookup = {code: i for i, code in enumerate(codes)}
    jobs = [(lookup[code], code, _flags(group), panel.native_pin(native.get(code)))
            for code, group in frame.groupby("ts_code", sort=False) if code in lookup]
    del frame, native
    shape = (len(codes), len(calendar))
    marks = {key: np.full(shape, np.nan) for key in PATH_KEYS}
    fills = {key: np.zeros(shape, bool) for key in FLAG_KEYS}
    daily = {k: np.zeros(len(axis), dtype=float) for k in kb.TOTAL_FIELDS}
    peer = np.full((len(codes), len(calendar) + PEER_LOOKBACK), np.nan)
    stocks, tails, telemetry, unknown = {}, {}, [], 0
    static = np.full(len(codes), np.nan)
    started = time.monotonic()
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_native_init,
                             initargs=(warmup, axis)) as pool:
        for results, receipt in pool.map(_historical_worker, _partition(jobs)):
            for i, stock in results:
                offsets, x, amount, ret1, paths, masks, increments, static[i], missing, tail, _ = stock
                selected = offsets > 0
                stocks[i] = (offsets[selected] - 1, x[selected], amount[selected])
                for key, value in zip(PATH_KEYS, paths, strict=True):
                    marks[key][i] = value[1:]
                for key, value in zip(FLAG_KEYS, masks, strict=True):
                    fills[key][i] = value[1:]
                peer[i] = ret1[1:]
                _reduce_totals(daily, increments)
                unknown += missing
                if store_for_live:
                    tails[i] = tail
            telemetry.append(receipt)
            if len(telemetry) % workers == 0:
                print(json.dumps({"phase": "B147_NATIVE", "shards": len(telemetry), "total": SHARDS,
                                  "minimum_date": minimum_date, "elapsed": time.monotonic() - started}), flush=True)
    observed = np.isfinite(marks["market_close"]).any(axis=1)
    if np.count_nonzero(observed) < 3000:
        raise RuntimeError("B147_HISTORICAL_READER_TOO_FEW_NATIVE_SYMBOLS")
    market, regime, market_daily = _market(kb, daily)
    if store_for_live:
        signal = code = np.empty(0, dtype=np.int32)
        amount20 = x = np.empty(0)
        peer_receipt = {"status": "deferred to live month assembly"}
    else:
        signal, code, amount20, x, peer_receipt = _ranked_rows(
            calendar, stocks, stocks, peer, market, workers=workers,
            minimum_signal=int(np.searchsorted(calendar, minimum_date)))
    result = {
        "calendar": calendar, "codes": codes, "names": np.full(len(codes), "", dtype=object),
        "signal": signal, "code": code, "amount20": amount20, "x": x, "market": market,
        "regime": regime, "market_daily": market_daily, "feature_names": FEATURES, **marks, **fills,
        "provenance": {
            "signed_price_reader": proof, "owner_projection": panel_proof,
            "b142_r_state_source": signed.PINS, "native_shards": len(telemetry), "native_worker_pids": sorted(
                {item["pid"] for item in telemetry}), "native_bytes": sum(item["bytes"] for item in telemetry),
            "native_missing": dict(sum((Counter(item["missing"]) for item in telemetry), Counter())),
            "ineligible_outside_board_symbols": int(len(universe_ids) - len(codes)),
            "observed_stock_count": int(np.count_nonzero(observed)),
            "candidate_unknown_static_st_rows": int(unknown),
            "static_st_policy": "exclude positive as-of or prior-known static flags; unknown not claimed non-ST",
            "peer": peer_receipt, "label_basis": "positive affine coordinates in actual execution day's basis",
        }
    }
    if store_for_live:
        result["live_context"] = (warmup, daily, tails, static, stocks, peer)
    if retain_static_context:
        result["static_research_context"] = (stocks, peer)
    return result


def load_history(*, workers=WORKERS, retain_static_context=False):
    """Separate close-time features, execution-bound labels, and All-A comparators."""
    if os.cpu_count() != WORKERS:
        raise RuntimeError("B147_REQUIRES_18_LOGICAL_CPU")
    result = _projection(20200102, False, workers=workers, retain_static_context=retain_static_context)
    result.update(_labels(result))
    return result


def _read_pinned(path, hex_digest):
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != hex_digest:
        raise RuntimeError(f"B147_LIVE_PIN_MISMATCH:{Path(path).name}")
    return json.loads(raw)


def _project_accepted_date(day, owner, reader):
    receipt_hash, generation = D2_D3[day]
    receipt_path = owner.OWNER / f"research_panel_daily/receipts/a-{day}.json"
    receipt = _read_pinned(receipt_path, receipt_hash)
    formula = receipt["formula"]
    if (receipt["status"] != "PARTIAL" or int(receipt["target_date"]) != day
            or int(formula["asof_date"]) != day or formula["generation_id"] != generation
            or formula["logical_reader_sha256"] != owner.READER_SHA):
        raise RuntimeError(f"B147_LIVE_WRONG_RECEIPT:{day}")
    paired_ref = formula["paired_publication"]
    paired = _read_pinned(paired_ref["path"], paired_ref["sha256"])
    selected = {}
    for role in ("backtest", "selector"):
        dated, link = receipt[role], paired["roles"][role]
        p_file = Path(dated)
        if link["path"] != dated or link["sha256"] != receipt[role + "_sha256"]:
            raise RuntimeError(f"B147_LIVE_WRONG_ROLE:{role}:{day}")
        with p_file.open("rb") as file:
            if file_digest(file, "sha256").hexdigest() != link["sha256"]:
                raise RuntimeError(f"B147_LIVE_LOGICAL_FILE_HASH:{role}:{day}")
        producer = link["producer_receipt"]
        candidate = _read_pinned(producer["path"], producer["sha256"])
        if (candidate["generation_id"] != generation or int(candidate["asof_date"]) != day
                or candidate["candidates"][role] != str(p_file)):
            raise RuntimeError(f"B147_LIVE_CANDIDATE_HASH:{role}:{day}")
        logical = reader.LogicalFile(p_file)
        metadata = json.loads(logical.schema_arrow.metadata[reader.META])
        if metadata["generation_id"] != generation or int(metadata["asof_date"]) != day:
            raise RuntimeError(f"B147_LIVE_LOGICAL_GENERATION:{role}:{day}")
        fields = ("tradeable_basic", "limit_up_approx", "limit_down_approx") if role == "backtest" else (
            *owner.SELECTOR_FIELDS, "name")
        dtype = str(logical.schema_arrow.field("trade_date").type)
        literal = str(day) if dtype in ("string", "large_string") else day
        batch = logical.read(columns=["ts_code", "trade_date", *fields],
                             filters=[("trade_date", "=", literal)]).to_pandas()
        batch["trade_date"] = batch["trade_date"].astype(int)
        if set(batch["trade_date"]) != {day} or batch["ts_code"].duplicated().any():
            raise RuntimeError(f"B147_LIVE_DATE_FILTER_ESCAPE:{role}:{day}")
        selected[role] = batch
    frame = selected["backtest"].merge(selected["selector"], on=["ts_code", "trade_date"],
                                       validate="one_to_one", how="left")
    ref = formula["adjustment_snapshot"]
    adjustment = _read_pinned(ref["path"], ref["sha256"])
    if int(adjustment["asof_date"]) != day or adjustment["historical_PIT"] is not False:
        raise RuntimeError(f"B147_LIVE_ADJUSTMENT_SCOPE:{day}")
    clean, seen = set(), set()
    for member in receipt["sync"]["authority"]["symbol_reconciliation"]:
        if member["market"] not in (0, 1):
            continue
        symbol = member["symbol"] + (".SH" if member["market"] == 1 else ".SZ")
        seen.add(symbol)
        if (member["classification"] == "ACCEPTED" and not member["quarantine"]
                and int(member["last_date_after"] or 0) == day and symbol in adjustment["symbols"]):
            clean.add(symbol)
    accepted = frame.loc[frame["ts_code"].isin(clean)]
    if len(accepted) != len(clean) or len(accepted) != {20261202: 5189, 20261203: 5217}[day]:
        raise RuntimeError(f"B147_LIVE_AUTHORIZED_COHORT_MISMATCH:{day}:{len(accepted)}/{len(clean)}")
    proofs = {"date": day, "status": "PARTIAL", "generation": generation, "receipt_sha256": receipt_hash,
              "reader_sha256": owner.READER_SHA, "adjustment_sha256": ref["sha256"], "paired_sha256": paired_ref["sha256"],
              "backtest_sha256": receipt["backtest_sha256"], "selector_sha256": receipt["selector_sha256"],
              "daily_product_authority_status": receipt["daily_product"].get("status"),
              "SH_SZ_reconciled": len(seen), "SH_SZ_accepted": len(accepted),
              "SH_SZ_receipt_coverage": len(accepted) / len(seen),
              "dated_name_known": int(accepted["name"].notna().sum()),
              "dated_ST_known": int(accepted["is_st_snapshot"].notna().sum())}
    return accepted, adjustment["symbols"], proofs


def _live_worker(task):
    kb, panel, warmup, _, live_day = _NATIVE
    number, rows = task
    result, missing, nbytes, static_inferred = [], Counter(), 0, 0
    for i, code, flags, ref, tail, previous_static in rows:
        stock, actions, _, count = panel.load_native(code, ref)
        nbytes += count
        if stock is None or stock.empty or actions is None or int(stock.index[-1]) != live_day:
            missing["missing_exact_target_native_or_actions"] += 1
            continue
        if any(int(action[0]) > live_day for action in actions):
            raise RuntimeError(f"B147_LIVE_POST_CUTOFF_ACTION:{code}:{live_day}")
        scale, shift = kb.owner.base.OLD._basis(warmup, actions)
        normalized, volume, amount = _raw_timeline(stock.iloc[-1:], flags, warmup, (scale, shift),
                                                   require_after=live_day)
        if tail is None:
            missing["no_verified_historical_projection"] += 1
            continue
        prior_values, prior_volume, prior_amount, prior_scale, prior_shift = tail
        m = len(prior_scale)
        # A revised historical action lineage cannot be silently grafted onto
        # the 12/01 frozen history or the separately accepted 12/02 prefix.
        if (not np.allclose(scale[-m - 1:-1], prior_scale, rtol=2e-12, atol=2e-12)
                or not np.allclose(shift[-m - 1:-1], prior_shift, rtol=2e-12, atol=2e-12)):
            missing["historical_affine_prefix_changed"] += 1
            continue
        normalized[-m - 1:-1], volume[-m - 1:-1], amount[-m - 1:-1] = prior_values, prior_volume, prior_amount
        dated_name = flags.iloc[-1]["name"]
        name = "" if pd.isna(dated_name) else str(dated_name).strip()
        built = _assemble_stock(kb, code, normalized, volume, amount, scale, shift, warmup, flags,
                                np.array([len(warmup) - 1]), name, live_delimit=live_day,
                                previous_static=previous_static)
        if not np.isfinite(built[4][3][0]):
            missing["untradeable_or_incomplete_target_ohlcv"] += 1
        static_inferred += int(np.isfinite(previous_static) and not np.isfinite(_field(flags, "is_st_snapshot")[0]))
        result.append((i, built))
    return result, {"shard": number, "pid": os.getpid(), "bytes": nbytes, "missing": dict(missing),
                    "older_static_flag_reused": static_inferred}


def _append_live_day(data, kb, reader, day, warmup, daily, tails, static, stocks, peer, *, workers):
    panel = kb.owner.base.B130.panel
    accepted, snapshots, provenance = _project_accepted_date(day, panel.owner(), reader)
    lookup = {code: i for i, code in enumerate(data["codes"])}
    previous_tails = dict(tails)
    tails.clear()
    days = np.append(data["calendar"], day)
    axis = days[-1:]
    warmup = np.append(warmup, day)
    planned = [(lookup[code], code, _flags(group), panel.native_pin(snapshots.get(code)),
                previous_tails.get(lookup[code]), static[lookup[code]])
               for code, group in accepted.groupby("ts_code", sort=False) if code in lookup]
    del snapshots, accepted
    daily = {key: np.r_[col, 0.] for key, col in daily.items()}
    peer = np.column_stack((peer, np.full(len(data["codes"]), np.nan)))
    for key in PATH_KEYS:
        data[key] = np.column_stack((data[key], np.full(len(data["codes"]), np.nan)))
    for key in FLAG_KEYS:
        data[key] = np.column_stack((data[key], np.zeros(len(data["codes"]), bool)))
    receipts, candidate_count, unknown = [], 0, 0
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_native_init,
                             initargs=(warmup, axis, day)) as pool:
        for results, receipt in pool.map(_live_worker, _partition(planned)):
            for i, built in results:
                offset, x, amount, ret1, paths, flags, totals, static[i], missing_st, tail, name = built
                j = len(days) - 1
                if len(offset):
                    candidate_count += len(offset)
                    dates0, x0, amount0 = stocks[i]
                    stocks[i] = (np.r_[dates0, offset + j], np.concatenate((x0, x)), np.r_[amount0, amount])
                unknown += missing_st
                for key, value in zip(PATH_KEYS, paths, strict=True):
                    data[key][i, j] = value[0]
                for key, value in zip(FLAG_KEYS, flags, strict=True):
                    data[key][i, j] = value[0]
                for key, value in totals.items():
                    daily[key][-1] += value[0]
                peer[i, -1] = ret1[-1]
                tails[i] = tail
                if name:
                    data["names"][i] = name
                    data["names_source"][i] = str(day) + "_DATED_SELECTOR"
            receipts.append(receipt)
    # Preserve the older causal prefix for an unobserved D2 bar without admitting a D2 fill.
    for i in previous_tails.keys() - tails.keys():
        prior_values, pv, pa, ps, ph = previous_tails[i]
        tails[i] = (np.vstack((prior_values[1:], np.full((1, 4), np.nan))),
                    np.r_[pv[1:], np.nan], np.r_[pa[1:], np.nan], np.r_[ps[1:], ps[-1]], np.r_[ph[1:], ph[-1]])
    provenance.update(native_projected=len(planned), native_bytes=sum(x["bytes"] for x in receipts),
                      observed_valid_tradeable=int(np.count_nonzero(np.isfinite(data["market_close"][:, -1]))),
                      native_missing=dict(sum((Counter(x["missing"]) for x in receipts), Counter())),
                      native_worker_pids=sorted({x["pid"] for x in receipts}),
                      older_static_flag_reused=sum(x["older_static_flag_reused"] for x in receipts),
                      candidate_st_unknown=unknown, modeled_rows=candidate_count,
                      previously_unseen_code_count=provenance["SH_SZ_accepted"] - len(planned))
    print(json.dumps({"phase": "B147_LIVE_DATED_PROJECTION", "date": day,
                      "accepted": provenance["SH_SZ_accepted"], "candidates": candidate_count,
                      "native_missing": provenance["native_missing"]}), flush=True)
    data["calendar"] = days
    return warmup, daily, peer, provenance


def load_live(history=None, *, workers=WORKERS):
    """A separate no-fit projection using Nov history and sealed D2/D3 append only."""
    if history is None:
        data = _projection(20261104, True, workers=workers)
    elif "live_context" in history:
        data = history
    else:
        raise RuntimeError("B147_LIVE_REQUIRES_ISOLATED_PROJECTION")
    if int(data["calendar"][-1]) != HISTORY_END:
        raise RuntimeError("B147_LIVE_HISTORY_ALREADY_EXTENDED")
    warmup, daily, tails, static, stocks, peer = data.pop("live_context")
    labels, name_receipt = _display_names()
    data["names"][:] = [labels.get(symbol, "") for symbol in data["codes"]]
    data["names_source"] = np.where(data["names"] != "", "STATIC_DISPLAY_20260812", "CANNOT_CONFIRM").astype(object)
    kb = signed.dependencies()
    reader, _ = kb.owner.base.B130.panel.owner()._reader()
    sources = {}
    for day in LIVE_DATES:
        warmup, daily, peer, receipt = _append_live_day(
            data, kb, reader, day, warmup, daily, tails, static, stocks, peer, workers=workers)
        sources[day] = receipt
    market, regime, market_daily = _market(kb, daily)
    previous_market, previous_regime = data["market"], data["regime"]
    if not np.array_equal(market[:-2], previous_market, equal_nan=True) or not np.array_equal(regime[:-2], previous_regime):
        raise RuntimeError("B147_LIVE_REWRITES_HISTORICAL_MARKET_STATE")
    data["market"], data["regime"], data["market_daily"] = market, regime, market_daily
    static_stocks, veto = _static_veto(stocks, data["codes"], data["calendar"], labels, name_receipt)
    signal, code, amount, x, peer_receipt = _ranked_rows(
        data["calendar"], static_stocks, static_stocks, peer, market, workers=workers,
        minimum_signal=int(np.searchsorted(data["calendar"], 20261104)))
    data.update(signal=signal, code=code, amount20=amount, x=x)
    data.update(_labels(data, make_benchmark=False))
    for date, source in sources.items():
        j = int(np.searchsorted(data["calendar"], date))
        source["static_name_veto_rows"] = sum(int(x["count"]) for x in veto["by_date"] if x["date"] == date)
        source["modeled_rows_after_static_name_veto"] = int(np.count_nonzero(signal == j))
    data["live_provenance"] = {
        "status": "PARTIAL", "dated_sources": sources, "name_reference": name_receipt, "static_name_veto": veto,
        "peer": peer_receipt, "cutoff": LIVE_DATES[-1], "inference_only": True, "FIT": 0,
        "traditional_ST": "known positives from dated/prior owner flags or strictly prior signed static ST-prefixed name excluded; remaining unavailable flags disclosed",
        "source_clock": "Close estimates, no future execution gate. Basis provenance changes quarantined."
    }
    return data


def _static_veto(stocks, codes, calendar, names, proof):
    if proof.get("vintage") != STATIC_VINTAGE or not proof.get("sha256"):
        raise RuntimeError("B147_CORRECTION_SIGNED_STATIC_MASTER_REQUIRED")
    cutoff = int(np.searchsorted(calendar, STATIC_VINTAGE, side="right"))
    corrected = dict(stocks)
    affected, counts = [], Counter()
    for i, symbol in enumerate(codes):
        name = names.get(symbol, "")
        if i not in stocks or not STATIC_ST_LABEL.match(str(name).strip()):
            continue
        days, fields, turnover = stocks[i]
        remove = days >= cutoff
        n = int(np.count_nonzero(remove))
        if n == 0:
            continue
        counts.update(int(day) for day in days[remove])
        corrected[i] = days[~remove], fields[~remove], turnover[~remove]
        affected.append({"symbol": str(symbol), "static_vintage_name": str(name), "removed_candidate_rows": n})
    result = {
        "effective": "Strictly after signed name observation day, applied before candidate peer correlation and ranks",
        "vintage": STATIC_VINTAGE, "name_master_sha256": proof["sha256"],
        "oldest_affected_signal_idx": cutoff,
        "oldest_affected_signal_date": int(calendar[cutoff]) if cutoff < len(calendar) else None,
        "removed_rows": int(sum(counts.values())), "affected_codes": affected,
        "by_date": [{"date": int(calendar[day]), "count": count} for day, count in sorted(counts.items())],
        "benchmark_rule": "Broad All-A comparator source, members, path and prior matured label remain unchanged",
        "missing_or_unmarked_names_are_not_evidence_of_non_ST": True,
    }
    return corrected, result


def apply_static_history(original, *, workers=WORKERS):
    """Re-rank only the causally affected suffix after verifying the known static proxy."""
    if "static_research_context" not in original:
        raise RuntimeError("B147_STATIC_RESEARCH_CONTEXT_REQUIRED")
    stocks, peer = original.pop("static_research_context")
    names, proof = _display_names()
    calendar, codes = original["calendar"], original["codes"]
    corrected, receipt = _static_veto(stocks, codes, calendar, names, proof)
    if not receipt["removed_rows"]:
        raise RuntimeError("B147_STATIC_CORRECTION_NO_KNOWN_POSITIVE_ROWS")
    first = receipt["oldest_affected_signal_idx"]
    prefix = int(np.searchsorted(original["signal"], first))
    signal, code, amount, values, peers = _ranked_rows(
        calendar, corrected, corrected, peer, original["market"], workers=workers, minimum_signal=first)
    receipt["exact_unaffected_prefix_rows"] = prefix
    receipt["affected_peer_processing"] = peers
    data = {**original, "provenance": {**original["provenance"], "static_name_veto": receipt}}
    data["signal"] = np.r_[original["signal"][:prefix], signal]
    data["code"] = np.r_[original["code"][:prefix], code]
    data["amount20"] = np.r_[original["amount20"][:prefix], amount]
    data["x"] = np.concatenate((original["x"][:prefix], values))
    if len(original["signal"]) - len(data["signal"]) != receipt["removed_rows"]:
        raise RuntimeError("B147_STATIC_VETO_COUNT_MISMATCH")
    tail = {**data, "signal": signal, "code": code}
    labels = _labels(tail, make_benchmark=False)
    for key in ("returns", "exit", "exit_price", "early_returns", "early_exit", "early_exit_price"):
        data[key] = {h: np.r_[original[key][h][:prefix], labels[key][h]] for h in HORIZONS}
    data["early_trigger"] = np.r_[original["early_trigger"][:prefix], labels["early_trigger"]]
    return data
