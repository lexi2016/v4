"""Causal translation of the fixed ACT-133 signal formulas."""

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from prior_bounded import BASE, POOL, WARM, RAW, KEY, TRADE, START, CUTOFF, END, projected

MODEL = "TC_V2_1_GOLD_BRICK_YELLOW"
WEIGHT_UNITS = np.array([4, 3, 3], dtype=np.int32)
SCHEMA = pa.schema([
    ("trade_date", pa.date32()), ("ts_code", pa.string()), ("raw_score", pa.float64()),
    ("rank_in_pool", pa.int32()), ("top5_flag", pa.int8()), ("model_tag", pa.string()),
])
CANARY_END = date(2006, 1, 17)
EXECUTION_COLUMNS = [*RAW, "qfq_relative_factor"]


@dataclass
class Market:
    axis: pd.DatetimeIndex
    sessions: pd.DatetimeIndex
    codes: pd.Index
    cube: np.ndarray
    pool_dates: np.ndarray
    pool_codes: np.ndarray
    session_rows: np.ndarray
    offsets: np.ndarray


def load(phase, proof):
    latest = CANARY_END if phase == "canary" else None
    pool = pd.concat(projected(POOL, KEY, phase, proof, latest), ignore_index=True)
    quote_columns = [*TRADE, *EXECUTION_COLUMNS] if phase == "stage2" else TRADE
    warm = pd.concat(projected(WARM, [*KEY, *quote_columns], phase, proof), ignore_index=True)
    if latest:
        pool = pool.loc[pool.trade_date.le(pd.Timestamp(latest))].reset_index(drop=True)
    if pool.empty or pool.duplicated(KEY).any() or not pool.trade_date.is_monotonic_increasing:
        raise RuntimeError("Exact pool keys are missing, duplicate or out of chronological order")
    axis = pd.DatetimeIndex(np.union1d(warm.trade_date.to_numpy(), pool.trade_date.to_numpy()))
    sessions = pd.DatetimeIndex(pool.trade_date.unique())
    codes = pd.Index(sorted(pool.ts_code.unique()))
    cube = np.full((len(codes), len(axis), len(quote_columns)), np.nan, dtype=np.float64)
    occupied = np.zeros(cube.shape[:2], dtype=bool)

    def ingest(frame, columns):
        if latest:
            frame = frame.loc[frame.trade_date.le(pd.Timestamp(latest))]
        i = axis.get_indexer(frame.trade_date)
        j = codes.get_indexer(frame.ts_code)
        if (i < 0).any():
            raise RuntimeError("Quote date outside exact bounded axis")
        keep = j >= 0
        i, j = i[keep], j[keep]
        if occupied[j, i].any() or len(np.unique(j * len(axis) + i)) != len(i):
            raise RuntimeError("Duplicate quote data key")
        occupied[j, i] = True
        cube[j, i, :len(columns)] = frame.loc[keep, columns].to_numpy()

    ingest(warm, quote_columns)
    for frame in projected(BASE, [*KEY, *quote_columns], phase, proof, latest):
        ingest(frame, quote_columns)
    pool_dates = axis.get_indexer(pool.trade_date)
    pool_codes = codes.get_indexer(pool.ts_code)
    if not occupied[pool_codes, pool_dates].all():
        raise RuntimeError("Missing bounded quote for common-pool key")
    if sessions[0].date() != START:
        raise RuntimeError("Pool start mismatch")
    if phase == "stage2" and (len(sessions), sessions[-1].date(), len(pool)) != (5082, END, 13_385_077):
        raise RuntimeError("Stage 2 pool counts and endpoints differ from dispatch")
    if phase == "stage1" and sessions[-1].date() != CUTOFF:
        raise RuntimeError("Stage 1 cutoff does not agree with the exact pool")
    if phase == "canary" and (len(sessions) != 10 or sessions[-1].date() != CANARY_END):
        raise RuntimeError("First ten pooled exchange sessions mismatch")
    session_rows = axis.get_indexer(sessions)
    if not np.array_equal(session_rows, np.arange(session_rows[0], len(axis))):
        raise RuntimeError("Evaluation exchange sessions must be consecutive on the source axis")
    offsets = np.r_[0, np.bincount(pool_dates, minlength=len(axis)).cumsum()]
    return Market(axis, sessions, codes, cube, pool_dates, pool_codes, session_rows, offsets)


