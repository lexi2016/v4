"""Six frozen decision paths, paired OOS gates and A2 stress diagnostics."""
import numpy as np

import assess113 as stats
import assess114 as fdr
import signals113 as legacy
import signals115 as fixed
from market113 import BOARDS

ARM=("B2_EX_STAR_LIMIT_CAP","B2_VOL_RANK_LIMIT_CAP","B2_EX_STAR_NO_CHASE","B2_VOL_RANK_NO_CHASE","B2_EX_STAR","B4")
HOLD=(2,3,5)
FEES=(40,0)
POOLS=(("ALL",None),("TOP3",3),("TOP5",5))
MODE=dict(zip(ARM,("CAP","CAP","NO_CHASE","NO_CHASE","NONE","NONE"),strict=True))
STATE=(*stats.STATE,"GAP_BELOW_NEG5","GAP_ABOVE_POS2","GAP_REFERENCE_MISSING",
       "A2_NO_BUY_UNKNOWN_DAY","ENTERED_DUE_NO_EXECUTABLE_EXIT_AT_CUTOFF")
ENTERED=(0,5,10)
T_CUT=20261203
T_OOS=20260105


def plans(t,px,facts,core,breadth,l2):
    p,notes=legacy.frozen_candidates(t,px,facts,core,breadth,l2)
    base,unavailable=fixed.ablations(t,p["B2_F2_SHORT"])
    old=lambda a:{d:r for d,r in a.items() if t.dates[d]>=T_OOS}
    ex,vol,b4=(old(s) for s in (base[fixed.EX],base[fixed.VOL],p["B4_F4_SHORT"]))
    return dict(zip(ARM,(ex,vol,ex,vol,ex,b4),strict=True)),vol,unavailable,notes


def market_states(t,H,gaps):
    state,x,gross=stats.outcomes(t,H)
    d=np.arange(t.n)
    due=d+1+H<t.n
    state[(state==5)&due[None,:]]=10
    a2=np.pad(gaps[:,1:],((0,0),(0,1)),constant_values=False)
    eligible_session=d+1<t.n
    state[a2&eligible_session[None,:]]=9
    return state,np.where(state==0,x,t.n),np.where(state==0,gross,np.nan)


def gate(raw,buckets,mode):
    if mode=="NONE":
        return raw
    s,x,r=raw
    chosen=s.copy()
    match=np.isin(s,ENTERED)
    chosen[match&(buckets==4)]=7
    chosen[match&(buckets<0)]=8
    if mode=="NO_CHASE":
        chosen[match&(buckets==0)]=6
    return chosen,np.where(chosen==0,x,s.shape[1]),np.where(chosen==0,r,np.nan)


def bench(t,quotes):
    s,_,r=quotes
    matched=t.valid&(s==0)
    count=matched.sum(axis=0)
    gross=np.divide(np.where(matched,r,0.).sum(axis=0),count,out=np.full(t.n,np.nan),where=count>0)
    return dict(mean_gross=gross,n_mature=count,opp=t.valid.sum(axis=0),
                rejected_market=(t.valid&np.isin(s,[1,2,3])).sum(axis=0),
                ambiguous_source_Dplus1=(t.valid&(s==9)).sum(axis=0),
                rejected_open_gate=(t.valid&np.isin(s,[6,7,8])).sum(axis=0),
                right_censored=(t.valid&np.isin(s,[4,5,10])).sum(axis=0))


def summarize(d,s,x,H,net,peer,n,calendar_count=None):
    r,m=stats.summarize(d,s,x,H,net,peer,n,den_days=calendar_count)
    c=np.bincount(s,minlength=len(STATE))
    ok=c[0]+c[5]+c[10]
    n_open=len(s)-c[4]
    r.update(locked_intents=len(s),observable_next_session_intents=int(n_open),execution_rate=float(ok/n_open) if n_open else None,
        entry_count=int(ok),entered_target_beyond_cutoff=int(c[5]),entered_due_unsettled=int(c[10]),
        entered_unmatured_total=int(c[5]+c[10]),gap_filtered_count=int(c[6]+c[7]),gap_lower_reject=int(c[6]),
        gap_upper_reject=int(c[7]),missing_gap_reference_count=int(c[8]),A2_no_buy_count=int(c[9]),
        state_counts=c.tolist())
    return r,m


