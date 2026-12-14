"""Frozen HK032 inference functions only. See feature_sources.json for exact source pins."""

from __future__ import annotations

import sys

import numpy as np

import pandas as pd

from scipy.stats import rankdata

from numpy.lib.stride_tricks import sliding_window_view

from types import SimpleNamespace as NS

px = patterns = sys.modules[__name__]

def load_oracle():
    return classify_pre_pattern, valid_trade_mask

def decode(raw):
    """Recognize the direct and float32-multiplied encodings of a nominal HKD mill.

    No near-mill snapping is used. Unmatched stored prices keep their shortest
    round-trip float32 decimal, including observed off-grid prices.
    """
    f=np.asarray(raw,dtype=np.float32)
    x=f.astype(np.float64)
    valid=np.isfinite(x)&(x>0)
    n=np.rint(np.where(valid,x,0.)*1000.)
    mill=n/1000.
    direct=valid&(mill.astype(np.float32)==f)
    product=valid&(n.astype(np.float32)*np.float32(.001)==f)
    special=valid&~(direct|product)
    out=np.where(direct|product,mill,x)
    if special.any():
        out[special]=f[special].astype(str).astype(float)
    return out,dict(finite_positive=int(valid.sum()),nominal_mill=int((direct|product).sum()),
                    float32_product_only=int((product&~direct).sum()),
                    off_grid_preserved=int(special.sum()))

def normalize_bars(bars):
    copy=bars.astype(np.float64)
    counts={}
    for i,key in enumerate(("open","high","low","close")):
        copy[i],counts[key]=decode(bars[i])
    return copy,counts

def arithmetic_tol(a,b):
    return np.spacing(np.maximum(np.abs(a), np.abs(b))) * 8

def ge(a,b):
    return np.greater_equal(a,b-arithmetic_tol(a,b))

def le(a,b):
    return np.less_equal(a,b+arithmetic_tol(a,b))

def giveback_gates(high,close,prev):
    span=high-prev
    known=span>0
    at_least10=le(close,high-.10*span)
    at_most35=ge(close,high-.35*span)
    return tuple(np.where(known,x,np.nan) for x in (~at_least10,at_least10&at_most35,~at_most35))

def valid_trade_mask(op, hi, lo, cl, tr, amt) -> np.ndarray:
    return (
        np.isfinite(op)
        & np.isfinite(hi)
        & np.isfinite(lo)
        & np.isfinite(cl)
        & np.isfinite(tr)
        & np.isfinite(amt)
        & (lo > 0)
        & (lo <= np.minimum(op, cl))
        & (hi >= np.maximum(op, cl))
        & (tr > 0)
        & (amt > 0)
    )

