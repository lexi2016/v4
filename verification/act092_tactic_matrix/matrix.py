"""Independent equal-date T+10 tactic pivots on observed endpoint pairs."""
from collections import Counter
import numpy as np

from native import COMPLETE, CENSORED, LEGACY, NO_BUY, NO_SELL, TACTICS

SHORT = tuple(t.split("_",1)[0] for t in TACTICS)
TEMP = ("COLD","LOW_GOLD","MID","HIGH_OBSERVE")
Q = ("Q1","Q2","Q3","Q4")
FIELDS = ("eligible_event_count","completed_event_count","paired_signal_days","net_T10","all_A_T10","excess_T10",
          "trade_win_rate","daily_ES05","right_censored","entry_unavailable","exit_unavailable")
PROFILES = {
    "rank":("LOW_LT_1_3","MID_LT_2_3","HIGH","UNKNOWN"),
    "amp":("AMP_LT_2_2","AMP_2_2_LT_4","AMP_4_TO_6_5","AMP_GT_6_5","UNKNOWN"),
    "big":("ZERO","ONE","TWO_OR_MORE"),
    "support":("LT_50","50_LT_75","GE_75","NO_TOUCH_OR_UNKNOWN"),
}


def temp(x):
    return np.digitize(np.asarray(x,dtype=float),[.20,.3491,.5546]).astype(np.uint8)


def seasons(dates):
    years=np.asarray(dates)//10000
    months=np.asarray(dates)//100%100
    return years,months,(months-1)//3


def scope(events):
    return dict(tactic_events=len(events),completed_event_pairs=int(np.count_nonzero(events["status"]==COMPLETE)),
                distinct_stock_signal_days=len({(int(e["stock"]),int(e["d"])) for e in events}),
                historical_ST_gate="NONE",PIT_precheck_gate="NONE")


def paired_values(events,n,bench,fees):
    done=events[events["status"]==COMPLETE]
    values=LEGACY.net_ratio(done["ratio"],fees)
    e=done["d"]
    count=np.bincount(e,minlength=n)
    where=np.flatnonzero(count)
    sums=np.bincount(e,weights=values,minlength=n)
    day_values=sums[where]/count[where]
    if not np.all(np.isfinite(bench[where])):
        raise ValueError("event exists on date without same endpoint all-A")
    return done,values,where,day_values


def fields(events,n,bench,fees):
    done,values,where,day_values=paired_values(events,n,bench,fees)
    audits=[int(np.count_nonzero(events["status"]==k)) for k in (CENSORED,NO_BUY,NO_SELL)]
    if len(events)!=len(done)+sum(audits):
        raise ValueError("independent tactic event fill/censor counts do not reconcile")
    base=[len(events),len(done),len(where)]
    if not len(done):
        return base + [None]*5 + audits
    ref=bench[where]
    return base + [
        float(np.mean(day_values)),float(np.mean(ref)),float(np.mean(day_values-ref)),
        float(np.count_nonzero(values>0)/len(values)),LEGACY.es05(day_values),*audits,
    ]


def tactics_rows(events,check,n,bench,fees):
    return {k:fields(e[check[e["d"]]] if check is not None else e,n,bench,fees)
            for k,e in events.items()}


def by_calendar(events,days,x,bench,fees):
    n=len(days)
    years,months,quarter=seasons(days)
    view=lambda mask:tactics_rows(events,mask,n,bench,fees)
    yn=range(2019,2024)
    return dict(
        temperature={k:view(x==i) for i,k in enumerate(TEMP)},
        aggregate=view(None),
        calendar={
            "year":{str(y):view(years==y) for y in yn},
            "month":{f"{i:02}":view(months==i) for i in range(1,13)},
            "quarter":{k:view(quarter==i) for i,k in enumerate(Q)},
            "year_month":{f"{y}-{j:02}":view((years==y)&(months==j)) for y in yn for j in range(1,13)},
            "year_quarter":{f"{y}-{k}":view((years==y)&(quarter==i)) for y in yn for i,k in enumerate(Q)},
            "quarter_temperature":{f"{k}/{t}":view((quarter==i)&(x==j))
                                   for i,k in enumerate(Q) for j,t in enumerate(TEMP)},
        },
        habits={feat:{tag:{k:fields(e[e[feat]==i],n,bench,fees) for k,e in events.items()}
                      for i,tag in enumerate(levels)} for feat,levels in PROFILES.items()},
    )


def best_tactic(table):
    avail=[(k,table[k]) for k in SHORT if table[k][5] is not None]
    if not avail:
        return None
    k,r=min(avail,key=lambda z:(-z[1][5],SHORT.index(z[0])))
    return dict(tactic=k,excess_T10=r[5],paired_signal_days=r[2],trades=r[1])


