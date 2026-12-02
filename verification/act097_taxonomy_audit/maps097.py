"""Taxonomy overlap, temperature map, rhythm, and structural failure summaries."""
from collections import Counter
from math import ceil, fsum, sqrt

import numpy as np

from cohort097 import CHAR, FAMILIES, FIELDS, FLAGS, HORIZONS, TACTICS, YEARS, family_masks
from rules_evo import LEGACY

HEX = (20,40)
T10 = HORIZONS.index(10)


def div(a,b):
    return float(a/b) if b else None


def mean(x):
    return float(np.mean(x)) if len(x) else None


def median(x):
    return float(np.median(x)) if len(x) else None


def observed_day_series(d,net,bench):
    if not len(net):
        return np.empty(0,dtype=int),np.empty(0),np.empty(0)
    count=np.bincount(d,minlength=len(bench))
    x=np.flatnonzero(count)
    y=np.bincount(d,weights=net,minlength=len(bench))[x]/count[x]
    if not np.isfinite(bench[x]).all():
        raise ValueError("a nominal tactic trade cannot be matched to the identical All-A D/H denominator")
    return x,y,y-bench[x]


def trim(d,ex):
    n=len(ex)
    drop=ceil(.01*n)
    ranked=np.lexsort((d,-ex))
    return mean(ex[ranked[drop:]]),d[ranked[:drop]]


def event_net(gross,bp):
    buy,sell=LEGACY.COSTS[bp]
    return gross*(1.-sell)/(1.+buy)-1.


def stats(ev,kind,hi,bench,bp,dates):
    d=ev["d"]
    raw=kind
    chosen=raw&~ev["one_d"]
    mature=chosen & (d+HORIZONS[hi]<len(dates))
    stable=chosen & ev["entry"]
    paired=chosen&np.isfinite(ev["gross"][:,hi])
    events=np.flatnonzero(paired)
    trigger_d=np.unique(d[chosen])
    count=dict(raw_trigger_rows=int(raw.sum()),trigger_rows=int(chosen.sum()),
               observed_D_trigger_days=len(trigger_d),one_price_D_excluded=int((raw&ev["one_d"]).sum()),
               D1_open_calendar_censored=int((chosen&~ev["has_d1"]).sum()),
               D1_open_unobserved=int((chosen&ev["has_d1"]&~ev["entry_observed"]).sum()),
               D1_one_price_excluded=int((chosen&ev["one_d1"]).sum()),
               D1_trade_admitted=int(stable.sum()),horizon_censored_after_entry=int((stable&~mature).sum()),
               mature_exit_not_executable=int((stable&mature&~paired).sum()))
    if count["D1_trade_admitted"] != count["horizon_censored_after_entry"]+count["mature_exit_not_executable"]+len(events):
        raise ValueError("tactic execution-stage denominator did not reconcile")
    d_trade=d[events]
    net=event_net(ev["gross"][events,hi],bp)
    signal_day,day_net,day_excess=observed_day_series(d_trade,net,bench)
    gross_rel=net-bench[d_trade]
    ex_mean=mean(gross_rel)
    std=float(np.std(gross_rel)) if len(gross_rel)>1 else None
    trimmed,dropped=trim(signal_day,day_excess)
    gains=net[net>0.]
    losses=net[net<0.]
    result=dict(**count,paired_trades=len(net),paired_signal_days=len(signal_day),
                paired_excess=mean(day_excess),paired_net=mean(day_net),
                all_A_net=mean(bench[signal_day]),top1_trimmed_excess=trimmed,
                top1_removed_days=[int(dates[i]) for i in dropped],
                net_trade_win_rate=div(len(gains),len(net)),
                average_win=mean(gains),average_loss=mean(losses),
                payoff_ratio=div(float(gains.mean()),-float(losses.mean())) if len(gains) and len(losses) else None,
                ES05_net_daily=LEGACY.es05(day_net),trade_excess_mean=ex_mean,
                trade_excess_population_sd=std,
                trade_excess_IR=(ex_mean/std if std and ex_mean is not None else None))
    return result,(signal_day,day_excess)


