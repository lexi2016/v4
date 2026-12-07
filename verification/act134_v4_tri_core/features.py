"""Exact OHLCVA features and deterministic common-pool cross sections."""
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
import pandas as pd

from edge_reference import edge20_batch
from inputs import CUTOFF, END, KEY, PURGE, QUOTES, START, projected

EDGE_SOURCE = "https://github.com/eguidotti/bidask/blob/main/python/bidask/edge.py"
FEATURES = ("amount20", "r20", "daily_ret", "max20", "edge20", "id20", "gapdiv20",
            "fip", "stepvol", "dtow", "no_new_low")
F = {name: i for i, name in enumerate(FEATURES)}


@dataclass
class Market:
    axis: pd.DatetimeIndex
    sessions: pd.DatetimeIndex
    codes: pd.Index
    cube: np.ndarray
    pool_symbols: np.ndarray
    offsets: np.ndarray
    first_session: int
    signal_stop: int

    def pool(self, day):
        return self.pool_symbols[self.offsets[day]:self.offsets[day + 1]]

    def row(self, day):
        return self.first_session + day


def load_market(pins, stage, evidence):
    pool = pd.concat(projected("pool", pins["pool"], KEY, stage, evidence), ignore_index=True)
    pool = pool.loc[pool.trade_date.between(pd.Timestamp(START), pd.Timestamp(CUTOFF if stage == 1 else END))]
    if pool.empty or pool.duplicated(KEY).any() or not pool.trade_date.is_monotonic_increasing:
        raise RuntimeError("Missing, duplicate, or out-of-order common pool keys")
    sessions = pd.DatetimeIndex(pool.trade_date.unique())
    stop = CUTOFF if stage == 1 else END
    if (sessions[0].date(), sessions[-1].date()) != (START, stop):
        raise RuntimeError("Pinned common pool misses an evaluation boundary")
    warm = None
    if pins["warm"]["status"] == "ADMITTED":
        warm = pd.concat(projected("warm", pins["warm"], [*KEY, *QUOTES], stage, evidence),
                         ignore_index=True)
        if warm.empty or warm.trade_date.max() >= sessions[0]:
            raise RuntimeError("Warmup file crosses evaluation start")
    warm_axis = [] if warm is None else warm.trade_date.unique()
    axis = sessions.union(pd.DatetimeIndex(warm_axis))
    codes = pd.Index(sorted(pool.ts_code.unique()))
    cube = np.full((len(codes), len(axis), len(QUOTES)), np.nan)
    occupied = np.zeros(cube.shape[:2], dtype=bool)

    def ingest(frame):
        cols = codes.get_indexer(frame.ts_code)
        rows = axis.get_indexer(frame.trade_date)
        # The common pool defines the evaluation axis and the security universe.
        if (rows < 0).any():
            raise RuntimeError("Quote date outside exact evaluation/warmup axis")
        keep = cols >= 0
        cols, rows = cols[keep], rows[keep]
        if occupied[cols, rows].any() or len(np.unique(cols * len(axis) + rows)) != len(rows):
            raise RuntimeError("Duplicate quote key within exact pool universe")
        occupied[cols, rows] = True
        cube[cols, rows] = frame.loc[keep, QUOTES].to_numpy(dtype=np.float64)

    if warm is not None:
        ingest(warm)
    for frame in projected("base", pins["base"], [*KEY, *QUOTES], stage, evidence):
        ingest(frame.loc[frame.trade_date.le(pd.Timestamp(stop))])
    day = sessions.get_indexer(pool.trade_date)
    symbols = codes.get_indexer(pool.ts_code).astype(np.int32)
    first_session = len(axis) - len(sessions)
    if not occupied[symbols, day + first_session].all():
        raise RuntimeError("One or more common pool keys have no quote")
    offsets = np.r_[0, np.bincount(day, minlength=len(sessions)).cumsum()]
    signal_stop = len(sessions) - (PURGE if stage == 1 else 0)
    if signal_stop <= 0:
        raise RuntimeError("Evaluation window does not cover the Stage 1 purge")
    return Market(axis, sessions, codes, cube, symbols, offsets, first_session, signal_stop)


def edge20(quote):
    """Authors' unsigned EDGE over 20 complete exchange-session OHLC bars."""
    out = np.full(len(quote), np.nan)
    if len(quote) >= 20:
        windows = sliding_window_view(quote, 20, axis=0)
        out[19:] = np.abs(edge20_batch(*(windows[:, column, :] for column in range(4))))
    return out


def valid_quotes(q):
    o, h, low, c, v = np.moveaxis(q[..., :5], -1, 0)
    return (np.isfinite(q[..., :5]).all(axis=-1) & (low > 0) & (low <= np.minimum(o, c))
            & (h >= np.maximum(o, c)) & (v > 0))


