"""R03 sections 1 and 2, indexed by the signal date only."""
import hashlib,json
import numpy as np
import pandas as pd
from dataclasses import dataclass,asdict
from collections import defaultdict
from features import pre_event
from clockdev import profile

@dataclass(frozen=True)
class Signal:
    t:int;code:str;ch:int;adv:float;close:float;high:float;low:float;floor:float
    a:float;Q:float;s:int;g:float;z:float;b:float;donor:str;dg:float;dz:float;db:float;nc:int
    B:float;m:float;dm:float;pp_ratio:float;vr:float;s0:int;old_push:int
    @property
    def key(self):return f'{self.t}-{self.code}'
    def profile(self,mismatch):
        if mismatch:return self.dg,self.dz,self.db
        return self.g,self.z,self.b

def impact(q,i,j,n):
    prev=q.c[i-n-1:i-1,j]
    move=q.c[i-n:i,j]/prev
    values=(1-move)/(q.r20[i-n:i,j]*np.clip(q.vr[i-n:i,j],.5,3))
    return values[(move<1)&np.isfinite(values)]

def confirm(q,s,t):
    assert t==s.t+1
    j=q.index[s.code];i=q.si[t]
    ch=s.ch&int(q.flags[i,j])
    if not ch or not q.safe_age[i,j]:return 'D1_PERMISSION',0,None
    if not np.isfinite(q.o[i,j]) or q.o[i,j]<=0:return 'D1_OPEN_UNKNOWN',0,None
    if q.o[i,j]>=1.05*s.close-1e-10 or q.o[i,j]<s.floor:return 'D1_GAP_OR_FLOOR',0,None
    c=float(q.c[i,j])
    if not q.valid[q.si[s.t]+1:i+1,j].all():return 'D1_BAR',0,None
    if c<s.floor or c>min(.92*s.high,1.05*s.close)+1e-10:return 'D1_CLOSE',0,None
    return 'OK',(1 if ch&1 else 2),c


def negative_gap(o,c,i,j):
    gap=1-o[i-100:i,j]/c[i-101:i-1,j]
    return float(np.median(gap[gap>0])) if (gap>0).any() else np.nan

def legacy(q,r):
    if r.pushes<2:return np.nan
    u=impact(q,r.day_id,r.code_id,15)
    v=impact(q,r.day_id-15,r.code_id,60)
    if len(u)<3 or len(v)<12 or np.median(v)<=0:return np.nan
    return float(np.median(u)/np.median(v))

def pivot(q,i,j,amplitude,med):
    down=q.v[i-10:i,j][q.c[i-10:i,j]<q.c[i-11:i-1,j]]
    r=float(q.v[i,j]/max(down)) if len(down) else np.nan
    return int(amplitude>=med and q.c[i,j]>q.c[i-1,j] and r>1),r

def build(q,base,through=None):
    q.orders=defaultdict(list)
    q.index={c:j for j,c in enumerate(q.codes)}
    q.donors=[]
    for t,g in base.groupby('t'):
        if through is not None and t>through:break
        i=q.si[t]
        frame,partners=profile(q,i)
        assert len(frame)>=50 and len(partners)==len(frame)
        med=frame.a.median()
        adv=frame.adv.median()
        digest=hashlib.sha256(''.join(f'{k}|{partners[k]}|' for k in sorted(partners)).encode()).hexdigest()
        for r in g.itertuples():
            j=r.code_id
            x=frame.loc[r.code]
            name=partners[r.code]
            assert name!=r.code
            y=frame.loc[name] if name else None
            if name:assert (x.a>=med,x.adv>=adv)==(y.a>=med,y.adv>=adv)
            m=negative_gap(q.o,q.c,i,j)
            dm=negative_gap(q.o,q.c,i,q.index[name]) if name else np.nan
            sel,pr=pivot(q,i,j,x.a,med)
            Q=legacy(q,r)
            low=q.l[i,j]
            s=Signal(t,r.code,int(r.channel_mask),r.adv20,r.ref_close,q.h[i-100:i,j].max(),
                     low,max(low,r.line8-.5*r.ref_close*x.a),x.a,Q,sel,x.g,x.z,x.b,name,
                     y.g if name else None,y.z if name else None,y.b if name else None,len(frame),
                     r.line8,m,dm,pr,r.d0_vr,int(Q<1),int(r.pushes>=2))
            q.orders[t].append(s)
            q.donors.append([s.key,r.d0,r.code,name,len(frame),int(x.adv>=adv),int(x.a>=med),med,digest,
                             int(not name),int(not np.isfinite(m)),int(not np.isfinite(dm))])
        q.orders[t].sort(key=lambda s:(-s.adv,s.code))
    return q

def rows(q):
    return [v for block in q.orders.values() for v in block]

def signed_overlap(q,e):
    old={s.key:s for s in rows(q) if s.old_push}
    assert len(old)==len(e)==655
    hashes={r[0]:r[8] for r in q.donors}
    for x in e.itertuples():
        s=old[x.signal]
        assert x.s==s.s0 and x.ch==s.ch and x.cohort==s.nc and x.donor==s.donor
        assert hashes[s.key]==x.cohort_mapping_sha256
        assert np.allclose([s.a,s.g,s.z,s.b,s.Q,s.low,s.floor,s.close,s.high,s.adv],
            [x.a,x.g,x.z,x.b,x.Q,x.D0low,x.protection,x.C,x.H100,x.adv],rtol=1e-9,atol=1e-10)
    assert sum(s.s for s in rows(q))==484
