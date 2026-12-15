"""Verbatim W18-09 and W18-09B computations. Frozen reference, no training or trading."""


import numpy as np
import pandas as pd


WARMUP_DP = 79


M_CW = np.array([
    [0.00, 0.80, 2.80, 0.95],  # from 0 黄潜伏: ->1 绿 (0.80), failed base ->3 红 (0.95)
    [2.80, 0.00, 0.65, 2.60],  # from 1 绿主升: ->2 橙 (0.65), direct 1->3 (2.60) blocked
    [2.80, 1.05, 0.00, 0.75],  # from 2 橙派发: ->3 红 (0.75), recovery ->1 绿 (1.05)
    [0.70, 3.20, 2.80, 0.00],  # from 3 红阴跌: ->0 黄 (0.70), direct 3->1 (3.20) strictly blocked
], dtype=np.float64)


def np_softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    xm = np.max(x, axis=axis, keepdims=True)
    ex = np.exp(x - xm)
    return ex / np.sum(ex, axis=axis, keepdims=True)


def trange(s: dict) -> pd.Series:
    c, h, l = (np.asarray(s[k], float) for k in ("close", "high", "low"))
    prev = np.r_[c[0], c[:-1]]
    return pd.Series(np.maximum.reduce([h - l, np.abs(h - prev), np.abs(l - prev)]))


def compute_dualclock_9feats(s: dict) -> np.ndarray:
    """9 strictly causal physical features for Slow Clock, Fast Clock & Wyckoff/Chandelier Gate."""
    c, h, l, o, v = (pd.Series(s[k], dtype=float) for k in ("close", "high", "low", "open", "volume"))
    tr = trange(s)
    atr = lambda n: tr.rolling(n).mean().clip(lower=1e-6)
    a20 = atr(20)
    r = np.log(c / c.shift()).fillna(0.0)

    def sortino(n: int) -> pd.Series:
        mu = r.ewm(halflife=n, adjust=False).mean()
        dev = np.sqrt(r.clip(upper=0.0).pow(2).ewm(halflife=n, adjust=False).mean())
        return (mu / dev.clip(lower=1e-8)).clip(-6.0, 6.0)

    def ud_vol(n: int) -> pd.Series:
        def mean_v(mask):
            cnt = mask.rolling(n).sum().clip(lower=1.0)
            return v.where(mask, 0.0).rolling(n).sum() / cnt
        return np.log((mean_v(c > o) + 1.0) / (mean_v(c < o) + 1.0)).clip(-3.0, 3.0)

    hi20 = h.rolling(20).max()
    lo20 = l.rolling(20).min()
    ma60 = c.rolling(60).mean()
    evr = (v / v.rolling(60).mean().clip(lower=1.0)) * (1.0 - 2.0 * (c - l) / (h - l).clip(lower=1e-6))

    f = np.column_stack([
        sortino(60),                                 # 0: slow Sortino 60d
        ((c - ma60) / (2.5 * a20)).clip(-3.0, 3.0),  # 1: Weinstein MA60 ATR distance
        sortino(8),                                  # 2: true fast clock 8d
        sortino(15),                                 # 3: medium-fast clock 15d
        ((c - hi20) / a20).clip(-8.0, 0.0),          # 4: Chandelier DD (ATRs below 20d high)
        ((c - lo20) / a20).clip(0.0, 8.0),           # 5: bounce ATRs above 20d low
        np.log(atr(15) / atr(60)).clip(-2.0, 2.0),   # 6: vol squeeze / crash expansion
        ud_vol(20),                                  # 7: 20d green/red mean volume ratio
        evr.rolling(15).mean().clip(-3.0, 3.0),      # 8: 15d Wyckoff effort-vs-result selling
    ])
    assert f.shape == (len(c), 9) and np.isfinite(f[WARMUP_DP:]).all()
    return np.nan_to_num(f, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float64)


