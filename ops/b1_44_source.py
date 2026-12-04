"""B1-44 causal PA signals on the signed historical Reader and isolated D-day scan."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import importlib
import importlib.util
import json
import multiprocessing as mp
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd

ARCHIVE = Path.home() / "Desktop/待删除文件夹"
PINS = {
    "B1_39_20261203/code/b139_data.py": "b26b4de00dc4d5b724531ca7b7cd94e96f5bd1f0738c741bb9fb42daaf242d0b",
    "B1_39_20261203/code/b139_models.py": "ec4878c54f6d08aee58dae9fd1de3a9a74957e76c56a67f136af718524bdc971",
    "B1_40_20261203/code/b140_models.py": "f9f9250239995f6e3c22fd42c62a289a9e179660080f0513cf23287959eb7d82",
    "B1_41_20261204/code/b141_input.py": "2ba29d2082b77a75d98758b2e2200392d6d955f99450b3f9fbee1f68c1ca2026",
    "B1_42_20261204/code/b142_input.py": "9208dac2d0c3d9c5aa3b2054eacab4c0512e3b2f9b71a5c658617fd50db9bdb3",
}
ARCHIVED_SCAN = "B1_43_FORWARD_S5_20261204/worktree/ops/b1_43_forward_s5_rsi.py"
SCAN_SHA = "ddb4054fbdc80eba9c6602ec18df63eee9aec86aefcc6805afcf82242a9e04c0"
TACTICS = ("PA_SC_AR_ST", "PA_MDB", "PA_H2", "PA_CHOCH_PB", "PA_SOS_LPS")
SCAN_DAY = 20261203
_CHILD = None


def _signed_path(relative, digest):
    path = ARCHIVE / relative
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise RuntimeError(f"B144_SIGNED_SOURCE_MISMATCH:{relative}")
    return path


def dependencies():
    for relative, digest in PINS.items():
        path = _signed_path(relative, digest)
        attached = sys.modules.get(path.stem)
        if attached is not None and Path(attached.__file__).resolve() != path.resolve():
            raise RuntimeError(f"B144_WRONG_IMPORTED_SOURCE:{path.stem}")
        folder = str(path.parent)
        if folder not in sys.path:
            sys.path.insert(0, folder)
    return importlib.import_module("b142_input")


def _rolling(values, window, method, lag=0):
    series = pd.Series(values)
    if lag:
        series = series.shift(lag)
    return getattr(series.rolling(window, min_periods=window), method)().to_numpy()


def _lag(values, n):
    return np.r_[np.full(n, np.nan), values][:-n]


def _pivot_masks(high, low):
    """Pivot index i is observable only at the close of i+2."""
    hi = np.zeros(len(high), dtype=bool)
    lo = np.zeros(len(low), dtype=bool)
    hi[1:-2] = (high[1:-2] > high[:-3]) & (high[1:-2] >= high[2:-1])
    lo[1:-2] = (low[1:-2] < low[:-3]) & (low[1:-2] <= low[2:-1])
    return hi, lo


def _flag(out, dates, mask, bit):
    out[dates[mask]] |= np.uint8(bit)


def pattern_masks(ohlc, volume, scale, shift, eligible):
    """OHLC in the invariant affine coordinate. Every price is compared in D's basis."""
    n = len(ohlc)
    out = np.zeros(n, dtype=np.uint8)
    dates = np.flatnonzero(eligible & (np.arange(n) >= 21))
    if not dates.size:
        return out
    opening, high, low, close = ohlc.T
    eps = 1e-12 / scale
    offset = shift / scale
    previous = _lag(close, 1)
    tr = np.maximum.reduce((high - low, np.abs(high - previous), np.abs(low - previous)))
    atr = _rolling(tr, 20, "mean")
    ma_vol = _rolling(volume, 20, "mean")
    hh = _rolling(high, 20, "max", lag=1)
    ll = _rolling(low, 20, "min", lag=1)
    clv = (close - low) / np.maximum(high - low, eps)
    ret1 = np.full(n, np.nan)
    np.divide(close - previous, previous + offset, out=ret1, where=(previous + offset > 0))
    hi_pivot, lo_pivot = _pivot_masks(high, low)
    sc = ((ret1 <= -.04) | (low <= ll)) & (volume >= 1.8 * ma_vol)
    breakout = close > hh
    sos = breakout & (clv >= .50) & (volume >= 1.2 * ma_vol) & (tr >= atr)
    prev_known_high = np.maximum.accumulate(np.where(hi_pivot, np.arange(n), -1))
    prior_high_index = np.maximum(0, np.arange(n) - 3)
    pivot = prev_known_high[prior_high_index]
    choch = ((pivot >= 0) & (close > high[np.maximum(pivot, 0)]) &
             (volume >= 1.2 * ma_vol) & (close > opening))
    base_low = _rolling(low, 11, "min")

    n1 = np.zeros(dates.size, bool)
    for gap in range(5, 16):
        d = dates
        start = d - gap
        subset = (sc[start] & (low[d] >= low[start] - .5 * atr[start]) &
                  (close[d] >= low[start]) & (close[d] + offset[d] <= 1.05 * (low[start] + offset[d])) &
                  (volume[d] <= .60 * volume[start]) & (clv[d] >= .50))
        q = np.flatnonzero(subset)
        if q.size:
            neighbors = start[q, None] + np.arange(1, gap - 1)
            n1[q] |= (high[neighbors] > close[start[q], None]).sum(axis=1) >= 2
    _flag(out, dates, n1, 1)

    n2 = np.zeros(dates.size, bool)
    for gap in range(3, 11):
        d = dates
        start = d - gap
        n2 |= (lo_pivot[start] & (low[d] >= low[start] - .5 * atr[d]) &
               (low[d] + offset[d] <= 1.015 * (low[start] + offset[d])) & (volume[d] < volume[start]) &
               (clv[d] > clv[start]) & (clv[d] >= .55) & (close[d] > opening[d]))
    _flag(out, dates, n2, 2)

    d3 = dates[(close[dates] > high[dates - 1]) & (clv[dates] >= .60) & np.isfinite(atr[dates])]
    for gap in range(5, 16):
        start = d3 - gap
        q = np.flatnonzero(breakout[start] & np.isfinite(base_low[start]) & ((out[d3] & 4) == 0))
        if not q.size:
            continue
        d, p = d3[q], start[q]
        future = p[:, None] + np.arange(1, gap + 1)
        valid_base = (np.min(low[future], axis=1) > base_low[p]) & np.isfinite(volume[future]).all(axis=1)
        d, p = d[valid_base], p[valid_base]
        if not d.size:
            continue
        okay = np.zeros(d.size, bool)
        # Both lows belong to the post-breakout interval. Latest confirmation is D.
        prefix = np.c_[np.zeros(d.size), np.cumsum(volume[p[:, None] + np.arange(1, gap)], axis=1)]
        for first in range(1, gap - 2):
            t1 = p + first
            for second in range(first + 1, gap - 1):
                t2 = p + second
                okay |= (lo_pivot[t1] & lo_pivot[t2] & (low[t2] >= low[t1] - .5 * atr[d]) &
                         ((prefix[:, second] - prefix[:, first]) / (second - first) < prefix[:, first] / first))
        _flag(out, d, okay, 4)

    for gap in range(2, 6):
        d = dates[(clv[dates] >= .50) & ((out[dates] & 8) == 0)]
        ch = d - gap
        good = choch[ch]
        d, ch = d[good], ch[good]
        following = ch[:, None] + np.arange(1, gap + 1)
        _flag(out, d, (volume[following].mean(axis=1) < volume[ch]) &
              (np.min(low[following], axis=1) > low[ch]), 8)

    for gap in range(2, 16):
        d = dates[(clv[dates] >= .50) & (volume[dates] < ma_vol[dates]) & ((out[dates] & 16) == 0)]
        start = d - gap
        good = sos[start] & (close[d] >= hh[start])
        d, start = d[good], start[good]
        following = start[:, None] + np.arange(1, gap + 1)
        _flag(out, d, np.min(low[following], axis=1) + offset[d] >= .99 * (hh[start] + offset[d]), 16)
    return out


