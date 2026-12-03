"""The four independent F3 books and paired, same-state opportunity diagnostics."""
from inspect import getsource
from math import fsum
from textwrap import dedent

import numpy as np

import ledger100 as L
from evaluate099 import stat
from evaluation import account_window
from extension import patch_source
from family099 import LEGACY, schedule_account
from retest099 import freeze_digest
from rules_evo import shadow

BASE, ALL= L.BASE,L.ALL
EX10,EX5="F3-EX_R2-K10","F3-EX_R2-K5"
ARMS=(BASE,EX10,ALL,EX5)
REGIMES=L.REGIMES


def capacities(arm, regimes):
    L.require(arm in ARMS,"unapproved arm")
    baseline=5 if arm in (ALL,EX5) else 10
    caps=np.where(np.isin(regimes,REGIMES),baseline,10)
    if arm in (EX10,EX5):
        caps[regimes==2]=0
    return caps


def run(bp,dates,breadth,regimes,pool,px,mapping,facts,arm):
    caps=capacities(arm,regimes)
    if arm in (BASE,ALL):
        reply=L.run(bp,dates,breadth,regimes,pool,px,mapping,facts,arm)
        return (*reply[:3],caps)
    src=patch_source(dedent(getsource(schedule_account)),"        cap=5 if brakes[d] else 10",
                    "        cap=int(capacity_by_day[d])")
    ns=dict(schedule_account.__globals__,capacity_by_day=caps)
    exec(compile(src,"<ACT099 scheduler with final ACT101 0/5/10 cap input>","exec"),ns)
    reuse=shadow(L.run,schedule_account=ns["schedule_account"])
    raw_arm=BASE if arm==EX10 else ALL
    kwargs=reuse(bp,dates,breadth,regimes,pool,px,mapping,facts,raw_arm)
    return (*kwargs[:3],caps)


def opportunity(bp,dates,regimes,px,facts,bench,d,c,rank):
    if d+1<len(dates):
        return L.opportunity(bp,dates,regimes,px,facts,bench,d,c,rank)
    return dict(signal_D=dates[d],R=int(regimes[d]),ticker=c,original_D_rank=rank,
                scheduled_open=None,nominal_close=None,status="D1_BOUNDARY_CENSORED",
                net=None,benchmark=None,excess=None)


def opportunities(bp,dates,regimes,pool,px,mapping,facts,bench,cash,caps,arm):
    prior={}
    current={row[0]:row[1:] for row in cash["approvals"]}
    output={k:[] for k in ("R2_BLOCKED","R3R5_CAP5_BLOCKED","R3R5_SAME_DAY_HEAD")}
    stages=[]
    for d,D in enumerate(dates):
        if d+1==len(dates):
            if caps[d]==0:
                output["R2_BLOCKED"].extend(dict(opportunity(bp,dates,regimes,px,facts,bench,d,row[1],rank),
                                                 old_policy_would_approve=None)
                                             for rank,row in enumerate(pool[d],1))
            continue
        if D not in current:
            L.require(not pool[d],"nonempty pool missing real approval record")
            continue
        cap,held,real,n=current[D]
        L.require(cap==caps[d] and n==len(pool[d]),"cap altered recipe or decision clock")
        h=set(held)
        L.require(len(h)==len(held) and len(h)<=10,"approval prestate violates physical slots")
        actual=L.choose_shadow(pool[d],h,prior,mapping,d,cap)
        L.require([[c,m] for _,c,m in actual]==real and len(actual)<=max(0,cap-len(held)),
                  "actual approvals do not equal same-state capacity replay")
        if cap==0:
            L.require(arm in (EX10,EX5) and regimes[d]==2 and not actual,"R2 approved a new order")
            restore=10 if arm==EX10 else 5
            eligible=L.choose_shadow(pool[d],h,prior,mapping,d,restore)
            e={c for _,c,_ in eligible}
            output["R2_BLOCKED"].extend(dict(opportunity(bp,dates,regimes,px,facts,bench,d,row[1],rank),
                                             old_policy_would_approve=row[1] in e)
                                         for rank,row in enumerate(pool[d],1))
        elif cap==5 and regimes[d] in (3,5):
            restore=10
            eligible=L.choose_shadow(pool[d],h,prior,mapping,d,restore)
            L.require(actual==eligible[:len(actual)],"live K5 approvals are not K10 ordered prefix")
            tail=eligible[len(actual):]
            output["R3R5_CAP5_BLOCKED"].extend(opportunity(bp,dates,regimes,px,facts,bench,d,c,rank)
                                                 for rank,c,_ in tail)
            if tail:
                output["R3R5_SAME_DAY_HEAD"].extend(opportunity(bp,dates,regimes,px,facts,bench,d,c,rank)
                                                       for rank,c,_ in actual)
        else:
            restore,eligible=None,None
        if restore is not None and (pool[d] or held):
            stages.append(dict(D=D,R=int(regimes[d]),held_after_close=held,current_cap=cap,
                               scan_count=n,actual_with_rank=actual,restored_cap=restore,
                               restored_with_rank=eligible,
                               recent_approval_D=[[c,dates[prior[c]]] for _,c,_,_ in pool[d]
                                                  if c in prior and d-prior[c]<=5]))
        prior.update({c:d for _,c,_ in actual})
    if arm in (EX10,EX5):
        L.require(len(output["R2_BLOCKED"])==sum(len(p) for p,r in zip(pool,regimes,strict=True) if r==2),
                  "EX full original R2 candidate coverage failed")
    output["audit_days"]=stages
    return output


