"""Freeze, check representative entry paths, then execute one admitted formal run."""
import argparse
from collections import Counter
import gzip
import json
import resource
import time

import numpy as np

import source111 as src
import market111 as market
import accounts109r as old
import router111 as router
import signals111 as rules
import trades111 as trades
import stats111 as stats
import report111 as report

NATIVE = src.native
REP = {"MAIN":"000001.SZ","GEM":"300750.SZ","STAR":"688981.SH","BJ":"920000.BJ"}


def sample_rows(entries):
    selected=[]
    for board,code in REP.items():
        possible=[x for x in entries if x["board"]==board]
        e=next((x for x in possible if x["code"]==code),possible[0])
        selected.append(e)
    return selected


def prepare():
    conf=src.contract()
    entries,*_=src.prior.universe()
    for sample,rows in ((False,entries),(True,sample_rows(entries))):
        NATIVE.emit(src.profile_path(sample),src.scope_profile(rows,conf,sample))
    body=NATIVE.json_bytes(src.receipt(conf))
    NATIVE.emit(src.LOCK,body)
    print("ACT111 preoutcome lock",NATIVE.digest(body),flush=True)


def protocol_scalar(value):
    if isinstance(value,np.generic):
        return value.item()
    raise TypeError(f"Unexpected result field, {type(value).__name__}")


def pack(value):
    body=json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":"),
                    default=protocol_scalar).encode()+b"\n"
    return gzip.compress(body,compresslevel=6,mtime=0)


