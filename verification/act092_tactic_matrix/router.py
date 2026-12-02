"""Predeclared exact-cell, prior-maturity rule selection and matched paper book."""
from collections import Counter
from math import ceil
from datetime import date

import numpy as np

from matrix import PROFILES, Q, SHORT, TEMP, paired_values, seasons, temp
from native import COMPLETE, EVENT, HORIZON, LEGACY, UNKNOWN, shadow

STATIC_IND = "STATIC_IND_BASE"
STATIC_TIE = "STATIC_TIE_HABIT"
STATIC_ELITE = "STATIC_ELITE_REGIME"
DYNAMIC = "DYNAMIC_REGIME_SEASON_ROUTER"
ARMS = (STATIC_IND,STATIC_TIE,STATIC_ELITE,DYNAMIC)
VALID_HABITS = (("rank",3),("big",3),("support",3))
AMP_CHOICES = tuple(range(4))


def past_mature(events, days, y):
    done=events[events["status"]==COMPLETE]
    d=done["d"].astype(int)
    cutoff=y*10000+101
    if np.any(d+HORIZON>=len(days)):
        raise ValueError("completed event exceeds exact nominal observation window")
    return done[(days[d]<cutoff)&(days[d+HORIZON]<cutoff)]


def score_observed(events,n,bench,days):
    done, _, pos, day_values = paired_values(events,n,bench,LEGACY.COSTS[40])
    if not len(pos):
        return None
    daily_excess=day_values-bench[pos]
    return dict(excess=float(daily_excess.mean()),trades=int(len(done)),days=int(len(pos)),
                last_signal_D=int(days[pos[-1]]),last_maturity=int(days[pos[-1]+HORIZON]),
                net=float(day_values.mean()),same_date_benchmark=float(np.mean(bench[pos])))


def filter_profile(events, amp, habit, bin_id):
    selected = events
    if amp is not None:
        selected = selected[selected["amp"]==amp]
    if habit is not None:
        selected = selected[selected[habit]==bin_id]
    return selected


def profile(events,n,bench,days):
    primary = (None,None,None)
    grid = [primary]
    grid += [(None,k,i) for k,num in VALID_HABITS for i in range(num)]
    for amp in AMP_CHOICES:
        grid.append((amp,None,None))
        grid += [(amp,k,i) for k,num in VALID_HABITS for i in range(num)]
    scores = []
    for i,(amp,k,bin_id) in enumerate(grid):
        evidence=score_observed(filter_profile(events,amp,k,bin_id),n,bench,days)
        if evidence is not None:
            scores.append((i,(amp,k,bin_id),evidence))
    if not scores:
        raise ValueError("observed independent tactic unexpectedly has empty fixed profile grid")
    # Fixed order means ANY×ANY wins an exact tie. Every non-ANY candidate
    # needs an observed paired day, but there is no extra sample threshold.
    i,(amp,k,bin_id), s=min(scores,key=lambda x:(-x[2]["excess"],
                                               sum(k is not None for k in x[1][:2]),x[0]))
    return dict(amp=amp,habit=k,habit_bin=bin_id,training=s,grid_index=i,evaluated=len(grid),
                observed_profiles=len(scores),
                amp_label=PROFILES["amp"][amp] if amp is not None else "ANY",
                habit_label=PROFILES[k][bin_id] if k is not None else "ANY")