def classify_pre_pattern(
    v_pos: int,
    vo: np.ndarray,
    vh: np.ndarray,
    vl: np.ndarray,
    vc: np.ndarray,
    vret1: np.ndarray,
    vvr: np.ndarray,
    ret_5d: float,
    ret_20d: float,
    range_20d: float,
    dd_60d: float,
) -> str:
    """Classify T-1 pre-ignition pattern using strictly <= v_pos (T-1) valid bars."""
    c1 = vc[v_pos]
    o1 = vo[v_pos]
    h1 = vh[v_pos]
    l1 = vl[v_pos]
    ret1_t1 = vret1[v_pos]
    vr_t1 = vvr[v_pos]
    is_yang_t1 = (c1 > o1) and np.isfinite(ret1_t1) and (ret1_t1 > 0.0)

    std5_20_t1 = np.nan
    if v_pos >= 19:
        r5 = vret1[v_pos - 4 : v_pos + 1]
        r20 = vret1[v_pos - 19 : v_pos + 1]
        if np.isfinite(r5).all() and np.isfinite(r20).all():
            s20 = float(np.std(r20, ddof=0))
            std5_20_t1 = float(np.std(r5, ddof=0)) / max(s20, 1e-6)

    hh20_prior = float(np.max(vh[max(0, v_pos - 20) : v_pos])) if v_pos >= 10 else np.nan

    # 1. 深跌恐慌反包
    if (np.isfinite(dd_60d) and dd_60d <= -0.25) or (np.isfinite(ret_20d) and ret_20d <= -0.20):
        cond_rebound = (
            np.isfinite(ret1_t1)
            and ret1_t1 >= 0.03
            and is_yang_t1
            and (
                (np.isfinite(vr_t1) and vr_t1 >= 1.5)
                or (v_pos >= 1 and vc[v_pos - 1] < vo[v_pos - 1] and c1 >= vo[v_pos - 1])
            )
        )
        cond_deep_stop = (
            np.isfinite(dd_60d)
            and dd_60d <= -0.35
            and np.isfinite(ret_5d)
            and ret_5d <= -0.10
            and c1 >= o1
        )
        if cond_rebound or cond_deep_stop:
            return "深跌恐慌反包"

    # 2. 强庄试拉回踩
    if v_pos >= 6 and np.isfinite(vr_t1) and np.isfinite(ret1_t1) and vr_t1 < 1.2 and ret1_t1 <= 0.03:
        rng1 = max(h1 - l1, 1e-6)
        lower_wick_ratio = (min(o1, c1) - l1) / rng1
        for j in range(max(5, v_pos - 4), v_pos):
            vr_j = vvr[j]
            ret_j = vret1[j]
            hi_ret_j = vh[j] / vc[j - 1] - 1.0
            if np.isfinite(vr_j) and vr_j >= 2.0 and ((np.isfinite(ret_j) and ret_j >= 0.05) or hi_ret_j >= 0.08):
                if (l1 >= vl[j] * 0.98) or (lower_wick_ratio >= 0.35):
                    return "强庄试拉回踩"

    # 3. 放量首阳起爆
    if np.isfinite(vr_t1) and vr_t1 >= 1.8 and is_yang_t1 and np.isfinite(ret1_t1) and ret1_t1 >= 0.03:
        prior_slice = vret1[max(1, v_pos - 10) : v_pos]
        max_prior = float(np.nanmax(prior_slice)) if len(prior_slice) else 0.0
        if not np.isfinite(max_prior) or max_prior < 0.12:
            return "放量首阳起爆"

    # 4. 缩量压缩突破
    if np.isfinite(ret_5d) and abs(ret_5d) <= 0.08:
        cond_comp = (np.isfinite(range_20d) and range_20d <= 0.20) or (
            np.isfinite(std5_20_t1) and std5_20_t1 <= 0.60
        )
        cond_vol_or_break = (np.isfinite(vr_t1) and vr_t1 <= 1.2) or (
            np.isfinite(hh20_prior) and c1 >= 0.97 * hh20_prior and (not np.isfinite(vr_t1) or vr_t1 < 1.8)
        )
        if cond_comp and cond_vol_or_break:
            return "缩量压缩突破"

    # 5. 横盘无先兆
    return "横盘无先兆"

PATTERNS = ("放量首阳起爆", "缩量压缩突破", "强庄试拉回踩", "深跌恐慌反包")

