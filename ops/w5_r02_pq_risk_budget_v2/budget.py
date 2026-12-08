"""Causal, fixed-grid budget decisions, aligned to the signed market clock."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

PQ = 'BASELINE_FROZEN_PQ'
ARMS = {
    PQ: (),
    'V2_VOL_12': (.12,),
    'V2_VOL_16': (.16,),
    'V2_LIQ_05_10': (.005, .10),
    'V2_LIQ_075_15': (.0075, .15),
    'V2_TREND_W15': (.15,),
    'V2_TREND_W20': (.20,),
}
GATES = {'cagr': .12, 'sharpe': .75, 'maxdd': -.20, 'top200_lift': 1.30, 'calmar': .430}
RANK = ('sharpe', 'calmar', 'top200_lift')
CAPITAL_RMB = 10_000_000


def passes(card):
    return all(card[key] is not None and np.isfinite(card[key])
               and (card[key] > threshold if key == 'calmar' else card[key] >= threshold)
               for key, threshold in GATES.items())


def select(cards):
    by_arm = {card['arm']: card for card in cards}
    if set(by_arm) != set(ARMS) or len(cards) != len(ARMS):
        raise ValueError('INCOMPLETE_FIXED_GRID')
    candidates = sorted(set(ARMS) - {PQ})
    passing = [arm for arm in candidates if passes(by_arm[arm])]

    def key(arm):
        card = by_arm[arm]
        return tuple(float(card[field]) if card[field] is not None and np.isfinite(card[field])
                     else -np.inf for field in RANK)

    return dict(passing=passing, selected=max(passing, key=key) if passing else None,
                evaluated=max(passing or candidates, key=key),
                decision='PROMOTED_IN_IS' if passing else 'NO_PROMOTION_IN_IS',
                role='IS_GATE_PASSED' if passing else 'DIAGNOSTIC_ONLY_NOT_PROMOTED')


def rolling(values, days, function):
    return getattr(pd.Series(values).rolling(days, min_periods=days), function)().to_numpy()


def difference_5(values):
    return np.r_[np.full(5, np.nan), values[5:] - values[:-5]][:len(values)]


def divided(total, count):
    return np.divide(total, count, out=np.full(len(total), np.nan), where=count > 0)


@dataclass
class RiskTape:
    micro: np.ndarray
    amount_median: np.ndarray
    amount_ratio: np.ndarray
    micro_width5: np.ndarray
    micro_relative5: np.ndarray
    ma60_width: np.ndarray
    width3_max: np.ndarray
    width5_change: np.ndarray
    index_slope: np.ndarray
    pool_sigma: np.ndarray


def risk_tape(stage, amount_pct, *, liquidity):
    tape = stage.tape
    n, symbols = tape.close.shape
    micro = (amount_pct <= .20) & tape.common_pool if liquidity else np.zeros((0, 0), bool)
    amount_med = np.full((n, symbols), np.nan, dtype=np.float32) if liquidity else np.empty((0, 0))
    ratio = np.full((n, symbols), np.nan, dtype=np.float32) if liquidity else np.empty((0, 0))
    width_total, width_count = np.zeros(n, dtype=int), np.zeros(n, dtype=int)
    up, returns, micro_count = np.zeros(n, dtype=int), np.zeros(n), np.zeros(n, dtype=int)
    valid = tape.ohlc_valid & tape.volume_positive
    for start in range(0, symbols, 128):
        end = min(start + 128, symbols)
        span = slice(start, end)
        close = np.where(valid[:, span], tape.close[:, span], np.nan)
        ma = np.full_like(close, np.nan)
        for j in range(end - start):
            rows = np.flatnonzero(valid[:, start + j])
            if len(rows):
                ma[rows, j] = rolling(close[rows, j], 60, 'mean')
            if liquidity:
                amount = tape.amount[:, start + j]
                good = np.flatnonzero(valid[:, start + j] & np.isfinite(amount) & (amount > 0))
                median = rolling(amount[good], 20, 'median')
                amount_med[good, start + j] = median
                ratio[good, start + j] = amount[good] / median
        in_width = np.isfinite(ma) & tape.common_pool[:, span]
        width_total += ((close > ma) & in_width).sum(axis=1)
        width_count += in_width.sum(axis=1)
        if liquidity:
            local = close[1:] / close[:-1] - 1.
            has_return = np.isfinite(local) & micro[1:, span]
            up[1:] += ((local > 0) & has_return).sum(axis=1)
            returns[1:] += np.where(has_return, local, 0.).sum(axis=1)
            micro_count[1:] += has_return.sum(axis=1)
    width = divided(width_total, width_count)
    pool_return = tape.common_pool_ew_return
    pool_index = np.cumprod(np.where(np.isfinite(pool_return), 1. + pool_return, 1.))
    pool_index[~np.isfinite(pool_return)] = np.nan
    micro_width = rolling(divided(up, micro_count), 5, 'mean')
    micro_return5 = np.expm1(rolling(np.log1p(divided(returns, micro_count)), 5, 'sum'))
    pool_return5 = np.expm1(rolling(np.log1p(pool_return), 5, 'sum'))
    amount_ratio = np.full(n, np.nan)
    if liquidity:
        for d in range(n):
            mask = micro[d] & np.isfinite(ratio[d])
            if mask.any():
                amount_ratio[d] = np.median(ratio[d, mask])
    return RiskTape(micro, amount_med, amount_ratio, micro_width, micro_return5 - pool_return5,
                    width, rolling(width, 3, 'max'), difference_5(width),
                    difference_5(rolling(pool_index, 20, 'mean')),
                    rolling(pool_return, 20, 'std') * np.sqrt(252))


@dataclass(frozen=True)
class Signal:
    multiplier: float = 1.
    state: str = 'FROZEN'
    micro_slot: float = 0.
    micro_total: float = 0.
    sigma20: float | None = None


def determine(arm, market, signal_day, regime, recent):
    if arm == PQ:
        return Signal()
    if arm.startswith('V2_VOL'):
        values = [row['daily_return'] for row in recent[-20:]]
        own = len(values) == 20 and np.isfinite(values).all()
        sigma = np.std(values, ddof=1) * np.sqrt(252) if own else market.pool_sigma[signal_day]
        if not np.isfinite(sigma):
            return Signal(0., 'VOL_MISSING_STOP')
        target, = ARMS[arm]
        scale = min(1., max(.35, target / sigma)) if sigma > 0. else 1.
        return Signal(scale, 'VOL_PORTFOLIO' if own else 'VOL_POOL_FALLBACK', sigma20=float(sigma))
    if arm.startswith('V2_LIQ'):
        state = (market.amount_ratio[signal_day], market.micro_width5[signal_day],
                 market.micro_relative5[signal_day])
        if not np.isfinite(state).all():
            return Signal(1., 'LIQ_INPUT_MISSING')
        if all(a < b for a, b in zip(state, (.8, .4, 0.), strict=True)):
            return Signal(1., 'LIQ_CONTRACTION', *ARMS[arm])
        return Signal(1., 'LIQ_NORMAL')
    if arm.startswith('V2_TREND'):
        if regime != 'R1':
            return Signal(1., 'TREND_NON_R1')
        state = (market.width3_max[signal_day], market.width5_change[signal_day],
                 market.index_slope[signal_day])
        if not np.isfinite(state).all():
            return Signal(0., 'TREND_MISSING_STOP')
        threshold, = ARMS[arm]
        if all(a < b for a, b in zip(state, (threshold, 0., 0.), strict=True)):
            return Signal(.5, 'TREND_R1_BREAKDOWN')
        return Signal(1., 'TREND_R1_REBOUND' if state[1] > 0 else 'TREND_R1_BASE')
    raise ValueError(f'UNKNOWN_ARM {arm}')
