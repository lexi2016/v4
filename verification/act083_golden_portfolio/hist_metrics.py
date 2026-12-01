"""Portfolio, structure and exact paired attribution from the one Stage B stock pass."""
from collections import Counter
from math import fsum,isfinite

import numpy as np

from golden import board,names,sort_key
from hist_y import CAUSES,MODELS

BANDS=("50M_TO_LT200M","200M_TO_LT500M","500M_PLUS")
BOARDS=("SH_MAIN","SZ_MAIN","CHINEXT","STAR")
WEEKLY=("UNKNOWN","GT","EQ","LT")
SLICES=("ALL",*(f"AMOUNT:{b}" for b in BANDS),*(f"BOARD:{b}" for b in BOARDS),*(f"WEEKLY:{b}" for b in WEEKLY))
ROUTES=(*MODELS,"PAIRED_NO_STOP_T10","PAIRED_R4_T10","PAIRED_NO_STOP_T20","PAIRED_R4_T20")
PORTS=("ALL_GOLDEN_HITS","TOP10_DAILY","BASE50_KNOWN_NON_GOLDEN")


def clean(n):
    return float(n) if isfinite(n) else None


def qmean(v):
    measured=v[np.isfinite(v)]
    return float(np.mean(measured)) if len(measured) else None


def tail(v):
    ordered=np.sort(v[np.isfinite(v)])
    n=len(ordered)
    if not n:
        return None
    k,r=divmod(n,20)
    return float((fsum(ordered[:k])+(ordered[k]*r/20 if r else 0.))/(n/20.))


def daymeans(values,n):
    return np.divide(values,n,where=n>0,out=np.full(len(n),np.nan))


