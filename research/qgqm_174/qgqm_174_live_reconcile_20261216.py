"""Fixed 20261216 read-only observation. No execution or network dependencies."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from q174_inputs import check, original_pool, snapshot, stages

PENDING = 'PENDING_1630_PANEL'


def ratio(a,b):
    return float(a/b) if b else None


def path_metrics(x):
    """Fractional, unannualized. Invalid prices never contribute a failure or a success."""
    op,hi,lo,pre,mark = (x[c].astype(float) for c in
        ['open_price','high_price','low_price','prev_close_price','last_price'])
    prices = pd.concat([op,hi,lo,pre,mark],axis=1)
    ok = (np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
          & hi.ge(op) & hi.ge(mark) & lo.le(op) & lo.le(mark))
    out = pd.DataFrame(dict(mfe_pre=hi/pre-1, mfe_open=hi/op-1, mae_open=lo/op-1,
                           ret_pre=mark/pre-1, gap=op/pre-1, ret_open=mark/op-1))
    out['space_odds'] = (hi-op)/(op-lo).where(lo.lt(op))
    return out.where(ok,axis=0)


def gap_test(t):
    core = t.tier.eq('一档')
    secondary = t.tier.eq('二档A')
    capped = t.plan.str.startswith('09:25平高开')
    gap = t.gap.round(12)
    return (gap.ge(0) & (~capped | gap.le(.035))).astype('boolean').where(
        (core|secondary) & gap.notna())


def defense(t, price1455=None, close=None):
    # Only evaluated against D-1 lines on a matched price basis.
    aligned = t.ret_pre.notna() & t.close.sub(t.prev_close_price).abs().lt(.0001)
    out = pd.DataFrame(index=t.index)
    for key,col in [('yellow','zge_yellow_line'),('white','zge_white_line')]:
        out['held_'+key] = t.low_price.ge(t[col]).astype('boolean').where(aligned & t[col].notna())
    for name,p in [('1455',price1455),('close',close)]:
        price = pd.Series(p,index=t.index,dtype=float)
        out['held_didi_'+name] = price.ge(t.didi_line_1455).astype('boolean').where(
            aligned & t.didi_line_1455.notna() & price.gt(0))
    out['gap_price_pass'] = gap_test(t)
    out['sim_open_mark'] = t.ret_open.where(t.tier.eq('一档') & out.gap_price_pass)
    return out


def threshold_table(t):
    valid = t.ret_pre.notna()
    core = valid & t.tier.eq('一档')
    risk = valid & t.tier.str.startswith('三档')
    out = []
    for level in (.05,.08,-.05):
        group = core if level>0 else risk
        ret = t.ret_pre.round(12)
        hit = valid & (ret.ge(level) if level>0 else ret.le(level))
        k, n, wins, caught = map(int,[group.sum(),valid.sum(),hit.sum(),(group & hit).sum()])
        out.append(dict(threshold=level,group='core' if level>0 else 'tier3',n=n,k=k,
                        events=wins,group_events=caught,share=ratio(caught,wins),
                        group_rate=ratio(caught,k),base_rate=ratio(wins,n),
                        lift=ratio(caught*n,k*wins),remaining_rate=ratio(wins-caught,n-k)))
    return pd.DataFrame(out)


def summarize(t):
    masks = {name:t.tier.eq(name) for name in t.tier.unique()}
    masks.update(全池=t.tier.notna(),三档合并=t.tier.str.startswith('三档'),
                 B1=t.B1.eq(1),breakout=t.breakout.eq(1),B2_B3=t.B2.eq(1)|t.B3.eq(1))
    for label,mask in masks.items():
        x = t[mask]
        row = dict(group=label,total=len(x),observed=x.ret_pre.count(),
                   space_odds=ratio(x.mfe_open.sum(),-x.mae_open.sum()))
        for k in ('mfe_pre','mfe_open','mae_open','ret_pre','sim_open_mark'):
            row[k] = x[k].mean()
        for k in ('held_yellow','held_white','gap_price_pass'):
            row[k+'_hits'] = x[k].sum()
            row[k+'_n'] = x[k].count()
        row['sim_n'] = x.sim_open_mark.count()
        yield row


def reconcile(pool, snap, win):
    x = pool.merge(snap,on='code6',how='left',validate='1:1')
    x = x.join(path_metrics(x))
    check(x.ret_pre.notna().any(),'no usable snapshot')
    x['status'] = np.select([x.close.isna(),x.open_price.isna(),x.ret_pre.isna(),
                             x.close.sub(x.prev_close_price).abs().gt(.0001)],
        ['D1_QUARANTINE','NO_CUMULATIVE_SNAPSHOT','INVALID_OHLC','BASE_MISMATCH_LINES_NA'],
        default='OBSERVED')
    x = x.join(defense(x))
    x['auction_0925'] = 'CANNOT_CONFIRM'
    x['eod'] = PENDING
    # A separate, gapped time series. Its first minute cannot replace auction open.
    x = x.merge(win.add_prefix('window_'),left_on='ts_code',right_on='window_ts_code',
                how='left',validate='1:1')
    x['path_group'] = np.select([x.B1.eq(1),x.breakout.eq(1),(x.B2.eq(1)|x.B3.eq(1))],
                                ['B1','breakout','B2_B3'],default='other')
    return x


def run(h,private,state,out):
    t,hashes = original_pool(h,private)
    snap,meta = snapshot(state,t)
    win,ws = stages(state,t)
    x = reconcile(t,snap,win)
    common = ['ts_code','name','tier','subtier','path_group','status','source_update_time',
              'close','prev_close_price','open_price','last_price']
    first = common+['B1','B2','B3','breakout','high_price','low_price','mfe_pre','mfe_open',
                    'mae_open','space_odds','ret_pre','eod','window_open_price','window_high_price',
                    'window_low_price','window_last_price']
    second = common+['plan','gap','auction_0925','gap_price_pass','zge_yellow_line','zge_white_line',
                     'didi_line_1455','held_yellow','held_white','held_didi_1455','held_didi_close',
                     'sim_open_mark','eod']
    output = {'SELECTION_334':x[first],'DEFENSE_334':x[second],
              'GROUPS':pd.DataFrame(summarize(x)),'OBSERVED_EVENTS':threshold_table(x)}
    out.mkdir(parents=True,exist_ok=True)
    for label,df in output.items():
        df.rename(columns={'close':'d1_close'}).to_csv(out/('QGQM_174_'+label+'.csv'),
            index=False,float_format='%.10g',encoding='utf-8-sig',lineterminator='\n')
    binding = dict(signal_date='20261215',target_date='20261216',baseline=hashes,snapshot=meta,
                   windows=ws,observed=int(x.ret_pre.count()),window_rows=len(win),
                   complete_334=False,terminal_status=PENDING,formal_recall_lift=None,
                   actual_confirmation=None,production_allowed=False,orders_sent=False,
                   RESEARCH_ONLY=True,FIT_ON_RETURNS=0)
    (out/'QGQM_174_INPUTS.json').write_text(json.dumps(binding,ensure_ascii=False,indent=2)+'\n')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ['h','private','state','out']:
        parser.add_argument('--'+arg,required=True,type=Path)
    run(**vars(parser.parse_args()))
