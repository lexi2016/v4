"""Pure event-level evaluation, matching, bootstrap, FDR and frozen cuts."""
from collections import defaultdict
from math import ceil
import numpy as np

import accounts109r as fees
from market113 import BOARDS, HORIZONS
from signals113 import ARMS

POOLS=("ALL","TOP3","TOP5")
COSTS=(40,0)
STATE=("MATURE","NO_OPEN_OR_ZERO_TURNOVER","ONE_PRICE_UP_BUY_BLOCK","UNKNOWN_ONE_PRICE_BUY_BLOCK",
       "RIGHT_CENSORED_ENTRY","RIGHT_CENSORED_EXIT")
DRAW=5000
BLOCK=5
SEED=6011320261204
Q=(.05,.10,.25,.50,.75,.90,.95)


def fnum(x):
    return float(x) if np.isfinite(x) else None


def p_date_index(dates):
    rng=np.random.Generator(np.random.PCG64(SEED))
    drawn=np.empty((DRAW,len(dates)),np.int16)
    for year in sorted(set(dates//10000)):
        ix=np.flatnonzero(dates//10000==year)
        s=rng.integers(len(ix),size=(DRAW,ceil(len(ix)/BLOCK)))
        whole=(s[:,:,None]+np.arange(BLOCK)[None,None,:])%len(ix)
        drawn[:,ix]=ix[0]+whole.reshape(DRAW,-1)[:,:len(ix)]
    return drawn


def point(v):
    a=np.asarray(v,dtype=float)
    a=a[np.isfinite(a)]
    return float(a.mean()) if len(a) else None


def es_trade(x):
    if not len(x):
        return None
    count=ceil(.05*len(x))
    return float(np.partition(x,count-1)[:count].mean())


def outcomes(t,H):
    m,n=t.size,t.n
    D=np.arange(n)
    a=D+1
    end=a+H
    body=a<n
    state=np.full((m,n),4,np.uint8)
    entry=np.full((m,n),np.nan)
    entry[:,body]=t.op[:,a[body]]
    # State is about the entry-day quote, not today D's tradability.
    state[:,body]=np.where(~t.valid[:,a[body]],1,np.where(t.locked_up[:,a[body]],2,
                   np.where(t.unknown_one_limit[:,a[body]],3,5)))
    due=end<n
    sold=np.full((m,n),n,dtype=np.int32)
    sold[:,due]=t.next_sell[:,end[due]]
    mature=(state==5)&(sold<n)
    state[mature]=0
    # A non-buy execution state must not expose a sale-price observation.
    sold[~mature]=n
    gross=np.full((m,n),np.nan)
    ri,ci=np.nonzero(mature)
    gross[ri,ci]=t.cl[ri,sold[ri,ci]]/entry[ri,ci]
    if (sold[ri,ci]<=a[ci]).any():
        raise ValueError("unexpected same-day or retroactive exit")
    return state,sold,gross


def bench(t,gross,state):
    match=t.valid&(state==0)
    count=match.sum(axis=0)
    r=np.divide(np.where(match,gross,0.).sum(axis=0),count,
                out=np.full(t.n,np.nan),where=count>0)
    return dict(mean_gross=r,n_mature=count,opp=t.valid.sum(axis=0),
                no_buy=(t.valid&np.isin(state,[1,2,3])).sum(axis=0),
                censored=(t.valid&np.isin(state,[4,5])).sum(axis=0))


def daily_mean(d,values,n):
    present=np.isfinite(values)
    sums=np.bincount(d[present],weights=values[present],minlength=n)
    counts=np.bincount(d[present],minlength=n)
    return np.divide(sums,counts,out=np.full(n,np.nan),where=counts>0)


def bootstrap(x,drawn):
    actual=x[np.isfinite(x)]
    if not len(actual):
        return dict(p=None,ci95=None,valid_bootstrap_draws=0)
    theta=float(actual.mean())
    out=np.full(DRAW,np.nan)
    for left in range(0,DRAW,256):
        q=x[drawn[left:left+256]]
        count=np.isfinite(q).sum(axis=1)
        out[left:left+len(q)]=np.divide(np.nansum(q,axis=1),count,out=np.full(len(q),np.nan),where=count>0)
    ok=np.isfinite(out)
    p=(1+int((~ok|(out-theta>=theta)).sum()))/(DRAW+1)
    return dict(p=p,ci95=np.percentile(out[ok],[2.5,97.5]).tolist() if ok.any() else None,
                valid_bootstrap_draws=int(ok.sum()))


def columns(day_rows,cap):
    d,i,r=[],[],[]
    for day,(order,score) in day_rows.items():
        k=len(order) if cap is None else min(cap,len(order))
        d.extend([day]*k)
        i.extend(order[:k])
        r.extend(score[:k])
    return np.array(d,int),np.array(i,int),np.array(r,float)


def summarize(d,state,exits,h,ret,B,n,*,den_days=None):
    eligible=state==0
    values=ret[eligible]
    merits=daily_mean(d[eligible],values-B[d[eligible]],n)
    gains=values[values>0]
    losses=values[values<0]
    trigger=len(np.unique(d))
    return dict(trigger_days=trigger,trigger_day_fraction=trigger/den_days if den_days else None,
                signals=len(d),n=int(eligible.sum()),unfillable_buy_count=int(np.isin(state,[1,2,3]).sum()),
                right_censored_no_entry=int((state==4).sum()),right_censored_no_exit=int((state==5).sum()),
                delayed_exit_count=int((eligible&(exits>d+1+h)).sum()),
                trade_net_mean=point(values),trade_net_median=float(np.median(values)) if len(values) else None,
                win_rate=float((values>0).mean()) if len(values) else None,
                pnl_ratio=float(gains.mean()/-losses.mean()) if len(gains) and len(losses) else None,
                ES05_trade=es_trade(values),D_excess_mean=point(merits),D_paired_dates=int(np.isfinite(merits).sum()),
                state_counts=np.bincount(state,minlength=len(STATE)).tolist()),merits


def available_extrema(t,d,ids,states,cost):
    valid=np.isin(states,[0,5])&(d+2<t.n)
    d,ids=d[valid],ids[valid]
    v=t.valid[ids,d+2]
    d,ids=d[v],ids[v]
    entry=t.op[ids,d+1]
    outputs={}
    for key,data in (("T_plus_2_open",t.op),("T_plus_2_high",t.hi)):
        ratio=fees.net(data[ids,d+2]/entry,cost)
        outputs[key]=dict(n=len(ratio),quantiles=np.quantile(ratio,Q,method="linear").tolist() if len(ratio) else None)
    return outputs


def strata(d,ids,s,x,h,ret,B,t,temp,cost):
    y=t.dates//10000
    cond={"annual":{str(k):(y[d]==k,int((y==k).sum())) for k in range(2019,2024)},
          "board":{name:(t.board[ids]==b,int((t.dates>=20190102).sum()))
                   for b,name in enumerate(BOARDS)},
          "temperature":{f"R{k}":(temp[d]==k,int(((temp==k)&(t.dates>=20190102)).sum())) for k in range(1,6)},
          "G2": {"EX_STAR":(t.board[ids]!=BOARDS.index("STAR"),int((t.dates>=20190102).sum())),
                 "R1_R2":(np.isin(temp[d],[1,2]),int((np.isin(temp,[1,2])&(t.dates>=20190102)).sum())),
                 "R3_R5":(np.isin(temp[d],[3,4,5]),int((np.isin(temp,[3,4,5])&(t.dates>=20190102)).sum()))}}
    return {name:{k:summarize(d[m],s[m],x[m],h,ret[m],B,t.n,den_days=n)[0]
                  for k,(m,n) in cuts.items()} for name,cuts in cond.items()}


def adjust(all_cells):
    for pool in POOLS:
        chosen=[x for x in all_cells if x["pool"]==pool]
        if len(chosen)!=32:
            raise ValueError("fixed FDR universe changed")
        p=np.array([x["p"] if x["p"] is not None else 1. for x in chosen])
        order=np.argsort(p,kind="stable")
        values=np.minimum.accumulate((p[order]*32/np.arange(1,33))[::-1])[::-1]
        harm=(1./np.arange(1,33)).sum()
        for j,i in enumerate(order):
            chosen[i].update(BH_q=float(min(1,values[j])),BY_q=float(min(1,harm*values[j])),effective_p=float(p[i]))


def acceptance(x,cost):
    n=x["trade_net_mean"]
    d=x["D_excess_mean"]
    def ge(v,a):
        return v is not None and v>=a
    annual=sum(ge(r["trade_net_mean"],0.) and r["trade_net_mean"]>0 for r in x["annual"].values())
    x["positive_trade_mean_years"]=annual
    x["G1_ULTRASHORT_ALPHA_PASS"]=(cost==40 and x["pool"] in ("TOP3","TOP5") and ge(n,.003) and d is not None
        and d>0 and x["p"] is not None and x["p"]<.05 and x["BH_q"]<.10 and annual>=4
        and (ge(x["win_rate"],.48) or ge(x["pnl_ratio"],1.25)) and ge(x["ES05_trade"],-.15) and x["n"]>=150)


def order_summary(cells):
    ranked={}
    for pool in ("TOP3","TOP5"):
        choices=[x for x in cells if x["pool"]==pool and x["trade_net_mean"] is not None]
        order=sorted(choices,key=lambda x:(-x["trade_net_mean"],
          -x["D_excess_mean"] if x["D_excess_mean"] is not None else np.inf,ARMS.index(x["arm"]),x["H"]))
        ranked[pool]=[{k:x[k] for k in ("arm","H","n","trade_net_mean","win_rate","D_excess_mean","BH_q",
                         "G1_ULTRASHORT_ALPHA_PASS")} for x in order[:3]]
    return ranked


def evaluate(t,plans,temp,start):
    result={str(k):[] for k in COSTS}
    top5={k:{int(d-start):[[int(i),float(s)] for i,s in zip(ids[:5],score[:5],strict=True)]
             for d,(ids,score) in rows.items()} for k,rows in plans.items()}
    execution_top={}
    C0={}
    D_seen=np.arange(start,t.n)
    draws=p_date_index(t.dates[start:])
    total_same_day=0
    for H in HORIZONS:
        s,x,r=outcomes(t,H)
        b=bench(t,r,s)
        C0[H]={k:[fnum(v) if a.dtype.kind=="f" else int(v) for v in a[start:]]
               for k,a in b.items()}
        execution_top[H]={k:{d-start:[[int(s[i,d]),int(x[i,d]-start) if s[i,d]==0 else None,fnum(r[i,d])]
                              for i in ids[:5]] for d,(ids,_) in z.items()} for k,z in plans.items()}
        for arm in ARMS:
            for pool,cap in (("ALL",None),("TOP3",3),("TOP5",5)):
                d,i,score=columns(plans[arm],cap)
                st,ex,rt=(xs[i,d] for xs in (s,x,r))
                total_same_day+=int(((st==0)&(ex==d+1)).sum())
                for cost in COSTS:
                    net=fees.net(rt,cost)
                    c0=fees.net(b["mean_gross"],cost)
                    row,merits=summarize(d,st,ex,H,net,c0,t.n,den_days=len(D_seen))
                    row.update(strata(d,i,st,ex,H,net,c0,t,temp,cost))
                    row.update(bootstrap(merits[start:],draws),arm=arm,H=H,pool=pool)
                    if H==1:
                        row["T_plus_2_excursion"]=available_extrema(t,d,i,st,cost)
                    result[str(cost)].append(row)
    for key,z in result.items():
        adjust(z)
        for row in z:
            acceptance(row,int(key))
    return dict(cells=result,benchmarks_by_H=C0,top5_ranked=top5,top5_executions_by_H=execution_top,
                same_day_buy_sell_count=total_same_day,ranked_40bp=order_summary(result["40"]),
                G1_qualifiers=[{k:r[k] for k in ("arm","pool","H","trade_net_mean","D_excess_mean","BH_q","n")}
                              for r in result["40"] if r["G1_ULTRASHORT_ALPHA_PASS"]])
