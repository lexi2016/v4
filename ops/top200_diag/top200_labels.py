"""Outcome-only top-200 labels and numerator/denominator primitives."""

from dataclasses import dataclass

import numpy as np

BUY_COST = .003
SELL_COST = .003
TOP_K = 200
NOMINAL = ("NOMINAL_H1", "NOMINAL_H2", "NOMINAL_H3", "NOMINAL_H1_H3_ANY")
BUYABLE = ("BUYABLE_CLOSE_H2", "BUYABLE_CLOSE_H3", "BUYABLE_HIGH_H2", "BUYABLE_HIGH_H3")
BOARDS = (*NOMINAL, *BUYABLE)


@dataclass(frozen=True, slots=True)
class LimitFlags:
    open_blocked: np.ndarray
    open_unknown: np.ndarray
    close_blocked: np.ndarray
    close_unknown: np.ndarray
    limit_up_feature: np.ndarray
    confirmed_bar: np.ndarray
    known_suspended: np.ndarray


@dataclass(frozen=True, slots=True)
class DayBoard:
    status: str
    observed: np.ndarray
    winners: np.ndarray
    net_returns: np.ndarray
    ranked_seats: int


def positive(x):
    return np.isfinite(x) & (x > 0)


def topk_mask(values, eligible, sorted_codes, k=TOP_K):
    """Tie order is the ascending stock code, independent of array order."""
    if values.ndim != 1 or len(values) != len(eligible) or len(values) != len(sorted_codes):
        raise ValueError("TOP200_INPUT_SHAPE_MISMATCH")
    members = np.flatnonzero(np.isfinite(values) & eligible)
    order = np.lexsort((sorted_codes[members], -values[members]))
    result = np.zeros(len(values), dtype=bool)
    result[members[order[:k]]] = True
    return result


def raw_limits(days, codes, confirmed_bar, raw, factor, opening_flags, nominal_bands, reform, known_suspended):
    """Use the established raw-cent opening proxy and certify same-close limit prices."""
    o, hi, low, close = (raw[k] for k in ("open", "high", "low", "close"))
    flat = (o == hi) & (o == low)
    _, open_blocked, _, open_unknown = opening_flags(days, codes, confirmed_bar, flat, o, close, factor)
    closed_down = np.zeros(confirmed_bar.shape, dtype=bool)
    closed_unknown = np.zeros_like(closed_down)
    up_feature = np.full(confirmed_bar.shape, np.nan, dtype=np.float32)
    pre, post = nominal_bands(codes, False), nominal_bands(codes, True)
    observed = np.zeros(len(codes), dtype=np.int32)
    max_cents_price = 2**53 / 100
    for d, day in enumerate(days):
        today = confirmed_bar[d]
        observed += today
        if d == 0:
            closed_unknown[d] = today
            continue
        band = post if day >= reform else pre
        now, prior = close[d], close[d - 1]
        exact = (today & confirmed_bar[d - 1] & positive(prior) & positive(now) & positive(factor[d])
                 & positive(factor[d - 1]) & np.isclose(factor[d], factor[d - 1], rtol=1e-10, atol=0)
                 & (now < max_cents_price) & (prior < max_cents_price))
        # Prevent an unreliable cent representation from proving either limit.
        prior_cent = np.rint(np.where(exact, prior, 0) * 100).astype(np.int64)
        now_cent = np.rint(np.where(exact, now, 0) * 100).astype(np.int64)
        exact &= (np.abs(prior * 100 - prior_cent) < 1e-5) & (np.abs(now * 100 - now_cent) < 1e-5)
        known = exact & (band > 0) & (observed > 5)
        lower = (prior_cent * (100 - band) + 50) // 100
        upper = (prior_cent * (100 + band) + 50) // 100
        down = known & (now_cent == lower) & (now_cent < prior_cent)
        up = known & (now_cent == upper) & (now_cent > prior_cent)
        st_lower = (prior_cent * 95 + 50) // 100
        st_upper = (prior_cent * 105 + 50) // 100
        possible_st_down = exact & (now_cent == st_lower) & (now_cent < prior_cent)
        possible_st_up = exact & (now_cent == st_upper) & (now_cent > prior_cent)
        closed_down[d] = down
        closed_unknown[d] = today & ~down & (~known | (now_cent < lower) | possible_st_down)
        known_up = known & (now_cent <= upper) & (~possible_st_up | up)
        up_feature[d, known_up] = up[known_up]
    return LimitFlags(open_blocked, open_unknown, closed_down, closed_unknown, up_feature,
                      confirmed_bar, known_suspended)