def _capture_aligned(*args):
    kb = _CHILD["kb"]
    ohlcv = _CHILD["market_prices"](*args)
    _CHILD["aligned"] = ohlcv
    return ohlcv


def _date_limits(kb, native, flags, board, calendar, actions):
    """D-only prior native close, D-effective actions and date-dependent bands."""
    raw_day = native.index.to_numpy(dtype=np.int64)
    day = flags.index.to_numpy(dtype=np.int64)
    raw = native[["open", "high", "low", "close"]].to_numpy(dtype=float)
    valid = kb.owner._valid_prices(raw)
    at, seen = kb.pinned._take(raw_day, day)
    scale, shift = kb.owner.base.OLD._basis(raw_day, actions)
    norm_close = (raw[valid, 3] - shift[valid]) / scale[valid]
    before = np.searchsorted(raw_day[valid], day, side="left") - 1
    previous = np.full(day.size, np.nan)
    previous[before >= 0] = norm_close[before[before >= 0]]
    previous = previous * scale[at] + shift[at]
    row = raw[at]
    valid_here = seen & valid[at]
    flat = valid_here & np.all(row == row[:, :1], axis=1)
    st = kb.owner.base.OLD._as_float(flags, "is_st_snapshot")
    rate = (np.where((day < kb.pinned.RATE_TRANSITION) & (st == 1), .05, .10) if board == 0
            else np.where(day < 20200824, .10, .20))
    known_rate = (np.isin(st, (0, 1)) | (day >= kb.pinned.RATE_TRANSITION)) if board == 0 else True
    listed = kb.owner.base.OLD._as_float(flags, "list_date")
    in_axis = np.isfinite(listed) & (listed >= calendar[0]) & (listed <= day)
    age = np.searchsorted(calendar, day) - np.searchsorted(calendar, listed)
    grace = np.where(listed >= (20230410 if board == 0 else 20200824), 5, 1)
    no_band = in_axis & (age < grace)
    band = (previous > 0) & np.isfinite(previous) & known_rate
    cents = kb.pinned._round_cents_half_up
    known = valid_here & (~flat | no_band | band)
    up = flat & ~no_band & band & (cents(row[:, 0]) == cents(previous * (1 + rate)))
    down = flat & ~no_band & band & (cents(row[:, 0]) == cents(previous * (1 - rate)))
    changed_contract = (board == 1) & (day < 20200824)
    return up, down, known, changed_contract, seen


