"""Historical open-gate flow, gap diagnostics and paired evaluation."""
import numpy as np

import assess113 as fixed
import assess114 as reusable
from signals115 import ARMS, COMP, NO_CHASE, EX, AC, BUCKETS, gap_bucket

HOLD = reusable.HOLD
FEES = reusable.FEES
POOLS = reusable.POOLS
STATE = (*fixed.STATE,"GAP_BELOW_NEG5","GAP_ABOVE_POS2","GAP_REFERENCE_MISSING")


def after_gap(state, exit, gross, buckets):
    selected=state.copy()
    market=np.isin(state,[0,5])
    for bucket,code in ((0,6),(4,7),(-1,8)):
        selected[market&(buckets==bucket)]=code
    return selected,np.where(selected==0,exit,state.shape[1]),np.where(selected==0,gross,np.nan)


def rate(n,d):
    return n/d if d else None


def execution(state, market, buckets):
    observable=state!=4
    entered=np.isin(state,[0,5])
    potential=np.isin(market,[0,5])
    filtered=(state==6)|(state==7)
    obs=int(observable.sum())
    n=int(entered.sum())
    pot=int(potential.sum())
    miss=int((state==8).sum())
    no_buy=int(np.isin(market,[1,2,3]).sum())
    assert obs==n+int(filtered.sum())+miss+no_buy
    assert pot==n+int(filtered.sum())+miss
    return dict(locked_intents=len(state),observable_next_session_intents=obs,
        no_next_session_intents=int((~observable).sum()), market_unfillable_count=no_buy,
        potential_market_buy_count=pot, actual_entries=n, bought_right_censored_exit=int((state==5).sum()),
        execution_rate=rate(n,obs), market_feasible_acceptance_rate=rate(n,pot),
        gap_filtered_count=int(filtered.sum()), gap_too_low_count=int((state==6).sum()),
        gap_too_high_count=int((state==7).sum()), gap_reference_missing_blocks=miss,
        market_feasible_gap_reference_missing=int((potential&(buckets<0)).sum()))


def bucket_summaries(d, state, exits, H, net, peer, n, buckets):
    mature=state==0
    good=mature&(buckets>=0)
    denominator=int(good.sum())
    results={}
    for k,label in enumerate(BUCKETS):
        choose=good&(buckets==k)
        results[label]=fixed.summarize(d[choose],state[choose],exits[choose],H,net[choose],peer,n)[0]
        results[label]["share_of_mature_valid_gap"]=rate(int(choose.sum()),denominator)
        results[label]["share_of_all_mature"]=rate(int(choose.sum()),int(mature.sum()))
    return dict(mature_n=int(mature.sum()),mature_valid_gap_n=denominator,
                mature_missing_gap_n=int((mature&~good).sum()),buckets=results)


def block_acceptance(cells,fee,means,draws):
    reusable.adjust(cells)
    by_key={(r["arm"],r["pool"],r["H"]):r for r in cells}
    def at(v,k):
        return v is not None and v>=k
    for row in cells:
        arm,pool,H=(row[k] for k in ("arm","pool","H"))
        year_positive=sum((v["trade_net_mean"] or 0.)>0 for v in row["annual"].values())
        row["positive_trade_mean_years"]=year_positive
        row["win_rate_above_50pct"]=(row["win_rate"] or 0.)>.50
        gates=dict(mean=at(row["trade_net_mean"],.0035),excess=(row["D_excess_mean"] or 0.)>0.,
                   BH=row["BH_q"]<.05,years=year_positive>=4,
                   win_OR_pnl=at(row["win_rate"],.48) or at(row["pnl_ratio"],1.30),
                   ES05=at(row["ES05_trade"],-.14),sample=row["n"]>=1000)
        eligible=fee==40 and pool in ("TOP3","TOP5") and H in (3,5) and arm in COMP
        row["G1"]=dict(absolute_checks=gates,eligible=eligible,passed=False)
        if arm not in COMP:
            continue
        variant,baseline=means[arm,pool,H],means[COMP[arm],pool,H]
        v,b=np.isfinite(variant),np.isfinite(baseline)
        delta=variant-baseline
        d=fixed.point(delta)
        test=fixed.bootstrap(delta,draws)
        old_es=by_key[COMP[arm],pool,H]["ES05_trade"]
        new_es=row["ES05_trade"]
        delta_es=new_es-old_es if new_es is not None and old_es is not None else None
        relative=dict(positive=(d or 0.)>0.,p=test["p"] is not None and test["p"]<.05,
                      ES05_margin=at(delta_es,-.005))
        row["G1"].update(comparator=COMP[arm],relative_checks=relative,
            paired=dict(mean_delta=d,paired_dates=int((v&b).sum()),variant_only_dates=int((v&~b).sum()),
                baseline_only_dates=int((b&~v).sum()),neither_dates=int((~v&~b).sum()),
                ES05_delta_pp=100.*delta_es if delta_es is not None else None,**test),
            passed=eligible and all(gates.values()) and all(relative.values()))


