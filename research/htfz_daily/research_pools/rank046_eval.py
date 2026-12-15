"""Read the sealed arms, evaluate once. Return units are percentage points."""
import numpy as np
import pandas as pd
from rank046 import Z,bind,read,digest,csv,daily
from archetype_eval import ledger,H

SEAL='b011998439521b9fb7a9084a255eb1506310860df7dd305492be4061d49081a2'
CUT={1:-5,5:-10,20:-15}
D='trade_date'

def getfile(name):
    return pd.read_csv(Z/(name+'.csv'),dtype={D:str,'day':str,'entry_day':str})

def verify():
    assert digest(Z/'seal.json')==SEAL
    seal=read(Z/'seal.json')
    assert all(digest(Z/k)==v for k,v in seal['files'].items())
    assert all(digest(k)==v for k,v in seal['source'].items())
    return bind()

def join():
    r,dates=verify()
    q=daily(r,dates[1],dates[-1],True)
    pool=read(Z/'random.json')
    w=ledger(q,dates[:97],pool)
    assert len(w)==sum(map(len,pool.values())) and w[D].nunique()==77
    f=getfile('signals').rename(columns={'code':'ts_code'})
    y=f.merge(w,on=[D,'ts_code'],validate='1:1')
    assert len(y)==len(f)
    random=[]
    for d,g in w.groupby(D):
        for h in H:
            s=g[f'net{h}']
            random.append(dict(trade_date=d,h=h,n=len(g),priced=s.count(),avg=s.mean(),
                win=100*s.gt(0).sum()/s.count(),hit=100*g.top200.mean(),t20=g.top20.sum()))
    for h in H:
        y[f'net60bp_{h}']=y[f'net{h}']+.15
    csv(pd.DataFrame(random),'random_daily')
    csv(y,'events')

def bootstrap(n):
    rng=np.random.default_rng(4601)
    j=rng.integers(n,size=(10000,(n+19)//20,1))
    return ((j+np.arange(20))%n).reshape(10000,-1)[:,:n]

def compare(x,idx):
    z=x.to_numpy(float)
    delta=np.nanmean(z)
    sim=np.nanmean(z[idx],axis=1)
    assert np.isfinite(sim).all()
    lo,hi=np.quantile(sim,[.025,.975])
    p=(1+np.sum(sim-delta>=delta-1e-12))/(len(sim)+1)
    return dict(days=x.count(),diff=delta,lo=lo,hi=hi,p=p)

def holm(p):
    assert len(p)==2
    ix=np.argsort(p)
    out=np.zeros(2)
    out[ix]=np.minimum(1,np.maximum.accumulate(np.asarray(p)[ix]*[2,1]))
    return out

def ic(g):
    a=g['rank']
    b=g.net
    if len(g)<2 or b.nunique()<2:
        return np.nan
    return (-a).rank().corr(b.rank())

def stats():
    f=getfile('events')
    cal=getfile('calendar')
    days=cal[D].tolist()
    full=cal.loc[cal.n_B>=10,D]
    rand=getfile('random_daily').pivot(index=D,columns='h',values='avg')
    idx=bootstrap(len(days))
    daily_rows=[]
    summaries=[]
    exposure={}
    deep={}
    for arm in range(3):
        a=f.assign(rank=f[f'rank{arm}'])
        for h in H:
            b=a.assign(net=a[f'net{h}'])
            for band,i,j in [('1-3',1,3),('4-7',4,7),('8-10',8,10),('top10',1,10),('pool',1,len(f))]:
                g=b[b['rank'].between(i,j)]
                rows=[]
                for d,u in g.groupby(D):
                    v=u.dropna(subset=['net'])
                    s=v.net
                    loss=v.loc[v.board_rank.notna()&~v.top200,'net']
                    rows.append(dict(arm=arm,h=h,band=band,trade_date=d,n=len(u),priced=len(v),
                        hits=u.top200.sum(),hit_pct=100*u.top200.mean(),top20=u.top20.sum(),
                        avg=s.mean(),win=100*s.gt(0).mean(),ic=ic(v),miss=len(loss),
                        deep=loss.le(CUT[h]).sum(),deep_pct=100*loss.le(CUT[h]).mean()))
                t=pd.DataFrame(rows).set_index(D)
                daily_rows.extend(rows)
                if band=='top10':
                    exposure[arm,h]=t.avg.reindex(days)
                    deep[arm,h]=t.deep_pct.reindex(days)
                for scope,u in [('all',t),('full',t[t.index.isin(full)])]:
                    s=g.loc[g[D].isin(u.index),'net'].dropna()
                    summaries.append(dict(scope=scope,arm=arm,h=h,band=band,days=len(u),n=u.n.sum(),
                        priced=len(s),hits=u.hits.sum(),hit_pct=100*u.hits.sum()/u.n.sum(),
                        top20=u.top20.sum(),avg75=u.avg.mean(),avg60=u.avg.mean()+.15,
                        win=u.win.mean(),ic=u.ic.mean(),ic_days=u.ic.count(),event_net=s.mean(),
                        event_win=100*s.gt(0).mean(),miss=u.miss.sum(),deep=u.deep.sum(),
                        deep_pct=u.deep_pct.mean(),event_deep_pct=100*u.deep.sum()/u.miss.sum()))
    csv(pd.DataFrame(daily_rows),'daily')
    csv(pd.DataFrame(summaries),'bands')
    tests=[]
    losses=[]
    for h in H:
        for a,b in [(1,0),(2,0),(2,1)]:
            res=compare(deep[a,h]-deep[b,h],idx)
            res.pop('p')
            losses.append(dict(h=h,arm=a,base=b,threshold=CUT[h],**res))
        if h==1:
            continue
        for name,baseline in [('random',rand[h]),('arm0',exposure[0,h])]:
            pair=[]
            for a in [1,2]:
                pair.append(dict(h=h,arm=a,base=name,**compare(exposure[a,h]-baseline,idx)))
            for item,p in zip(pair,holm([z['p'] for z in pair])):
                tests.append(dict(item,holm=p))
    csv(pd.DataFrame(tests),'excess')
    csv(pd.DataFrame(losses),'downside')
    tail=f.loc[(f.rank0<=10)&(f.net20>=50)].copy()
    for a in [1,2]:
        tail['kept'+str(a)]=tail['rank'+str(a)]<=10
    tail['double']=tail.net20>=100
    csv(tail,'winners')

if __name__=='__main__':
    join()
    stats()
