"""Matched-window, matched-day and matched-entry statistics."""
from collections import Counter
from math import ceil,isfinite,sqrt

import numpy as np
from scipy.stats import t as student

from accounts109r import FAMILIES,PP,divide,net
from market109r import WINDOWS,shift
from source109r import BOARD_COUNTS,native

EPS=1e-12


def number(v):
    return float(v) if np.isfinite(v) else None


def dist(vals):
    a=np.asarray(vals,float)
    a=a[np.isfinite(a)]
    if not len(a):
        return dict(n=0,mean=None,median=None,win_rate=None,ES05=None,P05=None)
    k=ceil(.05*len(a))
    return dict(n=len(a),mean=float(a.mean()),median=float(np.median(a)),
                win_rate=float(np.mean(a>0)),ES05=float(np.partition(a,k-1)[:k].mean()),
                P05=float(np.quantile(a,.05)))


def test(d,values,*,daily_equal):
    d,v=np.asarray(d,int),np.asarray(values,float)
    keep=np.isfinite(v)
    d,v=d[keep],v[keep]
    if not len(v):
        return dict(n=0,days=0,mean=None,se=None,t=None,p=None)
    key,rev=np.unique(d,return_inverse=True)
    sums=np.bincount(rev,weights=v)
    counts=np.bincount(rev)
    g=len(key)
    daily=sums/counts
    mean=float(daily.mean() if daily_equal else v.mean())
    if g<2:
        return dict(n=len(v),days=g,mean=mean,se=None,t=None,p=None)
    if daily_equal:
        se=float(daily.std(ddof=1)/sqrt(g))
    else:
        se=float(sqrt(g/(g-1)*np.square(sums-counts*mean).sum())/len(v))
    t=mean/se if se>0 else None
    return dict(n=len(v),days=g,mean=mean,se=se,t=t,p=None if t is None else float(2*student.sf(abs(t),g-1)))


def liquidity(q):
    amt=q["amt"]
    median=np.full(len(amt),np.nan)
    windows=np.lib.stride_tricks.sliding_window_view
    row=windows(amt,20)
    okay=np.all(np.isfinite(row)&(row>0)&windows(q["good"],20),axis=1)
    median[19:][okay]=np.median(row[okay],axis=1)
    down=np.zeros(len(amt),bool)
    down[19:]=windows(q["one_price_down"],20).any(axis=1)
    u=np.ones(len(amt),bool)
    u[19:]=windows(q["one_price_unknown"],20).any(axis=1)
    classified=np.isfinite(median)&~u
    known_fail=(np.isfinite(median)&(median<5e7))|down
    return np.where(classified&(median>=5e7)&~down,1,np.where(known_fail|classified,0,2)).astype(np.uint8)


def exit_features(q):
    o,h,l,c,a=(q[z] for z in ("open","high","low","close","amt"))
    windows=np.lib.stride_tricks.sliding_window_view
    med=np.full(len(a),np.nan)
    avg=med.copy()
    a=np.where((a>0)&q["good"],a,np.nan)
    med[19:]=np.median(windows(a,20),axis=1)
    avg[2:]=np.mean(windows(a,3),axis=1)
    prev=shift(c,1)
    tr=np.maximum.reduce((h-l,abs(h-prev),abs(l-prev)))
    t3=np.r_[np.full(2,np.nan),windows(tr,3).sum(axis=1)]
    with np.errstate(divide="ignore",invalid="ignore"):
        v=avg/med
        er=(c-shift(c,3))/(t3+1e-8)
        pos=(c-l)/(h-l+1e-8)
        pos20=c/shift(c,20)-1.
    valid=q["good"]&~q["up_at_close"]&~q["up_at_close_unknown"]
    condition=valid & (pos20>0)&(v>=2.2)&(er<=.25)&(pos<=.40)
    return valid,condition


def first_exit(q,features,d,entry,h,base,last):
    assert d+1<=base<=last
    v,c=q["high"],q["close"]
    valid,e1=features
    targets=[None,None]
    mfe=0.
    for e in range(d+1,min(d+h,base)):
        if np.isfinite(v[e]):
            mfe=max(mfe,float(v[e]/entry-1.))
        if not valid[e]:
            continue
        cur=c[e]/entry-1.
        if targets[0] is None and cur>0 and e1[e]:
            targets[0]=e
        if targets[1] is None and mfe>=.10 and (mfe-cur)/mfe>=.50:
            targets[1]=e
    return targets


