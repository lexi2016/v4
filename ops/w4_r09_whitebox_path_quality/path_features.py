"""Ten trailing-session path features projected onto the signed common-pool design."""

import numpy as np
import pandas as pd

from whitebox_model import Design, PRICE_FEATURES

PATH_FEATURES = (
    'POS750', 'POS1250', 'DRAWDOWN_750',
    'ACT_YANG_CNT_20', 'ACT_YIN_CNT_20', 'ANOMALY_PULLBACK_VOL_RATIO',
    'RED_VOL_SHARE_20', 'RED_VOL_SHARE_60', 'RED_GREEN_BODY_RATIO_20', 'TAIL_ASYM_20',
)
MODEL_FEATURES = (*PRICE_FEATURES, *PATH_FEATURES)


def trailing(values, size, method='sum'):
    return getattr(pd.DataFrame(values, copy=False).rolling(size, min_periods=1), method)().to_numpy()


def ratio(numerator, denominator, fallback):
    return np.divide(numerator, denominator, out=np.full(numerator.shape, fallback, dtype=float),
                     where=np.isfinite(denominator) & (denominator > 0.))


def pullback_ratio(volume, yang):
    dates = np.arange(len(volume))[:, None]
    latest = np.maximum.accumulate(np.where(yang, dates, -1000), axis=0)
    distance = dates - latest
    values = np.ones(volume.shape)
    row, col = np.where((distance >= 3) & (distance < 20))
    event = latest[row, col]
    positions = event[:, None] + np.arange(1, 4)
    after = volume[positions, col[:, None]]
    known = np.isfinite(after).all(axis=1)
    values[row[known], col[known]] = after[known].mean(axis=1) / volume[event[known], col[known]]
    return values


def feature_block(opening, high, low, close, volume, amount, valid):
    opening, high, low, close, volume = [np.where(valid, value, np.nan)
                                          for value in (opening, high, low, close, volume)]
    amount = np.where(valid & (amount >= 0.), amount, np.nan)
    hi750, hi1250 = (trailing(high, size, 'max') for size in (750, 1250))
    lo750, lo1250 = (trailing(low, size, 'min') for size in (750, 1250))
    pos750 = np.clip(ratio(close - lo750, hi750 - lo750, .5), 0., 1.)
    pos1250 = np.clip(ratio(close - lo1250, hi1250 - lo1250, .5), 0., 1.)
    drawdown = ratio(close, hi750, np.nan) - 1.

    lag = np.vstack((np.full((1, close.shape[1]), np.nan), close[:-1]))
    change = ratio(close, lag, np.nan) - 1.
    upper = ratio(high - np.maximum(opening, close), high - low, 0.)
    vol20 = trailing(volume, 20, 'mean')
    enough_volume = trailing(np.isfinite(volume), 20) == 20
    burst = enough_volume & (volume >= 1.8 * vol20)
    yang = burst & (close > opening) & (change >= .03 - 1e-12) & (upper <= .35)
    yin = burst & ((close < opening) | (upper > .50))
    pullback = pullback_ratio(volume, yang)

    red_amount = np.where(close >= opening, amount, np.where(np.isfinite(amount), 0., np.nan))
    shares = [ratio(trailing(red_amount, n), trailing(amount, n), np.nan) for n in (20, 60)]
    body = ratio(close - opening, opening, np.nan)
    red = ratio(trailing(np.where(body > 0., body, 0.), 20), trailing(body > 0., 20), 0.)
    green = ratio(trailing(np.where(body < 0., -body, 0.), 20), trailing(body < 0., 20), 0.)
    body_balance = np.clip(red / (green + 1e-4), 0., 5.)
    large_balance = trailing(change >= .05 - 1e-12, 20) - trailing(change <= -.05 + 1e-12, 20)
    return (pos750, pos1250, drawdown, trailing(yang, 20), trailing(yin, 20),
            pullback, *shares, body_balance, large_balance)


def extend_design(stage, base):
    tape = stage.tape
    count = len(PRICE_FEATURES)
    matrix = np.empty((len(base.day), len(MODEL_FEATURES)), dtype=np.float32, order='F')
    matrix[:, :count] = base.matrix[:, :count]
    order = np.argsort(base.symbol, kind='stable')
    boundaries = np.searchsorted(base.symbol[order], np.arange(len(tape.codes) + 1))
    for begin in range(0, len(tape.codes), 96):
        end = min(begin + 96, len(tape.codes))
        block = slice(begin, end)
        rows = order[boundaries[begin]:boundaries[end]]
        aligned = base.day[rows], base.symbol[rows] - begin
        arrays = (tape.open, tape.high, tape.low, tape.close, tape.volume, tape.amount)
        valid = tape.ohlc_valid[:, block] & tape.volume_positive[:, block]
        values = feature_block(*(a[:, block] for a in arrays), valid)
        for j, column in enumerate(values, count):
            matrix[rows, j] = column[aligned]
    complete = base.complete['WB_PRICE_ONLY'] & np.isfinite(matrix[:, count:]).all(axis=1)
    return Design(base.day, base.symbol, matrix, {'PATH_QUALITY': complete})
