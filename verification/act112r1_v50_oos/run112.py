"""Multi-phase blinded runner. Formal market consumption is exclusive."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
import json
import os
import resource
import time

import numpy as np

import source112 as src
import bounded112 as bounded
import market112 as market
import accounts109r as old
import ledger112 as ledger
import metrics112 as metrics
import report112 as report
import stats111 as stats
from market111 import History
from trades111 import Q

N=src.native
NAMES=dict(F1="F1",F2="F2_RAW",F2_M405_CLEAN="F2_M405_CLEAN",F3="F3_RAW",F4="F4")


def freeze():
    conf=src.scope()
    refs,*_=src.entries()
    _,_,gbbq=src.parser()
    code=src.evidence(conf)
    profiles={}
    for phase in ("index","canary","formal"):
        rep=src.rep(refs) if phase=="canary" else refs
        raw=src.profile(conf,rep,None if phase=="index" else gbbq,phase)
        N.emit(src.profile_file(phase),raw)
        profiles[phase]=src.sha(raw)
    data=report.encode(code|dict(profiles=profiles,native_generation=N.NATIVE.name))
    N.emit(src.LOCK,data)
    print("ACT112R1 PREOPEN_LOCK",src.sha(data),flush=True)


def open_phase(phase):
    conf=src.scope()
    refs,days,daily,l2=src.entries()
    code,k,gbbq=src.parser()
    if phase=="canary":
        refs=src.rep(refs)
    cfg,paths=src.paths(conf,[e["code"] for e in refs],None if phase=="index" else gbbq)
    b=src.assert_sandbox(paths[0],gbbq,phase)
    src.audit_install(cfg,paths,writes=src.phase_writes(phase))
    lock=src.verify_lock(conf)
    black_ref=N.NATIVE.parents[1]/"qfq_adjustment_input.json"
    try:
        open(black_ref,"rb")
    except PermissionError as exc:
        N.require("before open" in str(exc) or "forbidden source name" in str(exc),
                 "Python whitelist did not fail before open")
    else:
        raise AssertionError("forbidden path pre-open guard missing")
    return conf,refs,days,daily,l2,code,k,gbbq,cfg,paths,lock,b


def date_index(workers):
    conf,refs,days,_,_,_,_,_,_,_,lock,guard=open_phase("index")
    z=bounded.index(refs,days,workers)
    z["whitelist"]=guard
    z["preopen_lock_sha256"]=src.sha(src.LOCK.read_bytes())
    body=report.encode(z)
    N.emit(src.INDEX,body)
    N.emit(src.INDEX_HASH,(src.sha(body)+"\n").encode())
    print("ACT112R1 DATE_METADATA_ONLY",src.sha(body),flush=True)


def release_token():
    lock=src.sha(src.LOCK.read_bytes())
    idx=src.INDEX.read_bytes()
    idx_sha=src.sha(idx)
    N.require(idx_sha==src.INDEX_HASH.read_text().strip(),"bounded date index SHA drift")
    canary=src.CANARY.read_bytes()
    can=json.loads(canary)
    N.require(can["status"]=="PASS" and can["preopen_lock_sha256"]==lock,"canary not rooted in this freeze")
    d=json.loads(src.RELEASE.read_bytes())
    wanted=dict(task="ACT-112R1",authorization="ACT112R1_PRE_RUN_REVIEW_PASS",
                preopen_lock_sha256=lock,date_index_sha256=idx_sha,canary_sha256=src.sha(canary))
    N.require(all(d.get(k)==v for k,v in wanted.items()),"missing independently approved release")
    token=report.encode(wanted|{"once_only":True,"created_utc_seconds":time.time()})
    with src.NONCE.open("xb") as f:
        f.write(token)
        f.flush()
        os.fsync(f.fileno())
    return json.loads(idx),wanted


def trim_series(d,start):
    return {k:[stats.val(x) for x in series[start:]] for k,series in d.items()}


def market_benchmark(t,nav,name,start,init):
    returns=metrics.daily_returns(nav,init)
    output={}
    for w,ii in metrics.windows(t.dates).items():
        excess=returns[ii]-t.market[ii]
        actual=np.isfinite(excess)
        output[w]=dict(mean_excess=stats.avg(excess), excess_t=metrics.tval(excess),
                       benchmark_day_mean=stats.avg(t.market[ii]),n_dates=int(actual.sum()))
    return output


def serialize_trades(t,trades,cost,start):
    fees=old.FEES[cost][1]
    return [[r.d-start,int(t.ids[r.c]),r.x-start if r.price is not None else None,r.h,
             r.entry,r.price,r.units,r.basis,r.net(fees),
             (r.trigger-start if r.trigger>=0 else None),r.unknown,r.at_open]
            for r in sorted(trades,key=lambda z:(z.d,z.c))]


def router_ledger(r,start):
    f3=r["fixed"]["family"]["F3"]
    result={"F3_daily_order_fill_exit_cash_NAV_equal":r["F3_daily_order_fill_exit_cash_NAV_equal"],
            "F3_ledger_sha256":r["F3_ledger_sha256"],"warmup_four_quarters_funding_invariant":True,
            "risk":trim_series(r["risk"],start),
            "daily_returns":trim_series(r["data"],start),"match_coverage_all_days":r["match_coverage"]}
    for kind in ("fixed","routed"):
        z=r[kind]
        fam={name:dict(row,path=row["path"][start:])
             for name,row in z["family"].items()}
        result[kind]=dict(z,daily=z["daily"][start:],family=fam)
    return result


def evaluate(t,px,facts,core,breadth,l2,*,inject=None):
    for q in px.values():
        old.settlement_indices(q)
    start=int(np.flatnonzero(t.dates>=src.START)[0])
    dates=t.dates.tolist()
    plans=ledger.without_warmup(old.plans(px,facts,core,breadth,l2),start)
    if inject is not None:
        d,c=inject
        for j in (1,2):
            plans[j][d]=[(d,c,1,0.)]
    windows=metrics.windows(t.dates)
    bm=old.benchmark(px,sorted(px),{"OOS":windows["OOS"]},(2,10,20),len(dates))
    board={c:src.prior.native.board_for(str(c)) for c in t.codes}
    temp=old.temperatures(breadth)
    results={}
    for cost in (40,0):
        benchmark={h:metrics.fees_net(x[0],cost) for (_,h),x in bm.items()}
        out_arms={}
        trade_arms={}
        books=ledger.frozen_arms(dates,px,facts,plans,l2,breadth,cost)
        for f,name in NAMES.items():
            horizon=old.PP.get(f,10)
            tracked,nav,seed=ledger.original_positions(books[f][0],px,horizon,cost)
            trade_arms[name]=tracked
            out_arms[name]=metrics.describe(t.dates,px,tracked,nav,seed,board,temp,cost,benchmark)
        base=trade_arms["F3_RAW"]
        shadow=ledger.residual_exit(t,base,px)
        seed=old.legacy.INITIAL
        shadow_cash=ledger.shadow_min_cash(shadow,seed,t.n,cost)
        shadow_delta,*_=ledger.contributions(shadow,px,t.n,cost,board,temp)
        shadow_nav=seed+np.cumsum(shadow_delta["ALL"])
        out_arms["F3_KB43_4C"]=metrics.describe(t.dates,px,shadow,shadow_nav,seed,board,temp,cost,benchmark)
        trade_arms["F3_KB43_4C"]=shadow
        r=ledger.frozen_router(t,px,facts,plans,l2,breadth,cost,start)
        calc=max(r[k]["portfolio_nav_error"] for k in ("fixed","routed"))
        N.require(r["F3_daily_order_fill_exit_cash_NAV_equal"] and calc<=1e-6,"routed physical isolation/identity")
        for book_name,name in (("fixed","P0"),("routed","P1")):
            nav=np.array([row[0] for row in r[book_name]["daily"]])
            trades=ledger.legal_tape(r[book_name],px,cost)
            trade_arms[name]=trades
            out_arms[name]=metrics.describe(t.dates,px,trades,nav,Q,board,temp,cost,benchmark)
            for w,m in market_benchmark(t,nav,name,start,Q).items():
                out_arms[name]["periods"][w]["daily_equal_weight_market"]=m
        inference=metrics.periods(trade_arms,t.dates,cost,benchmark,r,base,shadow)
        q=metrics.qvalues(inference)
        gates=metrics.gate(out_arms,inference,q)
        for a,v in out_arms.items():
            v["NAV"]=v["NAV"][start:]
            v["strata_pnl_CNY"]={k:x[start:] for k,x in v["strata_pnl_CNY"].items()}
        results[str(cost)]=dict(arms=out_arms,inference=inference,slots=q,gates=gates,
            account_identity_max_CNY=calc,F3_same_entry=dict(same_entry=True,
                shadow_min_cash_CNY=float(shadow_cash),shadow_self_finances=bool(shadow_cash>=-1e-6),
                STRUCTURE_UNKNOWN=sum(x.unknown for x in shadow),
                triggered=sum(x.trigger>=0 for x in shadow)),
            benchmark_by_H={str(h):[stats.val(x) for x in b[start:]] for h,b in benchmark.items()},
            benchmark_by_H_eligible_counts={str(h):c[start:].tolist() for (_,h),(_,c) in bm.items()},
            trade_tapes={a:serialize_trades(t,x,cost,start) for a,x in trade_arms.items()},
            router_daily_ledger=router_ledger(r,start))
    return results,temp


def main_result(t,px,facts,core,b,reading,bcount,events,cfg,l2,lock,guard,index,auth,*,inject=None):
    start=int(np.flatnonzero(t.dates>=src.START)[0])
    books,temp=evaluate(t,px,facts,core,b,l2,inject=inject)
    after=N.v1(cfg)
    N.require(after==lock["v1"],"V1 drift")
    header=index["header_only_by_method"]
    bd=reading.pop("daily_good_by_board")
    data=dict(task="ACT-112R1",gates=books["40"]["gates"],fees=books,
        physical_read=reading,GBBQ=events,date_index=t.dates[start:].tolist(),full_code_index=t.codes.tolist(),
        frozen_roster_count=len(t.codes),board_counts=src.prior.BOARD_COUNTS,
        board_observed_volume={k:x[start:].tolist() for k,x in bd.items()},
        market_simple_eq_return=[stats.val(x) for x in t.market[start:]],
        market_return_eligible_counts=np.isfinite(t.ret[:,start:]).sum(axis=0).tolist(),
        market_return_missing_fraction=(1-np.isfinite(t.ret[:,start:]).sum(axis=0)/t.size).tolist(),
        market_breadth=[stats.val(x) for x in b[start:]],breadth_counts=bcount[:,start:].T.tolist(),
        market_temperature=temp[start:].tolist(),v1=dict(before=lock["v1"],after=after),
        date_boundary=dict(date_header_bytes=4*sum(n for k,n in header.items() if k.endswith("_date_headers")),
            future_date_header_bytes=4*header.get("forbidden_period_header_only",0),
            current_day_date_header_bytes=4*header.get("today_date_header_only",0),
            header_tallies=header,source_generation=N.NATIVE.name,method=index["date_source"],
            date_session_year_counts=index["evaluation_day_counts"],numeric_read_slices=len(index["entries"])),
        raw_path_guard=guard,HISTORICAL_ST_PIT_STATUS=src.prior.ST,
        board_semantics="frozen 5256, no new OOS listings; contemporaneous observed quotes without synthetic carry",
        guards=src.prior.GUARDS,formal_runs=1,launch_proof=auth,
        git_sync_audit=json.loads(src.GIT_AUDIT.read_bytes()),
        ledger_semantics=dict(trade=["D_index","security_index","sale_index_or_null","H","entry_adj",
            "exit_adj","adjusted_units","entry_cost","net","residual_trigger_index_or_null","unknown_structure","open_exit"],
            portfolio_daily=["NAV","cash_with_receivable","holdings_value","prior_beta","positions"],
            allocation_per_board="whole-arm capital plus stratum absolute marked PnL",
            cohort_right_censor="signal-year assigned; cutoff observed only"),
        bootstrap=dict(seed=stats.SEED,draws=stats.B,mean_block=stats.BLOCK,
                       process="joint stationary complete calendar sampled within each market year"))
    N.require(all(reading[k]==0 for k in ("prohibited_2026_plus_ohlcv_bytes_read","today_20261203_20261204_bytes_read",
             "qfq_adjustment_input_bytes_read","synthetic_bars")),"numeric forbidden reads")
    return data


def canary():
    conf,refs,days,daily,l2,code,k,gbbq,cfg,paths,locked,guard=open_phase("canary")
    receipt=json.loads(N.pinned(src.INPUT_INDEX,src.INPUT_INDEX_SHA))
    events,verify=bounded.bounded_gbbq(code,gbbq,src.WARM,receipt)
    rows=[bounded.scan_one(x,src.WARM)[0] for x in refs]
    px,facts,extra,core,b,B,reading=market.collection(rows,days,daily,events,gbbq,code,cfg,paths,2,sample=True)
    # Check original historical feature outputs using the very same approved
    # native GBBQ terms. The inherited feature routine does not open old
    # adjustment staging during this path.
    from market111 import symbol
    x=refs[0]
    c,p,f,_,_,_,_,u=symbol(x)
    assert all(np.array_equal(v,px[c][name],equal_nan=True) for name,v in p.items())
    assert all(np.array_equal(v,facts[c][name],equal_nan=True) for name,v in f.items())
    assert np.array_equal(u,extra[c])
    # Exercise exactly the process and open guards used for the formal reader,
    # while giving it only a <=2023 warmed representative.
    args=(days,events,code,gbbq,cfg,paths,src.WARM,False,True)
    with ProcessPoolExecutor(max_workers=1,mp_context=get_context("spawn"),
                 initializer=market.init,initargs=args) as p:
        raw=p.submit(market.calculate,rows[0]).result()
        assert raw[0]==rows[0]["code"] and raw[6]==rows[0]["records"]*32
    # Relabel only the signed <=2023 history for a complete gate/serialization
    # rehearsal. It is a test input, not output economics.
    fake=[d+20000 if d//10000 in (2022,2023) else d for d in days]
    t=History(refs,fake,px,extra)
    warm_i=int(np.flatnonzero(t.dates>=src.START)[0])
    jd=next(i for i in range(warm_i,len(days)-21) if px["000001.SZ"]["buy"][i+1])
    verify["gbbq_post_2025_records_dropped"]=0
    i=dict(header_only_by_method={},date_source="CANARY_RELABEL",evaluation_day_counts={2024:242,2025:242},entries=rows)
    data=main_result(t,px,facts,core,b,reading,B,verify,conf,l2,locked,guard,i,{"test_only":True},inject=(jd,"000001.SZ"))
    packed=report.pack(data)
    assert all(0<len(blob)<=report.MAX for blob in packed.values())
    assert len(data["fees"]["40"]["trade_tapes"]["F3_RAW"])>=1
    assert len(data["fees"]["40"]["arms"])==8
    assert data["fees"]["40"]["router_daily_ledger"]["F3_daily_order_fill_exit_cash_NAV_equal"]
    N.emit(src.CANARY,report.encode(dict(status="PASS",preopen_lock_sha256=src.sha(src.LOCK.read_bytes()),
          representative_names=t.codes.tolist(),source_numeric_cutoff=src.WARM,
          signed_representative_numeric_bytes=reading["numeric_bytes"],gbbq_historical_digest=verify["admitted_clear_record_sha256"],
          formal_oos_count=0,worker_guard="PASS",full_serialization_cap="PASS",original_feature_differential="PASS",
          warmup_quarters_untouched="PASS",
          outputs={p.name:len(x) for p,x in packed.items()},whitelist=guard)))
    print("ACT112R1 HISTORICAL_ONLY_CANARY_PASS",flush=True)


def formal(workers):
    t0=time.monotonic()
    conf,refs,warm,daily,l2,code,k,gbbq,cfg,paths,locked,guard=open_phase("formal")
    idx,proof=release_token()
    N.require(idx["preopen_lock_sha256"]==proof["preopen_lock_sha256"] and idx["date_index"][:len(warm)]==warm
              and idx["oos_numeric_ohlcv_reads"]==0 and [r["code"] for r in idx["entries"]]==[r["code"] for r in refs],
              "approved date index mismatch")
    # Formal economics deliberately produce no interim prints.
    receipt=json.loads(N.pinned(src.INPUT_INDEX,src.INPUT_INDEX_SHA))
    events,e=bounded.bounded_gbbq(code,gbbq,src.CUT,receipt)
    rows=idx["entries"]
    px,facts,extra,core,b,B,reading=market.collection(rows,idx["date_index"],daily,events,gbbq,code,cfg,paths,workers,sample=False)
    t=History(refs,idx["date_index"],px,extra)
    del extra
    result=main_result(t,px,facts,core,b,reading,B,e,conf,l2,locked,guard,idx,proof)
    result["resources"]=dict(worker_n=workers,elapsed_s=round(time.monotonic()-t0,3),
                             maxrss_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    packet=report.encode(result)
    N.emit(src.RECOVERY,packet)
    paths=report.pack(result)
    for name,blob in paths.items():
        N.emit(name,blob)
    print("ACT112R1 FORMAL_SEALED",src.sha(packet),flush=True)


def pack_recovery():
    # No source discovery or read calls in this path; resource opens only
    # the already generated sealed checkpoint, V1 refs and exact outputs.
    conf=src.scope()
    d=json.loads(src.RECOVERY.read_bytes())
    N.require(d["task"]=="ACT-112R1" and d["formal_runs"]==1 and
              N.v1(conf)==d["v1"]["after"] and src.NONCE.is_file(),"sealed result identity")
    for path,blob in report.pack(d).items():
        if path.exists():
            N.require(path.read_bytes()==blob,"existing packaging drift")
        else:
            N.emit(path,blob)
    print("ACT112R1 PACKAGING_ONLY",flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("freeze","index","canary","formal","package"))
    p.add_argument("--workers",type=int,default=12)
    args=p.parse_args()
    if args.mode in ("formal","index"):
        (formal if args.mode=="formal" else date_index)(args.workers)
    else:
        {"freeze":freeze,"canary":canary,"package":pack_recovery}[args.mode]()


if __name__=="__main__":
    main()