def _execution_deltas(kb, index, flags, dates, date_limits, prior_projection):
    """Record changed execution flags only, so C0 retains its exact signed inputs."""
    up, down, known, changed_contract, observed = date_limits
    days = flags.index.to_numpy(dtype=np.int64)
    on = np.searchsorted(dates, days)
    legacy_up, legacy_down, legacy_known, _, legacy_buy, legacy_sell, legacy_close = prior_projection
    selected = (on > 0) & (on < len(dates)) & changed_contract & known
    i = np.flatnonzero(selected)
    j = on[i]
    if not j.size:
        return None
    ordinals = np.searchsorted(days[observed], dates[j - 1])
    observed_days = days[observed]
    safe = np.minimum(ordinals, len(observed_days) - 1)
    previous_observed = (ordinals < len(observed_days)) & (observed_days[safe] == dates[j - 1])
    segment = kb.owner.base.WORK[4]
    permitted = (segment[j - 1] >= 0) & (segment[j - 1] == segment[j])
    trade = kb.owner.base.OLD._as_float(flags, "tradeable_basic")[i] != 0
    sell = trade & ~down[i]
    buy = trade & previous_observed & permitted & ~up[i]
    cols = np.column_stack((up[i], down[i], known[i], buy, sell, sell))
    reference = np.column_stack((legacy_up[j], legacy_down[j], legacy_known[j],
                                 legacy_buy[j], legacy_sell[j], legacy_close[j]))
    changed = np.any(cols != reference, axis=1)
    return (index, j[changed], cols[changed]) if np.any(changed) else None


def _historical_capture(code, native, actions, days, *, calendar=None):
    kb = _CHILD["kb"]
    rank = kb.owner
    history = _CHILD["history"]
    _CHILD["aligned"] = None
    result = kb._capture(code, native, actions, days, calendar=calendar)
    index, flags, board = rank.WORK["records"][code]
    if board >= 2:
        return result
    ohlc, volume = _CHILD.pop("aligned")
    warm = np.searchsorted(calendar, days)
    allowed = np.zeros(len(calendar), dtype=bool)
    amount = result["amount20"]
    signal_slot = np.searchsorted(rank.WORK["calendar"], days)
    limits = _date_limits(kb, native, flags, board, calendar, actions)
    last = kb._EXTRA["rows"][-1]
    if last[0] != index:
        raise RuntimeError("B144_LIMIT_PROJECTION_STOCK_MISMATCH")
    delta = _execution_deltas(kb, index, flags, rank.WORK["calendar"], limits, last[2])
    if delta is not None:
        _CHILD["deltas"].append(delta)
    up, _, known, _, _ = limits
    eligible = ((days >= rank.WORK["calendar"][0]) & (amount >= 50_000_000) &
                (amount <= 200_000_000) & known & ~up)
    allowed[warm] = eligible
    scale, shift = rank.base.OLD._basis(calendar, actions)
    masks = pattern_masks(ohlc, volume, scale, shift, allowed)[warm]
    picked = np.flatnonzero(masks)
    if not picked.size:
        return result
    row = rank.WORK["geometry"][-1]
    if row[0] != index:
        raise RuntimeError("B144_GEOMETRY_STOCK_MISMATCH")
    keys = signal_slot[picked]
    at = np.searchsorted(row[4], keys)
    if np.any(at >= len(row[4])) or np.any(row[4][at] != keys):
        raise RuntimeError("B144_NEW_SIGNAL_MISSING_FROZEN_CROSS_SECTION")
    cy, _ = rank.base.old._laggard_trend(result["close"], result["w"], result["y"])
    p250 = rank.base._p250(native, actions, days[picked])
    history.append((index, keys, masks[picked], amount[picked], cy[picked], p250,
                    result["vol60"][picked], row[5][at]))
    return result