def build_rules(events, days, temp_bins, bench40):
    dm=np.asarray(days)
    n=len(dm)
    _,_,quarter=seasons(dm)
    books={}
    output={}
    for y in range(2020,2024):
        observed=past_mature(events,dm,y)
        coords={}
        for q in range(4):
            for t in range(4):
                tag=f"{Q[q]}/{TEMP[t]}"
                if t==3:
                    coords[tag]=dict(status="HIGH_OBSERVATION_ONLY",selected=[],all_tactic_scores={})
                    continue
                mask=(quarter[observed["d"]]==q)&(temp_bins[observed["d"]]==t)
                cell=observed[mask]
                training={i:cell[cell["tactic"]==i] for i in range(len(SHORT))}
                s={i:score_observed(e,n,bench40,dm) for i,e in training.items()}
                available=[(i,x) for i,x in s.items() if x is not None]
                top=sorted(available,key=lambda z:(-z[1]["excess"],z[0]))[:2]
                chosen=[]
                for i,tactic_stats in top:
                    pick=profile(training[i],n,bench40,dm)
                    if pick["training"]["last_maturity"]>=y*10000+101 or tactic_stats["last_signal_D"]>=y*10000+101:
                        raise ValueError("router lineage matured in the year traded")
                    chosen.append(dict(tactic=SHORT[i],tactic_bit=i,profile=pick,tactic_training=tactic_stats))
                books[(y,q,t)]=chosen
                coords[tag]=dict(status="OBSERVED_EXACT_CELL" if chosen else "NO_OBSERVED_PRIOR_CELL",
                                 selected=chosen,all_tactic_scores={SHORT[i]:x for i,x in s.items()},
                                 contributing_tactic_events=len(cell),
                                 first_signal_D=int(np.min(dm[cell["d"]])) if len(cell) else None,
                                 last_signal_D=int(np.max(dm[cell["d"]])) if len(cell) else None,
                                 last_exit=int(np.max(dm[cell["d"]+HORIZON])) if len(cell) else None)
        output[str(y)]=dict(freeze_exclusive_not_after=y*10000+101,complete_prior_events=len(observed),cells=coords)
    return books,output


def planned(events, codes, days, temp_bins, books, pft_start=20200117):
    years,_,quarter=seasons(days)
    order=np.argsort(events["d"],kind="stable")
    ordered=events[order]
    endpoints=np.searchsorted(ordered["d"],np.arange(len(days)+1),side="left")
    tape=[]
    audit=Counter()
    for d,day in enumerate(days):
        if day<pft_start or temp_bins[d]==3:
            tape.append([])
            continue
        choices=books.get((int(years[d]),int(quarter[d]),int(temp_bins[d])),())
        if not choices:
            audit["no_observed_rule_dates"]+=1
            tape.append([])
            continue
        e=ordered[endpoints[d]:endpoints[d+1]]
        available=[]
        chosen=set()
        for r in choices:
            tactic=r["tactic_bit"]
            p=r["profile"]
            cohort=filter_profile(e[e["tactic"]==tactic],p["amp"],p["habit"],p["habit_bin"])
            for row in cohort[np.lexsort((cohort["stock"],cohort["shape"]))]:
                s=int(row["stock"])
                if s in chosen:
                    audit["duplicate_same_day_cross_tactic_dedup"]+=1
                    continue
                # Signal-side uses only D eligibility and the locked rule.
                # In particular, status and ratio (forward observations) do not
                # participate in this filter or the order.
                v=float(row["shape"])
                if not np.isfinite(v) or v<0:
                    raise ValueError("router encountered inadmissible signal-date shape")
                chosen.add(s)
                available.append((d,codes[s],1<<tactic,v))
                audit[f"routed_{SHORT[tactic]}_candidates"]+=1
        audit["routed_signal_dates"]+=bool(available)
        tape.append(available)
    return tape,dict(audit)


def shortlist(batch,d,held,prices,mapping,last_selected,ind,qgqm,rejected):
    """Respect already locked dynamic order while enforcing common ten/three slots."""
    if not (ind and not qgqm):
        raise ValueError("dynamic bracket used wrong execution engine configuration")
    chosen=[]
    groups=Counter(mapping.get(c,UNKNOWN) for c in held)
    cap=LEGACY.SLOTS-len(held)
    for order in batch:
        if len(chosen)>=cap:
            break
        code=order[1]
        g=mapping.get(code,UNKNOWN)
        if code in held:
            rejected["ALREADY_HELD"]+=1
        elif groups[g]>=LEGACY.SLOTS_PER_L2:
            rejected["L2_THREE_SLOT_CAP"]+=1
        else:
            chosen.append(order)
            groups[g]+=1
    return chosen


def dynamic_book(bp,days,breadth,candidates,prices,mapping):
    private=shadow(LEGACY.run_book,shortlist=shortlist)
    return private("V4.2-IND",bp,days,breadth,candidates,prices,mapping)


