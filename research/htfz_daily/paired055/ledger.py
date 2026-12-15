"""Mature labels and paired exits. Calendar indices, not observation counts."""
import numpy as np
import pandas as pd

def benchmarks(x,days):
    n=len(days)
    b=[]
    sale=np.full(x['c'].shape,-1,dtype=int)
    for i in reversed(range(n)):
        sale[i]=np.where(x['sell_c'][i],i,sale[i+1] if i+1<n else -1)
    for i,d in enumerate(days[:-20]):
        j=np.flatnonzero(x['bm'][i]&x['buy'][i+1]&(sale[i+20]>=0))
        gross=100*(x['c'][sale[i+20,j],j]/x['o'][i+1,j]-1)
        net=gross-.75
        b.append(dict(day=d,n=len(net),bm=net.mean(),left=int((net<=-15).sum()),
                      big=int((net>=50).sum()),double=int((net>=100).sum())))
    return pd.DataFrame(b).set_index('day'),sale

def exit_plan(x,days,j,e,base,stop,plan):
    due=e+19
    entry=x['o'][e,j]
    for day in range(e,due):
        if not x['ok'][day,j]:
            continue
        close=x['c'][day,j]
        if close<stop-1e-10:
            cause='support'
        elif plan=='E2' and day==e+2 and close<=entry+1e-10:
            cause='E+2'
        elif plan=='E2' and day==e+9 and close<=entry*1.0075+1e-10:
            cause='10th_close'
        else:
            continue
        for k in range(day+1,base+1):
            if x['sell_o'][k,j]:
                return k,x['o'][k,j],cause,days[day]
        return base,x['c'][base,j],cause+'_deferred_to_close',days[day]
    return base,x['c'][base,j],'maturity',''

def pair(picks,x,days,codes,sale):
    indices={k:i for i,k in enumerate(codes)}
    rows=[]
    for r in picks.itertuples():
        i=r.i
        assert days[i]==r.day
        if i+20>=len(days):
            continue
        e=i+1
        j=indices[r.code]
        entry=x['o'][e,j]
        risk=(entry-r.support)/r.atr
        d=dict(arm=r.arm,layer=r.layer,day=r.day,code=r.code,position=r.rank,i=i,shape=r.pattern,
               buy_day=days[e],open_raw=x['open'][e,j],risk_close=r.risk_atr,risk_open=risk)
        rows.append(d)
        base=sale[i+20,j]
        if not x['buy'][e,j]:
            d['status']='untradable'
        elif r.layer==2 and not (0<risk<=1):
            d['status']='risk_reject'
        elif base<0:
            d['status']='open_at_cut'
        else:
            d.update(status='paired',E0_day=days[base],E0=100*(x['c'][base,j]/entry-1)-.75)
            if r.layer==2:
                d.update(stop_raw_at_open=r.stop/x['factor'][e,j],support_raw_at_open=r.support/x['factor'][e,j])
                assert r.stop<r.support<entry and r.buffer>0
                for p in ['E1','E2']:
                    k,px,cause,trigger=exit_plan(x,days,j,e,base,r.stop,p)
                    assert e<k<=base and (not trigger or trigger<days[k])
                    d.update({p:100*(px/entry-1)-.75,p+'_day':days[k],p+'_cause':cause,p+'_trigger':trigger})
    u=pd.DataFrame(rows)
    assert not u.duplicated(['arm','layer','day','code']).any()
    assert u[u.layer.eq(2)&u.E0.notna()][['E1','E2']].notna().all().all()
    return u

def rematch(g,bm):
    """Same-day weights, first non-overlapping observation per stock."""
    def reduce3(f):
        totals=(f.E0-f.day.map(bm.bm)).groupby(f.code).sum()
        top=totals.sort_index().sort_values(ascending=False,kind='stable').head(3).index
        return f[~f.code.isin(top)],'|'.join(top)
    def mean(f):
        return (f.groupby('day').E0.mean()-bm.bm).mean()
    last={}
    keep=[]
    for r in g.sort_values(['day','position']).itertuples():
        if r.i-last.get(r.code,-100)>=20:
            keep.append(r.Index)
            last[r.code]=r.i
    unique=g.loc[keep]
    a,t=reduce3(g)
    b,v=reduce3(unique)
    return dict(dedup_n=len(unique),dedup_pp=mean(unique),remove3_pp=mean(a),remove3=t,
                both_n=len(b),both_pp=mean(b),dedup_then_remove=v)

def bootstrap(daily):
    values=daily.to_numpy()
    n=len(values)
    starts=np.random.default_rng(2026055).integers(n,size=(5000,(n+19)//20,1))
    ix=((starts+np.arange(20))%n).reshape(5000,-1)[:,:n]
    samples=values[ix]
    count=np.isfinite(samples).sum(axis=1)
    boot=np.nansum(samples[count>0],axis=1)/count[count>0]
    mu=np.nanmean(values)
    l,h=np.quantile(boot,[.025,.975])
    return dict(block_lo_pp=l,block_hi_pp=h,valid_draws=len(boot),
                p_one=(1+(boot-mu>=mu).sum())/(len(boot)+1))

def holm(ps):
    assert len(ps)==2
    order=np.argsort(ps)
    out=np.empty(2)
    out[order]=np.minimum(1,np.maximum.accumulate(np.asarray(ps)[order]*[2,1]))
    return out
