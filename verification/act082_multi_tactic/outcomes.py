"""Official historical Stage B. The admitted byte suffix never extends past 2023."""
from hashlib import sha256
from collections import defaultdict

import numpy as np

from inputs import HORIZONS, OUTCOME_COST, calendar_maps, module_refs
from qa import benchmark_adjust, reference_series
from rules import FIELDS, NAMES, lane_grammar, rank_bucket

# 0 valid, followed by inherited mutually exclusive missing causes.
CAUSES=("VALID","RIGHT_CENSORED_2023","ENTRY_MISSING_OR_INVALID","EXIT_MISSING_OR_INVALID",
        "CORPORATE_ACTION_UNRESOLVED")
QA_SEED=821120261130
WORK={}


def init(state, sample_indices):
    inp,metrics=module_refs()
    _,ordinals=calendar_maps(state)
    WORK.update(cal=np.array(state["calendar"]),n=len(state["dates"]),ordinals=ordinals,
                actions=state["actions"],offset=len(state["calendar"])-len(state["dates"]),qa=sample_indices)
    inp.install_guard("compute")
    metrics.DATA["ordinals"]=ordinals


def vector_outcomes(ids, present, action_conflict, o, c, one_price):
    n=len(present)
    endpoints=[]
    for horizon in HORIZONS:
        nx=ids+horizon
        eb,es=np.minimum(ids+1,n-1),np.minimum(nx,n-1)
        ing=present[eb]&(action_conflict[eb]|(np.isfinite(o[eb])&(o[eb]>0)))
        out=present[es]&(action_conflict[es]|(np.isfinite(c[es])&(c[es]>0)))
        conflict=action_conflict[ids]|action_conflict[eb]|action_conflict[es]
        reason=np.select([nx>=n,~ing,~out,conflict],[1,2,3,4],default=0).astype(np.uint8)
        valid=reason==0
        net=np.full(len(ids),np.nan)
        net[valid]=c[es[valid]]/o[eb[valid]]-1.-OUTCOME_COST
        if not np.isfinite(net[valid]).all():
            raise ValueError("nonfinite eligible outcome")
        endpoints.append((reason,net,valid&(one_price[eb]|one_price[es])))
    return endpoints


def reference_x(admitted, active, factors):
    _,m=module_refs()
    q=admitted[active]
    span=len(q)
    b={n:np.full(span,np.nan) for n in FIELDS}
    for name,raw in zip(("o","h","l","c"),("open","high","low","close"),strict=True):
        b[name]=q[raw].astype(float)*.01*factors[active]
    b["v"]=q["volume"].astype(float)
    c,h,l,o=b["c"],b["h"],b["l"],b["o"]
    b["w"],b["y"],b["bbi"],b["j"]=reference_series(c,l,h)
    b["pct"][1:]=(c[1:]/c[:-1]-1.)*100
    baseline=m.moving_mean_exact(b["v"],5)
    np.divide(b["v"],baseline,out=b["vr5"],where=baseline>0)
    for key,length in zip(("ma5","ma10","ma20","ma60"),(5,10,20,60),strict=True):
        b[key]=m.moving_mean_exact(c,length)
    wid=h-l
    valid=np.isfinite(wid)
    b["upper"][valid]=0.
    b["body"][valid]=0.
    np.divide(h-np.maximum(o,c),wid,out=b["upper"],where=valid&(wid>0))
    np.divide(np.abs(c-o),wid,out=b["body"],where=valid&(wid>0))
    weekly=m.week_facts(q["date"],c,WORK["ordinals"])[0]
    return b,weekly


def independent(p,rows,ad,takes,f,a,actions,vals):
    active_dates=takes[a]
    sampled=[]
    place={int(row["d"]):i for i,row in enumerate(rows)}
    for nr,d in enumerate(WORK["qa"]):
        j=int(np.searchsorted(active_dates,d+WORK["offset"]))
        eligible=False
        if 19<=j<len(active_dates) and active_dates[j]==d+WORK["offset"] and active_dates[j-19]==d+WORK["offset"]-19:
            amt=ad["amount"][a][j-19:j+1].astype(float)
            eligible=bool(np.isfinite(amt).all() and np.min(amt)>0 and np.mean(amt)>=50_000_000.)
        if eligible!=(d in place):
            raise ValueError(f"{p} sampled eligibility differs at {d}")
        if eligible:
            sampled.append((nr,d,j,place[d]))
    t=np.zeros((len(WORK["qa"]),len(HORIZONS),len(NAMES),2,9),float)
    if not sampled:
        return t,0
    factor=benchmark_adjust(ad["date"],ad["close"].astype(float)*.01,actions)
    if not np.allclose(factor,f,equal_nan=True,atol=2e-12,rtol=2e-12):
        raise ValueError("independent action-factor QA failed")
    b,wk=reference_x(ad,a,factor)
    source_day={int(i-WORK["offset"]):j for j,i in enumerate(takes) if i>=WORK["offset"]}
    for audit_i,d,j,ri in sampled:
        flags=lane_grammar(b,j,int(wk[j]),audit=True)
        if flags!=rows["flags"][ri].tolist():
            mismatch=[name for name,x,y in zip(NAMES,flags,rows["flags"][ri],strict=True) if x!=y]
            raise ValueError(f"{p} sampled frozen event discrepancy at {d}: {mismatch}")
        rank=3
        if j>=749:
            c=b["c"][j-749:j+1]
            if np.isfinite(c).all():
                rank=rank_bucket((np.count_nonzero(c<c[-1])+.5*np.count_nonzero(c==c[-1]))/750.)
        if rank!=rows["rank"][ri] or wk[j]!=rows["weekly"][ri]:
            raise ValueError(f"{p} sampled rank or weekly W/Y discrepancy at {d}")
        w,y=b["w"][j],b["y"][j]
        daily=(1 if w>y else 2 if w==y else 3) if np.isfinite([w,y]).all() else 0
        if daily!=rows["daily"][ri]:
            raise ValueError(f"{p} sampled daily W/Y discrepancy at {d}")
        for h,horizon in enumerate(HORIZONS):
            cause=0
            net=float("nan")
            proxy=False
            q=d+horizon
            entry,finish=source_day.get(d+1),source_day.get(q)
            if q>=WORK["n"]:
                cause=1
            elif entry is None:
                cause=2
            elif finish is None:
                cause=3
            elif not np.isfinite(factor[[source_day[d],entry,finish]]).all():
                cause=4
            else:
                net=(int(ad["close"][finish])*.01*factor[finish])/(int(ad["open"][entry])*.01*factor[entry])-1.-OUTCOME_COST
                proxy=bool(ad["low"][entry]==ad["high"][entry] or ad["low"][finish]==ad["high"][finish])
            actual,v,flags_proxy=vals[h]
            if cause!=actual[ri] or proxy!=flags_proxy[ri] or not np.isclose(v[ri],net,equal_nan=True,rtol=2e-12,atol=2e-12):
                raise ValueError(f"{p} sampled independent net/cause/proxy discrepancy at {d}")
            for tactic,flag in enumerate(flags):
                if flag<=1:
                    dest=t[audit_i,h,tactic,flag]
                    dest[cause]+=1
                    if cause==0:
                        dest[5]+=net
                        dest[6]+=net>0
                        dest[7]+=net<0
                        dest[8]+=proxy
    return t,len(sampled)


