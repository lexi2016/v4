"""Freeze, date-only admit, synthetic/schema canary, then formal evaluation."""
import argparse
import gzip
import json
import os
import resource
import time
from types import SimpleNamespace

import numpy as np

import source113 as src
import bounded113 as bounded
import market113 as market
import signals113 as signals
import assess113 as assess
import report113 as report
import accounts109r as old

N=src.N
INDEX_SHA=src.INDEX_SHA


def freeze():
    rows,_,_,_,(_,_,gbbq)=src.setup()
    for phase in ("index","canary","formal"):
        refs=src.past.rep(rows) if phase=="canary" else rows
        N.emit(src.profile_file(phase),src.profile(refs,None if phase=="index" else gbbq,phase))
    lock=report.encode(src.receipt())
    N.emit(src.LOCK,lock)
    print("ACT113 PREOUTCOME_LOCK",N.digest(lock),flush=True)


def prepare_index(workers):
    refs,days,_,_,_,_,_,_,_,guard=src.phase_open("index")
    z=bounded.index_all(refs,days,workers,False)
    z.update(lock_sha256=N.digest(src.LOCK.read_bytes()),guard=guard)
    b=report.encode(z)
    N.emit(src.INDEX,b)
    N.emit(INDEX_SHA,(N.digest(b)+"\n").encode())
    print("ACT113 DATE_ONLY_INDEX",N.digest(b),flush=True)


def gbbq_input(code,path,cutoff):
    pin=json.loads(N.pinned(src.past.INPUT_INDEX,src.past.INPUT_INDEX_SHA))
    data,e=src.bounded112.bounded_gbbq(code,path,cutoff,pin)
    N.require(e["admitted_clear_record_sha256"]==pin["GBBQ"]["admitted_clear_record_sha256"]
              and e["numeric_future_event_decode_records"]==0,"signed GBBQ terms differ")
    e["gbbq_post_2023_records_dropped"]=e["counts"].get("post_cutoff_date_only_records",0)
    e.pop("gbbq_post_2025_records_dropped",None)
    e["metadata_cipher_bytes"]=16*e["counts"]["metadata_headers"]+4
    return data,e


def synthetic():
    n=90
    g=np.arange(n,dtype=float)
    k=4
    mat=np.array([10+.001*i*g for i in range(k)])
    ds=np.array([y*10000+100+j for y in range(2019,2024) for j in range(2,20)])
    ok=np.ones((k,n),bool)
    one_up=np.zeros_like(ok)
    one_down=np.zeros_like(ok)
    unknown=np.zeros_like(ok)
    ok[0,5]=False
    one_up[1,5]=True
    one_down[2,6]=True
    down_only=np.zeros_like(ok)
    down_only[3,5]=True
    # Side-specific state: one-price down can enter on day 5.
    sell=ok&~one_down&~down_only
    ix=np.arange(n)
    q=SimpleNamespace(op=mat,cl=mat+.1,hi=mat+.2,low=mat-.1,valid=ok,
         locked_up=one_up,unknown_one_limit=unknown,next_sell=np.minimum.accumulate(
             np.where(sell,ix,n)[:,::-1],axis=1)[:,::-1],board=np.arange(k),dates=ds,n=n,size=k)
    state,exit,R=assess.outcomes(q,1)
    assert state[:,4].tolist()==[1,2,0,0] and exit[:,4].tolist()==[n,n,7,6]
    assert (state[:,n-1]==4).all() and (state[:,n-2]==5).all()
    plans={a:{4:(np.arange(k),np.array([4.,3.,2.,1.])),
              n-1:(np.array([1]),np.array([4.]))} for a in signals.ARMS}
    z=assess.evaluate(q,plans,np.r_[np.ones(30),np.full(60,3)],0)
    assert len(z["cells"]["40"])==len(z["cells"]["0"])==96
    star=z["cells"]["40"][0]["G2"]["EX_STAR"]
    assert star["signals"]==4 and z["same_day_buy_sell_count"]==0
    assert market.execution_limits(np.array([20200821,20200824]),np.array([1])).tolist()==[[.1,.2]]
    assert market.rounded_limit(np.array([4.85]),.10)[0]==5.34
    return z


def audit_words(i):
    h=i["headers"]
    return dict(date_words_bytes=4*sum(h.get(k,0) for k in ("binary_headers","prefix_headers","boundary_headers")),
                post_cutoff_date_word_bytes=4*h.get("post_cutoff_headers",0),
                today_date_word_bytes=4*h.get("today_headers",0),word_tallies=h)


def canary():
    refs,days,_,_,code,k,g,_,_,guard=src.phase_open("canary")
    i=bounded.index_all(refs,days,3,True)
    # Read signed native representatives without evaluating their outcomes.
    count=0
    for row in i["entries"]:
        _,n=bounded.body(row,k)
        count+=n
    _,e=gbbq_input(code,g,src.CUT)
    z=synthetic()
    z.update(gates=dict(G0="PASS",G1="TEST_ONLY",G2="TEST_ONLY"),physical_read=dict(
        warmup_2018_bytes=0,signed_2019_2023_bytes=0),native_GBBQ=e,date_word_read=audit_words(i),date_index=[])
    blobs=report.pack(z)
    N.emit(src.CANARY,report.encode(dict(status="PASS",lock_sha256=N.digest(src.LOCK.read_bytes()),
        signed_representatives=[x["code"] for x in refs],admitted_sample_bytes=count,
        GBBQ_historical_event_digest=e["admitted_clear_record_sha256"],GBBQ_cutoff=src.CUT,
        synthetic_evaluation_only=True,
        side_specific_limits="PASS",H_clock_and_right_censor="PASS",cell_counts={x:len(v) for x,v in z["cells"].items()},
        sample_pack_bytes=[len(x) for x in blobs],guard=guard)))
    print("ACT113 HISTORICAL_SOURCE_SYNTHETIC_ONLY_CANARY_PASS",flush=True)


