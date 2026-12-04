"""ACT117 frozen evaluation, cost pressure, tails and complete calendar inference."""
from collections import Counter
from hashlib import sha256
from math import ceil

import numpy as np

import signals117 as sig

POOLS=(("ALL",None),("TOP3",3),("TOP5",5))
HORIZONS=(2,3,5)
COSTS=(40,60,0)
BUCKETS=("R1_R2","R3","R4_R5")
ERAS=((20150105,20181231,"2015_2018"),(20190101,20221231,"2019_2022"),(20230101,20251231,"2023_2025"))
STATES=("MATURE","ENTRY_UNOBSERVED_OR_ZERO","ONE_PRICE_LIMIT_UP_BUY_DENIED",
        "UNKNOWN_ONE_PRICE_BUY_DENIED","ENTRY_AFTER_CUTOFF","TARGET_AFTER_CUTOFF",
        "DUE_EXIT_UNSETTLED_AT_CUTOFF","CAP_ABOVE_2PCT","CAP_REFERENCE_UNKNOWN")
ENTERED=(0,5,6)
SEED=20261205
REPS=5000
BLOCK=5
SLOTS=18
HALF=756
CAP="B2_EX_STAR_LIMIT_CAP"


def finite(x):
    return float(x) if np.isfinite(x) else None


def avg(x):
    z=x[np.isfinite(x)]
    return float(z.mean()) if len(z) else None


def settlement(t,H,cap_ratio=None):
    """R01 counts the entry session as day 1, so target at signal index + H."""
    d=np.arange(t.n)
    have=d+1<t.n
    due=d+H<t.n
    s=np.full((t.size,t.n),4,np.uint8)
    entry=t.op[:,d[have]+1]
    valid=t.valid[:,d[have]+1]
    s[:,have]=np.where(~valid,1,np.where(t.locked_up[:,d[have]+1],2,
                 np.where(t.unknown_one_limit[:,d[have]+1],3,5)))
    x=np.full(s.shape,t.n,dtype=np.int32)
    x[:,due]=t.next_sell[:,d[due]+H]
    s[:,due]=np.where(s[:,due]==5,6,s[:,due])
    if cap_ratio is not None:
        s[np.isin(s,ENTERED)&~np.isfinite(cap_ratio)]=8
        s[np.isin(s,ENTERED)&(cap_ratio>1.02)]=7
    mature=(s==6)&(x<t.n)
    s[mature]=0
    x[~mature]=t.n
    m,di=np.where(mature)
    if np.any(x[m,di]<=di+1):
        raise AssertionError("same-day sale")
    g=np.full(s.shape,np.nan)
    g[m,di]=t.cl[m,x[m,di]]/entry[m,di]-1.
    return s,x,g


def daily(d,v,n):
    ok=np.isfinite(v)
    count=np.bincount(d[ok],minlength=n)
    sums=np.bincount(d[ok],weights=v[ok],minlength=n)
    return np.divide(sums,count,out=np.full(n,np.nan),where=count>0)


def peer(features,market):
    s,_,gross=market
    mask=features&(s==0)
    n=mask.sum(axis=0)
    return np.divide(np.where(mask,gross,0.).sum(axis=0),n,out=np.full(mask.shape[1],np.nan),where=n>0),n


def trades(by_day,cap):
    ds,ids=[],[]
    for d,q in by_day.items():
        q=q if cap is None else q[:cap]
        ds.extend([d]*len(q))
        ids.extend(q)
    return np.asarray(ds,dtype=np.int32),np.asarray(ids,dtype=np.int32)


def overlap(a,b,cap,bucket):
    inter,na,nb,both=0,0,0,0
    for d in np.flatnonzero(bucket):
        x=a.get(d,np.empty(0,dtype=np.int32))
        y=b.get(d,np.empty(0,dtype=np.int32))
        if cap is not None:
            x,y=x[:cap],y[:cap]
        na+=len(x)
        nb+=len(y)
        both+=bool(len(x) and len(y))
        inter+=len(np.intersect1d(x,y,assume_unique=True))
    size=na+nb-inter
    return dict(candidate_intents=na,B2_intents=nb,intersection=inter,joint_signal_days=both,
                candidate_share=inter/na if na else None,B2_share=inter/nb if nb else None,
                Jaccard=inter/size if size else None)