def validate_everything(workers,sample):
    start=time.monotonic()
    guard=src.guard(sample)
    conf=src.contract()
    lock=src.LOCK.read_bytes()
    locked=json.loads(lock)
    NATIVE.require(locked==src.receipt(conf),"ACT111 code, input or scope changed after lock")
    entries,dates,daily,_,l2=src.prior.universe()
    comparison=src.prior.load(src.PINS["ACT109R"])
    NATIVE.require(comparison["date_index"]==dates and comparison["gates"]["G0"]=="PASS"
                   and comparison["v1"]["after"]==locked["v1"] and comparison["guards"]==src.prior.GUARDS,
                   "ACT109R comparator source/contract drift")

    targets=sample_rows(entries) if sample else entries
    px,facts,extra,core,breadth,B,reading=market.read(targets,dates,daily,workers,sample=sample)
    t=market.History(targets,dates,px,extra)
    del extra

    if sample:
        assert set(market.BOARDS[i] for i in t.b)==set(REP)
        assert np.array_equal(market.minimum_lot_shares(np.array([1999.,2000.,2010.,2005.]),
               np.full(4,10.),200,1),[0,200,201,200])
        x=np.tile(np.arange(60.)/10000,(2,1))
        y=1.25*x+.08
        assert np.allclose(market.History.slope(x,y,np.ones_like(x,dtype=bool),60),1.25)
        assert stats.scalar_es([-.3,.1,.2])==(-.3,1)
        yr=t.dates//10_000
        sampled=stats.sampled_calendar(t.dates)
        assert np.array_equal(yr[sampled[0]],yr) and (yr[sampled]==yr).all()
        assert np.isclose(stats.adjusted(dict(zip(stats.SLOTS,[.01,.015,None,.04,None])))["G1_2A"]["BH_q"],.0375)
        assert router.weights(.19).tolist()==[2,1,2]
        assert router.weights(.75).tolist()==[1,2,1]
        assert router.weights(np.nan).tolist()==[1,1,1]
        # Inherit exact F3 fills for the representative stock path, then check
        # raw lot, fee, no rollover, and a concrete F3 invariant.
        for q in px.values():
            old.settlement_indices(q)
        small=old.plans(px,facts,core,breadth,l2)
        books=old.account_books(breadth,px,facts,small,l2,dates,40)
        tracked=router.evaluate(t,px,facts,small,l2,breadth,40)
        corr=stats.correlation(np.arange(t.n,dtype=float),np.arange(t.n,dtype=float),
                               np.flatnonzero(t.dates//10_000==2022),sampled,np.ones(t.n,bool))
        assert np.isclose(corr["correlation"],1.) and np.allclose(corr["ci95"],[1.,1.])
        _,_,_,frozen_queues=rules.events(t,breadth)
        assert all(len(v["sha256"])==64 for v in frozen_queues.values())
        mock_day=next(iter(report.views(t)["2022"]))
        records=np.arange(t.n,dtype=float).tolist()
        records[mock_day]=None
        nullable=np.array(records,dtype=float)
        corr_nullable=stats.correlation(np.arange(t.n,dtype=float),nullable,
                          np.flatnonzero(t.dates//10_000==2022),sampled,np.ones(t.n,bool))
        assert corr_nullable["n_dates"]==corr["n_dates"]-1
        nav_receipt=report.nav_diagnostic(trades.standalone_nav(t,{},40,5),books,report.views(t),
                                          sampled,compare_corr=True)
        coverage=rules.status_of_market(t,100)[-1]
        test_bundle=dict(NAV=nav_receipt,cov=coverage,finite=np.bool_(True),settlement=np.int64(1),
                         F3=tracked["fixed"]["family"]["F3"],corr_nullable=corr_nullable)
        packed=pack(test_bundle)
        decoded=json.loads(gzip.decompress(packed))
        assert decoded["finite"] is True and decoded["cov"]==coverage and decoded["settlement"]==1
        injected=t.n//2
        k=int(np.flatnonzero(t.b==0)[0])
        picks=np.array([k],dtype=int)
        d=next(i for i in range(injected,injected+80) if t.buy[k,i+1] and t.sell[k,i+5])
        expected=float(old.net(t.close[k,d+5]/t.open[k,d+1],40))
        values,exits,reasons=trades.execution(t,d,d+5,picks,40,d+5)
        assert np.array_equal(exits,[d+5]) and np.array_equal(reasons,[0])
        assert np.allclose(values,[expected])
        a,exits,reasons=trades.execution(t,d,d+5,picks,40,d+4)
        assert np.isnan(a[0]) and exits.tolist()==[-1] and reasons.tolist()==[trades.CENSOR]
        assert tracked["F3_daily_order_fill_exit_cash_NAV_equal"]
        # Run one nontrivial order routed into F4; disable other selector gates
        # for no symbols, retain all original quote and capacity mechanics.
        plans=({a:[[] for _ in dates] for a in small[0]},[[] for _ in dates],
               [[] for _ in dates],small[3],small[4])
        plans[2][d].append((d,str(t.codes[k]),1,0.))
        funded=np.full(t.n,.19)
        pair=router.evaluate(t,px,facts,plans,l2,funded,40)
        assert pair["F3_daily_order_fill_exit_cash_NAV_equal"]
        f=[x[4] for x in pair["fixed"]["family"]["F4"]["audit"] if x[1]=="BUY"]
        r=[x[4] for x in pair["routed"]["family"]["F4"]["audit"] if x[1]=="BUY"]
        assert f and r and r[0]>f[0]
        NATIVE.require(NATIVE.v1(conf)==locked["v1"],"V1 drift on canary")
        body=NATIVE.json_bytes(dict(status="PASS",lock=NATIVE.digest(lock),physical_read=reading,
            representative_codes=t.codes.tolist(),F3_isolated=True,F4_buy_lots=[f,r],sandbox=guard,
            volatility_beta_test="PASS",date_segment_check="PASS",maturity_censor="PASS"))
        NATIVE.emit(src.CANARY,body)
        print("ACT111 signed-range and execution canary PASS",flush=True)
        return
    canary=json.loads(src.CANARY.read_bytes())
    NATIVE.require(canary["status"]=="PASS" and canary["lock"]==NATIVE.digest(lock),"ACT111 canary mismatch")
    signals,cold,temperature,freezes=rules.events(t,breadth)
    print("ACT111 candidate prelocks",[(k,len(d),sum(len(a) for a,_ in d.values())) for k,d in signals.items()],flush=True)
    for q in px.values():
        old.settlement_indices(q)
    plans=old.plans(px,facts,core,breadth,l2)
    windows=report.views(t)
    samples=stats.sampled_calendar(t.dates)
    z=dict(task="ACT-111",status="WRITER_EVIDENCE_READY",required_review=src.PASS_SIGNAL,
        G0="PASS",physical_read=reading,guards=src.prior.GUARDS,universe=len(px),
        board_counts=src.prior.BOARD_COUNTS,code_index=t.codes.tolist(),date_index=dates,
        breadth=[stats.val(x) for x in breadth],breadth_counts=B.T.tolist(),
        HISTORICAL_ST_PIT_STATUS=src.prior.ST,ST_filter_applied=False,
        input_membership_status="OBSERVED_LISTED_PROXY_DELIST_PIT_UNAVAILABLE",
        zero_order_scope="isolated simulations only; simulation instructions recorded separately",
        v1=dict(before=locked["v1"],after=None),source_pins=locked["source"],
        documents=locked["documents"],execution_lock_sha256=NATIVE.digest(lock),sandbox=guard,
        sample=canary,bootstrap=dict(seed=stats.SEED,replicates=stats.B,mean_block=stats.BLOCK,
                RNG="PCG64",partition="within year by complete calendar",slots=stats.SLOTS),
        cold_by_date_index=cold,medium_by_date_index=temperature,medium_freeze_by_date_index=freezes,
        order_outcome_code=trades.OUTCOME,matched_peer_index_sentinel=-1,
        candidate_code_index_by_slot={k:{d:a.tolist() for d,(a,_) in val.items()} for k,val in signals.items()},
        matched_peer_code_index_by_slot={k:{d:m.tolist() for d,(_,m) in val.items()} for k,val in signals.items()},
        candidate_record_columns=["D_index","security_index","unit_reason_idx","unit_exit_idx_or_minus1",
            "unit_R_net","unit_C1_net","unit_Z","slot_R_net","slot_C1_net",
            "slot_reason_idx","slot_exit_idx_or_minus1","slot_Z"],
        F3_ledger_columns=["D_index","security_index","native_exit_index","policy_exit_index",
            "trigger_index","common_end_index","structure_status","policy_return","native_return",
            "all_A_C0_return","matched_C1_return","Z"],
        account_daily_columns=["NAV","cash_including_receivable","marked_holdings","pre_Beta","positions"],
        family_account_daily_columns=["free_cash","receivable","marked_holdings","NAV","pre_Beta",
            "positions","cumulative_net_capital"],fees={})
    for cost in (40,0):
        books=old.account_books(breadth,px,facts,plans,l2,dates,cost)
        tape=trades.validate_f3(t,comparison,books["F3"][0],cost,px)
        print(f"ACT111 {cost}bp original F3 fills reconciled, {len(tape)} attempts filled",flush=True)
        fresh=trades.cohorts(t,signals,cold,cost)
        parts={}
        for k,res in fresh.items():
            res["name"]=k
            parts[k]=report.event_branch(t,k,res,windows,samples,cost=cost,reference=books,events=signals[k])
            parts[k].update(records=res["records"],execution_by_date=res["evidence"],
                            cutoff_inventory=res["cutoff_inventory"])
            ledger=trades.standalone_nav(t,signals[k],cost,rules.HORIZONS[k])
            parts[k]["standalone_NAV_diagnostic"]=report.nav_diagnostic(
                ledger,books,windows,samples,compare_corr=k=="3C")
        print(f"ACT111 {cost}bp cold/medium benchmarks and matched blocks checked",flush=True)
        f3=trades.shadow_f3(t,tape,px,cost,plans[1])
        parts["4C"]=report.event_branch(t,"4C",f3,windows,samples,cost=cost)
        parts["4C"].update({k:v for k,v in f3.items() if k not in ("cohorts","records")})
        parts["4B"]=report.account_branch(t,router.evaluate(t,px,facts,plans,l2,breadth,cost),windows,samples)
        print(f"ACT111 {cost}bp F3 and settled-cash invariants checked",flush=True)
        z["fees"][str(cost)]=parts
    z["gates"]=report.gate_book(z["fees"]["40"])
    h=z["fees"]["40"]
    bj=market.INDEX["BJ"]
    routed_bj={}
    routed_bj_closed={}
    for a in ("fixed","routed"):
        journal=h["4B"][a]["family"]
        for region in ("discovery","validation"):
            ii=set(windows[region].tolist())
            fills=[row for f in journal.values() for row in f["audit"]
                           if row[1]=="BUY" and row[2] in ii and t.b[t.ids[row[3]]]==bj]
            routed_bj[a+"_"+region]=len(fills)
            cutoff=int(windows[region][-1])
            routed_bj_closed[a+"_"+region]=sum(
                row[1]=="SELL" and row[2] in ii and row[0]<=cutoff and t.b[t.ids[row[3]]]==bj
                for f in journal.values() for row in f["audit"])
    z["BJ_coverage"]=dict(signed_universe=239,**dict(
        candidate_unique_all_prototypes=len({i for dd in signals.values() for a,_ in dd.values()
                                             for i in a if t.b[i]==bj}),
        completed_unique_all_prototypes=len({row[1] for k in ("2A","2B","3C") for row in h[k]["records"]
                                             if row[9]==0 and t.b[row[1]]==bj}),
        fills_40bp_by_gate={k:h[k]["periods"]["validation"]["boards"]["BJ"]["completed_n"]
                           for k in ("2A","2B","3C","4C")},
        fills_4B_40bp=routed_bj))
    z["BJ_coverage"]["4B_fills_40bp"]=routed_bj
    z["BJ_coverage"]["4B_closed_40bp"]=routed_bj_closed
    after=NATIVE.v1(conf)
    NATIVE.require(after==locked["v1"], "post-run V1 hash drift")
    z["v1"]["after"]=after
    z["resource"]=dict(workers=workers,elapsed_s=round(time.monotonic()-start,3),
        maxrss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    js=pack(z)
    md=report.render(z)
    NATIVE.emit(src.GZ,js)
    NATIVE.emit(src.MD,md)
    print("ACT111 exact",len(js),len(md),json.dumps({k:v["status"] for k,v in z["gates"].items()}),flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("freeze","canary","compute"))
    p.add_argument("--workers",default=12,type=int)
    a=p.parse_args()
    if a.phase=="freeze":
        prepare()
    else:
        validate_everything(a.workers,a.phase=="canary")


if __name__=="__main__":
    main()