def overlap(left,right):
    i=int((left&right).sum())
    a=int(left.sum())
    b=int(right.sum())
    return dict(a=a,b=b,intersection=i,union=a+b-i,Jaccard=div(i,a+b-i),
                P_B_given_A=div(i,a),P_A_given_B=div(i,b))


def corr(a,b):
    common,first,second=np.intersect1d(a[0],b[0],assume_unique=True,return_indices=True)
    x,y=a[1][first],b[1][second]
    if len(common)<2:
        value=None
        reason="TOO_FEW_COMMON_D"
    elif np.all(x==x[0]) or np.all(y==y[0]):
        value=None
        reason="CONSTANT"
    else:
        value=float(np.clip(np.corrcoef(x,y)[0,1],-1.,1.))
        reason="LOW_EVIDENCE_N2" if len(common)==2 else "OBSERVED"
    return dict(value=value,common_days=len(common),status=reason)


def labels(a,r):
    js=a["Jaccard"]
    contain=any(x is not None and x>=.60 for x in (a["P_B_given_A"],a["P_A_given_B"]))
    merged=(js is not None and js>=.30) or contain
    independent=bool(js is not None and r["value"] is not None and js<.05 and r["value"]<.30)
    return dict(merge=merged,orthogonal=independent,display="MERGE" if merged else "ORTHOGONAL" if independent else "OTHER")


def lights(m,positive):
    n=m["paired_trades"]
    e=m["paired_excess"]
    t=m["top1_trimmed_excess"]
    es=m["ES05_net_daily"]
    red=bool(n>=30 and (e<0. or es<-.15))
    green=bool(n>=30 and e>=.005 and t is not None and t>0. and positive>=3)
    return dict(red_condition=red,green_condition=green,collision=red and green,
                tag="LOW_N" if n<30 else "RED" if red else "GREEN" if green else "YELLOW")


def rhythm(measure):
    scores=[measure[str(h)]["trade_excess_IR"] for h in HORIZONS]
    if any(x is None for x in scores):
        return dict(label="UNRESOLVED",status="IR_MISSING",rules=dict(short=None,swing=None,trend=None))
    i2,i5,i10,i20=scores
    e10,e20=(measure[k]["paired_excess"] for k in ("10","20"))
    peak=max(scores)
    short=max(i2,i5)==peak and i20<i10
    swing=i10==peak
    trend=e10 is not None and e20 is not None and e20>e10 and i20>i10
    return dict(label="SWING_T10" if swing else "SHORT_PULSE" if short else "TREND_T20" if trend else "UNRESOLVED",
                status="EVALUATED",rules=dict(short=short,swing=swing,trend=trend),
                peak_IR_horizons=[h for h,v in zip(HORIZONS,scores,strict=True) if v==peak])