def weighted(v,mask,weights):
    use=np.isfinite(v)&mask
    return float(np.average(v[use],weights=weights[use])) if use.any() else None


def stats(t,d,ids,s,x,g,fee,primary,matched,D,clock,weights,H):
    n=len(d)
    observed=s!=4
    actual=np.isin(s,ENTERED)
    mat=s==0
    y=g[mat]-fee/10000
    dates=d[mat]
    queue=daily(dates,y,t.n)
    # Return over the full same-D eligible population under identical dates and holding rules.
    p=primary-fee/10000
    contrast=matched-fee/10000
    avg_excess=queue-p
    match_excess=queue-contrast
    positive=y[y>0]
    negative=y[y<0]
    planned_elapsed=x[mat]-dates
    dx=dict(sorted(Counter(map(int,planned_elapsed)).items()))
    slices={}
    for lo,hi,era in ERAS:
        day=(t.dates>=lo)&(t.dates<=hi)
        cut=day[dates]
        count=int(cut.sum())
        slices[era]=dict(n=count,net_mean=avg(y[cut]),D_excess_mean=avg(avg_excess[day]),
                          matched_domain_D_excess=avg(match_excess[day]),signal_days=int(np.unique(d[day[d]]).size),
                          matured_signal_days=int(np.unique(dates[cut]).size),
                          matured_delayed=int((planned_elapsed[cut]>H).sum()))
    # Signal first; an interval with no strategy signal but observable market remains in its bootstrap calendar.
    c=np.bincount(s,minlength=len(STATES))
    r=dict(n=int(mat.sum()),intents=n,signal_days=int(np.unique(d).size),matured_D=int(np.unique(dates).size),
        paired_D=int(np.isfinite(avg_excess).sum()),
        execution_rate=float(actual.sum()/observed.sum()) if observed.any() else None,
        entered=int(actual.sum()),unmatured_target_beyond=int(c[5]),unmatured_due_unsettled=int(c[6]),
        state_counts=c.tolist(),trade_net_mean=avg(y),daily_net_mean=avg(queue),
        weighted_daily_net_mean_756=weighted(queue,D,weights),D_excess_mean=avg(avg_excess),
        weighted_D_excess_mean_756=weighted(avg_excess,D,weights),matched_domain_D_excess=avg(match_excess),
        win_rate=float((y>0).mean()) if len(y) else None,
        payoff_ratio=float(positive.mean()/-negative.mean()) if len(positive) and len(negative) else None,
        ES05_trade=fractional_es(y),H_planned=H,H_actual_count=dx,
        H_actual_avg=float(planned_elapsed.mean()) if len(planned_elapsed) else None,
        mature_delayed=int((planned_elapsed>H).sum()),era=slices)
    # Two-day availability and exact H by terminal state are independently reconciled before packing.
    assert int(c.sum())==n and int(c[0])==sum(dx.values()) and not np.any(planned_elapsed<H)
    return r,queue,avg_excess[clock:]


def fractional_es(y):
    if not len(y):
        return None
    m=.05*len(y)
    k=int(m)
    low=np.partition(y,min(k,len(y)-1))
    return float((low[:k].sum()+(m-k)*low[k])/m)


def block_weights(n):
    assert n>=BLOCK
    g=np.random.Generator(np.random.PCG64(SEED))
    s=g.integers(0,n-BLOCK+1,size=(REPS,ceil(n/BLOCK)),dtype=np.int32)
    row=(s[:,:,None]+np.arange(BLOCK,dtype=np.int32)).reshape(REPS,-1)[:,:n]
    weights=np.asarray([np.bincount(draw,minlength=n) for draw in row],dtype=float)
    return weights,sha256(row.tobytes()).hexdigest()


def bootstrap(samples,weights):
    X=np.asarray(samples,dtype=float).T
    M=np.isfinite(X)
    filled=np.where(M,X,0.)
    n=M.sum(axis=0)
    theta=np.divide(filled.sum(axis=0,dtype=float),n,out=np.full(len(n),np.nan),where=n>0)
    total=weights@filled
    count=weights@M.astype(float)
    draws=np.divide(total,count,out=np.full(total.shape,np.nan),where=count>0)
    answer=[]
    for j,v in enumerate(theta):
        if not np.isfinite(v):
            answer.append(dict(p_raw=None,bootstrap_ci95=None,valid_draws=0))
            continue
        z=draws[:,j]
        ok=np.isfinite(z)
        p=(1+int((~ok|(z-v>=v)).sum()))/(REPS+1)
        answer.append(dict(p_raw=p,bootstrap_ci95=np.percentile(z[ok],[2.5,97.5]).tolist() if ok.any() else None,
                           valid_draws=int(ok.sum())))
    return answer


