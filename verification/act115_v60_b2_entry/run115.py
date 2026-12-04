"""Pre-register, canary, admit date words, then execute ACT115 once."""
import argparse
import gzip
import json
import os
import resource
import time
from types import SimpleNamespace

import numpy as np

import source115 as src
import bounded113 as bounded
import market113 as market
import run113 as frozen
import run114 as prev
import signals113 as sig113
import signals115 as sig
import assess115 as assess
import report115 as rep

N=src.N
ENC=rep.encode


def freeze():
    refs,_,_,(_,_,g)=src.refs()
    for phase in ("canary","index","formal"):
        sel=src.past.rep(refs) if phase=="canary" else refs
        N.emit(src.profile_path(phase),src.profile(sel,None if phase=="index" else g,phase))
    b=ENC(src.receipt())
    N.emit(src.LOCK,b)
    print("ACT115 METHOD_LOCK",N.digest(b),flush=True)


def index_only(workers):
    refs,days,_,_,_,_,_,_,guard=src.phase_open("index")
    z=bounded.index_all(refs,days,workers,False)
    z.update(lock_sha256=N.digest(src.LOCK.read_bytes()),guard=guard)
    b=ENC(z)
    N.emit(src.INDEX,b)
    N.emit(src.INDEX_SHA,(N.digest(b)+"\n").encode())
    print("ACT115 DATE_ONLY_INDEX",N.digest(b),flush=True)


def synthetic():
    # Integer cents and a nontrivial common factor recreate exact mathematical
    # thresholds which fall either side of naive IEEE division and subtraction.
    O=np.array([1615,294,510,501,9499,10201,9799,10000],float)*.01*1.01
    C=np.array([1700,300,500,501,10000,10000,10000,10000],float)*.01*1.01
    assert (O/C)[0]<.95 and (O/C)[2]>1.02
    bucket=sig.gap_bucket(sig.normalize_edges(O/C))
    assert bucket.tolist()==[1,2,3,3,0,4,1,3]
    edges=np.array([.95,.98,1.,1.02])
    assert np.array_equal(sig.normalize_edges(np.nextafter(edges,0.)),edges)
    assert sig.gap_bucket(sig.normalize_edges(np.r_[.95-1e-7,1.02+1e-7,np.nan])).tolist()==[0,4,-1]
    n,k=110,8
    ds=np.array([y*10000+100+j for y in range(2019,2024) for j in range(2,24)])
    p=np.full((k,n),10.)
    close=p.copy(); opening=p.copy(); raw=p.copy()
    # Simulated effective adjustment converts 5.00 raw into 10.00 on D+1.
    raw[7,30]=5.; opening[7,30]=raw[7,30]*2.
    opening[0,30]=9.49; opening[1,30]=10.21
    opening[2,30]=9.50; opening[3,30]=10.20
    valid=np.ones((k,n),bool); valid[4,29]=False; valid[5,30]=False
    up=np.zeros((k,n),bool); up[6,30]=True
    unknown=np.zeros((k,n),bool); down=np.zeros((k,n),bool); down[2,32]=True
    ix=np.arange(n)
    t=SimpleNamespace(n=n,size=k,dates=ds,op=opening,cl=close,hi=np.maximum(opening,close)*1.02,
       low=np.minimum(opening,close)*.99,amount=np.full_like(p,80.e6),valid=valid,
       board=np.array([0,0,1,1,3,3,2,0]),locked_up=up,unknown_one_limit=unknown,
       next_sell=np.minimum.accumulate(np.where(valid&~down,ix,n)[:,::-1],axis=1)[:,::-1])
    t.ret=t.cl/market.lag(t.cl,1)-1.
    ratio=sig.opening_ratio(t)
    assert ratio[7,29]==1. and np.isnan(ratio[4,29])
    base={29:(np.arange(k),-np.arange(1.,k+1.)),n-2:(np.array([0]),np.array([-1.])),
          n-1:(np.array([0]),np.array([-1.]))}
    seeded,_=sig.ablations(t,base)
    assert seeded[sig.EX][29][0].tolist()==[0,1,2,3,4,5,7]
    assert seeded[sig.EX][29][0] is seeded[sig.EX_NC][29][0]
    plans={a:base for a in sig.ARMS}
    result=assess.evaluate(t,plans,{},np.full(n,3),0,ratio)
    assert all(len(v)==54 for v in result["cells"].values())
    assert result["top5_executions_by_H"][2][sig.EX_NC][29]==[
        [6,None,None],[7,None,None],[0,33,10./9.5],[0,32,10./10.2],[8,None,None]]
    assert result["top5_executions_by_H"][2][sig.EX_NC][n-2][0][0]==5
    r=next(x for x in result["cells"]["40"] if x["arm"]==sig.EX_NC and x["pool"]=="ALL" and x["H"]==2)
    assert (r["actual_entries"],r["observable_next_session_intents"],r["no_next_session_intents"],
            r["gap_filtered_count"],r["market_unfillable_count"],r["gap_reference_missing_blocks"])==(4,9,1,2,2,1)
    for a in (sig.EX,sig.AC):
        d=result["gap_bucket_diagnostics"]["40"][a]["TOP5"][2]
        assert d["mature_n"]==5 and d["mature_valid_gap_n"]==4 and d["mature_missing_gap_n"]==1
    return result