def valid_sequence(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, amt: np.ndarray):
    n = len(c)
    i = np.arange(n)
    index = lambda k: np.maximum(i - k, 0)
    shift = lambda a, k, missing=np.nan: np.where(i >= k, a[index(k)], missing)
    v = amt / c
    cs = np.r_[0.0, np.cumsum(v)]
    prior = (cs[i] - cs[index(20)]) / np.maximum(i - index(20), 1)
    vr = np.where(i >= 5, v / np.maximum(prior, 1e-300), np.nan)
    ret = c / shift(c, 1) - 1
    ret5 = c / shift(c, 5) - 1
    ret20 = c / shift(c, 20) - 1
    hi60 = pd.Series(h).rolling(60, min_periods=20).max().to_numpy()
    hi250 = pd.Series(h).rolling(250, min_periods=60).max().to_numpy()
    high20 = pd.Series(h).rolling(20, min_periods=10).max().to_numpy()
    low20 = pd.Series(l).rolling(20, min_periods=10).min().to_numpy()
    range20 = (high20 - low20) / low20
    dd60 = c / hi60 - 1
    dd250 = c / hi250 - 1
    s5 = pd.Series(ret).rolling(5, min_periods=5).std(ddof=0).to_numpy()
    s20 = pd.Series(ret).rolling(20, min_periods=20).std(ddof=0).to_numpy()
    std = s5 / np.maximum(s20, 1e-6)
    prior_high = np.where(i >= 10, shift(pd.Series(h).rolling(20, min_periods=1).max().to_numpy(), 1), np.nan)
    bull = (c > o) & (ret > 0)
    cb = np.zeros(n, dtype=np.uint8)
    prev_bear = shift(c, 1) < shift(o, 1)
    deep = ((dd60 <= -0.25) | (ret20 <= -0.20)) & (
        ((ret >= 0.03) & bull & ((vr >= 1.5) | (prev_bear & (c >= shift(o, 1)))))
        | ((dd60 <= -0.35) & (ret5 <= -0.10) & (c >= o))
    )
    cb[deep] = 4
    wick = (np.minimum(o, c) - l) / np.maximum(h - l, 1e-6)
    clv = (c - l) / np.maximum(h - l, 1e-6)
    shake = np.zeros(n, bool)
    trial = (i >= 5) & (vr >= 2) & ((ret >= 0.05) | (h / shift(c, 1) - 1 >= 0.08))
    for j in range(1, 5):
        shake |= shift(trial, j, False) & ((l >= shift(l, j) * 0.98) | (wick >= 0.35))
    shake &= (i >= 6) & (vr < 1.2) & (ret <= 0.03)
    cb[(cb == 0) & shake] = 3
    pr = shift(pd.Series(ret).rolling(10, min_periods=1).max().to_numpy(), 1)
    first = (vr >= 1.8) & bull & (ret >= 0.03) & (~np.isfinite(pr) | (pr < 0.12))
    cb[(cb == 0) & first] = 1
    comp = ((range20 <= 0.20) | (std <= 0.60)) & (np.abs(ret5) <= 0.08)
    breakout = (vr <= 1.2) | ((c >= 0.97 * prior_high) & (~np.isfinite(vr) | (vr < 1.8)))
    cb[(cb == 0) & comp & breakout] = 2
    return cb, (ret, vr, ret5, ret20, range20, dd60), (vr, range20, std, dd60, dd250, wick, clv)

def edge_witness(cube, valid):
    """Vectorized archived two centered moments over 20 market-session pairs."""
    n, assets = valid.shape
    result = np.full((n, assets), np.nan, dtype=np.float32)
    if n < 21:
        return result
    w = 20
    noisy = np.errstate(divide="ignore", invalid="ignore")
    with noisy:
        for left in range(0, assets, 32):
            sl = slice(left, left + 32)
            p = valid[:, sl]
            op, hi, lo, cl = np.log(np.where(p[None], cube[:4, :, sl], 1))
            mid = (hi + lo) / 2
            pair = p[1:] & p[:-1]
            active = pair & ((hi[1:] != lo[1:]) | (lo[1:] != cl[:-1]))
            window = lambda arr: sliding_window_view(arr, w, axis=0).astype(float)
            a = window(active)
            paired = window(pair).astype(bool)
            count = paired.sum(axis=-1)
            pt = a.sum(axis=-1) / count
            po = window(active * ((op[1:] != hi[1:]).astype(float) + (op[1:] != lo[1:]))).sum(axis=-1) / count
            pc = window(active * ((cl[:-1] != hi[:-1]).astype(float) + (cl[:-1] != lo[:-1]))).sum(axis=-1) / count
            r1, r2 = window(mid[1:] - op[1:]), window(op[1:] - mid[:-1])
            r3, r4, r5 = window(mid[1:] - cl[:-1]), window(cl[:-1] - mid[:-1]), window(op[1:] - cl[:-1])
            avg = lambda x: np.where(paired, x, 0).sum(axis=-1) / count
            for v in (r1, r3, r5):
                v -= (avg(v) / pt)[..., None] * a
            x1 = -4 * (r1 * r2 / po[..., None] + r3 * r4 / pc[..., None])
            x2 = -4 * (r1 * r5 / po[..., None] + r4 * r5 / pc[..., None])
            m1, m2 = avg(x1), avg(x2)
            v1, v2 = avg((x1 - m1[..., None])**2), avg((x2 - m2[..., None])**2)
            sq = np.where(v1 + v2 > 0, (v2 * m1 + v1 * m2) / (v1 + v2), (m1 + m2) / 2)
            ok = (a.sum(axis=-1) >= 10) & (po > 0) & (pc > 0)
            result[w:, sl] = np.where(ok, np.sqrt(np.abs(sq)), np.nan)
    return result