class Tally:
    def __init__(self,dates,top):
        n=len(dates)
        self.dates=dates
        self.top={int(i):set(x) for i,x in top.items()}
        self.population=np.zeros((n,3),np.int64)
        self.count=np.zeros((3,len(ROUTES),len(SLICES),n,len(CAUSES)+3),np.int64)
        self.sums=np.zeros((3,len(ROUTES),len(SLICES),n,3))
        self.matches=np.zeros((3,2,len(CAUSES),len(CAUSES)),np.int64)
        self.qa_rows=self.qa_outcomes=self.raw_bytes=0
        self.cases=[]
        self.by_day=[[] for _ in dates]

    def measure(self,p,r,s,ids,cause,y,proxy):
        self.count[p,r,s,ids,cause]+=1
        good=cause==0
        days,nets=ids[good],y[good]
        self.count[p,r,s,days,len(CAUSES)]+=nets>0
        self.count[p,r,s,days,len(CAUSES)+1]+=nets<0
        self.count[p,r,s,days,len(CAUSES)+2]+=proxy[good]
        self.sums[p,r,s,days,0]+=nets
        self.sums[p,r,s,days,1]+=np.maximum(nets,0)
        self.sums[p,r,s,days,2]+=np.minimum(nets,0)

    def add(self,item):
        days,cat,rows,chosen,results=(item[k] for k in ("days","category","rows","chosen","results"))
        code=item["code"]
        self.population[days,cat]+=1
        self.qa_rows+=item["qa_rows"]; self.qa_outcomes+=item["qa_outcomes"]; self.raw_bytes+=item["raw_bytes"]
        eligible=cat<=1
        ctrl=(cat[eligible]==0)
        chosen_pos=np.searchsorted(chosen,rows["d"])
        is_top=np.array([code in self.top.get(int(row),()) for row in rows["d"]],bool)
        if not np.array_equal(chosen[chosen_pos],rows["d"]):
            raise ValueError("for this stock selected and Y maps differ")
        bb=1+np.digitize(rows["amount20"],[200_000_000.,500_000_000.])
        kind=4+BOARDS.index(item["board"])
        periods=8+rows["weekly"]
        csets=[(0,chosen_pos),(1,chosen_pos[is_top]),(2,np.flatnonzero(ctrl))]
        routes=list(results)
        # The two exits see identical stock/date membership on each paired view.
        for k,(prior,stop) in enumerate(((1,3),(2,4))):
            a,b=(results[j][0] for j in (prior,stop))
            paired=(a==0)&(b==0)
            for p,idx in csets:
                np.add.at(self.matches[p,k],(a[idx],b[idx]),1)
            for j in (prior,stop):
                c,y,_,_,_,proxy=results[j]
                routes.append((np.where(paired,0,-1),y,None,None,None,proxy))
        for p,idx in csets:
            case_index=np.flatnonzero(is_top) if p==1 else np.arange(len(rows)) if p==0 else None
            for route,(c,y,_,_,_,proxy) in enumerate(routes):
                usable=c[idx]>=0
                pick=idx[usable]
                self.measure(p,route,0,chosen[pick],c[pick],y[pick],proxy[pick])
                if p<2 and len(case_index):
                    ic=case_index[usable]
                    for dimensions in (bb[ic],np.full(len(ic),kind),periods[ic]):
                        for g in np.unique(dimensions):
                            q=pick[dimensions==g]
                            self.measure(p,route,int(g),chosen[q],c[q],y[q],proxy[q])
        for j,row in enumerate(rows):
            d=int(row["d"]); i=chosen_pos[j]
            entry=d+1
            self.by_day[d].append((code,float(row["amount20"]),float(row["slope"]),float(row["vr5"]),float(row["tight"])))
            outcome={}
            for base,m in enumerate(MODELS):
                class_,net,ex,tr,flags,proxy=results[base]
                end=int(ex[i]); trig=int(tr[i]); c=int(flags[i]); q=int(class_[i])
                sell=(item["stop_exit_O"] if c else item["stop_exit_C"])[end] if end>=0 else np.nan
                outcome[m]=dict(status=CAUSES[q],net=clean(net[i]),exit_date=self.dates[end] if end>=0 else None,
                    reason=("BREAK_PREV_LOW" if c&1 else "NO_PROFIT_DAY3" if c&2 else "NOMINAL_CLOSE") if (c or q==0) else None,
                    exit_basis=("NEXT_EXACT_OPEN" if c else "NOMINAL_CLOSE") if q==0 else None,
                    trigger_date=self.dates[trig] if trig>=0 else None,trigger_break_previous_low=bool(c&1),
                    trigger_day3_nonprofit=bool(c&2),exit_raw_price=clean(sell),one_price_execution_proxy=bool(proxy[i]))
            self.cases.append(dict(code=code,D=self.dates[d],signal_day_index=d,
                    primary_tactic=names(int(row["mask"]))[0],all_confirmed_tactics=names(int(row["mask"])),
                    in_top10=bool(is_top[j]),amount_band=BANDS[bb[j]-1],board=item["board"],
                    weekly_wy_relation=WEEKLY[int(row["weekly"])],daily_wy_relation="GT",
                    amount20=clean(row["amount20"]),rank_750=clean(row["p750"]),stock_rank_index=int(row["rank"]),
                    daily_w=clean(row["d_w"]),daily_y=clean(row["d_y"]),daily_j=clean(row["d_j"]),
                    weekly_w=clean(row["w_w"]),weekly_y=clean(row["w_y"]),advance30=clean(row["advance30"]),
                    nominal_limit_up_like_count30=int(row["limit_like"]),vr5=clean(row["vr5"]),tightness=clean(row["tight"]),
                    daily_wy_slope=clean(row["slope"]),r4_L_D_adjusted=clean(row["r4_L_D"]),
                    r4_L_D_raw=clean(row["r4_L_D_raw"]),entry_day=self.dates[entry] if entry<len(self.dates) else None,
                    entry_open_raw=clean(item["entry_raw"][j]),entry_open_forward_factor_basis=clean(item["entry_adjusted"][j]),
                    outcomes=outcome))

    def verify(self,partition,top,qa_sample):
        if not np.array_equal(self.population,np.array(partition)):
            raise ValueError("A/B daily partition differs")
        expected0=self.population[:,1]
        expected2=self.population[:,0]
        expected1=np.array([len(top.get(str(j),())) for j in range(len(expected0))])
        expected=np.array([expected0,expected1,expected2])
        totals=self.count[:,:5,0,:,:len(CAUSES)].sum(axis=-1)
        if not np.all(totals==expected[:,None,:]) or sum(expected0)!=len(self.cases):
            raise ValueError("outcome CANDIDATE reason identities do not close")
        for p,ns in enumerate(expected):
            for k in range(2):
                if (self.matches[p,k].sum()!=ns.sum()
                        or self.matches[p,k,0,0]!=self.count[p,5+k*2,0,:,0].sum()
                        or self.matches[p,k,0,0]!=self.count[p,6+k*2,0,:,0].sum()):
                    raise ValueError("paired event eligibility identities do not close")
        for p in (0,1):
            expected=self.count[p,:,0]
            for sect in (slice(1,4),slice(4,8),slice(8,12)):
                if not np.array_equal(self.count[p,:,sect].sum(axis=1),expected):
                    raise ValueError("portfolio structure projection counts do not close")
        for d in qa_sample:
            ref=sorted(self.by_day[d],key=lambda x:sort_key(*x[1:],x[0]))[:10]
            if [x[0] for x in ref]!=top.get(str(d),[]):
                raise ValueError("independent sampled top-10 ranking mismatch")


