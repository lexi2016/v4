"""Same-batch portfolio and alternative-entry evaluations."""
from collections import Counter
from hashlib import sha256
import json
from math import fsum

import numpy as np

from evaluation import account_window, check
from extension import LEGACY
from family099 import F3_20,F3_10,F4_2,FT_FIP,K5

YEARS=tuple(range(2019,2024))


def net(buy_sell_ratio,bp):
    return float(LEGACY.net_ratio(buy_sell_ratio,LEGACY.COSTS[bp]))


def stat(rows):
    """Each row is [original signal index, actual close-approval index, code, net, matched benchmark]."""
    by_day={}
    for d,a,c,value,bench in rows:
        by_day.setdefault(d,[]).append((value,bench))
    dates=sorted(by_day)
    paired=[(fsum(a for a,_ in by_day[d])/len(by_day[d]),fsum(b for _,b in by_day[d])/len(by_day[d])) for d in dates]
    v=[r[3] for r in rows]
    pos=[x for x in v if x>0.]
    neg=[x for x in v if x<0.]
    ti=[a-b for a,b in paired]
    result=dict(trades=len(rows),paired_days=len(paired),paired_excess=(fsum(ti)/len(ti) if ti else None),
                paired_net=(fsum(a for a,b in paired)/len(ti) if ti else None),
                trade_mean_excess=(fsum(r[3]-r[4] for r in rows)/len(rows) if rows else None),
                net_trade_win_rate=(len(pos)/len(v) if v else None),
                payoff_ratio=((fsum(pos)/len(pos))/(-fsum(neg)/len(neg)) if pos and neg else None),
                ES05_nominal_daily=LEGACY.es05([a for a,b in paired]))
    return result


