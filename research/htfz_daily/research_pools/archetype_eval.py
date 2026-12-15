"""Evaluate sealed labels against daily Top200 and exact matched random expectations."""
import hashlib
import json

import numpy as np
import pandas as pd

from archetypes import TAGS

SEAL = '2dc4e3b5a4c1464411c86436b4442ce4da2e48d6dee20cfdc4a6a6a0f6854a15'
H = (1,5,20)
BASE, UNION, ALL = '基础池','三型合集','原C'


def ledger(q, dates, pool):
    """Only candidate keys are persisted. No board restriction on the signal-day denominator."""
    q=q.copy()
    q['change']=(q.close/q.pre_close-1)*100
    assert not q.duplicated(['ts_code','trade_date']).any()
    q=q.sort_values(['trade_date','change','ts_code'],ascending=[True,False,True])
    q['board_rank']=q.groupby('trade_date').cumcount()+1
    qs={d:f.set_index('ts_code') for d,f in q.groupby('trade_date')}
    assert all(d in qs for d in dates[1:])
    frames=[]
    for i,d in enumerate(dates[:-20]):
        ids=pool[d]
        parts=[qs[t].reindex(ids) for t in dates[i+1:i+21]]
        a=parts[0]
        w=pd.DataFrame(dict(trade_date=d,ts_code=ids,entry_day=dates[i+1],
                            board_rank=a.board_rank.to_numpy(),next_pct=a.change.to_numpy(),
                            next_open=a.open.to_numpy()))
        w['top200']=w.board_rank.le(200)
        w['top20']=w.board_rank.le(20)
        first=a.close/a.open
        locked=(a.high==a.low)&(a.close>a.pre_close)
        for j,b in enumerate(parts,1):
            if j>1:
                first=first*(b.close/b.pre_close)
            if j in H:
                stuck=(b.high==b.low)&(b.close<b.pre_close)
                status=np.select([a.open.isna(),locked,first.isna(),stuck],
                                 ['次开缺价','首日一价上涨','窗口缺价','到期一价下跌'],default='可计')
                w[f'end{j}']=dates[i+j]
                w[f'status{j}']=status
                w[f'net{j}']=np.where(status=='可计',(first.to_numpy()-1)*100-.75,np.nan)
        frames.append(w)
    return pd.concat(frames,ignore_index=True)


def measures(g):
    a=dict(n=len(g),hit=int(g.top200.sum()),hit_rate=g.top200.mean()*100,t20=int(g.top20.sum()))
    for h in H:
        s=g[f'net{h}'].dropna()
        a[f'n{h}']=len(s)
        a[f'mean{h}']=s.mean()
        a[f'win{h}']=100*(s>0).mean()
    return a


def matched(row,control,stem):
    for k in ['hit','t20']:
        row[stem+k]=row['n']*control[k]/control['n']
    row[stem+'hit_rate']=control['hit_rate']
    for h in H:
        for v in ['mean','win']:
            row[f'{stem}{v}{h}']=control[f'{v}{h}']


def byday(ledger_data):
    rows=[]
    for day,b in ledger_data.groupby('trade_date'):
        c=b[b.group.notna()]
        groups={ALL:c,**{tag:c[c.group==tag] for tag in TAGS[:4]},
                UNION:c[c.group.isin(TAGS[1:4])]}
        if c.group.eq(TAGS[4]).any():
            groups[TAGS[4]]=c[c.group==TAGS[4]]
        assert len(c)==sum(len(g) for k,g in groups.items() if k in TAGS)
        base,ctrl=measures(b),measures(c)
        for name,f in groups.items():
            if not len(f):
                continue
            row=dict(date=day,group=name,**measures(f))
            matched(row,base,'rand_')
            matched(row,ctrl,'c_')
            rows.append(row)
    return pd.DataFrame(rows)


def aggregate(d):
    rows=[]
    for name,g in d.groupby('group',sort=False):
        r=dict(group=name,days=len(g),n=g.n.sum())
        for h in H:
            r[f'n{h}']=g[f'n{h}'].sum()
        for stem in ['','rand_','c_']:
            for k in ['hit','t20']:
                r[stem+k]=g[stem+k].sum()
            r[stem+'hit_rate']=100*r[stem+'hit']/r['n']
            for h in H:
                for key in ['mean','win']:
                    col=f'{stem}{key}{h}'
                    use=g[f'n{h}']>0
                    assert g.loc[use,col].notna().all()
                    r[col]=np.average(g.loc[use,col],weights=g.loc[use,f'n{h}']) if use.any() else np.nan
        rows.append(r)
    return pd.DataFrame(rows)


def main():
    from archetype_data import KEY, LAST, LOCK, Z, bind, checked, daily, digest, read, save
    r,dates=bind()
    a=json.loads(checked(Z/'screen.json',SEAL))
    assert a['lock']==LOCK and all(digest(p)==sha for p,sha in a['inputs'].items())
    assert digest(Z/'sealed.csv')==a['signals']
    pool=json.loads(checked(Z/'pool.json',a['pool']))
    signals=pd.read_csv(Z/'sealed.csv',dtype={'trade_date':str,'raw_tags':str})
    assert sorted(pool)==dates[:-20]
    assert set(signals.trade_date)==set(pool)
    q=daily(r,dates[1],LAST,True)
    size=q.groupby('trade_date').size()
    assert len(size)==49 and size.min()>=200
    b=ledger(q,dates,pool)
    m=b.merge(signals,on=KEY,how='left',validate='1:1')
    c=m[m.group.notna()].copy()
    assert len(c)==len(signals)
    assert (c.entry_day>c.trade_date).all() and c.end20.max()==LAST
    daily_stats=byday(m)
    total=aggregate(daily_stats)
    for tag,g in [(ALL,c),(UNION,c[c.group.isin(TAGS[1:4])]),*list(c.groupby('group'))]:
        full=measures(g)
        result=total[total.group==tag].iloc[0]
        assert all(np.isclose(result[k],v,equal_nan=True) for k,v in full.items())
    outputs={'observations':c,'days':daily_stats,'summary':total}
    for name,obj in outputs.items():
        obj.to_csv(Z/(name+'.csv'),index=False,mode='x',encoding='utf-8-sig')
    save(Z/'eval.json',dict(seal=SEAL,eval_sha=digest(__file__),
        outputs={k:digest(Z/(k+'.csv')) for k in outputs},calendar=dates,
        market={k:int(v) for k,v in size.items()},bounds=[dates[0],dates[29],dates[-1]],
        top200_n=200*30,top20_n=20*30,
        losses={str(h):c[f'status{h}'].value_counts().to_dict() for h in H}))
    print(total.iloc[:,:18].round(3).to_string(index=False))


if __name__=='__main__':
    main()