def metric(c,s,ctrl_c,ctrl_s,days):
    c,s,ctrl_c,ctrl_s=c[days],s[days],ctrl_c[days],ctrl_s[days]
    eff=c[:,0]
    event=daymeans(s[:,0],eff)
    control=daymeans(ctrl_s[:,0],ctrl_c[:,0])
    both=event-control
    win,loss=(int(v) for v in c[:,len(CAUSES):len(CAUSES)+2].sum(axis=0))
    valid=int(eff.sum())
    return dict(candidates=int(c[:,:len(CAUSES)].sum()),valid_trades=valid,
                valid_signal_days=int(np.isfinite(event).sum()),same_day_paired_control_days=int(np.isfinite(both).sum()),
                absolute_net_mean=qmean(event),same_day_base50_excess=qmean(both),event_ES05=tail(event),
                event_wins=win,event_losses=loss,event_flat=valid-win-loss,single_trade_win_rate=win/valid if valid else None,
                profit_loss_ratio=(float(s[:,1].sum())/win)/(-float(s[:,2].sum())/loss) if win and loss else None,
                one_price_endpoint_proxy_count=int(c[:,-1].sum()),
                outcome_cause_counts={cause:int(c[:,j].sum()) for j,cause in enumerate(CAUSES)})


def change(a,b,keys):
    return {k:b[k]-a[k] if b[k] is not None and a[k] is not None else None for k in keys}