def rolling_features(quotes):
    """TDX REF/MA use observed security bars and no fabricated suspension bar."""
    o, h, low, c, v = map(pd.Series, quotes.T)
    prev = c.shift()
    prior_high = h.rolling(10).max().shift()
    lowest5 = low.rolling(5).min()
    white = c.ewm(span=10, adjust=False).mean().ewm(span=10, adjust=False).mean()
    yellow = sum(c.rolling(window).mean() for window in (14, 28, 57, 114)) / 4
    white = white.where(np.arange(len(c)) >= 113)
    hi4, lo4 = h.rolling(4).max(), low.rolling(4).min()
    width = (hi4 - lo4).clip(lower=1e-8)
    var1 = (hi4 - c) / width * 100 - 90
    var2 = var1.ewm(alpha=.25, adjust=False).mean() + 100
    var3 = (c - lo4) / width * 100
    var4 = var3.ewm(alpha=1/6, adjust=False).mean()
    var5 = var4.ewm(alpha=1/6, adjust=False).mean() + 100
    brick = (var5 - var2 - 4).clip(lower=0)
    red = brick.diff()
    prev_green = -red.shift()
    green_count = red.lt(0).shift(fill_value=False).rolling(3).sum()
    # A 20-session return compounds the 20 close-to-close changes ending today.
    ret20 = c / c.shift(20) - 1
    amp20 = ((h-low) / prev).rolling(20).mean()
    upper = (h - np.maximum(o, c)) / (h-low).clip(lower=1e-8)
    ratio = red / prev_green.clip(lower=1e-6)
    proximity = -(lowest5 / yellow - 1).abs()
    vol_ratio = v / v.rolling(5).mean().shift().clip(lower=1e-8)
    eligible = (
        (v > 0) & (white >= yellow) & (yellow >= yellow.shift(5))
        & (lowest5 <= yellow * 1.03) & (lowest5 >= yellow * .94) & (c >= yellow * .995)
        & (prev <= prior_high * .97) & (ret20 < .40)
        & (prev_green > 0) & (green_count >= 1) & (red > 0) & (red >= (2/3) * prev_green)
        & (c > o) & (c / prev - 1 >= .015) & (upper <= .35)
        & (o / prev - 1 <= .04) & (h > low) & (amp20 >= .03)
    )
    vals = np.column_stack((ratio, proximity, vol_ratio))
    eligible &= np.isfinite(vals).all(axis=1)
    return eligible.to_numpy(), vals


def quote_valid(q):
    o, h, low, c, v = np.moveaxis(q[..., :5], -1, 0)
    return (np.isfinite(q[..., :5]).all(axis=-1) & (low > 0) & (low <= np.minimum(o, c))
            & (h >= np.maximum(o, c)) & (v > 0))


def score(market, output=None):
    """Rank the exact pool in its original key order. Only T1 gets a score."""
    shape = market.cube.shape[:2]
    features = np.full((*shape, 3), np.nan)
    adjudicated = 0
    t1_observed = 0
    max_observations = 0
    first_warm = np.full(len(market.codes), len(market.axis), dtype=np.int32)
    for sym, quotes in enumerate(market.cube):
        indices = np.flatnonzero(quote_valid(quotes))
        max_observations = max(max_observations, len(indices))
        if len(indices) < 114:
            continue
        first_warm[sym] = indices[113]
        eligible, vals = rolling_features(quotes[indices, :5])
        features[sym, indices[eligible]] = vals[eligible]
        adjudicated += len(indices)
        t1_observed += int(eligible.sum())
    print(f"SIGNALS indicators complete {adjudicated=} {t1_observed=}", flush=True)
    picks = []
    runs = []
    counts = {"candidate_t1": 0, "selected_seats": 0, "signal_days": 0, "rows": 0,
              "sessions": len(market.sessions), "structural_violations": 0,
              "max_observations_per_security": max_observations, "pool_rows_warmup_complete": 0,
              "first_warm_pool_session": None}
    writer = pq.ParquetWriter(output, SCHEMA, compression="zstd") if output else None
    try:
        for day in market.session_rows:
            lo, hi = market.offsets[day:day+2]
            ids = market.pool_codes[lo:hi]
            values = features[ids, day]
            candidates = np.flatnonzero(np.isfinite(values).all(axis=1))
            rank = np.zeros(len(ids), dtype=np.int32)
            top = np.zeros(len(ids), dtype=np.int8)
            raw = np.full(len(ids), np.nan)
            ranks = pd.DataFrame(values[candidates]).rank(method="average").to_numpy()
            integer_scores = (2 * ranks).astype(np.int32) @ WEIGHT_UNITS
            if len(candidates):
                raw[candidates] = integer_scores / (20 * len(candidates))
            order = candidates[np.lexsort((ids[candidates], -integer_scores))]
            rank[order] = np.arange(1, len(order)+1)
            selected = order[:5]
            top[selected] = 1
            if (len(np.unique(ids)) != len(ids) or not np.array_equal(top > 0, np.isin(rank, range(1, 6)))
                    or np.any((rank > 0) != np.isfinite(raw)) or len(selected) > 5
                    or not np.isfinite(raw[selected]).all()):
                counts["structural_violations"] += 1
                raise RuntimeError(f"Pool/score/selection violated contract at {market.axis[day]}")
            warmed = int((first_warm[ids] <= day).sum())
            counts["pool_rows_warmup_complete"] += warmed
            if warmed and counts["first_warm_pool_session"] is None:
                counts["first_warm_pool_session"] = market.axis[day].date().isoformat()
            counts["candidate_t1"] += len(candidates)
            counts["selected_seats"] += len(selected)
            counts["signal_days"] += bool(len(selected))
            counts["rows"] += len(ids)
            picks.append(ids[selected])
            if writer:
                names = market.codes.take(ids)
                date_int = (market.axis[day] - pd.Timestamp("1970-01-01")).days
                runs.append(pa.Table.from_arrays([
                    pa.array(np.full(len(ids), date_int, dtype=np.int32)).cast(pa.date32()),
                    pa.array(names), pa.array(raw, from_pandas=True),
                    pa.array(rank, mask=rank == 0), pa.array(top), pa.array([MODEL]*len(ids)),
                ], schema=SCHEMA))
                if len(runs) == 20:
                    writer.write_table(pa.concat_tables(runs))
                    runs.clear()
        if writer and runs:
            writer.write_table(pa.concat_tables(runs))
    finally:
        if writer:
            writer.close()
    if counts["rows"] != len(market.pool_codes):
        raise RuntimeError("Pool output row count changed")
    return picks, counts
