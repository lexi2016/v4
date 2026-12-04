"""B1-45 sparse causal price/volume extensions on the signed B142 Reader."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
import multiprocessing as mp
from multiprocessing import shared_memory
import os
import time

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

import b1_44_source as signed


WORKERS = 18
SHARDS = 54
LOOKBACK = 60
PEERS = 10
START = 20200102
END = 20261201
N_SESSIONS = 1675
EXTRA_NAMES = (
    "peer_ret5_spread", "ret_60d", "ret_252d", "dist_low_20d", "overnight_5d", "intraday_5d",
)
CORRECTION_NAMES = (
    "one_word_up", "one_word_down", "limit_band_known", "strict_open_buyable",
    "strict_open_sellable", "strict_close_sellable",
)
_NATIVE = None
_PEER = None


def _relative(current, base):
    observed = np.isfinite(current) & np.isfinite(base) & (current > 0) & (base > 0)
    factor = np.full(np.shape(current), np.nan, dtype=np.float64)
    np.divide(current, base, out=factor, where=observed)
    return factor - 1


def _lag(values, width):
    result = np.full(len(values), np.nan, dtype=np.float64)
    if width < len(values):
        result[width:] = values[:-width]
    return result


def causal_paths(ohlc, scale, shift):
    """Use each session's effective basis, including both ends of each overnight step."""
    opened, _, low, close = np.asarray(ohlc).T
    raw_close = close * scale + shift
    raw_open = opened * scale + shift
    prior_close = _lag(close, 1) * scale + shift
    daily = _relative(raw_close, prior_close)
    low20 = pd.Series(low).rolling(20, min_periods=20).min().to_numpy()
    overnight = np.log1p(_relative(raw_open, prior_close))
    intraday = np.log1p(_relative(raw_close, raw_open))
    paths = np.column_stack((
        _relative(raw_close, _lag(close, 60) * scale + shift),
        _relative(raw_close, _lag(close, 252) * scale + shift),
        _relative(raw_close, low20 * scale + shift),
        pd.Series(overnight).rolling(5, min_periods=5).sum().to_numpy(),
        pd.Series(intraday).rolling(5, min_periods=5).sum().to_numpy(),
    ))
    return daily, paths


def _capture_aligned(*args):
    full = _NATIVE["market_prices"](*args)
    _NATIVE["aligned"] = full
    return full


def _capture(code, native, actions, days, *, calendar=None):
    kb = _NATIVE["kb"]
    owner = kb.owner
    if calendar[-1] != END or native.index[-1] > END:
        raise RuntimeError("B145_POST_CUTOFF_NATIVE_INPUT")
    _NATIVE["aligned"] = None
    result = kb._capture(code, native, actions, days, calendar=calendar)
    index, flags, board = owner.WORK["records"][code]
    if board >= 2:
        return result
    ohlc, _ = _NATIVE.pop("aligned")
    scale, shift = owner.base.OLD._basis(calendar, actions)
    daily, paths = causal_paths(ohlc, scale, shift)
    dates = owner.WORK["calendar"]
    start = len(calendar) - len(dates)
    if start < LOOKBACK or not np.array_equal(calendar[start:], dates):
        raise RuntimeError("B145_SIGNED_WARMUP_OR_SESSION_GRID_MISMATCH")
    geometry = owner.WORK["geometry"][-1]
    prior_projection = kb._EXTRA["rows"][-1]
    if geometry[0] != index or prior_projection[0] != index:
        raise RuntimeError("B145_STOCK_PROJECTION_KEY_MISMATCH")
    rank_days = geometry[4]
    _NATIVE["paths"].append((index, rank_days, paths[start + rank_days], daily[start - LOOKBACK + 1:]))
    if board == 1:
        date_limits = signed._date_limits(kb, native, flags, board, calendar, actions)
        correction = signed._execution_deltas(kb, index, flags, dates, date_limits, prior_projection[2])
        if correction is not None:
            _NATIVE["corrections"].append(correction)
    return result


def _init_native(calendar, warmup, axis, n_industries):
    global _NATIVE
    kb = signed.dependencies()
    kb._init(calendar, warmup, axis, n_industries)
    _NATIVE = {"kb": kb, "market_prices": kb._market_prices}
    kb._market_prices = _capture_aligned
    kb.owner.base.B130.features.compute_features = _capture