def summary(tally,meta):
    cal=np.asarray(tally.dates)
    years=["ALL",*[str(y) for y in range(2019,2024)]]
    masks=[np.ones(len(cal),bool),*(cal//10000==int(y) for y in years[1:])]
    def gather(p,r,s):
        return {y:metric(tally.count[p,r,s],tally.sums[p,r,s],tally.count[2,r,0],tally.sums[2,r,0],d)
                for y,d in zip(years,masks,strict=True)}
    ports={}
    paired_delta={}
    for p,label in enumerate(PORTS[:2]):
        rows=[x for x in tally.cases if p==0 or x["in_top10"]]
        dcounts=Counter(x["D"] for x in rows)
        bands={r:{s:gather(p,j,k) for k,s in enumerate(SLICES) if k}
               for j,r in enumerate(ROUTES[:5])}
        main={r:gather(p,j,0) for j,r in enumerate(ROUTES[:5])}
        keys=("absolute_net_mean","same_day_base50_excess","single_trade_win_rate","profit_loss_ratio","event_ES05")
        pair={}
        for case,k in (("T10",0),("T20",1)):
            b,c=(gather(p,5+k*2,0),gather(p,6+k*2,0))
            base_codes,stop_codes=MODELS[1+k],MODELS[3+k]
            pmap={year:change(b[year],c[year],keys) for year in years}
            pair[case]=dict(no_stop=b,R4=c,R4_minus_no_stop_same_event_identity=pmap,
                            standalone_R4_minus_no_stop={year:change(main[base_codes][year],main[stop_codes][year],keys) for year in years},
                            realized_R4_only_vs_censored_baseline=int(tally.matches[p,k,1,0]),
                            compare_control="Same-day known non-golden BASE, requiring both exits valid in this paired view",
                            cause_cross_matrix=tally.matches[p,k].tolist(),cause_cross_axis_labels=list(CAUSES))
        y_counts={}
        for y,d in zip(years,masks,strict=True):
            n_days=int(d.sum())
            total=sum(dcounts[int(k)] for k in cal[d])
            used=sum(dcounts[int(k)]>0 for k in cal[d])
            y_counts[y]=dict(signal_date_count=used,no_new_signal_dates=n_days-used,exchange_sessions=n_days,
                             total_trigger_stock_days=total,avg_daily_candidates=total/n_days if n_days else None)
        profile=lambda k:dict(Counter(x[k] for x in rows))
        v30=np.asarray([x["advance30"] for x in rows],float)
        structure=dict(amount_band_stock_days=profile("amount_band"),boards=profile("board"),weekly_wy=profile("weekly_wy_relation"),
           numeric_advance30_winning_geometry={"count":len(v30),"min_p25_p50_p75_p90_max":np.quantile(v30,[0,.25,.5,.75,.9,1]).tolist()},
           nominal_limit_up_like_count30_histogram=profile("nominal_limit_up_like_count30"),
           weekly_GT_share_all=sum(x["weekly_wy_relation"]=="GT" for x in rows)/len(rows),
           weekly_GT_share_known=sum(x["weekly_wy_relation"]=="GT" for x in rows)/sum(x["weekly_wy_relation"]!="UNKNOWN" for x in rows))
        ports[label]=dict(signal_accounting=y_counts,outcomes=main,paired_comparisons=pair,
                          D_only_structure_counts=structure,structure_performance=bands,
                          structural_institution_note="Daily amount bands are liquidity proxies, not verified institutional ownership")
    pick=ports["ALL_GOLDEN_HITS"]["structure_performance"]["NO_STOP_T10"]
    income={b:pick["AMOUNT:"+b]["ALL"] for b in BANDS}
    names_good=[b for b in BANDS if income[b]["absolute_net_mean"] is not None]
    best=sorted(names_good,key=lambda b:(-income[b]["absolute_net_mean"],BANDS.index(b)))[0] if names_good else None
    return dict(task="ACT083",scope="IS_PORTFOLIO_INSPECTION_AND_STOCK_AUDIT",guards="RESEARCH_ONLY",historical_pit="CANNOT_CONFIRM",
      range=[20190101,20231231],return_unit="ratio, .01=1%",cost_once=.002,portfolios=ports,
      capital_band_reference=dict(scope="ALL_GOLDEN_HITS NO_STOP_T10",best_band=best,
             report={b:{k:v[k] for k in ("absolute_net_mean","same_day_base50_excess","single_trade_win_rate","valid_trades")} for b,v in income.items()}),
      reference_stage_a_sha256=meta["sha256"],fractional_ES05="Mean of worst 5% signal-date equal-weight returns with fractional edge.",
      controls="Same-day SH/SZ BASE50 known non-ALL. Dropped Top10 overflow is never a control.",
      staged_breadth="Above MA60 STEP1B published breadth.",false_exposure_claims="No open-position inventory was estimated.")