def calculate(payload):
    e,rows,digest=payload
    i,m=module_refs()
    raw=i.read_prefix(e)
    if sha256(raw).hexdigest()!=digest:
        raise ValueError("historical source content changed after Stage A")
    src=np.frombuffer(raw,dtype=m.NATIVE)
    cal=WORK["cal"]
    idx=np.searchsorted(cal,src["date"])
    known=(idx<len(cal))&(cal[np.minimum(idx,len(cal)-1)]==src["date"])
    numeric=known&m.price_mask(src)
    ad,takes=src[numeric],idx[numeric]
    actions=WORK["actions"].get(e["code"],[])
    f,_=m.adjustments(ad["date"],ad["close"].astype(float)*.01,actions)
    a=ad["volume"]>0
    q=takes>=WORK["offset"]
    dates=takes[q]-WORK["offset"]
    n=WORK["n"]
    fr=f[q]
    found,action,one_price=np.zeros(n,bool),np.zeros(n,bool),np.zeros(n,bool)
    o,c=np.full(n,np.nan),np.full(n,np.nan)
    found[dates],action[dates]=True,~np.isfinite(fr)
    one_price[dates]=ad["high"][q]==ad["low"][q]
    o[dates]=ad["open"][q].astype(float)*.01*fr
    c[dates]=ad["close"][q].astype(float)*.01*fr
    applied=vector_outcomes(rows["d"].astype(int),found,action,o,c,one_price)
    audit,count=independent(e["code"],rows,ad,takes,f,a,actions,applied)
    return rows,applied,audit,count,len(raw)


class Tally:
    def __init__(self,n,samples):
        self.count=np.zeros((len(HORIZONS),4,n,len(NAMES),2,8),np.int64)
        self.sums=np.zeros((len(HORIZONS),4,n,len(NAMES),2,3))
        self.qa=np.zeros((len(samples),len(HORIZONS),len(NAMES),2,9),float)
        self.qa_sampled_rows=self.bytes=0
        self.samples=samples

    def add(self,row):
        x,vals,audit,n,b=row
        self.qa+=audit
        self.qa_sampled_rows+=n
        self.bytes+=b
        r,t=np.nonzero(x["flags"]<=1)
        sid=x["flags"][r,t]
        idx=(x["rank"][r],x["d"][r],t,sid)
        for h,(reason,net,proxy) in enumerate(vals):
            rr=reason[r]
            self.count[h][(*idx,rr)]+=1
            valid=rr==0
            ii=tuple(p[valid] for p in idx)
            y=net[r[valid]]
            pxy=proxy[r[valid]]
            self.count[h][(*ii,5)]+=y>0
            self.count[h][(*ii,6)]+=y<0
            self.count[h][(*ii,7)]+=pxy
            self.sums[h][(*ii,0)]+=y
            self.sums[h][(*ii,1)]+=np.maximum(y,0.)
            self.sums[h][(*ii,2)]+=np.minimum(y,0.)

    def verify(self,prior):
        if not np.all(self.count[...,:5].sum(axis=-1)==prior.transpose(1,0,2,3)[None,:,:,:,:2]):
            raise ValueError("historical rank/strategy/horizon denominator mismatch")
        if not (np.all(self.count[...,5:7].sum(axis=-1)<=self.count[...,0])
                and np.all(self.count[...,7]<=self.count[...,0])):
            raise ValueError("outcome internal count closure failed")
        measured=self.count.sum(axis=1)[:,self.samples].transpose(1,0,2,3,4)
        means=self.sums.sum(axis=1)[:,self.samples].transpose(1,0,2,3,4)[...,0]
        if not (np.array_equal(self.qa[...,:5],measured[...,:5])
                and np.array_equal(self.qa[...,6:9],measured[...,5:8])
                and np.allclose(self.qa[...,5],means,atol=2e-10,rtol=2e-10)):
            raise ValueError("independent sampled-day group denominators or equal-weight component mismatch")