def tape_genes(cube, valid):
    """Rolling archived FIP / staircase amount pattern and EDGE-adjusted left tail."""
    _, _, _, close, _, amount = cube
    returns = np.full_like(close, np.nan, dtype=np.float32)
    np.divide(close[1:], close[:-1], out=returns[1:], where=valid[1:] & valid[:-1])
    returns[1:] -= 1
    tail = pd.DataFrame(returns).rolling(60, min_periods=40).quantile(.1).to_numpy(dtype=np.float32)
    edge = edge_witness(cube, valid)
    fip = np.full_like(close, np.nan)
    pattern = np.full_like(close, np.nan)
    if len(close) < 20:
        return tail - edge, edge, fip, pattern
    index = np.arange(10, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        for i in range(0, close.shape[1], 32):
            sl = slice(i, i + 32)
            r = sliding_window_view(returns[:, sl], 20, axis=0)
            ok = np.isfinite(r)
            count = ok.sum(axis=-1)
            safe = np.where(ok, r, 0).astype(float)
            t = np.prod(1 + safe, axis=-1) - 1
            sign = np.sign(t)
            up = (safe > 1e-6).sum(axis=-1)
            down = (safe < -1e-6).sum(axis=-1)
            strength = -sign * (down - up) / (up + down + 1e-12)
            concentration = np.maximum(safe * sign[..., None], 0).max(axis=-1) / (np.abs(safe).sum(axis=-1) + 1e-12)
            mean = safe.sum(axis=-1) / count
            variance = np.where(ok, (safe - mean[..., None])**2, 0).sum(axis=-1) / (count - 1)
            score = np.clip(t / (np.sqrt(variance * count) + 1e-4), -2, 2) * strength * (1 - concentration)
            fip[19:, sl] = np.where(count >= 12, score, np.nan)
            amt = np.where(valid[:, sl], amount[:, sl], np.nan)
            a = sliding_window_view(amt, 20, axis=0)
            se = a[..., -10:]
            has = np.isfinite(se)
            size = has.sum(axis=-1)
            prop = se / np.nansum(se, axis=-1)[..., None]
            entropy = -np.nansum(prop * np.log(prop), axis=-1) / np.log(size)
            arr = rankdata(np.where(has, se, np.inf), axis=-1, method="average")
            x = np.where(has, index, np.nan)
            y = np.where(has, arr, np.nan)
            x = np.where(has, x - np.nansum(x, axis=-1)[..., None] / size[..., None], 0)
            y = np.where(has, y - np.nansum(y, axis=-1)[..., None] / size[..., None], 0)
            denom = np.sqrt((x*x).sum(axis=-1) * (y*y).sum(axis=-1))
            trend = np.divide((x*y).sum(axis=-1), denom, out=np.zeros_like(denom), where=denom > 0)
            from warnings import catch_warnings, simplefilter
            with catch_warnings():
                simplefilter("ignore", RuntimeWarning)
                lift = np.clip(np.log((np.nanmedian(a[..., -5:], axis=-1) + 1) /
                                      (np.nanmedian(a[..., :-5], axis=-1) + 1)), -1.5, 1.5)
                peak = np.nanmax(prop, axis=-1)
            score = lift * entropy + .5 * trend - 2 * (peak - 1 / size)
            qualified = (size >= 7) & (np.isfinite(a[..., :-5]).sum(axis=-1) >= 8)
            qualified &= np.isfinite(a[..., -5:]).sum(axis=-1) >= 3
            pattern[19:, sl] = np.where(qualified, score, np.nan)
    return tail - edge, edge, fip, pattern

TICK_UPPER = np.array([.25, .50, 10., 20., 100., 200., 500., 1000., 2000., 5000., 9995.])

TICK_SIZE = np.array([.001, .005, .01, .02, .05, .10, .20, .50, 1., 2., 5.])

RULES = {
    "log_amount": ("liquidity", "ln(T amount HKD)", "amount"),
    "amt_ratio5": ("liquidity", "T amount / mean prior 5 valid quote amounts", "amount"),
    "amt_ratio20": ("liquidity", "T amount / mean prior 20 valid quote amounts", "amount"),
    "tick_bp": ("liquidity", "pinned upward tick ladder / T close * 10000", "close"),
    "log_price": ("liquidity", "ln(T close HKD)", "close"),
    "amt_slope20": ("liquidity", "OLS slope ln(amount) on quote positions 0..19", "amount"),
    "staircase_entropy": ("liquidity", "normalized Shannon entropy of amount shares over latest 20 valid quotes", "amount"),
    "dd60": ("elasticity", "close / highest high of last 60 valid quotes - 1", "high|close"),
    "dd250": ("elasticity", "close / highest high of last 250 valid quotes - 1", "high|close"),
    "range20": ("elasticity", "max(high)/min(low) - 1 over last 20 valid quotes", "high|low"),
    "std5_std20": ("elasticity", "ratio of 5 to 20 population std of close returns; zero denom missing", "close"),
    **{f"ret{k}": ("elasticity", f"close / close {k} valid quotes earlier - 1", "close") for k in (1,3,5,20)},
    "hi15_count180": ("elasticity", "count high/previous exchange session close >= 1.15 over trailing 180 exchange sessions, min 90 observed adjacent-quote pairs", "high|close"),
    "hi20_count180_cal": ("event_memory", "confirmed high/previous adjacent valid exchange close >=1.20 in [T-180 calendar days,T); NaN if beginning left truncated", "date|high|prior_close|validity"),
    "days_since_hi20": ("event_memory", "calendar days since last confirmed >=20% event strictly before T anywhere in archive prefix; NaN if none observed", "date|high|prior_close|validity"),
    "memory180_left_truncated": ("event_memory", "first valid archived date later than T minus 180 days", "date|validity"),
    "giveback_fraction": ("shape", "(T high-T close)/(T high-previous valid close), positive denominator only", "high|close|prior_close"),
    "giveback_lt10": ("shape", "valid giveback <10%", "high|close|prior_close"),
    "giveback_10_35": ("shape", "valid giveback 10%–35% inclusive", "high|close|prior_close"),
    "giveback_gt35": ("shape", "valid giveback >35%", "high|close|prior_close"),
    "quote_age": ("age", "exchange sessions since first valid archived quote inclusive; first archive day censored", "date|OHLC|amount"),
    **{f"age{lo}_{hi}": ("age", f"observable quote age between {lo} and {hi} exchange sessions inclusive", "date|OHLC|amount") for lo,hi in ((1,5),(61,90),(121,180))},
    "clv": ("shape", "(close-low)/(high-low)", "OHLC"),
    "upper_wick": ("shape", "(high-max(open,close))/(high-low)", "OHLC"),
    "lower_wick": ("shape", "(min(open,close)-low)/(high-low)", "OHLC"),
    "intraday_fade": ("shape", "(high-close)/high", "high|close"),
    "ardia_edge": ("microstructure", "HK025 centered 20-session two-moment EDGE with >=10 active adjacent pairs", "OHLC"),
    "fip": ("microstructure", "HK025 latest 20 market sessions FIP with >=12 adjacent returns", "close"),
    "deep_fade_rebound": ("shape", "HK029 valid-sequence case code 4 with pinned priority", "OHLC|amount"),
    "first_positive_volume": ("shape", "HK029 valid-sequence case code 1 with pinned priority", "OHLC|amount"),
    "probe_pullback": ("shape", "HK029 valid-sequence case code 3 with pinned priority", "OHLC|amount"),
    "market_breadth": ("market", "share of broad valid close>=1 HKD proxy above own MA20 with min 15 closes", "close|validity|date"),
    "market_index_ma60": ("market", "broad equal-weight adjacent-return index / own MA60 - 1", "close|validity|date"),
    "breadth_x_ret5": ("market", "ret5 times (market breadth - .4)", "close|validity|date"),
    "trend_gated_ret5_signed_square": ("market", "sign(ret5) * ret5^2 times sign(index/MA60-1); raw climate is diagnostic only", "close|validity|date"),
    "ice_x_giveback": ("market", "observed giveback fraction times breadth <.30 flag", "close|high|validity|date"),
    "strong_x_clv": ("market", "observed CLV times breadth >.50 flag", "close|high|low|validity|date"),
}

RAW = tuple(RULES)

def deny_from_notices(days,codes,notices,cap):
    result=np.zeros((len(days),len(codes)),bool)
    lookup={str(v):k for k,v in enumerate(codes)}
    for rec in notices:
        raw=str(rec["announcement_date"]).replace("-","")
        date=f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
        code="HK."+str(rec.get("stock_code",rec.get("code"))).split(".")[-1].zfill(5)
        if date>cap or code not in lookup:
            continue
        expiry=(pd.Timestamp(date)+pd.Timedelta(days=365)).date().isoformat()
        result[(days>date)&(days<expiry),lookup[code]]=True
    return result

def tick(px, old, side="right"):
    px = np.asarray(px, dtype=float)
    band = np.searchsorted(old.TICK_UPPER, np.round(px, 8), side=side)
    return old.TICK_SIZE[np.minimum(band, len(old.TICK_SIZE) - 1)]

def normalize(raw, starts):
    x = np.full((len(raw), len(RAW) * 2), np.nan, dtype=np.float32)
    for lo, hi in zip(starts[:-1], starts[1:]):
        if hi <= lo:
            continue
        f = pd.DataFrame(raw[lo:hi])
        x[lo:hi, :len(RAW)] = f.rank(pct=True, method="average").to_numpy()
        # Represent observed ties/zero variance as zero, missing remains missing.
        mean = f.mean()
        std = f.std(ddof=0)
        x[lo:hi, len(RAW):] = ((f - mean) / std.where(std > 1e-12, 1.0)).to_numpy()
    return x

def pool_masks(p, q):
    close, amount = q.close_t, q.amount
    bp=tick(close,p.old)/close*1e4
    return np.column_stack((amount>=1e7,(amount>=1e7)&px.le(bp,40.),np.ones(len(close),bool)))

def roll(values, n, op, minimum=None):
    return getattr(pd.Series(values).rolling(n, min_periods=n if minimum is None else minimum), op)().to_numpy()

def event_memory(days, first, idx, verified_event):
    """Use exclusive current-day event memory on a calendar, not a session count."""
    date_numbers=np.asarray(days,dtype="datetime64[D]").astype(np.int64)
    hit_dates=date_numbers[np.flatnonzero(verified_event)]
    today=date_numbers[idx]
    left=np.searchsorted(hit_dates,today-180,side="left")
    right=np.searchsorted(hit_dates,today,side="left")
    count=(right-left).astype(float)
    trunc=date_numbers[first]>today-180
    count[trunc]=np.nan
    age=np.full(len(idx),np.nan)
    has=right>0
    age[has]=today[has]-hit_dates[right[has]-1]
    assert np.all(age[has]>0)
    return count,age,trunc

def market_climate(p):
    close=p.bars[3].astype(float)
    broad=p.valid & (close>=1)
    history=pd.DataFrame(np.where(p.valid,close,np.nan))
    ma20=history.rolling(20,min_periods=15).mean().to_numpy()
    observable=broad&np.isfinite(ma20)
    counts=observable.sum(axis=1)
    breadth=np.divide(np.sum(observable&(close>ma20),axis=1),counts,
                      out=np.full(len(close),np.nan),where=counts>0)
    adjacent=broad[1:]&p.valid[:-1]
    ret=np.divide(close[1:],close[:-1],out=np.full_like(close[1:],np.nan),where=adjacent)-1
    n=adjacent.sum(axis=1)
    day_ret=np.divide(np.nansum(ret,axis=1),n,out=np.full(len(n),np.nan),where=n>0)
    index=np.r_[1.,np.cumprod(np.where(np.isfinite(day_ret),1+day_ret,1.))]
    ma60=roll(index,60,"mean")
    trend=index/ma60-1
    regime=np.select([~np.isfinite(breadth),breadth<.30,breadth>.50],
                     ["UNKNOWN","ICE","STRONG"],default="NEUTRAL")
    return NS(breadth=breadth,ma20_names=counts,index=index,ma60=ma60,trend=trend,
              regime=regime,broad_names=broad.sum(axis=1),return_names=np.r_[0,n],
              equal_weight_ret=np.r_[np.nan,day_ret])

def asset_features(p, k, ids, target_ix, edge, fip, oracle):
    o, h, l, c, _, a = p.bars[:, ids, k].astype(float)
    idx = np.searchsorted(ids, target_ix)
    assert (ids[idx] == target_ix).all()
    sc = pd.Series(c)
    sa = pd.Series(a)
    ret1 = sc.pct_change().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        std = roll(ret1, 5, "std") * np.sqrt(4/5) / (roll(ret1, 20, "std") * np.sqrt(19/20))
    cb, old, _ = patterns.valid_sequence(o, h, l, c, a)
    sampled = np.unique(np.r_[np.arange(min(3,len(c))), np.arange(k % 17, len(c), 211), len(c)-1])
    for j in sampled:
        got = oracle(j, o, h, l, c, old[0], old[1], old[2][j], old[3][j], old[4][j], old[5][j])
        expected = patterns.PATTERNS.index(got) + 1 if got in patterns.PATTERNS else 0
        assert cb[j] == expected, (k, j, cb[j], got)
    slope = np.full(len(c), np.nan)
    entropy = slope.copy()
    if len(c) >= 20:
        w = sliding_window_view(a, 20)
        xc = np.arange(20) - 9.5
        slope[19:] = np.sum(np.log(w) * xc, axis=1) / (xc @ xc)
        share = w / w.sum(axis=1, keepdims=True)
        entropy[19:] = -(share * np.log(share)).sum(axis=1) / np.log(20)
    age = target_ix - ids[0] + np.ones(len(idx))
    if ids[0] == 0:
        age[:] = np.nan
    pair = p.valid[1:, k] & p.valid[:-1, k]
    surge = np.full(len(p.days), np.nan)
    surge[1:] = np.divide(
        p.bars[1, 1:, k].astype(float), p.bars[3, :-1, k],
        out=np.full(len(pair), np.nan), where=pair,
    )
    count180,since20,left=event_memory(p.days,ids[0],target_ix,np.isfinite(surge)&px.ge(surge,1.20))
    close_prev=sc.shift().to_numpy()
    giveback=np.divide(h-c,h-close_prev,out=np.full(len(c),np.nan),where=(h-close_prev)>0)
    giveback=giveback[idx]
    hspan = np.where(h > l, h-l, np.nan)
    vals = {
        "log_amount": np.log(a)[idx],
        "amt_ratio5": a[idx] / sa.shift(1).rolling(5).mean().to_numpy()[idx],
        "amt_ratio20": a[idx] / sa.shift(1).rolling(20).mean().to_numpy()[idx],
        "tick_bp": tick(c[idx], p.old) / c[idx] * 1e4,
        "log_price": np.log(c)[idx],
        "amt_slope20": slope[idx],
        "staircase_entropy": entropy[idx],
        "dd60": (c / roll(h, 60, "max", 20) - 1)[idx],
        "dd250": (c / roll(h, 250, "max", 60) - 1)[idx],
        "range20": (roll(h, 20, "max", 10) / roll(l, 20, "min", 10) - 1)[idx],
        "std5_std20": std[idx],
        **{f"ret{k}": sc.pct_change(k).to_numpy()[idx] for k in (1,3,5,20)},
        "hi15_count180": roll(np.where(np.isfinite(surge), px.ge(surge,1.15).astype(float),np.nan),180,"sum",90)[target_ix],
        "hi20_count180_cal":count180,
        "days_since_hi20":since20,
        "memory180_left_truncated":left,
        "giveback_fraction":giveback,
        **dict(zip(("giveback_lt10","giveback_10_35","giveback_gt35"),px.giveback_gates(h[idx],c[idx],close_prev[idx]))),
        "quote_age": age,
        **{f"age{lo}_{hi}": np.where(np.isfinite(age), (age >= lo) & (age <= hi), np.nan) for lo,hi in ((1,5),(61,90),(121,180))},
        "clv": ((c - l) / hspan)[idx],
        "upper_wick": ((h - np.maximum(o,c)) / hspan)[idx],
        "lower_wick": ((np.minimum(o,c) - l) / hspan)[idx],
        "intraday_fade": ((h-c) / h)[idx],
        "ardia_edge": edge[target_ix,k],
        "fip": fip[target_ix,k],
        "deep_fade_rebound": np.where(idx >= 20, cb[idx] == 4, np.nan),
        "first_positive_volume": np.where(idx >= 5, cb[idx] == 1, np.nan),
        "probe_pullback": np.where(idx >= 6, cb[idx] == 3, np.nan),
    }
    return vals, len(sampled)

def build(p, mod, exact_date_codes=None):
    sig = p.service
    close = p.bars[3,sig].astype(float)
    # Empirical HK proxy is not historical Stock Connect membership.
    base = p.valid[sig] & ~p.deny[sig] & (close >= 1) & (p.bars[5, sig] >= 3e6)
    if exact_date_codes is not None:
        base[-1] &= np.isin(p.codes, sorted(exact_date_codes))
    ds, cs = (v.astype(np.int32) for v in np.where(base))
    ix = sig[ds]
    climate=market_climate(p)
    _, edge, fip, _ = mod.tape_genes(p.bars, p.valid)
    oracle, vfn = patterns.load_oracle()
    assert np.array_equal(p.valid, vfn(*p.bars)), "valid quote oracle mismatch"
    raw = np.full((len(ds), len(RAW)), np.nan, dtype=np.float32)
    checks = 0
    order = np.argsort(cs,kind="stable")
    stops = np.searchsorted(cs[order], np.arange(len(p.codes)+1))
    for k in range(len(p.codes)):
        target = order[stops[k]:stops[k+1]]
        if not len(target):
            continue
        ids = np.flatnonzero(p.valid[:,k])
        vals, n = asset_features(p,k,ids,ix[target],edge,fip,oracle)
        checks += n
        rows=ix[target]
        breadth=climate.breadth[rows]
        trend=climate.trend[rows]
        ice=climate.regime[rows]=="ICE"
        strong=climate.regime[rows]=="STRONG"
        vals["market_breadth"]=breadth
        vals["market_index_ma60"]=trend
        vals["breadth_x_ret5"]=(breadth-.4)*vals["ret5"]
        vals["trend_gated_ret5_signed_square"]=np.sign(trend)*np.sign(vals["ret5"])*vals["ret5"]**2
        vals["ice_x_giveback"]=np.where(np.isfinite(breadth),ice*vals["giveback_fraction"],np.nan)
        vals["strong_x_clv"]=np.where(np.isfinite(breadth),strong*vals["clv"],np.nan)
        raw[target] = np.column_stack([vals[k] for k in RAW])
    raw[~np.isfinite(raw)] = np.nan
    starts = np.searchsorted(ds,np.arange(len(sig)+1))
    q = NS(raw=raw,x=normalize(raw,starts),ds=ds,cs=cs,starts=starts,close_t=close[ds,cs],
           amount=p.bars[5,ix,cs], climate=climate, oracle_checks=checks)
    q.pools = pool_masks(p,q)
    return q
