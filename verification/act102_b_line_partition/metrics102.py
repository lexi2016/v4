"""Pre-registered whole natural-month bootstrap and non-portfolio cohort metrics."""
from math import fsum

import numpy as np

from partition102 import FAMILIES,GROUPS,HORIZON,REASONS,RETURN_STATUS,LEGACY,net_outcome,require

SEED,B=20261203,2000
WINDOWS={"main":20190102,"pft":20200117}
NO_STATUS=("FALSE","TRUE","RIGHT_CENSORED_FEWER_THAN_3_EFFECTIVE","D_CLOSE_UNAVAILABLE")
YEAR=tuple(range(2019,2024))


def numbers(rows,layout,dates,family,bp,market):
    dtype=[("event",np.int32),("day",np.int32),("month",np.int32),("year",np.int16),("R",np.uint8),
           ("subtype",np.uint8),("reasons",np.uint16),("no",np.uint8),("status",np.uint8),
           ("net",np.float64),("all_a",np.float64)]
    out=np.empty(len(rows),dtype=dtype)
    h=HORIZON[family]
    for i,(event,rank,mask,g,why) in enumerate(rows):
        row=layout["events"][event]
        d,_,r=row[:3]
        D=dates[d]
        status,net,bench=net_outcome(row,h,bp,market)
        require(status!=0 or (np.isfinite(net) and np.isfinite(bench)),"nominal outcome lacks executable benchmark")
        out[i]=(event,d,D//100,D//10000,r,g,why,row[11],status,np.nan if net is None else net,
                np.nan if bench is None else bench)
    return out


def counts(x,names):
    return {k:int(np.count_nonzero(x==i)) for i,k in enumerate(names)}


def stat(v):
    effective=v[v["status"]==0]
    net=effective["net"]
    ex=net-effective["all_a"]
    ups=net[net>0.]
    downs=net[net<0.]
    mean=lambda values:float(np.mean(values)) if len(values) else None
    no_known=int(np.count_nonzero(v["no"]<=1))
    no_true=int(np.count_nonzero(v["no"]==1))
    n=len(v)
    return dict(rows=n,nominal_pairs=len(effective),endpoint_status=counts(v["status"],RETURN_STATUS),
                mean_net=mean(net),mean_excess=mean(ex),mean_matched_all_A_net=mean(effective["all_a"]),
                net_win=mean(net>0.),payoff=(-float(np.mean(ups)/np.mean(downs)) if len(ups) and len(downs) else None),
                ES05_trade=LEGACY.es05(net),NO_CONFIRM=counts(v["no"],NO_STATUS),
                no_confirm_observed=no_known,no_confirm_true=no_true,
                no_confirm_rate=no_true/no_known if no_known else None)


def branches(data):
    population=len(data)
    groups={}
    for i,g in enumerate(GROUPS):
        v=data[data["subtype"]==i]
        item=stat(v)
        item["share"]=len(v)/population if population else None
        if i==2:
            masks=v["reasons"].tolist()
            require(all(m>0 for m in masks),"UNKNOWN has no frozen reason")
            item["primary_reasons"]={r:sum(((m&-m).bit_length()-1)==j for m in masks) for j,r in enumerate(REASONS)}
            item["all_reasons"]={r:sum(bool(m&(1<<j)) for m in masks) for j,r in enumerate(REASONS)}
        groups[g]=item
    require(sum(a["rows"] for a in groups.values())==population,"partition incomplete")
    return groups


def month_rows(v,*,confirm):
    months=[]
    for m in np.unique(v["month"]):
        mask=v[v["month"]==m]
        sums=[]
        for g in (0,1):
            current=mask[mask["subtype"]==g]
            if confirm:
                known=current[current["no"]<=1]
                sums.extend([len(known),int(np.count_nonzero(known["no"]==1))])
            else:
                executable=current[current["status"]==0]
                sums.extend([len(executable),fsum(executable["net"]-executable["all_a"])])
        months.append([int(m),*sums])
    return months


def inversion(result,est,*,positive_direction,inverse_direction):
    def ci(sample,estimate):
        if not len(sample):
            return dict(estimate=estimate,one_sided_lower95=None,ci95=[None,None])
        q=np.quantile(sample,[.025,.05,.975],method="linear")
        return dict(estimate=estimate,one_sided_lower95=float(q[1]),ci95=[float(q[0]),float(q[2])])
    return {positive_direction:ci(result,est),
            inverse_direction:ci(-result,-est if est is not None else None)}