def evaluate(t, plans, missing, temperature, start, ratios):
    cells={str(f):[] for f in FEES}
    means={f:{} for f in FEES}
    draws=fixed.p_date_index(t.dates[start:])
    count=np.arange(t.n)>=start
    gap=gap_bucket(ratios)
    top={a:{int(d-start):[[int(i),float(s)] for i,s in zip(ids[:5],score[:5],strict=True)]
            for d,(ids,score) in rows.items()} for a,rows in plans.items()}
    C0, C0_gap, top_e, bucket_out={},{},{},{}
    same_day=0
    for H in HOLD:
        state, sold, gross = fixed.outcomes(t,H)
        market_b=fixed.bench(t,gross,state)
        nc=after_gap(state,sold,gross,gap)
        gap_b=fixed.bench(t,nc[2],nc[0])
        gap_b.update(gap_filtered=(t.valid&np.isin(nc[0],[6,7])).sum(axis=0),
                     gap_reference_missing=(t.valid&(nc[0]==8)).sum(axis=0))
        def encode_bench(b):
            return {key:[fixed.fnum(v) if col.dtype.kind=="f" else int(v) for v in col[start:]]
                    for key,col in b.items()}
        C0[H]=encode_bench(market_b)
        C0_gap[H]=encode_bench(gap_b)
        top_e[H]={}
        for arm in ARMS:
            gate=arm in NO_CHASE
            X=nc if gate else (state,sold,gross)
            top_e[H][arm]={int(d-start):[[int(X[0][i,d]),int(X[1][i,d]-start) if X[0][i,d]==0 else None,
                                         fixed.fnum(X[2][i,d])] for i in ids[:5]]
                           for d,(ids,_) in plans[arm].items()}
            for pool,cap in POOLS:
                d, ids, _=fixed.columns(plans[arm],cap)
                s,x,g=(m[ids,d] for m in X)
                bucket=gap[ids,d]
                execution_counts=execution(s,state[ids,d],bucket)
                same_day+=int(((s==0)&(x==d+1)).sum())
                for fee in FEES:
                    net=fixed.fees.net(g,fee)
                    regular=fixed.fees.net(market_b["mean_gross"],fee)
                    peer=fixed.fees.net(gap_b["mean_gross"],fee) if gate else regular
                    r, ds=fixed.summarize(d,s,x,H,net,peer,t.n,den_days=int(count.sum()))
                    r.update(execution_counts,arm=arm,pool=pool,H=H,primary_C0="SAME_GAP" if gate else "UNFILTERED")
                    r.update(fixed.bootstrap(ds[start:],draws))
                    r.update(reusable.slices(d,ids,(s,x,H,net,peer),t,temperature,count))
                    if gate:
                        no_gate, sens=fixed.summarize(d,s,x,H,net,regular,t.n)
                        r["unfiltered_C0_sensitivity"]={"D_excess_mean":no_gate["D_excess_mean"],
                            "D_paired_dates":no_gate["D_paired_dates"],**fixed.bootstrap(sens[start:],draws)}
                    if arm in (EX,AC) and pool!="ALL":
                        bucket_out.setdefault(str(fee),{}).setdefault(arm,{}).setdefault(pool,{})[H]=(
                            bucket_summaries(d,s,x,H,net,regular,t.n,bucket))
                    cells[str(fee)].append(r)
                    means[fee][arm,pool,H]=fixed.daily_mean(d[s==0],net[s==0],t.n)[start:]
    for fee in FEES:
        block_acceptance(cells[str(fee)],fee,means[fee],draws)
    tgap={a:{int(d-start):[[fixed.fnum(ratios[i,d]-1.),int(gap[i,d])] for i in ids[:5]]
             for d,(ids,_) in plans[a].items()} for a in (EX,AC)}
    full_missing={str(t.dates[d]):ids.tolist() for d,ids in missing.items()}
    return dict(cells=cells,benchmarks_by_H=C0,gap_benchmarks_by_H=C0_gap,
                gap_bucket_diagnostics=bucket_out,top5_ranked=top,top5_executions_by_H=top_e,
                gap_top5_anchors=tgap,vol_rank_causal_feature_missing=full_missing,
                same_day_buy_sell_count=same_day,G1_pass=[(r["arm"],r["pool"],r["H"]) for r in cells["40"] if r["G1"]["passed"]])