def adjust(rows):
    assert len(rows)==SLOTS
    order=sorted(rows,key=lambda r:(1. if r["p_raw"] is None else r["p_raw"],r["arm"],r["H"]))
    pp=np.array([r["p_raw"] if r["p_raw"] is not None else 1. for r in order])
    holm=np.minimum(1.,np.maximum.accumulate(pp*np.arange(SLOTS,0,-1)))
    bh=np.minimum(1.,np.minimum.accumulate((pp*SLOTS/np.arange(1,SLOTS+1))[::-1])[::-1])
    for r,h,b in zip(order,holm,bh,strict=True):
        r.update(Holm_p=float(h),BH_q=float(b),FDR_family_size=SLOTS)


def correlation(a,b):
    use=np.isfinite(a)&np.isfinite(b)
    x,y=a[use],b[use]
    out=None
    if len(x)>=2 and np.ptp(x)>0 and np.ptp(y)>0:
        out=float(np.corrcoef(x,y)[0,1])
    return dict(paired_D=len(x),Pearson=out)


def evaluate(t,plans,groups,temperature,start,ledger):
    regimes=dict(zip(BUCKETS,(np.isin(temperature,[1,2]),temperature==3,np.isin(temperature,[4,5])),strict=True))
    for m in regimes.values():
        m[:start]=False
    weights=np.exp2((np.arange(t.n)-t.n+1)/HALF)
    bootstrap_indices,boothash=block_weights(t.n-start)
    stocks={lane:{arm:{p:trades(q,cap) for p,cap in POOLS} for arm,q in by_arm.items()}
            for lane,by_arm in plans.items()}
    result={lane:{str(f):[] for f in COSTS} for lane in plans}
    supplemental={str(f):[] for f in COSTS}
    benchmark={}
    tests=[]
    test_rows=[]
    overlap_rows={}
    for lane,arms in plans.items():
        overlap_rows[lane]={b:{p:{arm:overlap(arms[arm],arms[sig.ARMS[0]],k,mask) for arm in sig.ARMS[1:]}
                            for p,k in POOLS} for b,mask in regimes.items()}
    opening=sig.act115.opening_ratio(t)
    for H in HORIZONS:
        general=settlement(t,H)
        capped=settlement(t,H,opening)
        for lane,elig in groups.items():
            for eval_tag,main in (("UNFILTERED",general),("CAP",capped)):
                cp,cpn=peer(elig[0],main)
                cm,cmn=peer(elig[1],main)
                if eval_tag=="CAP":
                    unc,_=peer(elig[0],general)
                marker=f"{lane}/{eval_tag}/H{H}"
                benchmark[marker]=dict(full_A_mature=cpn[start:].tolist(),domain_mature=cmn[start:].tolist(),
                    full_A_gross=[finite(v) for v in cp[start:]],domain_gross=[finite(v) for v in cm[start:]])
                choice=sig.ARMS if eval_tag=="UNFILTERED" else sig.ARMS[:1]
                for b,mask in regimes.items():
                    q_by_arm={}
                    local_rows=[]
                    for arm in choice:
                        d_all,i_all=stocks[lane][arm]["ALL"]
                        subset=mask[d_all]
                        d0,i0=d_all[subset],i_all[subset]
                        ledger(lane,b,arm if eval_tag=="UNFILTERED" else CAP,H,d0,i0,
                               main[0][i0,d0],main[1][i0,d0])
                        for p,cap in POOLS:
                            d,i=stocks[lane][arm][p]
                            use=mask[d]
                            d,i=d[use],i[use]
                            state,exit,g=(a[i,d] for a in main)
                            for fee in COSTS:
                                row,q,delta=stats(t,d,i,state,exit,g,fee,cp,cm,mask,start,weights,H)
                                row.update(bucket=b,pool=p,arm=arm if eval_tag=="UNFILTERED" else CAP,H=H,fee=fee,universe_tier=lane)
                                if eval_tag=="CAP":
                                    row["unfiltered_fullA_D_excess"]=avg(q-(unc-fee/10000))
                                    supplemental[str(fee)].append(row)
                                else:
                                    result[lane][str(fee)].append(row)
                                    if fee==40:
                                        q_by_arm[arm,p]=q
                                        local_rows.append(row)
                                        if lane=="AMOUNT_150M":
                                            tests.append(delta)
                                            test_rows.append(row)
                    for rr in local_rows:
                        arm,p=rr["arm"],rr["pool"]
                        if arm!=sig.ARMS[0]:
                            rr["orthogonality"]=overlap_rows[lane][b][p][arm]
                            rr["B2_daily_queue_correlation"]=correlation(q_by_arm[arm,p],q_by_arm[sig.ARMS[0],p])
    for rr,inf in zip(test_rows,bootstrap(tests,bootstrap_indices),strict=True):
        rr.update(inf)
    for b in BUCKETS:
        for p,_ in POOLS:
            adjust([x for x in result["AMOUNT_150M"]["40"] if x["bucket"]==b and x["pool"]==p])
    return dict(cells=result,supplemental_B2_cap=supplemental,benchmark=benchmark,
                regimes={b:dict(exchange_days=int(m.sum()),episodes=int((m&~np.r_[False,m[:-1]]).sum()),
                    signal_dates={a:int(sum(m[d] for d in plans["AMOUNT_150M"][a])) for a in sig.ARMS})
                    for b,m in regimes.items()},shared_block_indices_sha256=boothash,
                verdict=gate(result["AMOUNT_150M"]))