def canary():
    refs,days,_,code,k,g,_,_,guard=src.phase_open("canary")
    i=bounded.index_all(refs,days,3,True)
    n=sum(bounded.body(r,k)[1] for r in i["entries"])
    _,ginfo=frozen.gbbq_input(code,g,src.old.CUT)
    z=synthetic()
    z.update(gates={"G0":"TEST","G1":"TEST","G2":"TEST"},native_GBBQ=ginfo,date_word_read=frozen.audit_words(i),
             board_counts={"BJ":0},ACT114_anchor_parity={"cells_checked":0},
             research_panel_schema_audit=json.loads(N.pinned(src.PANEL,src.PANEL_SHA)))
    b=rep.pack(z)
    N.emit(src.CANARY,ENC(dict(status="PASS",lock_sha256=N.digest(src.LOCK.read_bytes()),source_cutoff=src.old.CUT,
      GBBQ_sha256=ginfo["admitted_clear_record_sha256"],signed_representatives=[r["code"] for r in refs],
      admitted_sample_bytes=n, synthetic={"6x3x3":"PASS","cent_factor_edges":"PASS","corporate_action_ratio":"PASS",
        "observable_sessions_execution_and_rejects":"PASS","gap_buckets_and_top5_no_refill":"PASS"},
      pack_bytes=[len(x) for x in b],guard=guard)))
    print("ACT115 NO_ECONOMICS_CANARY_PASS",flush=True)