def _native_shard(job):
    _NATIVE["paths"], _NATIVE["corrections"] = [], []
    packet = _NATIVE["kb"]._shard(job)
    return packet, _NATIVE.pop("paths"), _NATIVE.pop("corrections")


def _load_native():
    kb = signed.dependencies()
    original = kb.ProcessPoolExecutor
    paths, corrections, warmup = {}, [], {}

    class CapturePool:
        def __init__(self, *args, initializer, initargs, **kwargs):
            if initializer is not kb._init or warmup:
                raise RuntimeError("B145_SIGNED_NATIVE_WORKER_ABI")
            dates, full_dates, _, _ = initargs
            pre_signal = len(full_dates) - len(dates)
            warmup.update(first_day=int(full_dates[0]), pre_signal_sessions=pre_signal,
                          ret_252d_earliest_calendar_day=int(full_dates[max(252, pre_signal)]),
                          ret_252d_boundary_unavailable_signal_days=max(0, 252 - pre_signal))
            self.executor = original(*args, initializer=_init_native, initargs=initargs, **kwargs)

        def __enter__(self):
            self.executor.__enter__()
            return self

        def __exit__(self, *args):
            return self.executor.__exit__(*args)

        def map(self, callback, *args, **kwargs):
            if callback is not kb._shard:
                raise RuntimeError("B145_SIGNED_NATIVE_SHARD_ABI")
            for shard, (packet, extension, changes) in enumerate(
                self.executor.map(_native_shard, *args, **kwargs), start=1
            ):
                for code, *features in extension:
                    if code in paths:
                        raise RuntimeError("B145_DUPLICATE_NATIVE_PATH")
                    paths[code] = features
                corrections.extend(changes)
                if shard % WORKERS == 0:
                    print(json.dumps({"phase": "B145_NATIVE", "shards": shard, "total": SHARDS}), flush=True)
                yield packet

    try:
        kb.ProcessPoolExecutor = CapturePool
        data = kb.build()
    finally:
        kb.ProcessPoolExecutor = original
    sessions = np.asarray(data["calendar"])
    roster = data["telemetry"]
    if (sessions.shape != (N_SESSIONS,) or sessions[0] != START or sessions[-1] != END
            or np.any(np.diff(sessions) <= 0)):
        raise RuntimeError("B145_SIGNED_HISTORICAL_SESSION_SCOPE")
    if len(roster) != SHARDS or len({x["worker_pid"] for x in roster}) != WORKERS:
        raise RuntimeError("B145_SIGNED_NATIVE_WORKER_COVERAGE")
    return data, paths, corrections, warmup


def peer_rows(daily, pool, queries, *, sample=False):
    """Exact Pearson on a single complete past window, with lexical index tie breaks."""
    eligible = pool[np.isfinite(daily[pool]).all(axis=1)]
    histories = daily[eligible]
    varying = np.ptp(histories, axis=1) > 0
    eligible, histories = eligible[varying], histories[varying]
    result = np.full(len(queries), np.nan)
    witness = None
    if len(eligible) <= PEERS:
        return result, int(len(eligible)), witness
    centered = histories - histories.mean(axis=1, keepdims=True)
    normalize = centered / np.linalg.norm(centered, axis=1, keepdims=True)
    # The pool is traversed in lexical ticker order. The index lookup allows
    # query rows to keep the original signed candidate order.
    lookup = np.full(len(daily), -1, dtype=np.int32)
    lookup[eligible] = np.arange(len(eligible))
    indices = lookup[queries]
    valid = np.flatnonzero(indices >= 0)
    query_rows = indices[valid]
    factors5 = np.prod(histories[:, -5:] + 1, axis=1) - 1
    correlation = np.clip(normalize[query_rows] @ normalize.T, -1.0, 1.0)
    correlation[np.arange(len(valid)), query_rows] = -np.inf
    chosen = np.argsort(-correlation, axis=1, kind="stable")[:, :PEERS]
    result[valid] = factors5[chosen].mean(axis=1) - factors5[query_rows]
    if sample and len(valid):
        k = 0
        witness = {
            "candidate_idx": int(queries[valid[k]]), "peer_indices": eligible[chosen[k]].tolist(),
            "pearson": correlation[k, chosen[k]].tolist(), "own_ret5": float(factors5[query_rows[k]]),
            "peer_mean_ret5": float(factors5[chosen[k]].mean()), "spread": float(result[valid[k]]),
        }
    return result, int(len(eligible)), witness