def annual(daily, keys, days, first, last):
    """Same observed daily pairing and carried close anchor, restricted by signal date."""
    c={k:i for i,k in enumerate(keys)}
    region=[row for row in daily if first<=row[c["D"]]<=last]
    before=[row for row in daily if row[c["D"]]<first]
    anchor=LEGACY.INITIAL if not before else before[-1][c["NAV"]]
    nav=np.array([anchor]+[row[c["NAV"]] for row in region])
    if len(region)<2 or np.any(nav<=0):
        raise ValueError("invalid annual NAV sample")
    y=(date.fromisoformat(str(region[-1][c["D"]]))-date.fromisoformat(str(region[0][c["D"]]))).days/365.2425
    paired=[(row[c["D"]],row[c["signal_equal_net"]],row[c["same_signal_all_A_net"]])
            for row in region if row[c["signal_equal_net"]] is not None]
    u=np.asarray([x[1] for x in paired])
    v=np.asarray([x[2] for x in paired])
    e=u-v
    cut=ceil(.01*len(e))
    i=sorted(range(len(e)),key=lambda i:(-e[i],paired[i][0]))[:cut]
    keep=np.ones(len(e),dtype=bool)
    keep[i]=False
    return dict(net_T10=float(u.mean()) if len(u) else None,matched_AllA_T10=float(v.mean()) if len(v) else None,
                excess_T10=float(e.mean()) if len(e) else None,trim_top1_excess_T10=float(e[keep].mean()) if keep.any() else None,
                daily_ES05=LEGACY.es05(u),MaxDD=float(np.max(1-nav/np.maximum.accumulate(nav))),
                CAGR=float((nav[-1]/nav[0])**(1/y)-1),first=region[0][c["D"]],last=region[-1][c["D"]],
                signal_days=len(paired),removed_D=[paired[j][0] for j in i],
                anchor_NAV=float(nav[0]),final_NAV=float(nav[-1]),
                prior_positions=int(before[-1][c["open_positions_at_close"]]) if before else 0)


def fixture_tests():
    expected = [0,1,1,2,2,3]
    cuts=np.array([np.nextafter(.2,0),.20,np.nextafter(.3491,0),.3491,np.nextafter(.5546,0),.5546])
    if temp(cuts).tolist()!=expected:
        raise ValueError("published temperature cutoffs are not exact left closed")
    dates=np.array([20191201+i for i in range(15)]+[20200101+i for i in range(15)])
    synthetic=np.zeros(4,dtype=EVENT)
    synthetic["d"]=[1,2,5,2]
    synthetic["status"]=[COMPLETE,COMPLETE,COMPLETE,2]
    observed=past_mature(synthetic,dates,2020)
    if observed["d"].tolist()!=[1,2]:
        raise ValueError("Dec signal with next-year exit entered prior-year rule")
    observed["ratio"]=[1.05,1.05]
    observed["amp"]=[0,0]
    learned=profile(observed,30,np.zeros(30),dates)
    if learned["grid_index"]!=0 or learned["amp"] is not None or learned["habit"] is not None:
        raise ValueError("equal-score fixed grid did not retain ANY×ANY")
    x=np.zeros(2,dtype=EVENT)
    x["d"]=[20,20]; x["tactic"]=[0,5]; x["stock"]=[0,1]; x["shape"]=0.05
    choice=lambda bit:dict(tactic_bit=bit,profile=dict(amp=None,habit=None,habit_bin=None))
    rules={(2020,0,0):[choice(5),choice(0)]}
    a,_=planned(x,["a","b"],dates.tolist(),np.zeros(30,dtype=int),rules,20200101)
    x["status"]=3
    x["ratio"]=float("nan")
    b,_=planned(x,["a","b"],dates.tolist(),np.zeros(30,dtype=int),rules,20200101)
    if a!=b or [v[1] for v in a[20]]!=["b","a"]:
        raise ValueError("dynamic route priority changed with current outcome observations")
    held={"h1":None,"h2":None,"h3":None}
    got=shortlist(a[20],20,held,{},dict(h1="O",h2="O",h3="O",b="O",a="P"),{},True,False,Counter())
    if [z[1] for z in got]!=["a"]:
        raise ValueError("dynamic order bypassed existing holdings in L2 slot cap")
    return ["temperature exact endpoints","next-year maturity absent from rule input","equal optimum selected ANY×ANY",
            "post-signal outcome does not alter planned rank","dynamic tactic order preserved","incumbent L2 slot cap"]