def bootstrap(months,*,mode,confirm):
    arr=np.asarray([r[1:] for r in months],dtype=float).reshape((-1,4))
    paired=(arr[:,0]>0)&(arr[:,2]>0)
    eligible=(arr[:,0]>0)|(arr[:,2]>0)
    rng=np.random.default_rng(SEED)
    flip=-1 if confirm else 1
    if mode=="PAIRED_EQUAL_MONTH":
        sub=arr[paired]
        by_month=flip*(sub[:,1]/sub[:,0]-sub[:,3]/sub[:,2])
        n=len(by_month)
        estimate=float(np.mean(by_month)) if n else None
        draws=by_month[rng.integers(0,n,(B,n))].mean(axis=1) if n else np.empty(0)
    elif mode=="POOLED_ROW_CLUSTER":
        sub=arr[eligible]
        n=len(sub)
        total=np.sum(sub,axis=0)
        estimate=float(flip*(total[1]/total[0]-total[3]/total[2])) if total[0]>0 and total[2]>0 else None
        if n and estimate is not None:
            a,ca,b,cb=sub[rng.integers(0,n,(B,n))].sum(axis=1).T
            ok=(a>0)&(b>0)
            draws=flip*(ca[ok]/a[ok]-cb[ok]/b[ok])
        else:
            draws=np.empty(0)
    else:
        raise ValueError("unknown bootstrap estimand")
    names=("PULL_MINUS_STRONG","STRONG_MINUS_PULL") if confirm else ("STRONG_MINUS_PULL","PULL_MINUS_STRONG")
    return dict(mode=mode,seed=SEED,requested_draws=B,usable_draws=len(draws),unusable_draws=B-len(draws),
                included_months=n,paired_months=int(np.count_nonzero(paired)),either_subtype_months=int(np.count_nonzero(eligible)),
                evaluated_months=len(months),resamples=inversion(draws,estimate,positive_direction=names[0],inverse_direction=names[1]))


def gate_result(cluster,*,confirm):
    expected="PULL_MINUS_STRONG" if confirm else "STRONG_MINUS_PULL"
    inverse="STRONG_MINUS_PULL" if confirm else "PULL_MINUS_STRONG"
    q=cluster["resamples"]
    low=q[expected]["one_sided_lower95"]; reverse=q[inverse]["one_sided_lower95"]
    status="PASS" if low is not None and low>0 else "FAIL"
    return dict(status=status,registered_direction=expected,
                note=("SIGN_REVERSED_OBSERVATION" if reverse is not None and reverse>0 else
                      "NO_ESTIMABLE_INTERVAL" if low is None else None))


def summarize(data,dates,first):
    d=dates.index(first)
    v=data[data["day"]>=d]
    m1=month_rows(v,confirm=False)
    m2=month_rows(v,confirm=True)
    a=bootstrap(m1,mode="PAIRED_EQUAL_MONTH",confirm=False)
    b=bootstrap(m2,mode="POOLED_ROW_CLUSTER",confirm=True)
    year={str(y):branches(v[v["year"]==y]) for y in YEAR}
    temp={f"R{r}":branches(v[v["R"]==r]) for r in range(1,6)}
    c={g:{x:stat(v[(v["subtype"]==i)&(v["no"]==j)]) for j,x in enumerate(NO_STATUS)}
       for i,g in enumerate(GROUPS[:2])}
    return dict(total=len(v),subtypes=branches(v),year_by_subtype=year,temperature_by_subtype=temp,
                conditional_NO_CONFIRM_outcomes=c,
                M1=dict(month_sufficient_columns=["month","strong_n","strong_sum_excess","pull_n","pull_sum_excess"],
                        monthly=m1,primary=a,sensitivity=bootstrap(m1,mode="POOLED_ROW_CLUSTER",confirm=False),
                        evaluation=gate_result(a,confirm=False)),
                M2=dict(month_sufficient_columns=["month","strong_valid","strong_hit","pull_valid","pull_hit"],
                        monthly=m2,primary=b,sensitivity=bootstrap(m2,mode="PAIRED_EQUAL_MONTH",confirm=True),
                        evaluation=gate_result(b,confirm=True)))


def signed_head(doc,bp):
    cash=doc["account_audits"][str(bp)]["F3-ALLK5"]["cash"]
    fills=[(D,c) for D,_,_,c,_ in cash["entry_rows"]]
    approvals=[(D,c) for D,_,_,placed,_ in cash["approvals"] for c,_ in placed]
    require(len(set(fills))==len(fills) and len(set(approvals))==len(approvals) and set(fills)<=set(approvals),
            "ACT101 K5 signed open/approval identity failed")
    return set(fills),set(approvals)


def head_overlap(f3,layout,dates,first,signed):
    d=dates.index(first)
    v=f3[f3["day"]>=d]
    event=layout["events"]; codes=layout["tickers"]
    keys=[(dates[event[i][0]],codes[event[i][1]]) for i in v["event"]]
    require(len(set(keys))==len(keys),"F3 raw pool repetition")
    result={}
    for label,ref in zip(("ACT101_actual_open_fills","ACT101_ordered_approvals"),signed,strict=True):
        scope={x for x in ref if x[0]>=first}
        require(scope<=set(keys),"signed K5 identity came from outside raw F3 scope")
        is_head=np.array([key in scope for key in keys],dtype=bool)
        r=dict(all_F3_count=len(keys),signed_head_count=len(scope),join_count=int(is_head.sum()),by_subtype={})
        for i,g in enumerate(GROUPS):
            sub=v["subtype"]==i
            shared=sub&is_head
            ng=int(sub.sum()); nb=int(shared.sum()); nh=len(scope)
            r["by_subtype"][g]=dict(subtype_n=ng,head_n=nh,intersection=nb,
                                     overlap_as_fraction_of_subtype=(nb/ng if ng else None),
                                     overlap_as_fraction_of_head=(nb/nh if nh else None),
                                     head=stat(v[shared]),nonhead=stat(v[sub&~is_head]))
        result[label]=r
    return result
