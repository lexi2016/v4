"""Stock-local EWM Sortino. T is included; no parameters from external markets."""
import hashlib
from types import SimpleNamespace
import numpy as np
import pandas as pd
from clockdev import prep
from signals import build,rows
from features import pre_event

from p1 import scale,decode,test_p1
COLORS=np.array(['yellow','green','orange','red'])
def sortino(c,valid,h):
    decay=2.**(-1./h)
    n,m=c.shape
    val=np.full((n,m),np.nan)
    count,mean,down=np.zeros((3,m))
    for t in range(1,n):
        ok=valid[t]&valid[t-1]
        r=np.divide(c[t],c[t-1],out=np.ones(m),where=ok)-1.
        count=(count*decay+1)*ok
        mean=(mean*decay+r)*ok
        down=(down*decay+np.minimum(r,0.)**2)*ok
        pos=ok&(down>0)
        val[t,pos]=mean[pos]/np.sqrt(down[pos]*count[pos])
        val[t,ok&~pos]=np.where(mean[ok&~pos]>0,np.inf,0.)
    return val

def masks(slow,fast):
    s=slow>0; f=fast>0
    raw=np.where(f,s.astype(np.int8),3-s.astype(np.int8))
    raw[np.isnan(slow)|np.isnan(fast)]=-1
    S,F=scale(slow),scale(fast)
    return raw,decode(S,F),S,F

def compute(q):
    slow,fast=[sortino(q.c,q.valid,h) for h in (60,15)]
    p0,p1,S,F=masks(slow,fast)
    data=[]
    for s in rows(q):
        if not s.s:continue
        i=q.si[s.t];j=q.index[s.code]
        assert q.streak[i,j]>=115 and not np.isnan(slow[i-1:i+1,j]).any() and not np.isnan(fast[i-1:i+1,j]).any()
        assert 0<=p0[i,j]<4 and 0<=p1[i,j]<4
        data.append([s.key,s.t,q.dates[s.t],s.code,slow[i,j],fast[i,j],slow[i-1,j],fast[i-1,j],
                     S[i,j],F[i,j],p0[i,j],p1[i,j],COLORS[p0[i,j]],COLORS[p1[i,j]]])
    return pd.DataFrame(data,columns='signal t date code Sortino60 Sortino15 lag60 lag15 S F P0_id P1_id P0 P1'.split()),(slow,fast,p0,p1,S,F)

def flags(colors):
    return np.column_stack([(colors>=0)&(colors!=3),(colors>=0)&(colors<=1),colors==1])

def allowed(group,color):
    return {'A':color!='red','B':color in ('green','yellow'),'C':color=='green'}[group]

def prefix(q,events,arrays):
    ts=np.unique(events.t)
    cuts=ts[np.rint(np.linspace(0,len(ts)-1,15)).astype(int)]
    assert len(set(cuts))==15
    out=[]
    for cut in cuts:
        stop=q.si[cut]+1
        thin=SimpleNamespace(**{k:getattr(q,k)[:stop].copy() for k in ('o','h','l','c','v','a','age','flags','days')},
                             si=q.si[:cut+1].copy(),dates=q.dates[:cut+1].copy(),codes=q.codes)
        prep(thin)
        build(thin,pre_event(thin))
        short,values=compute(thin)
        ref=events[events.t<=cut].reset_index(drop=True)
        pd.testing.assert_frame_equal(ref,short,check_exact=True)
        diff=0
        for idx,(full,part) in enumerate(zip(arrays,values)):
            orig=full[:stop]
            diff+=int(np.sum(~((orig==part)|(np.isnan(orig)&np.isnan(part)))))
            if idx in (2,3):
                for k in range(3):assert np.array_equal(flags(orig.ravel())[:,k],flags(part.ravel())[:,k])
        assert diff==0
        out.append(dict(t=int(cut),cut=q.dates[cut],hk_days=stop,events=len(short),diff=diff,
          hash=hashlib.sha256(short.to_csv(index=False,float_format='%.17g').encode()).hexdigest()))
    return pd.DataFrame(out)

def unit():
    c=np.array([100.,110.,99.,99.,101.,102.,103.])[:,None]
    valid=np.array([1,1,1,1,0,1,1],bool)[:,None]
    for h in [60,15]:
        v=sortino(c,valid,h)[:,0]
        assert np.isposinf(v[1]) and np.isnan(v[4:6]).all() and np.isposinf(v[6])
        u=np.diff(c[:4,0])/c[:3,0]
        wt=2.**(-np.arange(2,-1,-1)/h)
        assert abs(v[3]-np.average(u,weights=wt)/np.sqrt(np.average(np.minimum(u,0.)**2,weights=wt)))<1e-14
        assert sortino(np.ones((2,1)),np.ones((2,1),bool),h)[1,0]==0
    test_p1()
    a,*_=masks(np.array([[1.,1.,0.,-1.]]),np.array([[1.,0.,1.,-1.]]))
    assert a.tolist()==[[1,2,0,3]]
    for k,color in enumerate(COLORS):
        assert [allowed(g,color) for g in 'ABC']==flags(np.array([k]))[0].tolist()