def cohort_summary(ledger,dates,first):
    slices={g:L.sliced(ledger[g],dates,first,rejected=True)
            for g in ("R2_BLOCKED","R3R5_CAP5_BLOCKED","R3R5_SAME_DAY_HEAD")}
    slices["R2_WOULD_RESTORE"]=L.sliced([v for v in ledger["R2_BLOCKED"] if
                                        v["old_policy_would_approve"] is True],dates,first,rejected=True)
    groups=[]
    for s in ("R3R5_SAME_DAY_HEAD","R3R5_CAP5_BLOCKED"):
        by_date={}
        for v in ledger[s]:
            if v["signal_D"]>=first and v["net"] is not None:
                by_date.setdefault(v["signal_D"],[]).append(v["excess"])
        groups.append(by_date)
    a,b=groups
    table=[[D,len(a[D]),len(b[D]),fsum(a[D])/len(a[D]),fsum(b[D])/len(b[D])] for D in sorted(a.keys()&b.keys())]
    def compare(rows):
        return dict(days=len(rows),head_trades=sum(x[1] for x in rows),tail_trades=sum(x[2] for x in rows),
                    equal_D_head_minus_tail=fsum(x[3]-x[4] for x in rows)/len(rows) if rows else None)
    slices["head_tail_same_D"]={"window":compare(table),
                                "annual":{str(y):compare([t for t in table if t[0]//10000==y])
                                          for y in range(2019,2024)},"daily":table}
    return slices


def capital(book,daily,dates,first,cagr):
    start=dates.index(first)
    groups=[]
    for i,day in enumerate(daily[start:],start):
        close=day["NAV_after"]
        mark=fsum(r["end_value"] for r in day["R"].values())
        slots=sum(r["end_count"] for r in day["R"].values())
        L.require(slots==book["daily"][i][-1] and -1e-6<=close-mark, "marked capital and holdings do not balance")
        groups.append([dates[i],slots,mark,close-mark,close])
    avg_invest=fsum(x[2]/x[4] for x in groups)/len(groups)
    avg_cash=fsum(x[3]/x[4] for x in groups)/len(groups)
    L.require(abs(avg_invest+avg_cash-1.)<1e-14,"invested and idle cash fractions do not reconcile")
    return dict(observed_close_days=len(groups),AvgSlots=fsum(x[1] for x in groups)/len(groups),
                AvgInvestedRatio=avg_invest,AvgCashIdleRatio=avg_cash,CAGR_per_marked_capital=(cagr/avg_invest if avg_invest>0 else None),
                mean_marked_inventory_CNY=fsum(x[2] for x in groups)/len(groups), maximum_invested_ratio=max(x[2]/x[4] for x in groups),
                capital_days_sha256=freeze_digest(groups))


def annual_flat(book,paired,dates,first):
    start=dates.index(first)
    output={}
    for year in range(2019,2024):
        ds=[i for i in range(start,len(dates)) if dates[i]//10000==year]
        if not ds:
            output[str(year)]=None
            continue
        acc=account_window(book,dates,ds[0],ds[-1])
        v=stat([p for p in paired if ds[0]<=p[0]<=ds[-1]])
        counts=sum(n for d,n in book["bought_per_d"].items() if ds[0]<=d<=ds[-1])
        output[str(year)]=dict(**acc,**v,filled_count=counts)
    return output


def contrasts(books):
    metrics=("account_CAGR","MaxDD","Calmar","trade_mean_excess","paired_excess","ES05_nominal_trade",
             "AvgSlots","AvgInvestedRatio","AvgCashIdleRatio","CAGR_per_marked_capital")
    def outcome(label,k):
        return books[label][k] if k in books[label] else books[label]["capital"][k]
    def subtract(a,b):
        return {m:outcome(a,m)-outcome(b,m) if outcome(a,m) is not None and outcome(b,m) is not None else None
                for m in metrics}
    r10,r5=subtract(EX10,BASE),subtract(EX5,ALL)
    return dict(remove_R2_at_K10=r10,remove_R2_at_K5=r5,
                K5_vs_K10_all_R=subtract(ALL,BASE),K5_vs_K10_ex_R2=subtract(EX5,EX10),
                interaction_R2_removal_under_K5_minus_under_K10={m:r5[m]-r10[m] if r5[m] is not None and r10[m] is not None else None
                                                                for m in metrics})