def _init_peer(name, shape):
    global _PEER
    block = shared_memory.SharedMemory(name=name, track=False)
    view = np.ndarray(shape, dtype=np.float64, buffer=block.buf)
    view.setflags(write=False)
    _PEER = (block, view)


def _peer_shard(job):
    number, dates = job
    t0, cpu0 = time.monotonic(), time.process_time()
    outputs = []
    with threadpool_limits(limits=1):
        for day, pool, queries, sample in dates:
            values, count, witness = peer_rows(_PEER[1][:, day:day + LOOKBACK], pool, queries, sample=sample)
            outputs.append((day, values, count, witness))
    return outputs, {
        "shard": number, "worker_pid": os.getpid(), "wall_seconds": time.monotonic() - t0,
        "cpu_seconds": time.process_time() - cpu0, "days": len(dates),
    }


def _peer_projection(data, paths, signal, codes, bounds):
    """Share an in-memory derived return array and release it after the workers exit."""
    n_codes, n_days = len(data["codes"]), len(data["calendar"])
    shape = (n_codes, n_days + LOOKBACK - 1)
    size = int(np.prod(shape)) * np.dtype(np.float64).itemsize
    block = shared_memory.SharedMemory(create=True, size=size)
    jobs = [[] for _ in range(SHARDS)]
    output = np.full(len(signal), np.nan)
    witnesses, available, receipts = [], [], []
    started = time.monotonic()
    try:
        shared = np.ndarray(shape, dtype=np.float64, buffer=block.buf)
        shared.fill(np.nan)
        for code, (_, _, daily) in paths.items():
            shared[code] = daily
        pool = data["stage_a"]["main_pool"]
        lexical_code_order = np.argsort(data["codes"], kind="stable")
        inspect = {int(np.searchsorted(data["calendar"], date)) for date in (20200102, 20241231, END)}
        for day in np.flatnonzero(np.diff(bounds)):
            eligible = lexical_code_order[pool[lexical_code_order, day]].astype(np.int32)
            queries = codes[bounds[day]:bounds[day + 1]]
            jobs[day % SHARDS].append((int(day), eligible, queries, day in inspect))
        with ProcessPoolExecutor(WORKERS, mp_context=mp.get_context("spawn"),
                                 initializer=_init_peer, initargs=(block.name, shape)) as executor:
            for rows, receipt in executor.map(_peer_shard, enumerate(jobs), chunksize=1, buffersize=WORKERS):
                receipts.append(receipt)
                for day, values, count, witness in rows:
                    output[bounds[day]:bounds[day + 1]] = values
                    available.append(count)
                    if witness is not None:
                        witnesses.append({"date": int(data["calendar"][day]), **witness})
        for entry in witnesses:
            entry["candidate"] = str(data["codes"][entry.pop("candidate_idx")])
            entry["peers"] = [str(data["codes"][i]) for i in entry.pop("peer_indices")]
    finally:
        block.close()
        block.unlink()
    if not receipts or not available or not np.isfinite(output).any():
        raise RuntimeError("B145_EMPTY_PEER_PROJECTION")
    return output, {
        "requested_workers": WORKERS, "worker_pids": sorted({r["worker_pid"] for r in receipts}),
        "telemetry": receipts, "wall_seconds": time.monotonic() - started,
        "worker_cpu_seconds": sum(r["cpu_seconds"] for r in receipts),
        "derived_shared_bytes_peak": size, "derived_shared_segments_released": 1,
        "physical_ohlcv_copies_written": 0, "n_signal_dates": len(available),
        "eligible_peers_min": min(available), "eligible_peers_max": max(available), "witnesses": witnesses,
    }


