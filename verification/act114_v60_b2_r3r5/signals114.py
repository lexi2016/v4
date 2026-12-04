"""Frozen B2 ladder and the two preregistered quiet hot-regime arms."""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from market113 import BOARDS, lag
from signals113 import cross_gate, ordered, running, volume_percentile, zscore

ARMS = ("B2_BASE", "B2_EX_STAR", "B2_ANTI_CLIMAX", "B2_OICS_CLEAN",
        "U1R_OICS_QUIET", "U2R_VES_LOCKED")
OLD_ARM = "B2_F2_SHORT"
ROUTE_BOARDS = tuple(BOARDS.index(x) for x in ("MAIN", "GEM", "BJ"))


def standardize(x):
    sigma = x.std()
    return (x - x.mean()) / sigma if sigma > 0 else np.zeros_like(x)


def ladder(t, base, volume_ratio, upper_shadow, ret5, shrink, top_oics):
    ex_star, anti, clean = {}, {}, {}
    for d, (ids, rank) in base.items():
        exclude = np.isin(t.board[ids], ROUTE_BOARDS)
        x, s = ids[exclude], rank[exclude]
        if not len(x):
            continue
        ex_star[d] = x, s
        use = np.isfinite(shrink[x, d]) & (volume_ratio[x, d] < 2.5) & (
            upper_shadow[x, d] < .45) & (ret5[x, d] <= .18)
        x, s = x[use], s[use]
        if not len(x):
            continue
        s = standardize(s) - .35 * standardize(shrink[x, d])
        order = np.lexsort((x, -s))
        x, s = x[order], s[order]
        anti[d] = x, s
        support = top_oics[x, d]
        if support.any():
            clean[d] = x[support], s[support]
    return dict(zip(ARMS[:4], (base, ex_star, anti, clean), strict=True))


def plans(t, base, temperatures):
    with np.errstate(invalid="ignore", divide="ignore"):
        height = np.maximum(t.hi - t.low, 1e-6)
        upper_shadow = (t.hi - np.maximum(t.op, t.cl)) / height
        clv = (t.cl - t.low) / height
        bullish = t.cl > t.op
        current_amount = running(t.amount, 20) / 20.
        volume_ratio = t.amount / lag(current_amount, 1)
        shrink = (running(t.amount, 5) / 5.) / np.maximum(current_amount, 1e-6)
        ret1 = t.ret
        logret = np.log1p(ret1)
        ret5 = np.where(np.isfinite(running(logret, 5)), t.cl / lag(t.cl, 5) - 1., np.nan)
        oics = running(np.log(t.op / lag(t.cl, 1)) - np.log(t.cl / t.op), 20)
        out = ladder(t, base, volume_ratio, upper_shadow, ret5, shrink, cross_gate(oics, .60))
        liquid = np.isin(t.board[:, None], ROUTE_BOARDS) & (t.age >= 60) & (t.amount >= 5e7) & (
            np.isfinite(current_amount) & ~cross_gate(current_amount, .10, low=True))
        eligible = liquid & bullish & t.not_limit & np.isin(temperatures, [1, 2, 3, 4, 5])
        quiet = eligible & cross_gate(oics, .20) & (clv >= .55) & (
            (volume_ratio >= .7) & (volume_ratio <= 1.8)) & (ret5 >= -.03) & (ret5 <= .10)
        quiet_score = zscore(oics) - .50*zscore(volume_ratio) - .30*zscore(ret5)
        mean = running(logret, 20) / 20.
        vol = np.sqrt(np.maximum(0., running(logret * logret, 20) / 20. - mean * mean))
        pct = volume_percentile(vol)
        prev_20_peak = np.pad(sliding_window_view(t.cl, 20, axis=1).max(axis=2)[:, :-1],
                             ((0, 0), (20, 0)), constant_values=np.nan)
        locked = eligible & (pct <= .30) & (t.cl > prev_20_peak) & (
            (ret1 >= .01) & (ret1 <= .055)) & (upper_shadow <= .30) & (
            (volume_ratio >= 1.) & (volume_ratio <= 2.))
        locked_score = -.50*zscore(pct) - .50*zscore(volume_ratio) - .30*zscore(ret1)
        out[ARMS[4]] = ordered(t, quiet, quiet_score)
        out[ARMS[5]] = ordered(t, locked, locked_score)
    return out
