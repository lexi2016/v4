"""Pure research operators. No data discovery, cache, model fitting or network.
Inputs are date-ordered per symbol. Signals are evaluated at the close only.
"""
from pathlib import Path
import hashlib
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

DEV_COLUMNS = 'trade_date code open high low close amount volume adjusted_pre_close_proxy proxy_gain denominator_status rankable'.split()
PRICE_COLUMNS = 'ts_code date raw_open raw_high raw_low raw_close volume amount ref_prev_close is_halt LIM board'.split()
PIT_COLUMNS = 'ts_code trade_date pit_circ_mv pit_turnover_rate pit_cert_status certification_scope strict_source_pit_status'.split()


def pinned_table(path, digest, columns):
    path = Path(path)
    if path.is_symlink() or columns not in (DEV_COLUMNS, PRICE_COLUMNS, PIT_COLUMNS):
        raise ValueError('Unapproved projection')
    with path.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
            raise ValueError('Input SHA mismatch')
        f.seek(0)
        with pq.ParquetFile(f) as pf:
            names = pf.schema.names
            if any(names.count(k) != 1 for k in columns):
                raise ValueError('Missing or ambiguous field')
            return pf.read(columns=columns, use_threads=False).to_pandas(ignore_metadata=True)


def check_units(frame, lot_size=1, raw=''):
    """Volume in declared shares or lots, amount in yuan. One tick rounding tolerance."""
    if lot_size not in (1, 100) or not frame.columns.is_unique:
        raise ValueError('Invalid schema or volume unit')
    v = frame['volume'].to_numpy(float) * lot_size
    a = frame['amount'].to_numpy(float)
    o = frame[raw+'open'].to_numpy(float)
    h = frame[raw+'high'].to_numpy(float)
    l = frame[raw+'low'].to_numpy(float)
    c = frame[raw+'close'].to_numpy(float)
    ok = np.isfinite(v+a+o+h+l+c) & (v>0) & (a>0) & (l>0)
    ok &= (l <= np.minimum(o,c)+1e-5) & (h >= np.maximum(o,c)-1e-5)
    ok &= (a >= v*(l-.010001)) & (a <= v*(h+.010001))
    if not ok.all():
        raise ValueError(f'Invalid OHLC or yuan/share unit mismatch at {np.flatnonzero(~ok)[:3]}')
    return v


def causal_prices(frame, lot_size=1):
    """One live symbol, raw gates immutable. Fail closed for unknown bridges."""
    f = frame.copy().reset_index(drop=True)
    if f.empty or f.ts_code.nunique(dropna=False)!=1 or f.date.duplicated().any() or not f.date.is_monotonic_increasing:
        raise ValueError('Expected one ordered, unique symbol')
    f['raw_volume'] = check_units(f, lot_size, 'raw_')
    ref = f.ref_prev_close.to_numpy(float)
    if not (np.isfinite(ref[1:]) & (ref[1:]>0)).all():
        raise ValueError('Missing prior reference: isolate and restart segment')
    prev = f.raw_close.to_numpy(float)[:-1]
    ratio = prev/ref[1:]
    scale = np.cumprod(np.r_[1.,ratio])
    if not (np.isfinite(scale) & (scale>0)).all():
        raise ValueError('Invalid price chain')
    f['factor'] = scale
    for k in ('open','high','low','close'):
        f[k] = f['raw_'+k]*scale
    f['volume'] = f.raw_volume/scale
    return f


def load_dev(path, digest, codes):
    df = pinned_table(path,digest,DEV_COLUMNS)
    if (set(df.code)!=set(codes) or df.duplicated(['code','trade_date']).any()
            or not df.trade_date.between('2010-01-01','2016-12-30').all()):
        raise ValueError('Cohort or date violation')
    df = df.sort_values(['code','trade_date']).reset_index(drop=True)
    check_units(df)
    return df


def dev_symbol(g):
    f = g.rename(columns={'code':'ts_code','trade_date':'date','adjusted_pre_close_proxy':'ref_prev_close',
                          **{k:'raw_'+k for k in ('open','high','low','close')}}).reset_index(drop=True)
    good = f.rankable & f.denominator_status.eq('RANKABLE')
    if not good.iloc[1:].all() or not np.allclose(f.raw_close[good]/f.ref_prev_close[good]-1,
                                                f.proxy_gain[good],rtol=0,atol=1e-8):
        raise ValueError('Reference mismatch or unbridged segment')
    return causal_prices(f)


def lag(a):
    return np.r_[np.nan,a[:-1]]


def P1_DUAL_CLOCK_HYSTERESIS(old, p, veto):
    """One-sided damage clock, two-close recovery clock. 0/1 positive, 2/3 defensive."""
    c,w,y = p['ca'],p['wl'],p['yl']
    pw,py,pc = lag(w),lag(y),lag(c)
    scale = lag(p['atr20'])
    bear = (y<py)&(w<y)&(c<y)
    below = (c<w)&(c<y)
    firm = (c>w)&(w>pw)&(y>=py)&(c>=y)
    push = (c>pc)&(p['vr20']>=1)
    out = np.full(len(c),-1,dtype=int)
    state,proposal,streak,held,damage = 3,-1,0,0,0.
    for i,raw in enumerate(old):
        if raw not in (0,1,2,3) or not np.isfinite(y[i]+scale[i]) or scale[i]<=0:
            state,proposal,streak,held,damage = 3,-1,0,0,0.
            continue
        damage = max(0.,damage+(pc[i]-c[i])/scale[i]-.5)
        shock = damage>=1 and c[i]<w[i]
        panic = veto[i] or bear[i] or shock or (below[i] and w[i]<pw[i])
        if panic:
            state,held,streak,proposal = 3,0,0,-1
        elif below[i] or (state<2 and raw>=2 and c[i]<w[i]):
            state,held,streak,proposal = (3 if raw==3 else 2),0,0,-1
        elif state>=2 and raw<2:
            held = held+1 if firm[i] else 0
            if held>=2 and (push[i] or push[i-1]):
                state,held,damage = int(raw),0,0.
            proposal,streak = -1,0
        else:
            held = 0
            streak = streak+1 if proposal==raw else 1
            proposal = raw
            if streak>=2:
                state = int(raw)
        out[i] = state
    return out


def s1_signals(p, e):
    """Daily flags, independent of inventory. Runner latch belongs to the ledger."""
    c,w,y = p['ca'],p['wl'],p['yl']
    support = (c>=p['prev_l']) & (c>=w)
    stairs = e['didi'] | e['s3_stair']
    damage = stairs | e['wl_dead_cross_yl'] | (c<w) | ((w<lag(w))&(y<lag(y)))
    damage |= (e['s1_akill']|e['s1_windmill']|e['s1_big_yin']) & ~support
    safe = (e['fangmaifei_score']>=4) & (w>y) & (w>=lag(w)) & support & ~damage
    return safe, damage


def run_swing(sleeves, calendar, policy='RUNNER', fee_bps=30):
    from qgqm_stage_b_portfolio_ledger_v2_3 import PortfolioConfig, run_closed_swing_ledger
    return run_closed_swing_ledger(sleeves,calendar,PortfolioConfig(
        s1_policy=policy, one_way_fee_bps=fee_bps, max_half_trims_per_position=1))
