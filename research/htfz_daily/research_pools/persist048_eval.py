"""Attach common labels once, with separate illustrative 12/14 snapshot."""
import json,io
import numpy as np
import pandas as pd
from persist048_data import Z,KEY,D,C,END,START,PINS,history,official,bind,checked,frozen,save
from persist048_signal import four,tickets,percentiles
from rank046 import csv
from archetype_eval import ledger

SEAL='c4e16d9eccb0f3a2386d6b9725b8eb036721dd3395ce08b771ca7a743b50ac3d'
def sealed():
    s=json.loads(checked(Z/'seal.json',SEAL))
    for k,v in s['files'].items():
        checked(Z/k,v)
    for k,v in s['source'].items():
        checked(k,v)
    return s

def market(r,days):
    s=sealed()
    x=history(r,END)
    assert PINS['bridge']==s['pins']['bridge']
    q=pd.concat([x[x.trade_date>=START]]+[official(d) for d in days[82:]],ignore_index=True)
    assert not q.duplicated(KEY).any() and sorted(q.trade_date.unique())==days
    assert q.pre_close.gt(0).all()
    return q

def latest():
    dt='20261214'
    ds=sorted(json.loads(frozen('source_hashes.json')))[-20:]
    assert len(ds)==20 and ds[-1]==dt
    l,p=percentiles(pd.concat([official(d) for d in ds],ignore_index=True),[dt])
    a=pd.read_csv(io.BytesIO(frozen('rank_evidence.csv')),dtype={'day':str})
    assert len(a)==27 and a.code.is_unique
    a[D]=dt
    a['score1']=a.score*(1+a[['wdev','ydev']].abs().min(axis=1))
    t=tickets(four(a,l,p))
    assert len(t)==40
    return t[[D,'arm','position','code','name','amount_yi','p_D','day','p_key','pref_pct_20d','iqr_20d','align','score','score1','score2','score3']]

def breakdown(t):
    out=[]
    for arm,g in t.groupby('arm'):
        for cohort,sample in [('all',g),('full10',g[g.groupby(D).code.transform('size')==10])]:
            for lo,hi in [(1,10),(1,1),(2,5),(1,3),(4,7),(8,10)]:
                u=sample[sample.position.between(lo,hi)]
                for bp in [75,60]:
                    for h in [1,5,20]:
                        net=u[f'net{h}']+(75-bp)/100
                        groups=net.groupby(u.trade_date)
                        wins=net.gt(0).where(net.notna()).astype(float)
                        out.append(dict(arm=arm,cohort=cohort,band=f'R{lo}-{hi}',cost_bp=bp,h=h,
                            n=len(u),valid=net.count(),days=u.trade_date.nunique(),valid_days=groups.mean().count(),
                            mean_pct=groups.mean().mean(),per_ticket_pct=net.mean(),win_pct=wins.groupby(u.trade_date).mean().mean()*100,
                            win_ticket_pct=wins.mean()*100,top200=u.top200.sum(),hit_pct=u.groupby(D).top200.mean().mean()*100,
                            hit_ticket_pct=u.top200.mean()*100,w50=net.ge(50).sum(),w100=net.ge(100).sum(),
                            deep=net.le(-15).sum(),deep_pct=net.dropna().le(-15).mean()*100,
                            median_yi=u.amount_yi.median(),under1_pct=u.amount_yi.lt(1).mean()*100,
                            top_amt_pct=u.p_D.le(.2).mean()*100))
    return pd.DataFrame(out)

if __name__=='__main__':
    r,days=bind()
    q=market(r,days)
    a=pd.read_csv(Z/'signals.csv',dtype={D:str})
    t=pd.read_csv(Z/'tickets.csv',dtype={D:str})
    w=ledger(q,days[:102],a.groupby(D).code.apply(list).to_dict()).rename(columns={C:'code'})
    assert len(w)==len(a) and not w.duplicated([D,'code']).any()
    u=t.merge(w,on=[D,'code'],validate='m:1')
    assert len(t)==len(u)
    b=breakdown(u)
    now=latest()
    csv(w,'outcomes')
    csv(b,'metrics')
    csv(now,'latest')
    save(Z/'sources.json',PINS)
    print(b.query("cohort=='all' and band=='R1-10' and cost_bp==75").round(3).to_string(index=False))
    print(now[now.arm>=2].iloc[:,:7].round(4).to_string(index=False))