def year_slices(dates,first):
    n=dates.index(first)
    return [(y,[i for i in range(n,len(dates)) if dates[i]//10000==y]) for y in YEARS]


def annual(rows,dates,first):
    n=dates.index(first)
    return {str(y):stat([r for r in rows if r[0]>=n and dates[r[0]]//10000==y]) for y in YEARS}


def account_pairs(book,market,bp,origin=None):
    result=[]
    for a,lots in enumerate(book["endpoints"]):
        for h,mode,c,v in lots:
            if mode!="close":
                raise ValueError("experiment only approves fixed target closes")
            d=a if origin is None else origin[(a,c)]
            result.append((d,a,c,v,market[str(h)]["net_by_cost"][str(bp)][a]))
    return result


def account_summary(book,rows,dates,first):
    i=dates.index(first)
    row=account_window(book,dates,i,len(dates)-1)
    row.update(stat([r for r in rows if r[0]>=i]))
    row["annual"]=annual(rows,dates,first)
    return row


def f4_counts(orders,book,pairs,dates,first):
    s=dates.index(first)
    out={}
    for y,indices in year_slices(dates,first):
        dset=set(indices)
        fills=sum(d in dset for d,_,_ in book["fills"])
        p=stat([r for r in pairs if r[0] in dset])
        out[str(y)]=dict(eligible_trigger_rows=sum(len(orders[d]) for d in dset),
                         eligible_trigger_days=sum(bool(orders[d]) for d in dset),
                         actual_D1_fills=fills,**p)
    return dict(raw=sum(n["eligible_trigger_rows"] for n in out.values()),
                annualized_mean_triggers_full_year_basis=sum(n["eligible_trigger_rows"] for n in out.values())/5 if s==0 else None,
                actual_D1_fills=sum(n["actual_D1_fills"] for n in out.values()),by_year=out)


def get_ready(raw,bm,bp):
    direct,alternative={},{}
    for key,pair in raw.items():
        d,c=key
        (adl,g1),(arl,g2)=pair
        if g1 is not None:
            direct[key]=(d,adl,c,net(g1,bp),bm[adl])
        if g2 is not None:
            alternative[key]=(d,arl,c,net(g2,bp),bm[arl])
    both=sorted(direct.keys()&alternative.keys())
    return direct,alternative,both


def comparison(keys,left,right):
    x=[left[k] for k in keys]
    y=[right[k] for k in keys]
    aa,bb=stat(x),stat(y)
    diff=[(a[3]-a[4])-(b[3]-b[4]) for a,b in zip(y,x,strict=True)]
    p1,p2=aa["paired_excess"],bb["paired_excess"]
    avg=fsum(diff)/len(diff) if diff else None
    sd=float(np.std(diff)) if len(diff)>1 else None
    return dict(direct_same_keys=aa,retest_same_keys=bb,
                matched_pair_count=len(keys),
                same_D_day_weighted_excess_lift=(p2-p1 if p2 is not None and p1 is not None else None),
                matched_trade_excess_lift_mean=avg,matched_trade_excess_lift_population_sd=sd,
                standardized_matched_difference=(avg/sd if sd and avg is not None else None))


def cohort_summary(raw,signals,dates,first,bm,bp,actual_keys):
    i=dates.index(first)
    direct,alternative,keys=get_ready(raw,bm,bp)
    all_keys=sorted(k for k in signals if k[0]>=i)
    reported=[k for k in keys if k[0]>=i]
    executed=[k for k in reported if k in actual_keys]
    non=[k for k in all_keys if signals[k]["first"] is None]
    all_observed=[k for k in non if len(signals[k]["checks"])==3 and
                  all(x is False for x in signals[k]["checks"])]
    missed=[k for k in all_observed if signals[k]["strength"] is True]
    no_clear_strength=[k for k in all_observed if signals[k]["strength"] is None]
    true=[k for k in all_keys if signals[k]["first"] is not None]
    all_direct=[direct[k] for k in all_keys if k in direct]
    all_alt=[alternative[k] for k in true if k in alternative]
    missed_rows=[direct[k] for k in missed if k in direct]
    observed_rows=[direct[k] for k in all_observed if k in direct]
    result=dict(eligible_original_signal_n=len(all_keys),raw_confirmed_n=len(true),
                all_three_known_not_confirmed_n=len(all_observed),
                no_confirmation_unknown_or_boundary_n=len(non)-len(all_observed),
                not_confirmed_mature_observation_unknown_n=sum(len(signals[k]["checks"])==3 for k in non)-len(all_observed),
                not_confirmed_boundary_truncated_observation_n=sum(len(signals[k]["checks"])<3 for k in non),
                direct_strength_raw_n=len(missed),
                fully_observed_nonretest_not_stronger_n=len(all_observed)-len(missed)-len(no_clear_strength),
                fully_observed_nonretest_strength_undefined_n=len(no_clear_strength),
                raw_confirmed_missing_direct_nominal_n=sum(k not in direct for k in true),
                raw_confirmed_missing_retest_nominal_n=sum(k not in alternative for k in true),
                actual_retest_account_nominal_n=sum(k[0]>=i for k in actual_keys),
                raw_direct_statuses=dict(Counter(r[0] if r[1] is None else "NOMINAL_PAIR" for k in all_keys for r in raw[k][:1])),
                raw_confirmed_retest_statuses=dict(Counter(r[0] if r[1] is None else "NOMINAL_PAIR" for k in true for r in raw[k][1:])),
                all_signal_direct=stat(all_direct),raw_confirmed_retest=stat(all_alt),
                direct_strength_missed=stat(missed_rows),
                all_observed_non_retest_direct=stat(observed_rows),
                same_batch=comparison(reported,direct,alternative),
                actual_retest_account_matched_direct_sensitivity=comparison(executed,direct,alternative))
    yr={}
    for y in YEARS:
        filterrows=lambda x:[r for r in x if dates[r[0]]//10000==y]
        selected=[k for k in reported if dates[k[0]]//10000==y]
        yr[str(y)]=dict(all_signal_direct=stat(filterrows(all_direct)),
                        raw_confirmed_retest=stat(filterrows(all_alt)),
                        direct_strength_missed=stat(filterrows(missed_rows)),
                        all_observed_non_retest_direct=stat(filterrows(observed_rows)),
                        same_batch=comparison(selected,direct,alternative))
    chronology={}
    for k in reported:
        d=k[0]
        a,b=direct[k],alternative[k]
        chronology.setdefault(d,[]).append((a[3],a[4],b[3],b[4]))
    result["canonical_same_batch_original_key_sha256"]=sha256(
        json.dumps([[dates[d],c] for d,c in reported],separators=(",",":")).encode()).hexdigest()
    result["same_batch_daily_audit_columns"]=["original_D","paired_trades","direct_net","direct_market_net",
                                             "retest_net","retest_market_net","direct_excess","retest_excess","lift"]
    result["same_batch_daily_audit"]=[]
    for d,v in sorted(chronology.items()):
        a,a_bm,b,b_bm=(fsum(r[i] for r in v)/len(v) for i in range(4))
        old,new=a-a_bm,b-b_bm
        result["same_batch_daily_audit"].append([dates[d],len(v),a,a_bm,b,b_bm,old,new,new-old])
    result["annual"]=yr
    result["same_batch_positive_years"]=sum(z["same_batch"]["same_D_day_weighted_excess_lift"] is not None
                                            and z["same_batch"]["same_D_day_weighted_excess_lift"]>0.
                                            for z in yr.values())
    return result


def strict_less(value,boundary):
    return dict(value=value,boundary=boundary,comparison="<",
                passed=value is not None and value<boundary,
                signed_margin=boundary-value if value is not None else None)


def h1_gate(windows,matrix):
    choices={}
    for w,v in windows.items():
        w40=v["40"]
        t20,t10=w40[F3_20],w40[F3_10]
        risk={k:m["value"] for k,m in matrix[w]["40"][F3_20].items() if k in (FT_FIP,K5)}
        choices[w]=dict(excess=check(t20["paired_excess"],t10["paired_excess"],">"),
                        calmar=check(t20["Calmar"],t10["Calmar"],">"),
                        correlation={a:dict(stat=strict_less(x,.70),absolute_value=abs(x) if x is not None else None)
                                     for a,x in risk.items()})
    w=all(x["excess"]["passed"] and all(v["stat"]["passed"] for v in x["correlation"].values())
          for x in choices.values())
    return dict(status="PASS" if w else "FAIL",disjoint_four_family_map_complete=True,
                F3_joint_hypothesis_pass=w,by_window=choices,F4_quantitative_promotion_gate=None)


def h2_gate(windows,raw,base,retest):
    z=raw["main"]["40"][base]
    lift=z["same_batch"]["same_D_day_weighted_excess_lift"]
    checks=dict(main_raw_same_batch_lift=check(lift,.005,">="),
                annual_same_batch_consistency=check(z["same_batch_positive_years"],4,">="))
    for w in ("main","pft"):
        a,b=windows[w]["40"][retest],windows[w]["40"][base]
        checks[w+"_calmar"]=check(a["Calmar"],b["Calmar"],">=")
        checks[w+"_maxdd"]=check(a["MaxDD"],b["MaxDD"],"<=")
    return dict(status="PASS" if all(v["passed"] for v in checks.values()) else "FAIL",checks=checks)