def maps(ev,benchmarks,dates,temperature):
    raw={t:(ev["bits"]&bit)!=0 for t,bit in zip(TACTICS,CHAR,strict=True)}
    trigger={t:v&~ev["one_d"] for t,v in raw.items()}
    traded={t:v&np.isfinite(ev["gross"][:,T10]) for t,v in raw.items()}
    bench={h:{bp:np.asarray(benchmarks[str(h)]["net_by_cost"][str(bp)]) for bp in HEX} for h in HORIZONS}
    indices=ev["d"]
    calendar_year=dates//10000
    years=calendar_year[indices]
    et=temperature[indices]
    matrix={}
    resolution={}
    chrono={}
    for t in TACTICS:
        resolution[t]={}
        for bp in HEX:
            per={}
            for i,h in enumerate(HORIZONS):
                q,s=stats(ev,raw[t],i,bench[h][bp],bp,dates)
                per[str(h)]=q
                if h==10 and bp==40:
                    chrono[t]=s
            resolution[t][str(bp)]=per
        resolution[t]["rhythm_40bp"]=rhythm(resolution[t]["40"])
        resolution[t]["rhythm_20bp"]=rhythm(resolution[t]["20"])
        matrix[t]={}
        for rr in range(1,6):
            relevant=raw[t]&(et==rr)
            slot={}
            for bp in HEX:
                m,_=stats(ev,relevant,T10,bench[10][bp],bp,dates)
                years_record={}
                for y in YEARS:
                    y_m,s=stats(ev,relevant&(years==y),T10,bench[10][bp],bp,dates)
                    years_record[str(y)]={k:y_m[k] for k in ("paired_excess","paired_trades","paired_signal_days")}
                    years_record[str(y)]["regime_market_days"]=int(((temperature==rr)&(calendar_year==y)).sum())
                n=sum(r["paired_excess"] is not None and r["paired_excess"]>0. for r in years_record.values())
                m.update(by_year=years_record,positive_years=n,year_denominator=5)
                light=lights(m,n)
                slot[str(bp)]=m
                if bp==40:
                    slot["light"]=light
            matrix[t][f"R{rr}"]=slot
    overlaps={}
    highest=None
    for i,a in enumerate(TACTICS):
        overlaps[a]={}
        for j,b in enumerate(TACTICS):
            shared=overlap(trigger[a],trigger[b])
            p=overlap(traded[a],traded[b])
            r=corr(chrono[a],chrono[b])
            overlaps[a][b]=dict(triggers=shared,trade_admitted_H10=p,pearson_excess_40bp=r,
                                trigger_classification=labels(shared,r))
            if a!=b and j>i and shared["Jaccard"] is not None:
                key=(shared["Jaccard"],-i,-j)
                if highest is None or key>highest[0]:
                    highest=(key,dict(classes=[a,b],Jaccard=shared["Jaccard"],intersection=shared["intersection"],
                                      union=shared["union"]))
    statuses=[x["light"] for by_regime in matrix.values() for x in by_regime.values()]
    return dict(class_overlap=overlaps,temperature_by_class=matrix,horizon_by_class=resolution,
                summary=dict(highest_nonself_trigger_Jaccard=highest[1] if highest is not None else None,
                             traffic_light_counts_40bp=dict(Counter(x["tag"] for x in statuses)),
                             red_green_collisions=sum(x["collision"] for x in statuses),
                             rhythm_counts_40bp=dict(Counter(r["rhythm_40bp"]["label"] for r in resolution.values()))),
                paired_day_series_40bp={k:[[int(dates[d]),float(f)] for d,f in zip(*v,strict=True)] for k,v in chrono.items()})


def tail_indices(excess,d,ticker):
    n=len(excess)//5
    order=np.lexsort((ticker,d,excess))
    return (order[-n:] if n>0 else order[:0]),order[:n]


def part_group(a,b):
    x=a[np.isfinite(a)]
    y=b[np.isfinite(b)]
    mx,my=mean(x),mean(y)
    diff=mx-my if mx is not None and my is not None else None
    pooled=None
    if len(x)>1 and len(y)>1:
        pooled=sqrt(((len(x)-1)*np.var(x,ddof=1)+(len(y)-1)*np.var(y,ddof=1))/(len(x)+len(y)-2))
    return dict(top=dict(n=len(x),missing=len(a)-len(x),mean=mx,median=median(x)),
                bottom=dict(n=len(y),missing=len(b)-len(y),mean=my,median=median(y)),
                top_minus_bottom=diff,SMD=(diff/pooled if pooled and diff is not None else None),
                direction=(int(np.sign(diff)) if diff is not None else None))


def flag_stats(status,remaining,net):
    bad=net<=-.10
    strong=net>=.10
    known=status>=0
    hit=status>0
    recall=div(int((bad&hit).sum()),int((bad&known).sum()))
    far=div(int((strong&hit).sum()),int((strong&known).sum()))
    lr=recall/far if recall is not None and far is not None and far>0. else None
    lr_status=("FINITE" if lr is not None else "UNBOUNDED" if far==0. and recall is not None and recall>0. else "UNDEFINED")
    gap=recall-far if recall is not None and far is not None else None
    ok=np.isfinite(remaining)&hit
    return dict(matched_population=len(net),all_triggered=int(hit.sum()),all_unknown=int((~known).sum()),
                failures_total=int(bad.sum()),failures_observed=int((bad&known).sum()),
                failures_unknown=int((bad&~known).sum()),failed_flags=int((bad&hit).sum()),
                bulls_total=int(strong.sum()),bulls_observed=int((strong&known).sum()),
                bulls_unknown=int((strong&~known).sum()),bull_flags=int((strong&hit).sum()),
                Recall=recall,False_Alarm=far,LR=lr,LR_status=lr_status,recall_minus_far=gap,
                direction=(int(np.sign(gap)) if gap is not None else None),
                mean_remaining_net_after_first_flag=mean(remaining[ok]),remaining_observed=int(ok.sum()),
                first_flags_by_offset={str(j):int((status==j).sum()) for j in range(1,4)})