def anchor(z, plans, t, temp, start):
    a=json.loads(gzip.decompress(N.pinned(src.ANCHOR,src.ANCHOR_SHA)))
    N.require(a["gates"]["G0"]=="PASS" and a["ACT113_BASE_parity"]["status"]=="PASS" and
       a["date_index"]==t.dates[start:].tolist() and a["full_code_index"]==t.codes.tolist() and
       a["market_temperature"]==temp[start:].tolist(),"ACT114 source/roster/calendar parity")
    compared=0
    required={(sig.EX,"TOP3",3):(3395,.0031726107396075117),
              (sig.EX,"TOP5",5):(5462,.003838386440893298),
              (sig.AC,"TOP5",5):(5286,.0039879919747184455)}
    receipts={}
    ranks={}
    common=("signals","trigger_days","trigger_day_fraction","n","unfillable_buy_count","delayed_exit_count",
      "right_censored_no_entry","right_censored_no_exit","trade_net_mean","trade_net_median","win_rate",
      "pnl_ratio","ES05_trade","D_excess_mean","D_paired_dates","state_counts","p","ci95",
      "valid_bootstrap_draws","annual","board","temperature","temperature_group","positive_trade_mean_years")
    for arm in (sig.EX,sig.AC):
        ranks[arm]=prev.canonical_plan_hash(plans[arm])
        N.require(ranks[arm]==a["signal_order_sha256"][arm] and
          z["top5_ranked"][arm]=={int(d):v for d,v in a["top5_ranked"][arm].items()},"ACT114 anchor rank drift")
        for H in assess.HOLD:
            N.require(z["benchmarks_by_H"][H]==a["benchmarks_by_H"][str(H)] and
               z["top5_executions_by_H"][H][arm]==
               {int(d):v for d,v in a["top5_executions_by_H"][str(H)][arm].items()},"ACT114 C0 or execution drift")
    for fee, rows in z["cells"].items():
        prior={(r["arm"],r["pool"],r["H"]):r for r in a["cells"][fee]}
        for r in rows:
            key=(r["arm"],r["pool"],r["H"])
            if r["arm"] not in (sig.EX,sig.AC):
                continue
            old=prior[key]
            mismatch=[k for k in common if r[k]!=old[k]]
            N.require(not mismatch,f"ACT114 {fee}/{key} mismatch metrics {mismatch}")
            compared+=1
            if fee=="40" and key in required:
                N.require((r["n"],r["trade_net_mean"])==required[key],"ACT114 dispatched numeric anchors drift")
                receipts["/".join(map(str,key))]=dict(n=r["n"],mean=r["trade_net_mean"],
                    ACT114_BH_q=old["BH_q"],ACT115_BH_q=r["BH_q"])
    N.require(compared==36 and len(receipts)==3,"ACT114 anchor comparison coverage")
    return dict(status="PASS",cells_checked=compared,prior_gzip_sha256=src.ANCHOR_SHA,
         full_rank_sha256=ranks,top5_ranks=True,top5_executions_H=assess.HOLD,C0_benchmarks_H=assess.HOLD,
         matched_unrounded_metrics=common,dispatched_40bp=receipts,q_is_study_specific=True)


