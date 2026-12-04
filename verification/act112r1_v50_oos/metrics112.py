"""Three frozen OOS hypothesis slots and per-account marked attribution."""
from collections import defaultdict
from datetime import date
from math import ceil
import numpy as np

import accounts109r as old
from market111 import BOARDS
import stats111 as stat
from source112 import START
from ledger112 import contributions

SLOTS=("F2_CLEAN_VS_RAW","F3_RESIDUAL_VS_RAW","P1_VS_P0")
STRATA=("ALL",*BOARDS,*(f"R{i}" for i in range(1,6)),"TEMPERATURE_UNKNOWN")


def fees_net(bench,cost):
    return old.net(bench,cost)


def windows(dates):
    y=dates//10000
    return {"OOS":np.flatnonzero(dates>=START),"2024":np.flatnonzero(y==2024),
            "2025":np.flatnonzero(y==2025)}


def es_trade(values):
    a=np.asarray(values,dtype=float)
    a=a[np.isfinite(a)]
    if not len(a):
        return None
    k=ceil(.05*len(a))
    return float(np.mean(np.partition(a,k-1)[:k]))


def daily_returns(nav,initial):
    return np.divide(nav,np.r_[initial,nav[:-1]])-1


def finite(v):
    return stat.val(v)


def nav_stats(dates,daily,ix,anchor):
    p=np.r_[anchor,daily[ix]]
    if len(ix)==0 or not (p>0).all():
        return dict(CAGR=None,cumulative=None,MaxDD=None,Calmar=None)
    n=(date.fromisoformat(str(dates[ix[-1]]))-date.fromisoformat(str(dates[ix[0]]))).days+1
    total=p[-1]/p[0]-1.
    cagr=np.expm1(np.log1p(total)*365.2425/n)
    draw=(1.-p/np.maximum.accumulate(p)).max()
    return dict(CAGR=float(cagr),cumulative=float(total),MaxDD=float(draw),
                Calmar=float(cagr/draw) if draw>0 else None)


def tval(values):
    a=np.asarray(values,dtype=float)
    a=a[np.isfinite(a)]
    if a.size<2 or a.std(ddof=1)==0:
        return None
    return float(a.mean()/a.std(ddof=1)*np.sqrt(a.size))


def named_lists(trades,cost,bench,ix):
    group=defaultdict(list)
    f=old.FEES[cost][1]
    hold=[t for t in trades if ix[0]<=t.d<=ix[-1]]
    for t in hold:
        if t.price is not None:
            group[t.d].append((t.net(f),bench[t.h][t.d]))
    net=np.array([v for vlist in group.values() for v,_ in vlist],dtype=float)
    excess=[stat.avg([r-b for r,b in rlist]) for rlist in group.values()]
    errors=np.array(excess,dtype=float)
    vals=net[net>0]
    lose=net[net<0]
    return dict(matured=len(net),RIGHT_CENSORED_2025=len(hold)-len(net),
                win_rate=float((net>0).mean()) if len(net) else None,
                pnl_ratio=float(vals.mean()/-lose.mean()) if len(vals) and len(lose) else None,
                trade_net_mean=stat.avg(net),trade_net_median=float(np.median(net)) if len(net) else None,
                ES05_trade=es_trade(net),D_excess_mean=stat.avg(errors),D_excess_t=tval(errors),
                D_pair_dates=int(np.isfinite(errors).sum()))


def describe(dates,px,trades,nav,initial,board,temperature,cost,bench):
    pnl,tapes,_,_=contributions(trades,px,len(dates),cost,board,temperature)
    if np.max(abs(initial+np.cumsum(pnl["ALL"])-nav))>5e-6:
        raise ValueError("trade mark attribution does not reconcile account NAV")
    rows={}
    for w,ix in windows(dates).items():
        strata={}
        for group in STRATA:
            cur=nav if group=="ALL" else initial+np.cumsum(pnl[group])
            first=ix[0]
            top=cur[first-1] if first>0 else initial
            strata[group]=nav_stats(dates,cur,ix,top)|named_lists(tapes[group],cost,bench,ix)
        rows[w]=strata
    return dict(periods=rows,NAV=nav.tolist(),strata_pnl_CNY={k:a.tolist() for k,a in pnl.items()})