def _historical_worker(calendar, warmup, axis, n_industries):
    global _CHILD
    kb = dependencies()
    kb._init(calendar, warmup, axis, n_industries)
    _CHILD = {"kb": kb, "market_prices": kb._market_prices}
    kb._market_prices = _capture_aligned
    kb.owner.base.B130.features.compute_features = _historical_capture


def _historical_shard(task):
    _CHILD["history"] = []
    _CHILD["deltas"] = []
    packet = _CHILD["kb"]._shard(task)
    return packet, _CHILD.pop("history"), _CHILD.pop("deltas")


def _enrich(data, market, industry, parts, rank):
    counts = [len(p[1]) for p in parts]
    if not counts:
        raise RuntimeError("B144_NO_HISTORICAL_HITS_OR_CALLBACK_NOT_LOADED")
    signal = np.concatenate([p[1] for p in parts])
    code = np.repeat([p[0] for p in parts], counts)
    mask, amount, cy, p250, vol60 = [np.concatenate([p[k] for p in parts]) for k in range(2, 7)]
    w_y, slope, ret5, ret20, v20, clv = np.concatenate([p[7] for p in parts]).T
    momentum = industry["industry_momentum"]
    sector = data["sector_by_code"][code]
    safe = np.maximum(sector, 0)
    hot = np.where(sector >= 0, rank._heat_percentile(momentum[:, 1, :])[signal, safe], np.nan)
    relative = np.where(sector >= 0, ret20 - momentum[signal, 0, safe], np.nan)
    x = np.column_stack((cy, w_y, slope, p250, ret5, ret20, v20, vol60, clv,
                         np.log(amount), hot, relative, market[signal, 1], market[signal, 3]))
    order = np.lexsort((code, signal))
    data["b144"] = {
        "signal_idx": signal[order].astype(np.int16), "code_idx": code[order].astype(np.int32),
        "new_mask": mask[order], "rank_numeric": x[order],
        "rank_numeric_names": tuple(rank.RANK_NAMES[:14]), "amount20": amount[order],
    }


