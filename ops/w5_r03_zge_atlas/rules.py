"""Fixed, causal ZGE interpretations for the W5-R03 research atlas."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

TAG_NAMES = ('FUNDING_K', 'TURN_K', 'BURST_K', 'BREAKOUT_K', 'BURST_BREAKOUT',
             'ACCUMULATION_WAVE', 'SUPER_B1', 'B1', 'B2', 'B3', 'FAKE_BREAK', 'S1',
             'DUAL_BULL', 'DUAL_BEAR', 'DUAL_BULL_DIVERGING')
TAG_TEXT = ('资', '转', '暴', '破', '★暴突', '★建仓波', '↖超B1', '↖B1低吸',
            '★B2确认', '↖B3中继', '▼假破', '▼S1天量', '双线多头', '双线空头', '双线向上发散')
BITS = {name: 1 << offset for offset, name in enumerate(TAG_NAMES)}
FEATURES = ('ret_1d', 'white', 'yellow', 'ma5', 'ma20', 'vol_ratio5', 'vol_ratio_prev',
            'amount20', 'k', 'd', 'j', 'pos750', 'body_fraction', 'upper_wick_fraction',
            'lower_wick_fraction', 'amount20_pct')

RULES = {
    'moving': 'valid observed stock bars, full windows; white double EMA span 10 adjust=False and yellow MA14/28/57/114; KDJ RSV9, K/D seeded 50, alpha=1/3',
    'FUNDING_K': 'ret_1d >=.02 and close>open and upper_wick_fraction<=.25; volume >=1.68x previous or 5-day max and >=1.45x MA5V including today or moderate three-day ascending pile 1.20–2.50x prior MA5V',
    'TURN_K': 'lower wick >=.55, body <=.30, low within 1% of trailing 10-day low, close in upper 40% of range; OR bullish engulf of prior down body and >=1.20x previous volume; OR reclaim white/yellow/MA20 with wick through line and close in upper 40%',
    'BURST_K': 'ret >=.06 or nominal upper limit, positive body >=.65 of range, volume >=1.20x prior completed MA5',
    'BREAKOUT_K': 'first close above prior 15/20/25 observed-bar high in any fixed box with high/low <=1.28, previous close at/below same neckline, above both lines and >=1.20x prior MA5',
    'BURST_BREAKOUT': 'same-day BURST_K and BREAKOUT_K',
    'ACCUMULATION_WAVE': '5-day >=4 positive real bodies and normalized location at window onset <=.50 in prior 60-day range; mean vol5 vs prior disjoint 20-day mean 1.20–3.50x, >=2 nondecreasing volume transitions, no limit-up or >=6% bar, close above yellow',
    'SUPER_B1': '1–12 market sessions after latest key, bullish structure white>yellow with yellow nondecreasing from 3 observed bars ago, J<=13, volume <=.60x prior MA5, absolute body <=1.5% prior close and <=.35 of range; close direction unrestricted',
    'B1': '1–12 market sessions after latest key, J<38, volume <=.80x prior MA5, touch within 2% of white/yellow/key body midpoint and close no more than 2% below the tested support',
    'B2': 'B1 or SUPER_B1 1–5 market sessions earlier, positive ret>=.04, volume >=1.20x previous, prior J<55, upper wick<=.25 and close exceeds latest B1 high',
    'B3': 'white>yellow, white rises and white-yellow gap widens over 3 observed bars; 1–6 market sessions after BREAKOUT_K; volume <=.80x prior MA5, low touches MA5/white within 2%, close recovers and stays within 3% of the chosen support',
    'FAKE_BREAK': 'on immediately following market session of a positive BREAKOUT_K, negative real body and volume .70–.90x the breakout bar',
    'S1': '60-day range position >=.80, volume >=3.5x prior completed MA5 and equals 20-day max; either upper wick >=.35 with ret<=.02, or opens higher than last close and closes red-to-green (close<open)',
    'float_shares': 'no PIT float shares or turnover field in signed quote schema; turnover is nullable and unavailable',
    'amount20_pct': 'market-wide same-date midrank fraction over finite observed AMT20 within signed quote universe',
    'pos750': 'causal rank of current close in last 750 valid stock bars, average ties, full minimum 750',
}


def lag(values, n=1):
    result = np.full(len(values), np.nan)
    if n < len(values):
        result[n:] = values[:-n]
    return result


def div(a, b):
    return np.divide(a, b, out=np.full(len(a), np.nan), where=np.isfinite(b) & (b > 0))


def moving(values, n, op):
    return getattr(pd.Series(values, copy=False).rolling(n, min_periods=n), op)().to_numpy()


def ema(values, span):
    return pd.Series(values, copy=False).ewm(span=span, adjust=False, min_periods=1).mean().to_numpy()


def kdj(close, high, low):
    bottom, top = moving(low, 9, 'min'), moving(high, 9, 'max')
    rsv = 100 * div(close - bottom, top - bottom)
    rsv[(top == bottom) & np.isfinite(top)] = 50.
    k, d = np.full(len(close), np.nan), np.full(len(close), np.nan)
    if len(close) >= 9:
        k[8:] = pd.Series(np.r_[50., rsv[8:]]).ewm(alpha=1/3, adjust=False).mean().to_numpy()[1:]
        d[8:] = pd.Series(np.r_[50., k[8:]]).ewm(alpha=1/3, adjust=False).mean().to_numpy()[1:]
    return k, d, 3*k-2*d


def previous_anchor(mask, day):
    idx = np.arange(len(mask))
    anchors = np.maximum.accumulate(np.where(mask, idx, -1))
    previous = np.r_[-1, anchors[:-1]]
    gap = np.where(previous >= 0, day - day[np.maximum(previous, 0)], np.iinfo(np.int32).max)
    return previous, gap


def near_band(low, close, anchor, *, close_max=None):
    lower = low >= anchor * .98
    upper = low <= anchor * 1.02
    hold = close >= anchor * .98
    return lower & upper & hold & (True if close_max is None else close <= anchor * close_max)


@dataclass
class Tags:
    values: dict
    mask: np.ndarray
    known: np.ndarray


def asset(day, o, h, low, c, volume, amount, upper_limit):
    """Compute all indicators from ordered, valid observed rows of one asset."""
    previous = lag(c)
    ret = div(c, previous) - 1
    white = ema(ema(c, 10), 10)
    yellow = sum(moving(c, span, 'mean') for span in (14, 28, 57, 114)) / 4
    ma5, ma20 = moving(c, 5,'mean'), moving(c, 20,'mean')
    v5, amount20 = moving(volume, 5, 'mean'), moving(amount, 20, 'mean')
    vr, vp = div(volume, lag(v5)), div(volume, lag(volume))
    k, d, j = kdj(c, h, low)
    pos750 = pd.Series(c).rolling(750, min_periods=750).rank(method='average', pct=True).to_numpy()
    spread = h-low
    body, body_up = np.abs(c-o), c > o
    body_f = div(body, spread)
    upper = div(h-np.maximum(o,c), spread)
    lower = div(np.minimum(o,c)-low, spread)
    location = div(c-low, spread)
    for a in (body_f, upper, lower, location):
        a[spread == 0] = .0
    is_limit = upper_limit == 1
    moderate = (volume > lag(volume)) & (lag(volume) > lag(volume,2)) & (vr >= 1.2) & (vr <= 2.5)
    funding = (ret >= .02) & body_up & (upper <= .25) & (
        (vp >= 1.68) | ((volume == moving(volume, 5,'max')) & (div(volume,v5) >= 1.45)) | moderate)
    needle = (lower >= .55) & (body_f <= .30) & (low <= lag(moving(low,10,'min'))*1.01) & (location >= .60)
    engulf = body_up & (lag(c) < lag(o)) & (o <= lag(c)) & (c >= lag(o)) & (vp >= 1.20)
    reclaim = np.logical_or.reduce([(low < anchor) & (c >= anchor) & (location >= .60)
                                   for anchor in (white,yellow,ma20)])
    turn = needle | engulf | reclaim
    burst = ((ret >= .06) | is_limit) & body_up & (body_f >= .65) & (vr >= 1.20)
    neck = np.zeros(len(day), dtype=bool)
    for span in (15,20,25):
        top, bottom = lag(moving(h,span,'max')), lag(moving(low,span,'min'))
        neck |= (c > top) & (previous <= top) & (div(top,bottom) <= 1.28)
    breakout = body_up & neck & (c > white) & (c > yellow) & (vr >= 1.20)
    low60, high60 = moving(low,60,'min'), moving(h,60,'max')
    pos60 = div(c-low60, high60-low60)
    pile = div(v5, lag(moving(volume,20,'mean'),5))
    pos_transitions = moving((volume >= lag(volume)).astype(float), 4,'sum')
    accumulation = (moving(body_up.astype(float),5,'sum') >= 4) & (lag(pos60,4) <= .50) & (
        (pile >= 1.20) & (pile <= 3.50)) & (pos_transitions >= 2) & (
        moving((is_limit | (ret >= .06)).astype(float),5,'sum') == 0) & (c >= yellow)
    key, key_age = previous_anchor(funding | turn | burst | breakout, day)
    key_support = np.where(key >= 0, ((o+c)/2)[np.maximum(key,0)], np.nan)
    bull, bear = white > yellow, white < yellow
    diverging = bull & (white > lag(white,3)) & (white-yellow > lag(white-yellow,3))
    small = (div(body,previous) <= .015) & (body_f <= .35)
    super_b1 = (key_age <= 12) & bull & (yellow >= lag(yellow,3)) & (j <= 13) & (vr <= .60) & small
    b1 = (key_age <= 12) & (j < 38) & (vr <= .80) & np.logical_or.reduce([
        near_band(low,c,anchor) for anchor in (white,yellow,key_support)])
    entry, b_age = previous_anchor(b1 | super_b1, day)
    entry_high = np.where(entry >= 0, h[np.maximum(entry,0)], np.nan)
    b2 = (b_age <= 5) & (ret >= .04) & body_up & (vp >= 1.20) & (lag(j) < 55) & (upper <= .25) & (c > entry_high)
    _, break_age = previous_anchor(breakout, day)
    b3 = (break_age <= 6) & diverging & (vr <= .80) & (
        near_band(low,c,ma5,close_max=1.03) | near_band(low,c,white,close_max=1.03))
    fake = (break_age == 1) & (c < o) & (lag(c) > lag(o)) & (vp >= .70) & (vp <= .90)
    s1 = (pos60 >= .80) & (vr >= 3.50) & (volume == moving(volume,20,'max')) & (
        ((upper >= .35) & (ret <= .02)) | ((o > previous) & (c < o)))
    flags = (funding,turn,burst,breakout,burst & breakout,accumulation,super_b1,b1,b2,b3,fake,s1,bull,bear,diverging)
    support = (
        np.isfinite(ret) & (np.isfinite(vp) | np.isfinite(v5)),
        np.isfinite(yellow) & np.isfinite(lag(moving(low,10,'min'))),
        np.isfinite(vr) & np.isfinite(ret),
        np.isfinite(yellow) & np.isfinite(vr), np.isfinite(yellow) & np.isfinite(vr) & np.isfinite(ret),
        np.isfinite(lag(pos60,4)) & np.isfinite(pile) & np.isfinite(yellow),
        np.isfinite(lag(yellow,3)) & np.isfinite(j) & np.isfinite(vr),
        np.isfinite(yellow) & np.isfinite(j) & np.isfinite(vr),
        np.isfinite(yellow) & np.isfinite(lag(j)) & np.isfinite(vp),
        np.isfinite(lag(yellow,3)) & np.isfinite(vr), np.isfinite(lag(yellow)) & np.isfinite(vp),
        np.isfinite(pos60) & np.isfinite(vr), np.isfinite(yellow), np.isfinite(yellow), np.isfinite(lag(yellow,3)),
    )
    mask, known = np.zeros(len(c),np.uint16), np.zeros(len(c),np.uint16)
    for i,(flag, observable) in enumerate(zip(flags,support,strict=True)):
        mask[flag] |= 1<<i
        known[observable | flag] |= 1<<i
    values = dict(zip(FEATURES[:-1], (ret,white,yellow,ma5,ma20,vr,vp,amount20,k,d,j,pos750,body_f,upper,lower),strict=True))
    return Tags(values,mask,known)
