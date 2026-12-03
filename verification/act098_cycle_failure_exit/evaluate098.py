"""ACT098 no-fit counterfactual and hard-gate evaluation."""
from math import fsum

import numpy as np

from evaluation import account_window, check, paired_window, span_years
from extension import CLOSE, OPEN, LEGACY


def measures(book,pair,dates,first):
    start=dates.index(first)
    last=len(dates)-1
    result=account_window(book,dates,start,last)
    result.update(paired_window(pair,dates,start,last))
    result["annual"]={}
    for y,(a,b) in span_years(dates,first).items():
        r=account_window(book,dates,a,b)
        r.update(paired_window(pair,dates,a,b))
        result["annual"][y]=r
    return result


def aggregate_cf(rows):
    matched=[r for r in rows if r[-1] is not None]
    gains=[r[-1] for r in matched if r[-1]>0.]
    losses=[r[-1] for r in matched if r[-1]<0.]
    true_winner_cuts=[r[-1] for r in matched if r[-1]<0. and r[-2]>0.]
    downs_saved=[r[-1] for r in matched if r[-1]>0. and r[-2]<0.]
    n=len(matched)
    return dict(fills=len(rows),triggered=sum(r[3] is not None for r in rows),
                missing_trigger_observations=sum(r[4] for r in rows),
                trigger_fraction=(sum(r[3] is not None for r in rows)/len(rows) if rows else None),
                actual_early=sum(r[9] for r in rows),
                actual_early_forced=sum(r[9] and r[10] for r in rows),
                matched=n,matched_with_forced_open_retry=sum(r[10] for r in matched),
                planned_early=sum(r[3] is not None for r in rows),
                blocked_nominal_early=sum(r[3] is not None and r[8] in ("FORCED_SETTLEMENT","UNSETTLED") for r in rows),
                forced_settlement_after_early_plan=sum(r[3] is not None and r[8]=="FORCED_SETTLEMENT" for r in rows),
                unsettled_after_early_plan=sum(r[3] is not None and r[8]=="UNSETTLED" for r in rows),
                actual_early_without_executable_H10=sum(r[9] and r[-2] is None for r in rows),
                actual_early_H10_boundary_censored=sum(r[9] and not r[11] for r in rows),
                actual_early_mature_H10_unexecutable=sum(r[9] and r[11] and r[-2] is None for r in rows),
                censored=sum(r[8]=="RIGHT_CENSORED" for r in rows),
                mean_early_net=(fsum(r[-3] for r in matched)/n if n else None),
                mean_counterfactual_T10_net=(fsum(r[-2] for r in matched)/n if n else None),
                mean_early_minus_T10=(fsum(r[-1] for r in matched)/n if n else None),
                sum_positive_contribution=fsum(gains),sum_negative_contribution=fsum(losses),
                sum_saved_on_baseline_losses=fsum(downs_saved),sum_cut_on_baseline_winners=fsum(true_winner_cuts),
                positive_contribution_trades=len(gains),negative_contribution_trades=len(losses))