def one_security(quotes):
    """Use exchange-session windows. Missing bars invalidate affected windows."""
    good = valid_quotes(quotes)
    ohlc = np.where(good[:, None], quotes[:, :4], np.nan)
    op, _, _, close = map(pd.Series, ohlc.T)
    amount = pd.Series(np.where(good & (quotes[:, 5] >= 0), quotes[:, 5], np.nan))
    ret = close / close.shift() - 1
    r20 = close / close.shift(20) - 1
    on_ret, id_ret = op / close.shift() - 1, close / op - 1
    negative = ret.lt(0).where(ret.notna()).rolling(20).mean()
    positive = ret.gt(0).where(ret.notna()).rolling(20).mean()
    dispersion = np.sign(r20) * (negative - positive)
    max_ret = ret.rolling(20).max()
    denom = ret.rolling(20).std(ddof=0) * np.sqrt(20)
    standardized = (r20 / denom).where(denom > 0).clip(-2, 2)
    max_pos = max_ret.clip(lower=0)
    fip = standardized * -dispersion * (1 - max_pos / (ret.abs().rolling(20).sum() + 1e-8))
    stepvol = np.full(len(quotes), np.nan)
    if len(quotes) >= 20:
        shares = sliding_window_view(amount.to_numpy(), 10)
        total = shares.sum(axis=1, keepdims=True)
        with np.errstate(divide="ignore", invalid="ignore"):
            shares = np.divide(shares, total, where=total > 0, out=np.full_like(shares, np.nan))
            entropy = -(shares * np.log(shares + 1e-12)).sum(axis=1) / np.log(10)
            pulse = shares.max(axis=1) - 0.1
            recent = amount.rolling(5).median()
            older = amount.rolling(15).median().shift(5).clip(lower=1e-8)
            lift = np.log(recent.where(recent > 0) / older).to_numpy()
            stepvol[9:] = lift[9:] * entropy - 2 * pulse
    tow = ((on_ret > 0) & (id_ret < 0)).where(on_ret.notna() & id_ret.notna()).rolling(20).mean()
    dtow = tow - tow.rolling(60).mean().shift(20)
    prior_min = close.rolling(9).min().shift()
    new_low = close.lt(prior_min).where(close.notna() & prior_min.notna())
    no_new_low = 1 - new_low.rolling(20).max()
    return np.column_stack((amount.rolling(20).mean(), r20, ret, max_ret, edge20(ohlc),
                            dispersion, (id_ret - on_ret).rolling(20).sum(), fip, stepvol,
                            dtow, no_new_low))


def make_features(market):
    # Purged quotes are retained solely for settlement. They never enter rolling signals.
    stop = market.row(market.signal_stop)
    out = np.full((len(market.codes), stop, len(FEATURES)), np.nan)
    for symbol, quotes in enumerate(market.cube[:, :stop]):
        good = np.flatnonzero(valid_quotes(quotes))
        if len(good) >= 20:
            lo, hi = good[0], good[-1] + 1
            out[symbol, lo:hi] = one_security(quotes[lo:hi])
    return out


def pct_rank(values):
    finite = pd.Series(np.where(np.isfinite(values), values, np.nan))
    return finite.rank(method="average", pct=True).to_numpy()


def zscore(values):
    out = np.full(len(values), np.nan)
    valid = np.isfinite(values)
    if valid.any():
        available = values[valid]
        sd = available.std(ddof=0)
        out[valid] = (available - available.mean()) / sd if sd > 0 else 0.0
    return out


def ranked(symbols, values, keep):
    """Code order breaks score ties reproducibly."""
    keep = keep & np.isfinite(values)
    selected, score = symbols[keep], values[keep]
    order = np.lexsort((selected, -score))
    return selected[order], score[order]


def tactical(market, features, regimes, *, dtow=False):
    """Rank the common pool only for authorized R3/R4 signal sessions."""
    daily = {}
    counts = {"r3_or_r4_sessions": 0, "pool_rows_evaluated": 0, "unknown_feature_rows": 0,
              "eligible_rows": 0, "industry_status": "DEGRADED_NO_HISTORICAL_SW_L1"}
    for day in range(market.signal_stop):
        regime = regimes[day]
        if regime != 3 and (dtow or regime != 4):
            continue
        symbols = market.pool(day)
        x = features[symbols, market.row(day)]
        edge = pct_rank(x[:, F["edge20"]])
        counts["r3_or_r4_sessions"] += 1
        counts["pool_rows_evaluated"] += len(symbols)
        if dtow:
            score = x[:, F["dtow"]]
            ready = np.isfinite(score) & np.isfinite(edge) & np.isfinite(x[:, F["no_new_low"]])
            ok = (edge <= .80) & (x[:, F["no_new_low"]] == 1)
        else:
            amount = pct_rank(x[:, F["amount20"]])
            momentum = pct_rank(x[:, F["r20"]])
            max_ret = pct_rank(x[:, F["max20"]])
            score = zscore(x[:, F["fip"]]) + zscore(x[:, F["stepvol"]])
            daily_ret = x[:, F["daily_ret"]]
            ready = np.isfinite(np.column_stack((edge, amount, momentum, max_ret, score,
                                                daily_ret))).all(axis=1)
            ok = ((amount >= (.5 if regime == 3 else .25))
                  & (max_ret <= .80) & (daily_ret < .07)
                  & (edge <= .80) & (x[:, F["r20"]] > 0)
                  & (momentum >= .50) & (momentum <= .95))
        selection = ranked(symbols, score, ready & ok)
        daily[day] = selection
        counts["unknown_feature_rows"] += int((~ready).sum())
        counts["eligible_rows"] += len(selection[0])
    return daily, counts
