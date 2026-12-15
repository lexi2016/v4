"""C1 similarity follow-up. Only signal-day and earlier evidence enters ranking."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

KEY = ['signal_date', 'ts_code']
STAGES = ['收复区','主升强','主升回踩','黄线下','资料待核']
GATES = ['valid','has_key','support','no_s1','pulled','shrunk','above_y']
REASONS = ['窗口或指标待核','前15日无关键阳线','收盘破关键低','关键日起有S1',
           '未从峰值回踩','回踩量未收缩','黄线下']


def inspect(r, series, calendar):
    end = calendar.index(r.signal_date)
    days = calendar[end-34:end+1]
    x = series.loc[series.day.between(days[0],r.signal_date)].reset_index(drop=True)
    why = ''
    if x.day.tolist()!=days or not (x[['o','h','l','c','v','prev']] > 0).all().all():
        why = '缺日或无效量价'
    elif x.breaks.iloc[1:].any():
        why = '复权衔接'
    elif not all(np.isfinite(v) and v>0 for v in [r.W,r.Y,r.vr5,r.vr20]):
        why = '线或量比缺失'
    elif not np.allclose([x.c.iat[-1],x.vr5.iat[-1],x.vr.iat[-1]],
                         [r.close,r.vr5,r.vr20], rtol=1e-5):
        why = '面板与日包不符'
    f = dict.fromkeys(GATES,False)
    f.update(data_note=why,stage=STAGES[-1],priority=4,vr_first=False,
             key_day='',days_from_key=np.nan,key_gain=np.nan,key_vr20=np.nan,
             key_low=np.nan,wick_below=None,post_ratio=np.nan,today_ratio=np.nan)
    if why:
        return f
    stage = 3 if r.close<r.Y else (0 if r.W<=r.Y else (1 if r.close>=r.W else 2))
    f.update(valid=True,above_y=stage<3,stage=STAGES[stage],priority=stage,vr_first=r.vr5<=.85)
    keys = x.iloc[-16:-1]
    keys = keys[keys.key]
    if keys.empty:
        return f
    k = keys.iloc[-1]
    after = x.iloc[k.name+1:]
    inc = x.iloc[k.name:]
    f.update(has_key=True,key_day=k.day,days_from_key=len(after),key_gain=k.ret,
             key_vr20=k.vr,key_low=k.l,wick_below=after.l.min()<k.l,
             support=after.c.min()>=k.l,no_s1=not inc.s1.any(),pulled=r.close<inc.c.max(),
             shrunk=after.v.mean()<k.v and after.v.iat[-1]<k.v,
             post_ratio=after.v.mean()/k.v,today_ratio=after.v.iat[-1]/k.v)
    return f


def rank(x):
    x = x.copy()
    assert not x.duplicated(KEY).any()
    x['eligible'] = x[GATES].all(axis=1)
    x['first_block'] = np.select([~x[k] for k in GATES], REASONS,default='合格')
    cols = ['vr_first','priority','vr5','post_ratio','corr_p','ts_code']
    seq = x[x.eligible].sort_values(cols, ascending=[False,True,True,True,False,True])
    x['slot'] = seq.groupby('signal_date').cumcount()+1
    x['chosen'] = x.slot.le(10)
    x.loc[x.eligible & ~x.chosen,'first_block'] = '超出10名'
    base = x.sort_values(['corr_p','corr_v','ts_code'],ascending=[False,False,True])
    x['corr_rank'] = base.groupby('signal_date').cumcount()+1
    x['equal_k'] = x.corr_rank.le(x.groupby('signal_date').chosen.transform('sum'))
    assert x.groupby('signal_date').chosen.sum().equals(x.groupby('signal_date').equal_k.sum())
    assert x.chosen.sum() == x.groupby('signal_date').eligible.sum().clip(upper=10).sum()
    return x.sort_values(['signal_date','slot','corr_rank']).reset_index(drop=True)


def screen(q, stock, days):
    details = pd.DataFrame([inspect(r,stock[r.ts_code],days) for r in q.itertuples()])
    return rank(pd.concat([q.reset_index(drop=True),details],axis=1))


def run(canary):
    from binding import digest, save
    from second_inputs import COHORT, EXTRA, GEN, LOCK, QUERY, SOURCES, Y, prepare, enrich
    q, bars, days, hashes = prepare(canary)
    stock = enrich(bars)
    x = screen(q, stock, days)
    print('signal count',len(x),'stocks',len(stock),'invalid',x.data_note.value_counts().to_dict())
    for day in days[-22:-1]:
        subset = q.loc[q.signal_date==day]
        partial = enrich(bars.loc[bars.day.le(day) & bars.code.isin(subset.ts_code)])
        y = screen(subset,partial,days[:days.index(day)+1])
        pd.testing.assert_frame_equal(x[x.signal_date==day].reset_index(drop=True),y,
                                      check_dtype=False,check_exact=True)
    if not canary:
        fname = Y/'screen.csv'
        x.to_csv(fname,mode='x',encoding='utf-8-sig',index=False)
        save(Y/'screen.json',dict(signal_sha256=digest(fname),rules=LOCK,cohort=COHORT,
            generation=GEN,extra=EXTRA,query=QUERY,sources=SOURCES,official=hashes,
            code={p.name:digest(p) for p in map(Path,['second.py','second_inputs.py','binding.py','patterns.py'])},
            truncation_days=days[-22:-1],rows=len(x)))
        print(digest(fname))
    print(x.groupby(x.signal_date.eq(days[-1]))[['valid','has_key','eligible','chosen']].sum())


if __name__ == '__main__':
    assert sys.argv[1:] in (['--canary'],['--freeze'])
    run(sys.argv[1]=='--canary')