def counterfactual(book,stop,prices,dates,bp):
    data=[]
    fees=LEGACY.COSTS[bp]
    actual_by_id={(r[0],r[1]):r for r in book["journal"]}
    for s,c,entry in book["fills"]:
        key=(s,c)
        D=dates[s]
        first=stop.first_loss.get(key)
        targeted=stop.target.get(key)
        actual=stop.executed.get(key)
        quote=prices[c]
        early=bool(actual and actual[1]==OPEN and actual[0]<s+10)
        forced=bool(actual and actual!=targeted)
        h10_inside=s+10<len(dates)
        if h10_inside and quote["sell"][s+10]:
            flat=float(LEGACY.net_ratio(quote["close"][s+10]/entry,fees))
        else:
            flat=None
        early_net=float(LEGACY.net_ratio(quote["open"][actual[0]]/entry,fees)) if early else None
        diff=early_net-flat if early_net is not None and flat is not None else None
        observations=stop.observations.get(key,[])
        data.append([D,c,entry,dates[first] if first is not None else None,
                     sum(not known for _,known,_ in observations),
                     dates[targeted[0]] if targeted and targeted[0]<len(dates) else None,
                     dates[actual[0]] if actual else None,actual[1] if actual else None,
                     actual_by_id[(D,c)][-1],early,forced,h10_inside,early_net,flat,diff])
    all_year={str(y):aggregate_cf([r for r in data if r[0]//10000==y]) for y in range(2019,2024)}
    result=aggregate_cf(data)
    result.update(by_year=all_year,denominator_years=5,
                  positive_years=sum(q["mean_early_minus_T10"] is not None and q["mean_early_minus_T10"]>0. for q in all_year.values()),
                  negative_years=sum(q["mean_early_minus_T10"] is not None and q["mean_early_minus_T10"]<0. for q in all_year.values()),
                  audit_columns=["signal_D","ticker","entry_D1_open","first_observed_flag_D","unknown_before_flag_days",
                                 "planned_exit_D","actual_exit_D","actual_open_or_close","nominal_status",
                                 "actual_preT10_open_sale","forced_actual_settlement","H10_inside_window","early_actual_net","T10_CF_net","early_minus_T10"],
                  trades=data)
    return result


def h1_gate(a,b,k5):
    p,m=a["pft"],a["main"]
    qp,qm=b["pft"],b["main"]
    exc={n:check(z["paired_excess"],q["paired_excess"],">") for n,z,q in (("main",m,qm),("pft",p,qp))}
    cal={n:check(z["Calmar"],q["Calmar"],">") for n,z,q in (("main",m,qm),("pft",p,qp))}
    dd=check(m["MaxDD"],.22,"<=")
    floor=check(m["annual"]["2022"]["account_CAGR"],k5["annual"]["2022"]["account_CAGR"]-.005,">=")
    strict=(all(x["passed"] for x in exc.values()) or all(x["passed"] for x in cal.values()))
    combined=strict and dd["passed"] and floor["passed"]
    return dict(status="STRICT_SCREEN_PASS_MATERIALITY_UNQUANTIFIED" if combined else "FAIL",
                strict_screen_pass=combined,materiality_threshold=None,
                excess_pair_win=exc,calmar_pair_win=cal,strict_dual_window_win=strict,main_capacity_drawdown=dd,
                year_2022_cagr=floor)


def h2_gate(new,base,cf):
    main,pft=new["main"],new["pft"]
    old_m,old_p=base["main"],base["pft"]
    gain = {
        "bounded_PFT_CAGR":check(pft["account_CAGR"],old_p["account_CAGR"]-.015,">="),
        "MaxDD_main":check(main["MaxDD"],old_m["MaxDD"]-.02,"<="),
        "MaxDD_PFT":check(pft["MaxDD"],old_p["MaxDD"]-.02,"<="),
        "ES05_main":check(main["ES05_paired_nominal_daily"],old_m["ES05_paired_nominal_daily"],">"),
        "ES05_PFT":check(pft["ES05_paired_nominal_daily"],old_p["ES05_paired_nominal_daily"],">"),
        "Calmar_main":check(main["Calmar"],old_m["Calmar"],">"),
        "Calmar_PFT":check(pft["Calmar"],old_p["Calmar"],">"),
        "CF_positive_mean":check(cf["mean_early_minus_T10"],0.,">"),
        "CF_4_of_5":check(cf["positive_years"],4,">="),
    }
    return dict(status="PASS" if all(v["passed"] for v in gain.values()) else "FAIL",
                checks=gain,PFT_MaxDD_improvement=old_p["MaxDD"]-pft["MaxDD"],
                main_MaxDD_improvement=old_m["MaxDD"]-main["MaxDD"])


def best_h2(gates,cf):
    def score(k):
        v=cf[k]["mean_early_minus_T10"]
        return (gates[k]["status"]!="PASS",-(v if v is not None else -float("inf")),
                -gates[k]["PFT_MaxDD_improvement"],k)
    return min(gates,key=score)
