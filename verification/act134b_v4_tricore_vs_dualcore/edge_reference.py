"""Vectorized signed EDGE, Ardia, Guidotti & Kroencke (2024), JFE 161, 103916.

Author reference: https://github.com/eguidotti/bidask/blob/main/python/bidask/edge.py
Paper: https://doi.org/10.1016/j.jfineco.2024.103916
"""

import numpy as np

WINDOW = 20


def edge20_batch(open_, high, low, close):
    """Estimate spread using exactly twenty valid, ordered OHLC observations.

    The estimate preserves sign using sign(s²) * sqrt(abs(s²)). A missing
    20-observation window or a zero-probability estimation case returns NaN.
    """
    opened, highest, lowest, closed = (
        np.asarray(values, dtype=np.float64) for values in (open_, high, low, close)
    )
    shape = opened.shape
    if opened.ndim != 2 or shape[1] != WINDOW or any(
        item.shape != shape for item in (highest, lowest, closed)
    ):
        raise ValueError("Expected four equally shaped [symbol, 20] OHLC matrices")

    valid = (
        np.isfinite(highest) & np.isfinite(lowest) & np.isfinite(opened) & np.isfinite(closed)
        & (lowest > 0) & (lowest <= np.minimum(opened, closed))
        & (np.maximum(opened, closed) <= highest)
    ).all(axis=1)
    estimates = np.full(shape[0], np.nan)
    if not valid.any():
        return estimates

    o, h, l, c = (np.log(item[valid]) for item in (opened, highest, lowest, closed))
    midpoint = (h + l) / 2
    prior_h, prior_l, prior_c, prior_m = (item[:, :-1] for item in (h, l, c, midpoint))
    o, h, l, m = (item[:, 1:] for item in (o, h, l, midpoint))
    active = (h != l) | (l != prior_c)
    p_trade = active.mean(axis=1)
    p_open = (active & (o != h)).mean(axis=1) + (active & (o != l)).mean(axis=1)
    p_close = (active & (prior_c != prior_h)).mean(axis=1) + (active & (prior_c != prior_l)).mean(axis=1)
    identified = (active.sum(axis=1) >= 2) & (p_open > 0) & (p_close > 0)
    if not identified.any():
        return estimates

    active, p_trade, p_open, p_close = (
        item[identified] for item in (active, p_trade, p_open, p_close)
    )
    mid_open = (m - o)[identified]
    open_prior_mid = (o - prior_m)[identified]
    mid_prior_close = (m - prior_c)[identified]
    prior_close_mid = (prior_c - prior_m)[identified]
    open_prior_close = (o - prior_c)[identified]

    def demean(returns):
        center = returns.mean(axis=1) / p_trade
        return returns - center[:, None] * active

    open_component = (-4 / p_open[:, None]) * demean(mid_open)
    close_weight = -4 / p_close[:, None]
    x1 = open_component * open_prior_mid + close_weight * demean(mid_prior_close) * prior_close_mid
    x2 = open_component * open_prior_close + close_weight * demean(open_prior_close) * prior_close_mid
    e1, e2 = x1.mean(axis=1), x2.mean(axis=1)
    v1 = (x1**2).mean(axis=1) - e1**2
    v2 = (x2**2).mean(axis=1) - e2**2
    variance = v1 + v2
    square_spread = np.divide(v2 * e1 + v1 * e2, variance, out=(e1 + e2) / 2, where=variance > 0)
    estimates[np.flatnonzero(valid)[identified]] = np.sign(square_spread) * np.sqrt(np.abs(square_spread))
    return estimates