def maximum_before(q,enter,x,entry,at_open):
    hi=q["high"][enter:x] if at_open else q["high"][enter:x+1]
    best=np.nanmax(hi) if np.isfinite(hi).any() else entry
    if at_open:
        best=max(best,q["open"][x])
    return max(0.,float(best/entry-1.))


def exit_pairs(rows,px,bp,window,h,dates,cache):
    last=int(window[-1])
    begin=int(window[0])
    points={"E1":[], "E2":[]}
    funnel={"E1":Counter(),"E2":Counter()}
    for d,c,entry,base,price,nominal_known in rows:
        if not begin<=d<=last:
            continue
        for a in funnel.values():
            a["entries"]+=1
        if d+h>last:
            for a in funnel.values():
                a["nominal_right_censored"]+=1
            continue
        if base>last:
            for a in funnel.values():
                a["baseline_close_unsettled_by_end"]+=1
            continue
        q=px[c]
        if c not in cache:
            cache[c]=exit_features(q)
        targets=first_exit(q,cache[c],d,entry,h,base,last)
        mfe_baseline=maximum_before(q,d+1,base,entry,False)
        old=float(net(price/entry,bp))
        for name,e in zip(points,targets,strict=True):
            f=funnel[name]
            f["baseline_mature"]+=1
            f["baseline_deferred"]+=base>d+h
            at_open=e is not None
            if at_open:
                f["triggered"]+=1
                x=int(q["next_sell"][e+1])
                if x>last:
                    f["alternative_unsettled_by_end"]+=1
                    continue
                native.require(e< x <=base and q["sell"][x],"alternative exit timing")
                p=float(q["open"][x])
                f["triggered_settled"]+=1
                delay=x-e-1
                f["open_deferral_count"]+=delay>0
                f["open_deferral_sessions"]+=delay
            else:
                f["unchanged_base_exit"]+=1
                x,p=base,price
                delay=0
            m=maximum_before(q,d+1,x,entry,at_open)
            new=float(net(p/entry,bp))
            points[name].append([int(d),c,entry,int(base),int(x),None if e is None else int(e),
                                 old,new,mfe_baseline,m,
                                 float(price/entry-1.),float(p/entry-1.),int(delay)])
    out={}
    for name,tape in points.items():
        values=np.array([[r[0],r[6],r[7],r[8],r[9],r[10],r[11]] for r in tape],float).reshape(-1,7)
        d,old,new,mfe0,mfe1,g0,g1=values.T
        delta=test(d,new-old,daily_equal=False)
        day_delta=test(d,new-old,daily_equal=True)
        old_dist,new_dist=dist(old),dist(new)
        p05=None if not len(old) else new_dist["P05"]-old_dist["P05"]
        mask=mfe0>0
        shared_cap=dict(n=int(mask.sum()),baseline=dist(g0[mask]/mfe0[mask]),
                        alternative=dist(g1[mask]/mfe0[mask]))
        own=mfe1>0
        fl=dict(funnel[name])
        fl["matched"]=len(tape)
        fl["deferral_rate"]=fl.get("open_deferral_count",0)/fl["triggered_settled"] if fl.get("triggered_settled",0) else None
        out[name]=dict(delta=delta,delta_day_equal=day_delta,baseline=old_dist,alternative=new_dist,
                       P05_diff=p05,common_opportunity_MFE_capture=shared_cap,
                       alternative_own_path_MFE_capture=dist(g1[own]/mfe1[own]),funnel=fl)
    return out,points


def nominal_rows(rows,px,bp,window,h,bench):
    valid=[]
    status=Counter()
    start,stop=int(window[0]),int(window[-1])
    for d,c,entry,base,price,_ in rows:
        if not start<=d<=stop:
            continue
        status["filled"]+=1
        if d+h>stop:
            status["nominal_right_censored"]+=1
        elif base>stop:
            status["nominal_or_deferred_close_unsettled_by_end"]+=1
        elif base!=d+h:
            status["deferred_settled"]+=1
        else:
            status["nominal_mature"]+=1
            valid.append((d,c,float(net(price/entry,bp)),float(net(bench[d],bp))))
    return valid,dict(status)