def build_wyckoff_costs(feats: np.ndarray, rms: np.ndarray, chand_k: float, fm_delta: np.ndarray | None = None) -> np.ndarray:
    S_slow = 0.60 * (feats[:, 0] / rms[0]) + 0.40 * (feats[:, 1] / rms[1])
    F8 = feats[:, 2] / rms[2]
    F15 = feats[:, 3] / rms[3]
    dd20, bnc20, vsq, ud20, evr15 = feats[:, 4], feats[:, 5], feats[:, 6], feats[:, 7], feats[:, 8]

    chand_term = np.where(dd20 >= -chand_k, 0.40 * (dd20 + chand_k) / chand_k, 0.85 * (dd20 + chand_k))
    pv_term = 0.25 * np.clip(ud20 / 0.25 - evr15 / 0.20, -1.5, 1.2)
    F_top = F8 + chand_term + pv_term

    bot_term = (
        0.55 * np.clip(-vsq / 0.25, -2.0, 0.7)
        + 0.40 * np.clip((bnc20 - 1.8) / 1.5, -1.5, 1.0)
        + 0.20 * np.clip(ud20 / 0.25, -1.0, 1.0)
    )
    F_bot = F15 + bot_term

    if fm_delta is not None:
        F_top = F_top + fm_delta
        F_bot = F_bot + fm_delta

    relu = lambda u: np.maximum(0.0, u)
    return np.column_stack([
        relu(S_slow - 0.10) + relu(-F_bot),    # 0 黄: macro <= +0.10 & calm bottom stabilizing
        relu(-S_slow) + relu(-F_top),          # 1 绿: macro > 0 & F_top > 0 (0 cost throughout uptrend!)
        relu(-(S_slow + 0.20)) + relu(F_top),  # 2 橙: macro >= -0.20 & F_top < 0 (fast brake triggered)
        relu(S_slow) + relu(F_bot),            # 3 红: macro < 0 & F_bot < 0 (0 cost throughout waterfall!)
    ])


def decode_4state_online(costs: np.ndarray, gammas, lengths, return_probs: bool = False):
    """Batched strictly causal forward DP with Clockwise Highway M_CW. No backtracking."""
    lengths = np.asarray(lengths, dtype=np.int64)
    assert len(costs) == lengths.sum() and np.isfinite(costs).all()
    g = np.asarray(gammas, dtype=np.float64)
    ptr = np.cumsum(np.r_[0, lengths[:-1]])
    state = np.zeros((len(g), len(lengths), 4), dtype=np.float64)
    path = np.empty((len(g), len(costs)), dtype=np.int8)
    penalty = g[:, None, None, None] * M_CW
    hist = np.empty_like(costs) if return_probs else None
    if return_probs:
        assert len(g) == 1 and len(lengths) == 1
    for t in range(int(max(lengths))):
        inds = np.minimum(ptr + t, ptr + lengths - 1)
        state = costs[inds][None] + (state[:, :, :, None] + penalty).min(axis=2)
        state -= state.min(axis=-1, keepdims=True)
        live = t < lengths
        path[:, inds[live]] = state.argmin(axis=-1)[:, live]
        if return_probs:
            hist[t] = state[0, 0]
    if return_probs:
        probs = np_softmax(-hist / max(float(g[0]) / 2.5, 0.5), axis=1).astype(np.float32)
        return path[0], probs
    return path


GAP_RESET_DAYS = 30


def split_suspension_segments(hfq_df: pd.DataFrame, gap_days: int = GAP_RESET_DAYS):
    """Split causal HFQ non-halt dataframe into contiguous segments whenever calendar gap > gap_days."""
    dates = hfq_df["date"].to_numpy(dtype=str)
    dt = pd.Series(pd.to_datetime(dates))
    gaps = dt.diff().dt.days.fillna(0).to_numpy()
    split_pts = [0] + [int(i) for i in np.flatnonzero(gaps > gap_days)] + [len(hfq_df)]
    segs = []
    for si in range(len(split_pts) - 1):
        a, b = split_pts[si], split_pts[si + 1]
        sub = hfq_df.iloc[a:b]
        segs.append({
            "seg_id": si,
            "start_row": a,
            "end_row": b,
            "dates": sub["date"].to_numpy(dtype=str),
            "open": sub["open"].to_numpy(dtype=np.float64),
            "high": sub["high"].to_numpy(dtype=np.float64),
            "low": sub["low"].to_numpy(dtype=np.float64),
            "close": sub["close"].to_numpy(dtype=np.float64),
            "volume": sub["volume"].to_numpy(dtype=np.float64),
        })
    return segs, split_pts[1:-1]