def formal(workers):
    wall=time.monotonic()
    refs,days,l2,code,k,g,allowed,files,guard=src.phase_open("formal")
    lock=N.digest(src.LOCK.read_bytes())
    can=json.loads(src.CANARY.read_bytes())
    N.require(can["status"]=="PASS" and can["lock_sha256"]==lock and can["source_cutoff"]==src.old.CUT,
      "preflight drift")
    raw=src.INDEX.read_bytes()
    ix=json.loads(raw)
    digest=N.digest(raw)
    N.require(digest==src.INDEX_SHA.read_text().strip() and ix["lock_sha256"]==lock and
        ix["baseline_cutoff"]==src.old.CUT and ix["numeric_bytes"]==0 and ix["day_index"][243:]==days and
        ix["source_generation"]==N.NATIVE.name and all(
         (x["code"],x["identity"],x["board"],x["signed_sha256"])==
         (y["code"],y["identity"],y["board"],y["subrange_sha256"])
         for x,y in zip(ix["entries"],refs,strict=True)),"ACT115 date-only authority drift")
    with src.NONCE.open("xb") as f:
        f.write(ENC(dict(lock_sha256=lock,index_sha256=digest,task="ACT-115")))
        f.flush()
        os.fsync(f.fileno())
    events,gbbq=frozen.gbbq_input(code,g,src.old.CUT)
    ds=ix["day_index"]
    p,facts,extra,core,b,B,physical=market.collect(ix["entries"],ds,events,allowed,files,workers,False)
    t=market.Panel(ix["entries"],ds,p,extra)
    del extra
    previous,diagnostics=sig113.frozen_candidates(t,p,facts,core,b,l2)
    del p,facts,core
    base=previous["B2_F2_SHORT"]
    del previous
    plans,missing=sig.ablations(t,base)
    temp=frozen.old.temperatures(b)
    start=ds.index(src.old.EVAL)
    ratio=sig.opening_ratio(t)
    z=assess.evaluate(t,plans,missing,temp,start,ratio)
    N.require(z["same_day_buy_sell_count"]==0 and all(physical[x]==0 for x in
      ("synthetic_bars","today_20261203_20261204_bytes_read","qfq_adjustment_input_bytes_read",
       "prohibited_2024_plus_ohlcv_bytes_read")),"G0 safety invariant")
    parity=anchor(z,plans,t,temp,start)
    after=N.v1(src.old.V1)
    N.require(after==src.old.V1["v1_sha256_before"] and src.receipt()==json.loads(src.LOCK.read_bytes()),
              "pre-outcome lock or V1 changed")
    panel_audit=json.loads(N.pinned(src.PANEL,src.PANEL_SHA))
    z.update(task="ACT-115",schema="V60_B2_ENTRY_FILTER_AND_ABLATION_V1",coverage=len(t.codes),
      board_counts=src.old.P.BOARD_COUNTS,date_index=ds[start:],full_code_index=t.codes.tolist(),
      stockboard_index=t.board.tolist(),market_temperature=temp[start:].tolist(),breadth_counts=B[:,start:].T.tolist(),
      market_breadth=[assess.fixed.fnum(v) for v in b[start:]],prior_l2_and_eligibility=diagnostics,
      physical_read=physical,date_word_read=frozen.audit_words(ix),native_GBBQ=gbbq,formal_guard=guard,
      V1=dict(before=src.old.V1["v1_sha256_before"],after=after),guards=src.old.P.GUARDS,
      method_lock_sha256=lock,date_index_sha256=digest,canary=can,ST_filter_applied=False,
      HISTORICAL_ST_PIT_STATUS=src.old.P.ST,ACT114_anchor_parity=parity,
      signal_order_sha256={a:prev.canonical_plan_hash(v) for a,v in plans.items()},
      fees=dict(buy_sell_40bp=frozen.old.FEES[40],zero=frozen.old.FEES[0]),
      research=dict(portfolio_layer=False,routing=False,quantity_simulation=False,orders_sent=False),
      state_codes=assess.STATE, gap_bucket_codes=sig.BUCKETS,
      gap_entry=dict(low_ratio=sig.GAP_LOW,high_ratio=sig.GAP_HIGH,inclusive=True,edge_rounding="4 float64 ULP",
         source="causally adjusted TDX .day open as historical proxy",actual_0925_auction_execution_verified=False,
         execution_rate="entries / locked intents with observable next exchange session"),
      bootstrap=dict(B=assess.fixed.DRAW,block_days=assess.fixed.BLOCK,PCG64_seed=assess.fixed.SEED,
        segmentation="fixed continuous blocks, circular within each year, full D clock",FDR_slots_per_cost_pool=18),
      research_panel_schema_audit=panel_audit,panel_audit_sha256=src.PANEL_SHA,
      gates=dict(G0="PASS",G1="G1_ENTRY_FILTER_PASS" if z["G1_pass"] else "NO_QUALIFYING_CELL",
                 G2="G2_ABLATION_AND_GAP_DIAGNOSTICS_COMPLETE"),
      resource=dict(workers=workers,elapsed_s=round(time.monotonic()-wall,3),
                    maxrss_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    gz,md=rep.pack(z)
    N.emit(src.GZ,gz)
    N.emit(src.MD,md)
    print("ACT115 FORMAL_SEALED",N.digest(gz),N.digest(md),flush=True)


def main():
    a=argparse.ArgumentParser()
    a.add_argument("mode",choices=("freeze","index","canary","formal"))
    a.add_argument("--workers",type=int,default=10)
    cli=a.parse_args()
    if cli.mode=="freeze":
        freeze()
    elif cli.mode=="index":
        index_only(cli.workers)
    elif cli.mode=="canary":
        canary()
    else:
        formal(cli.workers)


if __name__=="__main__":
    main()