def load_history():
    """Extend the signed B142 54-shard source with sparse B144 signal records."""
    kb = dependencies()
    rank = kb.owner
    parts = []
    deltas = []
    original_pool = kb.ProcessPoolExecutor
    original_cols = rank._rank_cols

    class CapturePool:
        def __init__(self, *args, initializer, initargs, **kwargs):
            if initializer is not kb._init:
                raise RuntimeError("B144_B142_WORKER_ABI_MISMATCH")
            self.executor = original_pool(*args, initializer=_historical_worker, initargs=initargs, **kwargs)

        def __enter__(self):
            self.executor.__enter__()
            return self

        def __exit__(self, *args):
            return self.executor.__exit__(*args)

        def map(self, callback, *args, **kwargs):
            if callback is not kb._shard:
                raise RuntimeError("B144_B142_SHARD_ABI_MISMATCH")
            for index, (result, additions, corrections) in enumerate(
                self.executor.map(_historical_shard, *args, **kwargs), 1
            ):
                parts.extend(additions)
                deltas.extend(corrections)
                if index % 18 == 0:
                    print(json.dumps({"phase": "HISTORICAL_NATIVE", "shards": index, "total": 54}), flush=True)
                yield result

    def rank_columns(data, geometry, market, industry):
        cols = original_cols(data, geometry, market, industry)
        _enrich(data, market, industry, parts, rank)
        return cols

    try:
        kb.ProcessPoolExecutor = CapturePool
        rank._rank_cols = rank_columns
        data = kb.build()
    finally:
        kb.ProcessPoolExecutor = original_pool
        rank._rank_cols = original_cols
    if len(data["telemetry"]) != 54 or len({x["worker_pid"] for x in data["telemetry"]}) != 18:
        raise RuntimeError("B144_NATIVE_SHARD_OR_WORKER_COVERAGE_MISMATCH")
    names = ("one_word_up", "one_word_down", "limit_band_known",
             "strict_open_buyable", "strict_open_sellable", "strict_close_sellable")
    values = np.concatenate([r[2] for r in deltas]) if deltas else np.empty((0, len(names)), dtype=bool)
    day_idx = np.concatenate([r[1] for r in deltas]).astype(np.int16) if deltas else np.empty(0, np.int16)
    if np.any(data["calendar"][day_idx] >= 20200824):
        raise RuntimeError("B144_FILL_OVERRIDE_OUTSIDE_CHINEXT_PRE_REFORM")
    data["b144"]["fill_overrides"] = {
        "code_idx": np.repeat(np.asarray([r[0] for r in deltas], dtype=np.int32),
                              np.asarray([len(r[1]) for r in deltas], dtype=np.intp)),
        "day_idx": day_idx,
        **dict(zip(names, values.T, strict=True)),
    }
    data["provenance"]["B1_44"] = {
        "owner_scope": "One pinned B142 native historical owner pass ending 2026-12-01; no live scan imports.",
        "source_code_pins": PINS, "native_passes": 1, "shards": 54, "workers": 18,
        "historical_ST": "STATIC_PROXY", "historical_delisted": "CANNOT_CONFIRM", "pit_certified": False,
        "raw_candidate_admission": "MAIN_CHINEXT, amount20=[50000000,200000000], complete D bar, D non-one-word-up; before D+1.",
        "labels_fill": "Signed B142 masks for exact C0 and all OOS arms; sparse pre-2020-08-24 ChiNext corrections for new-arm diagnostics and training only.",
        "fill_override_rows": int(len(values)),
        "adjustment": "Positive affine map to each D-effective price basis with raw native volume.",
        "pivot_known_at": "i+2 close, with no use before known_at",
        "patterns": dict(zip(TACTICS, (1, 2, 4, 8, 16), strict=True)),
    }
    return data


def _archived_scan():
    key = "_b144_verified_scan_support"
    if key not in sys.modules:
        path = _signed_path(ARCHIVED_SCAN, SCAN_SHA)
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        spec.loader.exec_module(module)
    return sys.modules[key]


def _scan_init(warmup):
    global _CHILD
    kb = dependencies()
    owner = kb.owner.base.B130.panel.owner()
    owner.END = SCAN_DAY
    owner._codec.cache_clear()
    sys.addaudithook(kb.owner.base.B130.prior.forbid_inet)
    _CHILD = {"kb": kb, "owner": owner, "warmup": warmup}


def _scan_annotation(name, st):
    label = None if pd.isna(name) else str(name).strip() or None
    st = bool(st) if not pd.isna(st) and st in (0, 1) else None
    return {"name": label, "static_st": st,
            "static_st_status": "UNKNOWN" if st is None else "STATIC_PROXY",
            "annotation_source": "VERIFIED_20261203_SELECTOR"}