def trade_ragged(trades,cost,n):
    groups=[[] for _ in range(n)]
    for t in trades:
        if t.price is not None:
            groups[t.d].append(t.net(old.FEES[cost][1]))
    return [np.array(row,dtype=float) for row in groups]


def boot_pair(left,right,ix,samples,*,kind):
    s1=left[ix[0]:ix[-1]+1]
    s2=right[ix[0]:ix[-1]+1]
    if kind=="tail":
        aa=np.concatenate(s1)
        bb=np.concatenate(s2)
        low_a=es_trade(aa)
        low_b=es_trade(bb)
        if low_a is None or low_b is None:
            return dict(theta=None,p=None,ci95=None,valid_draws=0)
        estimate=low_a-low_b
        sizes=[np.array([len(x) for x in s],int) for s in (s1,s2)]
        def pick(source,ids,n):
            out=np.concatenate([source[k] for k in ids if n[k]]) if n[ids].sum() else ()
            return es_trade(out)
    else:
        values=[np.array([x.sum() for x in s]) for s in (s1,s2)]
        num=values[0]-values[1]
        den=np.array([len(x) for x in s1])
        if den.sum()==0:
            return dict(theta=None,p=None,ci95=None,valid_draws=0)
        estimate=float(num.sum()/den.sum())
    qs=np.full(stat.B,np.nan)
    for i,dr in enumerate(samples[:,ix]-ix[0]):
        if kind=="tail":
            a,b=pick(s1,dr,sizes[0]),pick(s2,dr,sizes[1])
            if a is not None and b is not None:
                qs[i]=a-b
        elif den[dr].sum()>0:
            qs[i]=num[dr].sum()/den[dr].sum()
    ok=np.isfinite(qs)
    p=(1+int((~ok|(qs-estimate>=estimate)).sum()))/(stat.B+1)
    return dict(theta=float(estimate),p=p,ci95=np.percentile(qs[ok],[2.5,97.5]).tolist() if ok.any() else None,
                valid_draws=int(ok.sum()))


def tail_dates(ragged,ix):
    records=[(float(v),int(d)) for d in ix for v in ragged[d]]
    n=ceil(.05*len(records))
    return len({d for _,d in sorted(records)[:n]})


def cohort_excess(ragged,bench):
    return np.array([np.mean(r)-b if len(r) and np.isfinite(b) else np.nan
                     for r,b in zip(ragged,bench,strict=True)])


def periods(trades,dates,fee,bench,router,base,shadow):
    ixall=windows(dates)
    samples=stat.sampled_calendar(dates)
    n=len(dates)
    raw,clean=(trade_ragged(trades[k],fee,n) for k in ("F2_RAW","F2_M405_CLEAN"))
    c0=bench[10]
    rr,cc=cohort_excess(raw,c0),cohort_excess(clean,c0)
    f3=[(p,q) for p,q in zip(base,shadow,strict=True) if p.price is not None and q.price is not None]
    native=trade_ragged([p for p,q in f3],fee,n)
    policy=trade_ragged([q for p,q in f3],fee,n)
    out={}
    for w,ix in ixall.items():
        d0,d1=ix[0],ix[-1]
        inc=router["data"]["cand"]
        comp=router["data"]["native"]
        pred=router["data"]["C0_matched"]
        f2=stat.test(cc,ix,samples,rr)
        f3_point=boot_pair(policy,native,ix,samples,kind="trade")
        fp=dict(slot_count=3,rows={
            SLOTS[0]:dict(mean=f2,ES05=boot_pair(clean,raw,ix,samples,kind="tail"),
                          both_D=f2["n_dates"],raw_mature=sum(len(raw[d]) for d in ix),
                          clean_mature=sum(len(clean[d]) for d in ix)),
            SLOTS[1]:dict(mean=f3_point,ES05=boot_pair(policy,native,ix,samples,kind="tail"),
                          paired_mature=sum(len(policy[d]) for d in ix),
                          days_n=sum(len(policy[d])>0 for d in ix),
                          tail_distinct_dates=[tail_dates(x,ix) for x in (native,policy)],
                          unmatched_or_censored=sum(d0<=p.d<=d1 and (p.price is None or q.price is None)
                                                   for p,q in zip(base,shadow,strict=True)),
                          same_entry_exact=True),
            SLOTS[2]:dict(mean=stat.test(inc,ix,samples,comp),
                          ES05=stat.test(inc,ix,samples,comp,tail=True),
                          exposure_days=int(router["exposure_diff"][ix].sum()),
                          matched=stat.test(inc,ix,samples,pred),calendar_days=len(ix))})
        out[w]=fp
    return out