def group(d,ids,s,x,H,net,peer,t,temp,start):
    month=t.dates//100%100
    oos=np.arange(t.n)>=start
    def calc(m,den):
        return summarize(d[m],s[m],x[m],H,net[m],peer,t.n,den)[0]
    def clock(c):
        return calc(c[d],int((c&oos).sum()))
    groups=dict(
       month={f"2026-{j:02}":clock(month==j) for j in range(1,13)},
       quarter={f"Q{j}":clock((month-1)//3+1==j) for j in range(1,5)},
       temperature={f"R{j}":clock(temp==j) for j in range(1,6)},
       environment={"R1_R2":clock(np.isin(temp,[1,2])),"R3":clock(temp==3),"R4_R5":clock(np.isin(temp,[4,5]))},
       board={b:calc(t.board[ids]==k,t.n-start) for k,b in enumerate(BOARDS)})
    groups["monthly_mature_net_sums"]={f"2026-{j:02}":float(net[(month[d]==j)&(s==0)].sum()) for j in range(1,13)}
    return groups


def gap_buckets(t,d,ids,H,q,r,buck,peer,draws,start):
    s,x=q
    eligible=(s==0)&(buck>=0)
    n=int(eligible.sum())
    z={}
    for j,k in enumerate(fixed.BUCKETS):
        keep=eligible&(buck==j)
        row,_=summarize(d[keep],s[keep],x[keep],H,r[keep],peer,t.n)
        row["mature_valid_gap_fraction"]=int(keep.sum())/n if n else None
        row["mature_all_fraction"]=int(keep.sum())/int((s==0).sum()) if (s==0).any() else None
        z[k]=row
    high=eligible&(buck==4)
    metric,dates=summarize(d[high],s[high],x[high],H,r[high],peer,t.n)
    negative=stats.bootstrap(-dates[start:],draws)
    a=z["GT_POS2"]["trade_net_mean"]
    b=z["NEG2_TO_0"]["trade_net_mean"]
    return dict(buckets=z,mature_gap_n=n,mature_missing_gap_n=int(((s==0)&~eligible).sum()),
                GapToxicity=a-b if a is not None and b is not None else None,
                upper_gap_D_excess=metric["D_excess_mean"],upper_gap_paired_D=metric["D_paired_dates"],
                upper_gap_negative_p=negative["p"],upper_gap_negative_valid_draws=negative["valid_bootstrap_draws"])


def worst(t,d,ids,s,x,gross,cash_peer,gaps_cum,fee):
    alive=np.isin(s,ENTERED)
    m=s==0
    end=np.where(m,x,t.n-1)
    opened=np.minimum(d+1,t.n-1)
    days=gaps_cum[ids,end]-gaps_cum[ids,opened]
    affected=alive&(days>0)
    mature=affected&m
    pct=np.array([.10,.20,.20,.30,.30])[t.board[ids]]
    shocked=1.-(1.-pct)**days
    stressed=gross.copy()
    stressed[mature] *= 1.-shocked[mature]
    censored=shocked[affected&~m]
    returns=stats.fees.net(stressed[m],fee)
    excess=stats.daily_mean(d[m],returns-cash_peer[d[m]],t.n)
    return dict(affected_entered=int(affected.sum()),affected_mature=int(mature.sum()),
      affected_entered_censored=int((affected&~m).sum()),gap_days_mature=int(days[mature].sum()),
      gap_days_entered_censored=int(days[affected&~m].sum()),
      entered_censored_shock_mean=stats.point(censored),
      entered_censored_shock_max=float(censored.max()) if len(censored) else None,
      entered_censored_shock_basis="1-(1-board_limit)^unresolved_held_gap_days; no exit P&L",
      mature_count=int(m.sum()),
      stressed_mature_net_mean=stats.point(returns),stressed_mature_ES05=stats.es_trade(returns),
      stressed_D_excess_mean=stats.point(excess),affects_G1=False)


def decide(cells,means,mechanism,draws):
    passed=[]
    positive=[]
    for r in cells:
        arm,pool,H=(r[k] for k in ("arm","pool","H"))
        eligible=arm in ARM[:4] and pool in ("TOP3","TOP5") and H in (3,5)
        r["G1"]=dict(eligible=eligible,passed=False)
        if not eligible:
            continue
        def at(v,threshold):
            return v is not None and v>=threshold
        numerator=r["monthly_mature_net_sums"]
        total=sum(numerator.values())
        positive_months=sum(numerator[f"2026-{j:02}"]>0 for j in range(1,12))
        worst_month,contribution=max(numerator.items(),key=lambda kv:kv[1])
        concentration=contribution/total if total>0 else None
        a,b=means[arm,pool,H],means[ARM[4],pool,H]
        delta=a-b
        value=stats.point(delta)
        paired=stats.bootstrap(delta,draws)
        upper=mechanism["EX_STAR" if arm in (ARM[0],ARM[2]) else "VOL_RANK"][pool][H]
        toxicity=upper["GapToxicity"]
        high=upper["upper_gap_D_excess"]
        neg_p=upper["upper_gap_negative_p"]
        fallback=toxicity is not None and toxicity<0 and high is not None and high<0 and neg_p is not None and neg_p<.05
        both=(r["D_excess_mean"] or 0.)>0 and (r["unfiltered_C0_sensitivity"]["D_excess_mean"] or 0.)>0
        if both and (r["trade_net_mean"] or 0)>0:
            positive.append((arm,pool,H))
        checks=dict(mean=at(r["trade_net_mean"],.0025),dual_excess_and_BH=bool(both and r["BH_q"]<.05),
                    months=positive_months>=7 and concentration is not None and concentration<=.80,
                    win_or_pnl=at(r["win_rate"],.46) or at(r["pnl_ratio"],1.25),
                    ES05_and_execution=at(r["ES05_trade"],-.15) and at(r["execution_rate"],.90),
                    paired_or_high_gap=bool(at(value,0.) or fallback))
        r["G1"].update(checks=checks,passed=all(checks.values()),positive_months_Jan_Nov=positive_months,
                       positive_month_total_return_sum=total,largest_contributing_month=worst_month,
                       largest_contribution_ratio=concentration,comparison=dict(mean_delta=value,
                       paired_dates=int(np.isfinite(delta).sum()),variant_only=int((np.isfinite(a)&~np.isfinite(b)).sum()),
                       baseline_only=int((~np.isfinite(a)&np.isfinite(b)).sum()),**paired),
                       high_gap_fallback=dict(passed=fallback,GapToxicity=toxicity,upper_gap_D_excess=high,p=neg_p))
        if all(checks.values()):
            passed.append((arm,pool,H))
    cap=[x for x in passed if MODE[x[0]]=="CAP"]
    research=[x for x in passed if MODE[x[0]]=="NO_CHASE"]
    return dict(passes=passed,cap_passes=cap,research_passes=research,eligible_positive_candidates=positive,
        verdict="OOS_PASS_READY_FOR_PANEL" if cap else "OOS_MIXED_HOLD" if research or positive else "OOS_FAIL_STOP")


def evaluate(t,plans,vol,temp,start,gaps):
    ratios=fixed.opening_ratio(t)
    buck=fixed.gap_bucket(ratios)
    gap_cum=np.cumsum(gaps,axis=1,dtype=np.int16)
    days=t.dates[start:]
    draws=stats.p_date_index(days)
    c={str(f):[] for f in FEES}
    diag={str(f):{k:{p:{} for p,_ in POOLS} for k in ("EX_STAR","VOL_RANK","B4_CAP","B4_NO_CHASE")} for f in FEES}
    means={}
    peer_out={}
    tail={}
    same_day=0
    for H in HOLD:
        plain=market_states(t,H,gaps)
        trees={m:gate(plain,buck,m) for m in ("NONE","CAP","NO_CHASE")}
        peers={m:bench(t,raw) for m,raw in trees.items()}
        peer_out[H]={m:{k:[stats.fnum(v) if a.dtype.kind=="f" else int(v) for v in a[start:]] for k,a in group.items()}
                     for m,group in peers.items()}
        for arm in ARM:
            md=MODE[arm]
            x0,y0,r0=trees[md]
            for pool,cap in POOLS:
                d,i,_=stats.columns(plans[arm],cap)
                s,x,r=x0[i,d],y0[i,d],r0[i,d]
                same_day+=int(((s==0)&(x==d+1)).sum())
                for fee in FEES:
                    n=stats.fees.net(r,fee)
                    ordinary=stats.fees.net(peers["NONE"]["mean_gross"],fee)
                    actual=stats.fees.net(peers[md]["mean_gross"],fee)
                    row,daily=summarize(d,s,x,H,n,actual,t.n,t.n-start)
                    row.update(stats.bootstrap(daily[start:],draws))
                    row.update(group(d,i,s,x,H,n,actual,t,temp,start))
                    if md!="NONE":
                        sens,m=summarize(d,s,x,H,n,ordinary,t.n)
                        row["unfiltered_C0_sensitivity"]=dict(D_excess_mean=sens["D_excess_mean"],
                           D_paired_dates=sens["D_paired_dates"],**stats.bootstrap(m[start:],draws))
                    row.update(arm=arm,pool=pool,H=H,mode=md,auction_constraint="PREAUCTION_LIMIT_CAP_NATIVE_OPEN_PROXY" if md=="CAP" else
                        "RESEARCH_ONLY_OPEN_FILL" if md=="NO_CHASE" else "UNFILTERED_HISTORICAL_OPEN",
                        A2_worst_case=worst(t,d,i,s,x,r,actual,gap_cum,fee))
                    c[str(fee)].append(row)
                    if fee==40:
                        means[arm,pool,H]=stats.daily_mean(d[s==0],n[s==0],t.n)[start:]
        for name,ordered,mode in (("EX_STAR",plans[ARM[4]],"NONE"),("VOL_RANK",vol,"NONE"),
                                 ("B4_CAP",plans[ARM[5]],"CAP"),("B4_NO_CHASE",plans[ARM[5]],"NO_CHASE")):
            for pool,cap in POOLS:
                d,i,_=stats.columns(ordered,cap)
                s,x,r=(q[i,d] for q in trees[mode])
                for fee in FEES:
                    n=stats.fees.net(r,fee)
                    peer=stats.fees.net(peers[mode]["mean_gross"],fee)
                    if name.startswith("B4"):
                        diag[str(fee)][name][pool][H]=summarize(d,s,x,H,n,peer,t.n,t.n-start)[0]
                    else:
                        diag[str(fee)][name][pool][H]=gap_buckets(t,d,i,H,(s,x),n,buck[i,d],peer,draws,start)
        if H==5:
            for arm in ARM[:2]:
                a=plans[arm]
                tail[arm]={int(t.dates[d]):[
                  dict(code=str(t.codes[i]),rank_no=j+1,score=float(score),
                       adjusted_gap=stats.fnum(ratios[i,d]-1.),above_upper_price_cap=bool(buck[i,d]==4),
                       entry_and_H5_state=STATE[trees["CAP"][0][i,d]]) for j,(i,score) in enumerate(zip(
                       a[d][0][:5],a[d][1][:5],strict=True))] if d in a else []
                  for d in range(t.n-5,t.n)}
    for fee in FEES:
        fdr.adjust(c[str(fee)])
    decision=decide(c["40"],means,diag["40"],draws)
    return dict(cells=c,opening_benchmark_timeseries=peer_out,G2_opening_diagnostics=diag,
       G2_tail_top5=tail,G1=decision,same_day_buy_sell_count=same_day,
       state_codes=STATE,months_primary="Jan–Nov; concentration denominator includes all matured partial December")