def quality(rows,dates):
    d=np.array([x[0] for x in rows],int)
    v=np.array([x[2] for x in rows],float)
    b=np.array([x[3] for x in rows],float)
    keep=np.isfinite(b)
    comp=test(d,v-b,daily_equal=True)
    days,rev=np.unique(d,return_inverse=True)
    daily=np.bincount(rev,weights=v)/np.bincount(rev) if len(d) else []
    year=np.asarray(dates)[d]//10000
    annual={}
    for y in range(2019,2024):
        m=year==y
        annual[str(y)]={"mature":int(m.sum()),"excess":test(d[m],(v-b)[m],daily_equal=True)["mean"]}
    return dict(**dist(v),benchmark_mean=number(b[keep].mean()) if keep.any() else None,
                paired_excess=comp,ES05_daily=dist(daily)["ES05"],annual=annual,
                positive_years=sum(a["excess"] is not None and a["excess"]>0 for a in annual.values()),
                observed_years=sum(a["excess"] is not None for a in annual.values()),
                benchmark_unavailable=int((~keep).sum()))


def compare_liquidity(rows,buckets,dates,cache):
    by={"CLEAN":[],"TAIL":[]}
    unknown=0
    for r in rows:
        d,c=r[:2]
        if c not in cache:
            cache[c]=liquidity(buckets[c])
        b=int(cache[c][d])
        unknown+=b==2
        by["CLEAN" if b==1 else "TAIL"].append(r)
    measures={k:quality(rr,dates) for k,rr in by.items()}
    series={}
    for k,rr in by.items():
        day={}
        for d,_,r,b in rr:
            if isfinite(b):
                day.setdefault(d,[]).append(r-b)
        series[k]={d:float(np.mean(v)) for d,v in day.items()}
    dates_common=sorted(series["CLEAN"].keys()&series["TAIL"].keys())
    matched=test(dates_common,[series["CLEAN"][d]-series["TAIL"][d] for d in dates_common],daily_equal=True)
    a,b=(measures[k]["ES05"] for k in ("CLEAN","TAIL"))
    date_set=set(dates_common)
    da,db=(dist([r[2] for r in by[k] if r[0] in date_set])["ES05"] for k in ("CLEAN","TAIL"))
    return dict(groups=measures,CLEAN_coverage=len(by["CLEAN"])/len(rows) if rows else None,
                TAIL_unknown_n=unknown,paired_delta=matched,ES05_diff=None if a is None or b is None else a-b,
                matched_day_population_ES05_diff=None if da is None or db is None else da-db,
                CLEAN_only_days=len(series["CLEAN"])-len(dates_common),TAIL_only_days=len(series["TAIL"])-len(dates_common))


def bh(pins):
    values=sorted(((1. if p is None else p,k) for k,p in pins.items()))
    q={}
    best=1.
    for order,(p,k) in reversed(list(enumerate(values,1))):
        best=min(best,p*len(values)/order)
        q[k]=best
    return q


def declared_gates(result):
    x=result["windows"]["validation"]["40"]
    gates={}
    eflat={f+"/"+v:q for f,per in x["exits"].items() for v,q in per.items()}
    liq=x["liquidity"]
    p0={k:q["delta"]["p"] for k,q in eflat.items()}
    q=bh(p0|{f+"/M405":z["paired_delta"]["p"] for f,z in liq.items()})
    q6=bh(p0)
    for f,z in liq.items():
        effect,tail=z["paired_delta"],z["ES05_diff"]
        z["BH_q_pooled10"]=q[f+"/M405"]
        z["gate_t"]=effect["t"] is not None and effect["mean"]>0 and effect["t"]>2.
        z["gate_ES05"]=tail is not None and tail>=.015
        gates[f]=z["gate_t"] or z["gate_ES05"]
    exits={}
    for k,z in eflat.items():
        impact,p05=z["delta"]["mean"],z["P05_diff"]
        z["BH_q_pooled10"],z["BH_q_exits6_sensitivity"]=q[k],q6[k]
        z["gate_significance"]=impact is not None and impact>0 and q[k]<.10 and p05>=0.
        z["gate_P05"]=impact is not None and abs(impact)<=.0015 and p05>=.015
        exits[k]=z["gate_significance"] or z["gate_P05"]
    return dict(G0="PASS",G1="PASS" if any(gates.values()) else "FAIL",G2="PASS" if any(exits.values()) else "FAIL",
                G1_by_family={f:"PASS" if v else "FAIL" for f,v in gates.items()},
                G2_by_family_exit={k:"PASS" if v else "TOMBSTONE" for k,v in exits.items()})