def _scan_shard(items):
    kb, owner, warmup = (_CHILD[k] for k in ("kb", "owner", "warmup"))
    begin = time.process_time()
    result, failures, read_bytes, verified = [], Counter(), 0, 0
    for code, flags, pin, board in items:
        frame, actions, _, count = owner.load_native(code, pin)
        read_bytes += count
        if frame is None or frame.empty or actions is None:
            failures["MISSING_NATIVE_OR_ACTION_LINEAGE"] += 1
            continue
        days = flags.index.to_numpy(dtype=np.int64)
        native_dates = frame.index.to_numpy(dtype=np.int64)
        if int(native_dates[-1]) > SCAN_DAY or any(int(a[0]) > SCAN_DAY for a in actions):
            raise RuntimeError(f"B144_SCAN_POST_CUTOFF:{code}")
        if days[-1] != SCAN_DAY or native_dates[-1] != SCAN_DAY:
            failures["NO_VERIFIED_TARGET_NATIVE_BAR"] += 1
            continue
        last_flags = flags.iloc[-1]
        native_row = frame.iloc[-1][["open", "high", "low", "close"]].to_numpy(dtype=float)
        if not kb.owner._valid_prices(native_row[np.newaxis])[0]:
            failures["NONFINITE_OR_INVALID_TARGET_OHLC"] += 1
            continue
        verified += 1
        if board >= 2:
            continue
        base = kb.owner.base
        values = kb.owner.FEATURES(code, frame, actions, days, calendar=warmup)
        amount = values["amount20"][-1]
        if not 50_000_000 <= amount <= 200_000_000:
            continue
        up, _, known, _, _ = _date_limits(kb, frame, flags.iloc[-1:], board, warmup, actions)
        if up[0] or not known[0]:
            continue
        raw, scale, shift, _ = base.old._world_prices(frame, actions, warmup)
        normalized = (raw[:, :4] - shift[:, None]) / scale[:, None]
        eligible = np.zeros(warmup.size, dtype=bool)
        eligible[-1] = last_flags["tradeable_basic"] == 1
        mask = pattern_masks(normalized, raw[:, 4], scale, shift, eligible)[-1]
        if mask:
            close, yellow = values["close"][-1], values["y"][-1]
            cy = float(close / yellow - 1) if np.isfinite(yellow) and yellow > 0 else None
            annotation = _scan_annotation(last_flags["name"], last_flags["is_st_snapshot"])
            for i, name in enumerate(TACTICS):
                if int(mask) & (1 << i):
                    result.append({"date": SCAN_DAY, "code": code, **annotation,
                                   "tactic": f"N{i + 1}", "pattern": name, "amount20": float(amount),
                                   "c_over_y_minus_1": cy, "D_plus_1": "NOT_ASSESSED"})
    return result, failures, read_bytes, verified, time.process_time() - begin


def scan_1203(workers=18, sample=None):
    """Isolated MATCH/PARTIAL date-bound D-close scan with no D+1 data access."""
    started = time.monotonic()
    kb = dependencies()
    panel = kb.owner.base.B130.panel
    support = _archived_scan()
    publication, symbols, reader, accepted, proof = support.bound_source(SCAN_DAY, panel)
    raw = support.checked(panel.CALENDAR, panel.CALENDAR_SHA)[0]
    day_list = json.loads(raw)["calendar_warmup_from_2019"]
    if day_list[-1] != 20261201:
        raise RuntimeError("B144_HISTORICAL_CLOSE_DATE_MISMATCH_BEFORE_SCAN")
    warmup = np.asarray([*day_list, 20261202, SCAN_DAY], dtype=np.int64)
    projected = support.project(publication, reader, accepted, warmup[-272:])
    items = [(code, flags.droplevel("ts_code"), panel.native_pin(symbols.get(code)),
              kb.owner.base.B132._board_id(code))
             for code, flags in projected.groupby(level="ts_code", sort=True, observed=True)
             if code in accepted and (sample is None or code in sample)]
    count = min(len(items), workers * 3)
    if not count:
        raise RuntimeError("B144_NO_1203_ACCEPTED_KEYS")
    parts = [items[i::count] for i in range(count)]
    rows, failures = [], Counter()
    read_bytes = verified = 0
    cpu = 0.
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"),
                             initializer=_scan_init, initargs=(warmup,)) as pool:
        for picks, rejected, size, good, elapsed in pool.map(_scan_shard, parts):
            rows.extend(picks)
            failures.update(rejected)
            read_bytes += size
            verified += good
            cpu += elapsed
    rows.sort(key=lambda row: (row["tactic"], row["code"]))
    hit_symbols = {row["code"]: row for row in rows}
    metadata = {"hit_symbols": len(hit_symbols), "source": "VERIFIED_20261203_SELECTOR",
                "name_known": sum(row["name"] is not None for row in hit_symbols.values()),
                "static_st_known": sum(row["static_st"] is not None for row in hit_symbols.values())}
    metadata["name_missing"] = metadata["hit_symbols"] - metadata["name_known"]
    metadata["static_st_unknown"] = metadata["hit_symbols"] - metadata["static_st_known"]
    proof.update(native_verified=verified, scan_accepted_requested=len(items), native_bytes=read_bytes,
                 worker_cpu_seconds=cpu, wall_seconds=time.monotonic() - started, shards=count,
                 workers_requested=workers, native_missing=dict(failures), D_plus_1="NOT_ASSESSED",
                 historical_usage=False, sample=sample is not None, hit_annotation_coverage=metadata)
    return {"picks": rows, "coverage": proof}