def group_cases(events,side,codes,days,fees):
    done=events[events["status"]==COMPLETE]
    net=LEGACY.net_ratio(done["ratio"],fees)
    # A single retrospective example per stock. No promotion from these examples.
    order=np.lexsort((done["stock"],done["d"],-net if side=="TOP" else net))
    chosen=[]
    seen=set()
    for i in order:
        e=done[i]
        stock=int(e["stock"])
        if stock in seen:
            continue
        seen.add(stock)
        chosen.append(dict(code=codes[stock],D=days[int(e["d"])],exit=days[int(e["d"])+10],net_T10=float(net[i])))
        if len(chosen)==3:
            return chosen
    return chosen


def l2_pivot(events,codes,mapping,days,bench,fees):
    current=np.array([mapping.get(s,"UNKNOWN_L2") for s in codes])
    labels=sorted(set(current))
    n=len(days)
    table={}
    sparse=[]
    totals={}
    ranking={k:{"top5_positive_excess":[],"bottom5_negative_net":[]} for k in SHORT}
    for label in labels:
        code_mask=current==label
        groups={k:e[code_mask[e["stock"]]] for k,e in events.items()}
        all_rows=np.concatenate(tuple(groups.values()))
        tot=fields(all_rows,n,bench,fees)
        totals[label]=dict(tactic_signal_rows=tot[0],tactic_completed_rows=tot[1],paired_signal_days=tot[2],
                           stock_signal_days=len({(int(r["stock"]),int(r["d"])) for r in all_rows}),
                           completed_distinct_stock_signal_days=len({(int(r["stock"]),int(r["d"]))
                                                                  for r in all_rows if r["status"]==COMPLETE}))
        top=totals[label]["completed_distinct_stock_signal_days"]
        if label=="UNKNOWN_L2" or top<30:
            sparse.append(dict(industry=label,**totals[label]))
            continue
        stat={k:fields(v,n,bench,fees) for k,v in groups.items()}
        top_arm=[(k,v) for k,v in stat.items() if v[5] is not None and v[5]>0]
        loss=[(k,v) for k,v in stat.items() if v[3] is not None and v[3]<0]
        best=min(top_arm,key=lambda x:(-x[1][5],SHORT.index(x[0])),default=None)
        worst=min(loss,key=lambda x:(x[1][3],SHORT.index(x[0])),default=None)
        table[label]=dict(totals=totals[label],tactics=stat,
                          best_positive_excess=best[0] if best else None,
                          worst_negative_net=worst[0] if worst else None)
    for k,e in events.items():
        positive=[(g,r) for g,v in table.items() if (r:=v["tactics"][k])[5] is not None and r[5]>0]
        negative=[(g,r) for g,v in table.items() if (r:=v["tactics"][k])[3] is not None and r[3]<0]
        for name,ranked,side in (
            ("top5_positive_excess", sorted(positive,key=lambda z:(-z[1][5],z[0]))[:5],"TOP"),
            ("bottom5_negative_net", sorted(negative,key=lambda z:(z[1][3],z[0]))[:5],"BOTTOM"),
        ):
            ranking[k][name]=[
                dict(industry=g,metrics=m,tactic_cell_completed_lt30=m[1]<30,
                     examples=group_cases(e[current[e["stock"]]==g],side,codes,days,fees))
                for g,m in ranked
            ]
    return dict(groups=table,all_group_totals=totals,unknown_or_sparse=sparse,per_tactic_rankings=ranking,
                threshold="At least 30 distinct completed stock/signal-date pairs per known L2. Rank observed tactic cells by positive excess or most negative net. Sparse tactic cells below 30 are flagged, not excluded; no sign imputation.")


def describe(events,ind,codes,mapping,days,x,bench,fees):
    report={}
    for title,base in (("PRE_R2_PRE_GOLDEN",events),("FROZEN_IND_AND_TIE_HABIT",ind)):
        tactics={k:base[base["tactic"]==i] for i,k in enumerate(SHORT)}
        views=by_calendar(tactics,days,x,bench,fees)
        views["industry"]=l2_pivot(tactics,codes,mapping,days,bench,fees)
        views["leaders"]=dict(
            temperatures={k:best_tactic(v) for k,v in views["temperature"].items()},
            quarters={k:best_tactic(v) for k,v in views["calendar"]["quarter"].items()},
            quarter_temperature={k:best_tactic(v) for k,v in views["calendar"]["quarter_temperature"].items()},
        )
        report[title]=views
    return report
