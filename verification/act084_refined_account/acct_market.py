"""Legal Stage B price quotes and independent settled-day feature comparison."""
from hashlib import sha256
import numpy as np

from acct_inputs import module_refs
from observations import UNKNOWN

STORE={}


def init(state, sample):
    inp,_=module_refs()
    STORE.update(calendar=np.asarray(state["calendar"]),offset=len(state["calendar"])-len(state["dates"]),
                 length=len(state["dates"]),actions=state["actions"],sample=sample)
    inp.install_guard("compute")


def sampled_facts(ix, active, bars, f, frozen):
    """Recompute X from a different vector/window path, up to sampled D only."""
    _,m=module_refs()
    sampled=STORE["sample"]
    q=bars[active]
    x=ix[active]
    c=q["close"]*.01*f[active]
    o=q["open"]*.01*f[active]
    high=q["high"]*.01*f[active]
    low=q["low"]*.01*f[active]
    vol=q["volume"].astype(float)
    y=sum(m.moving_mean_exact(c,n) for n in (14,28,57,114))/4.
    vr5=vol/m.moving_mean_exact(vol,5)
    for d in sampled:
        j=int(np.searchsorted(x,d))
        known=j<len(x) and x[j]==d and np.isfinite(c[j])
        yellow=int(c[j]<y[j]) if known and np.isfinite(y[j]) else UNKNOWN
        s1=UNKNOWN
        if known and np.isfinite(vr5[j]):
            if vr5[j]<2:
                s1=0
            elif c[j]<o[j]:
                s1=1
            elif j>=59:
                lo=float(np.min(low[j-59:j+1])); hi=float(np.max(high[j-59:j+1]))
                if hi>lo:
                    w=(high[j]-max(o[j],c[j]))/(high[j]-low[j]) if high[j]>low[j] else 0.
                    s1=int((c[j]-lo)/(hi-lo)>=.75 and w>=.45)
        if s1!=frozen["s1"][d] or yellow!=frozen["yellow_below"][d]:
            raise ValueError(f"independent held-day S1/yellow input mismatch {d}")
    return len(sampled)*2


def load(payload):
    e,expected,facts=payload
    inp,m=module_refs()
    raw=inp.read_prefix(e)
    if sha256(raw).hexdigest()!=expected:
        raise ValueError("held-price prefix differs from ACT082/Stage A")
    q=np.frombuffer(raw,dtype=m.NATIVE)
    source_days=STORE["calendar"]
    ix=np.searchsorted(source_days,q["date"])
    matched=(ix<len(source_days))&(source_days[np.minimum(ix,len(source_days)-1)]==q["date"])&m.price_mask(q)
    x=ix[matched]-STORE["offset"]
    t=q[matched]
    f,_=m.adjustments(t["date"],t["close"]*.01,STORE["actions"].get(e["code"],[]))
    now=x>=0
    loc=x[now]
    n=STORE["length"]
    series={key:np.full(n,np.nan) for key in ("open","close","low","raw_open","raw_close","prior_close","prior_low")}
    for field in ("open","close","low"):
        series[field][loc]=t[field][now]*.01*f[now]
    for field in ("open","close"):
        series["raw_"+field][loc]=t[field][now]*.01
    present=np.zeros(n,bool); present[loc]=True
    positive=t["volume"]>0
    active=np.zeros(n,bool);active[loc]=positive[now]
    corporate=np.zeros(n,bool);corporate[loc]=~np.isfinite(f[now])
    one=np.zeros(n,bool);one[loc]=t["high"][now]==t["low"][now]
    j=np.flatnonzero(positive)
    p=j[x[j]>=0]
    offset=np.searchsorted(j,p)-1
    present_prev=offset>=0
    prior=j[offset[present_prev]]
    at=x[p[present_prev]]
    series["prior_close"][at]=t["close"][prior]*.01*f[prior]
    series["prior_low"][at]=t["low"][prior]*.01*f[prior]
    series.update(active=active,present=present,corporate=corporate,one=one,facts=facts)
    nchecks=sampled_facts(x,positive,t,f,facts)
    return e["code"],series,len(raw),nchecks