def qvalues(three):
    aux=three["OOS"]["rows"]
    count=(
        aux[SLOTS[0]]["both_D"]>=60 and min(aux[SLOTS[0]]["raw_mature"],aux[SLOTS[0]]["clean_mature"])>=200 and
        all(three[y]["rows"][SLOTS[0]]["both_D"]>=20 for y in ("2024","2025")),
        aux[SLOTS[1]]["paired_mature"]>=200 and aux[SLOTS[1]]["days_n"]>=60 and
        min(aux[SLOTS[1]]["tail_distinct_dates"])>=10 and
        all(three[y]["rows"][SLOTS[1]]["days_n"]>=20 for y in ("2024","2025")),
        aux[SLOTS[2]]["calendar_days"]>=200 and aux[SLOTS[2]]["ES05"]["n_tail"]>=10 and
        all(three[y]["rows"][SLOTS[2]]["exposure_days"]>0 for y in ("2024","2025")))
    p_atoms=[[aux[k][name]["p"] for name in ("mean","ES05")] for k in SLOTS]
    pm=[max(a) if used and all(t is not None for t in a) else None
        for a,used in zip(p_atoms,count,strict=True)]
    values=np.array([1. if r is None else r for r in pm])
    order=np.argsort(values,kind="stable")
    bh=np.minimum.accumulate((values[order]*3/np.arange(1,4))[::-1])[::-1]
    fac=1+1/2+1/3
    q={}
    for j,i in enumerate(order):
        p=pm[i]
        q[SLOTS[i]]=dict(raw_single_sided_p=p,effective_p=float(values[i]),BH_q=float(min(1.,bh[j])),
                         BY_q=float(min(1.,bh[j]*fac)),sample_status="ADEQUATE" if p is not None else "INSUFFICIENT",
                         p_atoms=p_atoms[i])
    return q


def gate(summary,inference,q):
    p0=summary["P0"]["periods"]
    annual=[p0[y]["ALL"]["cumulative"] for y in ("2024","2025")]
    r=p0["OOS"]["ALL"]
    day=p0["OOS"]["daily_equal_weight_market"]["mean_excess"]
    g1=r["CAGR"]>0 and day is not None and day>0 and r["MaxDD"]<=.25 and max(annual)>0 and min(annual)>-.15
    one,two,three=(inference["OOS"]["rows"][k] for k in SLOTS)
    def compare(x,m,e):
        return (x["mean"]["theta"] is not None and x["mean"]["theta"]>=m and
                x["ES05"]["theta"] is not None and x["ES05"]["theta"]>=e)
    g2=compare(one,0.,0.) and one["mean"]["theta"]>0.
    ample=q[SLOTS[1]]["sample_status"]=="ADEQUATE"
    both_pos=compare(two,0.,0.) and two["mean"]["theta"]>0 and two["ES05"]["theta"]>0
    g3=ample and (compare(two,-.002,.01) or (both_pos and q[SLOTS[1]]["BH_q"]<=.1))
    a=q[SLOTS[2]]["raw_single_sided_p"]
    g4=(compare(three,0.,-.002) and three["mean"]["theta"]>0 and a is not None and a<=.05
        and q[SLOTS[2]]["BY_q"]<=.1)
    matched=three["matched"]["p"]
    return dict(G0="PASS", G1="OOS_PASS_P0_BASELINE" if g1 else "OOS_FAIL_P0_BASELINE",
                G2="OOS_PASS_KEEP_F2_M405_CLEAN" if g2 else "OOS_FAIL_REVERT_F2_RAW",
                G3="OOS_PASS_PROMOTE_F3_GUARD" if g3 else "OOS_FAIL_TOMBSTONE",
                G4=("OOS_PASS_PROMOTE_V50_ROUTER" if matched is not None and matched<=.05
                    else "RESEARCH_CANDIDATE_ONLY") if g4 else "OOS_FAIL_TOMBSTONE")