def _net(entry, exit_, usable):
    return np.divide(exit_ * (1 - SELL_COST), entry * (1 + BUY_COST),
                     out=np.full(len(entry), np.nan), where=usable) - 1


def boards_for_signal(i, stop, code, pool, opening, high, close, flags):
    """All formal labels stop together at D+3; quotes beyond stop are invisible."""
    count = len(code)
    none = np.zeros(count, dtype=bool)
    null = np.full(count, np.nan)
    if i + 3 >= stop:
        return {tag: DayBoard("IMMATURE_TAIL", none, none, null, 0) for tag in BOARDS}

    def proxy(h, *, high_only=False):
        u, e = i + 1, i + h
        entry, exit_ = opening[u], high[e] if high_only else close[e]
        full = positive(entry) & positive(exit_) & positive(close[e])
        blocked = (flags.open_blocked[u] | flags.close_blocked[e]
                   | flags.known_suspended[u] | flags.known_suspended[e])
        unknown = (flags.open_unknown[u] | flags.close_unknown[e]
                   | ~flags.confirmed_bar[u] | ~flags.confirmed_bar[e])
        known = full & (~unknown | blocked)
        return known, _net(entry, exit_, known & ~blocked)

    out = {}
    for h in (1, 2, 3):
        d = i + h
        current, prior = close[d], close[d - 1]
        observable = positive(current) & positive(prior)
        ret = np.divide(current, prior, out=np.full(count, np.nan), where=observable) - 1
        top = topk_mask(ret, pool[d] & observable, code)
        _, net = proxy(h)
        out[f"NOMINAL_H{h}"] = DayBoard("MATURE", observable, top, net, int(top.sum()))
    # A hit proves membership; a miss needs all three outcomes to be determined.
    primary_nominal = [out[f"NOMINAL_H{h}"] for h in (1, 2, 3)]
    union = np.logical_or.reduce([tag.winners for tag in primary_nominal])
    nominal_seen = union | np.logical_and.reduce([tag.observed for tag in primary_nominal])
    out["NOMINAL_H1_H3_ANY"] = DayBoard("MATURE", nominal_seen, union, out["NOMINAL_H3"].net_returns,
                                       int(union.sum()))
    for tag, high_only in (("CLOSE", False), ("HIGH", True)):
        for h in (2, 3):
            known, net = proxy(h, high_only=high_only)
            winner = topk_mask(net, pool[i] & known, code)
            out[f"BUYABLE_{tag}_H{h}"] = DayBoard("MATURE", known, winner, net, int(winner.sum()))
    return out


def precision_parts(selected, board, common):
    """Daily arbitrary signal mask against its observable, date-matched random pool."""
    if board.status != "MATURE":
        return len(selected), 0, 0, 0, 0
    observed = board.observed[selected]
    support = common & board.observed
    return (len(selected), int(observed.sum()), int(board.winners[selected][observed].sum()),
            int(support.sum()), int((support & board.winners).sum()))


def peak_flags(i, stop, high, early):
    """Complete 20-session high path; ties honor the first observed maximum."""
    if i + 20 >= stop:
        return np.zeros(high.shape[1], bool), np.full(high.shape[1], -1, np.int16)
    future = high[i + 1:i + 21]
    witnessed = np.all(positive(future), axis=0) & early.observed
    peak = np.argmax(np.where(positive(future), future, -np.inf), axis=0) + 1
    return witnessed, np.where(witnessed, peak, -1).astype(np.int16)