def _extensions(data, paths):
    event = data["events"]
    selected = event["liquidity_main"]
    signal, codes = event["signal_idx"][selected], event["code_idx"][selected]
    n_codes, n_days = len(data["codes"]), len(data["calendar"])
    keys = signal.astype(np.int64) * n_codes + codes
    if not len(keys) or np.any(np.diff(keys) <= 0):
        raise RuntimeError("B145_SIGNED_CANDIDATE_KEYS_NOT_STRICT")
    by_code = np.argsort(codes, kind="stable")
    code_bounds = np.searchsorted(codes[by_code], np.arange(n_codes + 1))
    date_bounds = np.searchsorted(signal, np.arange(n_days + 1))
    values = np.full((len(signal), len(EXTRA_NAMES)), np.nan)
    for code in np.flatnonzero(np.diff(code_bounds)):
        keep = by_code[code_bounds[code]:code_bounds[code + 1]]
        rank_days, scalars, _ = paths[code]
        pos = np.searchsorted(rank_days, signal[keep])
        if np.any(pos >= len(rank_days)) or np.any(rank_days[pos] != signal[keep]):
            raise RuntimeError("B145_CANDIDATE_WITHOUT_CAUSAL_NATIVE_ROW")
        values[keep, 1:] = scalars[pos]
    values[:, 0], peer = _peer_projection(data, paths, signal, codes, date_bounds)
    return signal, codes, keys, values, peer


def _fill_overrides(data, corrections):
    count = np.array([len(r[1]) for r in corrections], dtype=np.intp)
    codes = np.repeat(np.asarray([r[0] for r in corrections], dtype=np.int32), count)
    days = np.concatenate([r[1] for r in corrections]).astype(np.int16) if corrections else np.empty(0, np.int16)
    values = np.concatenate([r[2] for r in corrections]) if corrections else np.empty((0, 6), dtype=bool)
    if np.any(data["calendar"][days] >= 20200824):
        raise RuntimeError("B145_FILL_OVERRIDE_OUTSIDE_CHINEXT_PRE_REFORM")
    return {"code_idx": codes, "day_idx": days, **dict(zip(CORRECTION_NAMES, values.T, strict=True))}


def load_source():
    """Return the unchanged B142 data plus keyed B145 feature and execution additions."""
    if os.cpu_count() != WORKERS:
        raise RuntimeError("B145_REQUIRES_18_LOGICAL_CORES")
    data, paths, corrections, warmup = _load_native()
    signal, codes, keys, extra, peer = _extensions(data, paths)
    overrides = _fill_overrides(data, corrections)
    data["b145"] = {
        "signal_idx": signal, "code_idx": codes, "keys": keys,
        "extra": extra, "extra_names": EXTRA_NAMES, "peer_receipt": peer, "fill_overrides": overrides,
        "provenance": {
            "source_code_pins": signed.PINS, "native_passes": 1, "native_shards": SHARDS,
            "native_workers": WORKERS, "first_signal": START, "last_signal": END,
            "n_signal_sessions": N_SESSIONS, "warmup": warmup, "post_cutoff_rows": 0,
            "candidate_rows": len(keys), "unique_key_sorted": True,
            "feature_values_sha256": sha256(np.ascontiguousarray(extra).tobytes()).hexdigest(),
            "finite_raw_features": dict(zip(EXTRA_NAMES, np.isfinite(extra).sum(axis=0).tolist(), strict=True)),
            "peer_universe": "D-known B135 Main/ChiNext Stage-A RMB 50m–200m with a complete nonconstant 60-session return window",
            "peer_fit": "Top10 highest signed Pearson excluding self, exact numeric ties by lexical code",
            "peer_ret5": "Product of the five through-D daily causal return factors minus one",
            "positive_price_basis": "Normalized native affine action chain; price ratios restated at the effective session basis",
            "rolling_requirement": "Full exchange sessions for peer windows, 20-day lows and five-day logs; lagged return endpoints must exist",
            "missing": "Native NaN; no zero fill, partial window, shorter window or cross-pool fallback",
            "historical_ST": "STATIC_PROXY", "pit_certified": False,
            "historical_delisted": "CANNOT_CONFIRM", "historical_sector_PIT": "CANNOT_CONFIRM",
            "pre_reform_chinext_execution_override_rows": int(len(overrides["day_idx"])),
        },
    }
    return data


def align_extras(data, signal_idx, code_idx):
    extension = data["b145"]
    keys = np.asarray(signal_idx, dtype=np.int64) * len(data["codes"]) + np.asarray(code_idx)
    signed_keys = extension["keys"]
    positions = np.searchsorted(signed_keys, keys)
    if np.any(positions >= len(signed_keys)) or np.any(signed_keys[positions] != keys):
        raise RuntimeError("B145_ORIGINAL_BOOK_FEATURE_KEY_MISSING")
    return extension["extra"][positions]