def gate(primary):
    base=primary["40"]
    stress={(x["bucket"],x["arm"],x["pool"],x["H"]):x for x in primary["60"]}
    qualified={b:{} for b in BUCKETS}
    for r in base:
        arm,b,p,h=(r[x] for x in ("arm","bucket","pool","H"))
        r["G1_eligible"]=arm!=sig.ARMS[0] and p in ("TOP3","TOP5") and h in (3,5)
        near=r["era"]["2023_2025"]
        r["near_dual_negative"]=near["net_mean"] is not None and near["net_mean"]<0 and (
             near["D_excess_mean"] is not None and near["D_excess_mean"]<0)
        if not r["G1_eligible"]:
            continue
        total,weighted_,latest=r["trade_net_mean"],r["weighted_daily_net_mean_756"],near["net_mean"]
        excess=r["D_excess_mean"]
        ov=r["orthogonality"]["candidate_share"]
        pressure=stress[b,arm,p,h]["trade_net_mean"]
        checks=dict(whole_weighted_near_positive=all(x is not None and x>0 for x in (total,weighted_,latest)),
                    Holm_excess=excess is not None and excess>0 and r["p_raw"] is not None and r["Holm_p"]<.05,
                    orthogonality=ov is not None and ov<.15,reported_60bp=pressure is not None)
        r["G1_checks"]=checks
        r["G1_status"]=("THIN_EDGE_PASS" if pressure<0 else "PASS") if all(checks.values()) else "FAIL"
        if all(checks.values()):
            key=(-min(total,weighted_,latest),r["Holm_p"],arm,p,h)
            prior=qualified[b].get(arm)
            if prior is None or key<prior[0]:
                qualified[b][arm]=(key,r)
    winner={}
    for b,q in qualified.items():
        winner[b]=[dict(arm=r["arm"],pool=r["pool"],H=r["H"],G1=r["G1_status"],whole=r["trade_net_mean"],
                         weighted=r["weighted_daily_net_mean_756"],near=r["era"]["2023_2025"]["net_mean"],
                         excess=r["D_excess_mean"],Holm_p=r["Holm_p"],overlap=r["orthogonality"]["candidate_share"])
                   for _,r in sorted(q.values(),key=lambda z:z[0])[:2]]
    return dict(bucket_top2=winner,promoted={b:sorted(v) for b,v in qualified.items()},
                PRUNE_ELIMINATE=[a for a in sig.ARMS[1:] if all(a not in x for x in qualified.values())],
                M6="SKIPPED_MISSING_PIT_TURNOVER")