def structure(ev,benchmark,dates,temperature):
    bench=np.asarray(benchmark["net_by_cost"]["40"])
    base=family_masks(ev,temperature)
    d=ev["d"]
    complete=np.isfinite(ev["gross"][:,T10])
    outputs={}
    leaders=[]
    for name,k in base.items():
        rows=np.flatnonzero(k&complete)
        day,ticker=d[rows],ev["ticker_i"][rows]
        sample_year=dates[day]//10000
        net=event_net(ev["gross"][rows,T10],40)
        ex=net-bench[day]
        top,bot=tail_indices(ex,day,ticker)
        q=ev["feature"][rows]
        features={}
        period_tail={}
        for y in YEARS:
            yr=np.flatnonzero(sample_year==y)
            plus,minus=tail_indices(ex[yr],day[yr],ticker[yr])
            period_tail[y]=(yr[plus],yr[minus])
        for i,field in enumerate(FIELDS):
            overall=part_group(q[top,i],q[bot,i])
            annual={str(y):part_group(q[a,i],q[b,i]) for y,(a,b) in period_tail.items()}
            direction=overall["direction"]
            overall.update(by_year=annual,year_denominator=5,
                           observed_years=sum(v["direction"] is not None for v in annual.values()),
                           same_direction_years=sum(direction is not None and direction!=0 and v["direction"]==direction
                                                    for v in annual.values()))
            features[field]=overall
        flags={}
        for i,name_flag in enumerate(FLAGS):
            state=ev["first_flag"][rows,i]
            remaining=ev["remain_gross"][rows,i]*(1.-LEGACY.COSTS[40][1])-1.
            overall=flag_stats(state,remaining,net)
            annual={str(y):flag_stats(state[sample_year==y],remaining[sample_year==y],net[sample_year==y]) for y in YEARS}
            direction=overall["direction"]
            overall.update(by_year=annual,year_denominator=5,
                           observed_years=sum(v["direction"] is not None for v in annual.values()),
                           same_direction_years=sum(direction is not None and direction!=0 and v["direction"]==direction
                                                    for v in annual.values()),
                           favorable_years=sum(v["direction"]==1 for v in annual.values()))
            if overall["recall_minus_far"] is not None:
                lr=overall["LR"]
                priority=float("inf") if overall["LR_status"]=="UNBOUNDED" else lr if lr is not None else -1.
                score=(-overall["recall_minus_far"],-priority,-min(overall["failures_observed"],overall["bulls_observed"]),name,name_flag)
                leaders.append((score,name,name_flag))
            flags[name_flag]=overall
        outputs[name]=dict(raw_family_triggers=int(k.sum()),causal_family_triggers=int((k&~ev["one_d"]).sum()),paired_T10=len(rows),
                           top_n=len(top),bottom_n=len(bot),
                           annual_tail_counts={str(y):dict(top_n=len(a),bottom_n=len(b),paired=int((sample_year==y).sum()))
                                               for y,(a,b) in period_tail.items()},
                           structure=features,failure=flags)
    winner=None
    if leaders:
        _,fam,flag=min(leaders)
        m=outputs[fam]["failure"][flag]
        winner=dict(family=fam,flag=flag,**{k:m[k] for k in ("Recall","False_Alarm","LR","LR_status","recall_minus_far",
                         "failures_observed","bulls_observed","failed_flags","bull_flags","same_direction_years","favorable_years")})
    return dict(families=outputs,strongest=winner)