def formal(workers):
    start_clock=time.monotonic()
    refs,days,daily,l2,code,k,g,allowed,paths,guard=src.phase_open("formal")
    can=json.loads(src.CANARY.read_bytes())
    locksha=N.digest(src.LOCK.read_bytes())
    N.require(can["status"]=="PASS" and can["lock_sha256"]==locksha and can["GBBQ_cutoff"]==src.CUT,"canary does not bind latest lock")
    raw=src.INDEX.read_bytes()
    index=json.loads(raw)
    i_sha=N.digest(raw)
    N.require(i_sha==INDEX_SHA.read_text().strip() and
        index["lock_sha256"]==locksha and index["baseline_cutoff"]==src.CUT and index["numeric_bytes"]==0 and
        index["day_index"][243:]==days and index["source_generation"]==N.NATIVE.name
        and all((x["code"],x["identity"],x["board"],x["signed_sha256"])==
                (y["code"],y["identity"],y["board"],y["subrange_sha256"])
                for x,y in zip(index["entries"],refs,strict=True)),"date-only approval drift")
    token=report.encode(dict(index_sha256=i_sha,preoutcome_lock_sha256=locksha,formal_started=True))
    with src.FORMAL.open("xb") as f:
        f.write(token)
        f.flush()
        os.fsync(f.fileno())
    event,ginfo=gbbq_input(code,g,src.CUT)
    ds=index["day_index"]
    px,facts,extra,core,b,B,physical=market.collect(index["entries"],ds,event,allowed,paths,workers,False)
    t=market.Panel(index["entries"],ds,px,extra)
    del extra
    plans,notes=signals.frozen_candidates(t,px,facts,core,b,l2)
    del facts,core,px
    plans.update(signals.new_candidates(t))
    raw_plans={a:N.digest(report.encode({d:[x.tolist(),score.tolist()] for d,(x,score) in z.items()}))
               for a,z in plans.items()}
    starts=ds.index(src.EVAL)
    result=assess.evaluate(t,plans,old.temperatures(b),starts)
    N.require(result["same_day_buy_sell_count"]==0 and all(x==0 for k,x in physical.items()
                     if k in ("prohibited_2024_plus_ohlcv_bytes_read","today_20261203_20261204_bytes_read",
                              "qfq_adjustment_input_bytes_read","synthetic_bars")),"G0 physical safety")
    after=N.v1(src.V1)
    N.require(after==src.V1["v1_sha256_before"],"V1 changed")
    result.update(task="ACT-113",schema="V60_ULTRASHORT_PURE_STOCK_PICKING_V1",date_index=ds[starts:],
       full_code_index=t.codes.tolist(),board_counts=src.P.BOARD_COUNTS,scope_roster_n=len(t.codes),
       physical_read=physical,date_word_read=audit_words(index),native_GBBQ=ginfo,formal_guard=guard,
       prior_l2_and_eligibility_diagnostics=notes,signal_order_sha256=raw_plans,
       GBBQ_causal_actions_applied=physical["action_events"].get("effective_category1_actions_applied",0),
       V1=dict(before=src.V1["v1_sha256_before"],after=after),
       guards=src.P.GUARDS,ST_filter_applied=False,HISTORICAL_ST_PIT_STATUS=src.P.ST,
       date_index_sha256=i_sha,method_lock_sha256=locksha,canary=can,
       stockboard_index=t.board.tolist(),market_temperature=old.temperatures(b)[starts:].tolist(),
       market_breadth=[assess.fnum(x) for x in b[starts:]],breadth_counts=B[:,starts:].T.tolist(),
       status_codes=assess.STATE,bootstrap=dict(B=assess.DRAW,block_days=assess.BLOCK,PCG64_seed=assess.SEED,
            segmentation="fixed contiguous blocks, circular within each year, full D clock",FDR_slots_per_cost_pool=32),
       diagnostic_quantiles=assess.Q,fees=dict(buy_sell_40bp=old.FEES[40],zero=old.FEES[0]),
       gates=dict(G0="PASS",G1="G1_ULTRASHORT_ALPHA_PASS" if result["G1_qualifiers"] else "NO_QUALIFYING_CELL",
                  G2="G2_CLEAN_SLICE_DIAGNOSTIC_COMPLETE"),
       research=dict(portfolio_layer=False,routing=False,quantity_simulation=False,orders_sent=False),
       top5_rank_schema=["date_index","security_index","causal_score"],
       top5_outcome_schema=["quote_state_enum","actual_exit_day_index","gross_ratio"],
       resource=dict(workers=workers,elapsed_s=round(time.monotonic()-start_clock,3),
                     maxrss_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    blob,page=report.pack(result)
    N.emit(src.GZ,blob)
    N.emit(src.MD,page)
    print("ACT113 FORMAL_SEALED",N.digest(blob),N.digest(page),flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("freeze","index","canary","formal"))
    p.add_argument("--workers",type=int,default=12)
    a=p.parse_args()
    if a.mode=="freeze":
        freeze()
    elif a.mode=="index":
        prepare_index(a.workers)
    elif a.mode=="canary":
        canary()
    else:
        formal(a.workers)


if __name__=="__main__":
    main()
