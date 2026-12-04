"""Lock, safe source canary, date-only admission, exact formal ACT-114."""
import argparse
import gzip
import json
import os
import resource
import time
from types import SimpleNamespace

import numpy as np

import source114 as src
import bounded113 as bounded
import market113 as market
import run113 as prior
import signals113 as sig113
import signals114 as sig
import assess114 as assess
import report114 as rep

N = src.N
ENC = rep.encode


def freeze():
    refs, _, _, (_,_,g) = src.refs()
    for phase in ("canary","index","formal"):
        use = src.past.rep(refs) if phase=="canary" else refs
        N.emit(src.profile_path(phase),src.profile(use,None if phase=="index" else g,phase))
    lock = ENC(src.receipt())
    N.emit(src.LOCK,lock)
    print("ACT114 METHOD_LOCK",N.digest(lock),flush=True)


def index_only(workers):
    refs, days, _, _, _, _, _, _, guard = src.phase_open("index")
    z = bounded.index_all(refs,days,workers,False)
    z.update(lock_sha256=N.digest(src.LOCK.read_bytes()), guard=guard)
    body = ENC(z)
    N.emit(src.INDEX,body)
    N.emit(src.INDEX_SHA,(N.digest(body)+"\n").encode())
    print("ACT114 DATE_ONLY_INDEX",N.digest(body),flush=True)


def synthetic():
    n, k = 110, 6
    rng = np.random.default_rng(114)
    close = (1 + rng.normal(.001,.012,(k,n))).cumprod(axis=1)*10
    positive = np.ones((k,n),bool)
    positive[0,30] = False
    up = np.zeros_like(positive); up[1,30] = True
    unknown = np.zeros_like(positive)
    down = np.zeros_like(positive); down[2,32] = True
    index = np.arange(n)
    ds = np.array([y*10000+100+j for y in range(2019,2024) for j in range(2,24)])
    price = SimpleNamespace(n=n,size=k,dates=ds,board=np.array([2,0,1,3,4,0]),
         op=close*.99,cl=close,hi=close*1.01,low=close*.98,amount=1e8+np.abs(rng.normal(0,1e7,(k,n))),
         age=np.broadcast_to(index+1,(k,n)),valid=positive, locked_up=up, unknown_one_limit=unknown,
         next_sell=np.minimum.accumulate(np.where(positive&~down,index,n)[:,::-1],axis=1)[:,::-1],
         not_limit=positive&~up)
    price.ret = price.cl/market.lag(price.cl,1)-1.
    base = {29:(np.arange(6),-np.arange(1.,7.)), 63:(np.array([0,1]),np.array([-1.,-2.]))}
    r = np.ones((k,n))
    r[2,29] = 2.5
    shadow = np.zeros_like(r)
    shadow[3,29] = .45
    ret = np.zeros_like(r)
    ret[5,29] = .18
    oics = np.ones_like(r,dtype=bool)
    oics[1,29] = False
    arms = sig.ladder(price,base,r,shadow,ret,r,oics)
    assert arms["B2_EX_STAR"][29][0].tolist()==[1,2,3,5]
    assert arms["B2_ANTI_CLIMAX"][29][0].tolist()==[1,5]
    assert arms["B2_OICS_CLEAN"][29][0].tolist()==[5]
    assert arms["B2_OICS_CLEAN"][29][1][0]==arms["B2_ANTI_CLIMAX"][29][1][1]
    temperature = np.r_[np.ones(22,dtype=int),np.full(88,3)]
    actual_new = sig.plans(price,base,temperature)
    assert len(actual_new)==6
    arms.update({"U1R_OICS_QUIET":{29:(np.array([1,3]),np.array([1.,0.])),
                                  45:(np.array([2]),np.array([0.]))},
                 "U2R_VES_LOCKED":{45:(np.array([2]),np.array([0.]))}})
    out = assess.evaluate(price,arms,temperature,0)
    assert all(len(v)==54 for v in out["cells"].values()) and out["same_day_buy_sell_count"]==0
    overlap = out["overlap"]["U1R_OICS_QUIET"]["TOP3"]["R3_R5"]
    assert overlap["both_active_days"]==1 and overlap["mean_overlap_coefficient"]==.5
    assert overlap["new_only_days"]==1 and overlap["overlap_coefficient_unconditional_new_days"]==.25
    no_pair = out["overlap"]["U2R_VES_LOCKED"]["TOP3"]["R3_R5"]
    assert no_pair["both_active_days"]==0 and no_pair["mean_overlap_coefficient"] is None
    assert out["top5_executions_by_H"][2]["B2_BASE"][29][0][0]==1
    assert out["top5_executions_by_H"][2]["B2_BASE"][29][1][0]==2
    assert out["top5_executions_by_H"][2]["B2_BASE"][29][2][1]==33
    return out


def canary():
    refs, days, _, code, k, g, _, _, guard = src.phase_open("canary")
    i = bounded.index_all(refs,days,3,True)
    counted = sum(bounded.body(row,k)[1] for row in i["entries"])
    _, gbbq = prior.gbbq_input(code,g,src.old.CUT)
    z = synthetic()
    z.update(gates={"G0":"TEST","G1":"TEST","G2":"TEST"}, native_GBBQ=gbbq,date_word_read=prior.audit_words(i),
             board_counts={"BJ":0}, ACT113_BASE_parity={"n":0,"mean":None,"ACT113_BH_q":None})
    sample = rep.pack(z)
    N.emit(src.CANARY,ENC(dict(status="PASS", lock_sha256=N.digest(src.LOCK.read_bytes()),
       source_cutoff=src.old.CUT, GBBQ_sha256=gbbq["admitted_clear_record_sha256"],
       signed_representatives=[r["code"] for r in refs], admitted_sample_bytes=counted,
       synthetic_execution_ranking_paired_overlap="PASS", synthetic_cell_counts={x:len(v) for x,v in z["cells"].items()},
       pack_bytes=[len(s) for s in sample], guard=guard)))
    print("ACT114 NO_ECONOMICS_CANARY_PASS",flush=True)


def canonical_plan_hash(base):
    return N.digest(ENC({d:[x.tolist(),s.tolist()] for d,(x,s) in base.items()}))


def compare_anchor(z, plan_hash, t, temp, start):
    a = json.loads(gzip.decompress(N.pinned(src.ANCHOR, src.ANCHOR_SHA)))
    raw = sig.OLD_ARM
    N.require(a["gates"]["G0"]=="PASS" and
              a["date_index"]==t.dates[start:].tolist() and a["full_code_index"]==t.codes.tolist() and
              a["market_temperature"]==temp[start:].tolist() and a["signal_order_sha256"][raw]==plan_hash,
              "ACT113 original roster, calendar, regime or all-rank hash mismatch")
    N.require(z["top5_ranked"][sig.ARMS[0]]=={int(d):v for d,v in a["top5_ranked"][raw].items()},
              "ACT113 Top5 rank path mismatch")
    for H in assess.HOLD:
        N.require(z["benchmarks_by_H"][H]==a["benchmarks_by_H"][str(H)] and
                  z["top5_executions_by_H"][H][sig.ARMS[0]]==
                  {int(d):v for d,v in a["top5_executions_by_H"][str(H)][raw].items()},
                  "ACT113 C0 or original Top5 outcomes mismatch")
    common = ("signals","trigger_days","trigger_day_fraction","n","unfillable_buy_count","delayed_exit_count",
              "right_censored_no_entry","right_censored_no_exit","trade_net_mean","trade_net_median",
              "win_rate","pnl_ratio","ES05_trade","D_excess_mean","D_paired_dates","state_counts","p","ci95",
              "valid_bootstrap_draws","annual","board","temperature","positive_trade_mean_years")
    checked = 0
    anchor = None
    for fee, cells in z["cells"].items():
        prev = {(x["pool"],x["H"]):x for x in a["cells"][fee] if x["arm"]==raw}
        for r in cells:
            if r["arm"]!=sig.ARMS[0]:
                continue
            b = prev[r["pool"],r["H"]]
            mismatch = [key for key in common if r[key]!=b[key]]
            N.require(not mismatch,f"ACT113 BASE {fee}/{r['pool']}/H{r['H']} mismatch fields {mismatch}")
            checked += 1
            if fee=="40" and r["pool"]=="TOP5" and r["H"]==5:
                N.require(r["n"]==5475 and r["trade_net_mean"]==.0035501198684448785,"exact dispatched BASE anchor")
                anchor = dict(n=r["n"],mean=r["trade_net_mean"],win_rate=r["win_rate"],p=r["p"],
                              D_excess_mean=r["D_excess_mean"],ACT113_BH_q=b["BH_q"],ACT114_BH_q=r["BH_q"])
    N.require(checked==18 and anchor is not None,"ACT113 BASE cell parity scope")
    return anchor | dict(status="PASS",prior_SHA256=src.ANCHOR_SHA,matched_cells=checked,rank_sha256=plan_hash,
      top5_ranks=True,top5_executions_H=assess.HOLD,C0_benchmark_H=assess.HOLD,matched_unrounded_metrics=common,
      q_is_scope_specific=True)


def formal(workers):
    wall = time.monotonic()
    refs, days, l2, code, k, g, allowed, files, guard = src.phase_open("formal")
    can = json.loads(src.CANARY.read_bytes())
    locked = N.digest(src.LOCK.read_bytes())
    N.require(can["status"]=="PASS" and can["lock_sha256"]==locked and
              can["source_cutoff"]==src.old.CUT,"fresh exact-cutoff preflight")
    ib = src.INDEX.read_bytes()
    ix = json.loads(ib)
    digest = N.digest(ib)
    N.require(digest==src.INDEX_SHA.read_text().strip() and ix["lock_sha256"]==locked and
      ix["baseline_cutoff"]==src.old.CUT and ix["numeric_bytes"]==0 and ix["day_index"][243:]==days and
      ix["source_generation"]==N.NATIVE.name and all(
        (x["code"],x["identity"],x["board"],x["signed_sha256"])==
        (y["code"],y["identity"],y["board"],y["subrange_sha256"])
        for x,y in zip(ix["entries"],refs,strict=True)), "ACT114 sealed date-only index drift")
    with src.NONCE.open("xb") as f:
        f.write(ENC(dict(lock_sha256=locked,index_sha256=digest,task="ACT-114")))
        f.flush()
        os.fsync(f.fileno())
    events, gbbq = prior.gbbq_input(code,g,src.old.CUT)
    ds = ix["day_index"]
    px,facts,extra,core,breadth,B,physical = market.collect(ix["entries"],ds,events,allowed,files,workers,False)
    t = market.Panel(ix["entries"],ds,px,extra)
    del extra
    old_plans, diagnostics = sig113.frozen_candidates(t,px,facts,core,breadth,l2)
    del px,facts,core
    base = old_plans[sig.OLD_ARM]
    del old_plans
    temp = prior.old.temperatures(breadth)
    start = ds.index(src.old.EVAL)
    plans = sig.plans(t, base, temp)
    z = assess.evaluate(t, plans, temp, start)
    N.require(z["same_day_buy_sell_count"]==0 and all(physical[k]==0 for k in
       ("synthetic_bars","today_20261203_20261204_bytes_read","qfq_adjustment_input_bytes_read",
        "prohibited_2024_plus_ohlcv_bytes_read")),"G0 source or execution breach")
    parity = compare_anchor(z,canonical_plan_hash(base),t,temp,start)
    after = N.v1(src.old.V1)
    N.require(after==src.old.V1["v1_sha256_before"] and src.receipt()==json.loads(src.LOCK.read_bytes()),
              "V1 or pre-market method changed during run")
    z.update(task="ACT-114",schema="V60_B2_PURIFY_AND_R3R5_COMPLEMENT_V1",coverage=len(t.codes),
      board_counts=src.old.P.BOARD_COUNTS, full_code_index=t.codes.tolist(),stockboard_index=t.board.tolist(),
      date_index=ds[start:], market_temperature=temp[start:].tolist(),breadth_counts=B[:,start:].T.tolist(),
      market_breadth=[assess.fixed.fnum(x) for x in breadth[start:]],
      physical_read=physical,date_word_read=prior.audit_words(ix),native_GBBQ=gbbq,
      formal_guard=guard,date_index_sha256=digest,method_lock_sha256=locked,canary=can,
      V1=dict(before=src.old.V1["v1_sha256_before"],after=after),guards=src.old.P.GUARDS,
      ST_filter_applied=False,HISTORICAL_ST_PIT_STATUS=src.old.P.ST, ACT113_BASE_parity=parity,
      research=dict(portfolio_layer=False,routing=False,quantity_simulation=False,orders_sent=False),
      prior_l2_and_eligibility=diagnostics,signal_order_sha256={a:canonical_plan_hash(v) for a,v in plans.items()},
      bootstrap=dict(B=assess.fixed.DRAW,block_days=assess.fixed.BLOCK, PCG64_seed=assess.fixed.SEED,
        segmentation="fixed contiguous blocks, circular within each year, full D clock",
        FDR_slots_per_scope_cost_pool=assess.SLOTS),
      state_codes=assess.fixed.STATE, fees=dict(buy_sell_40bp=prior.old.FEES[40],zero=prior.old.FEES[0]),
      overlap_daily_schema=["date","U_pool_n","BASE_pool_n","intersection","both_active_overlap_coefficient",
                            "directional_U_overlap_or_null","temperature"],
      gate_clock="40 bp; G1 whole window on TOP3/5 H3/H5; G2 R3/R4/R5 on TOP3/5 H2/H3/H5",
      gates=dict(G0="PASS",G1="G1_B2_UPGRADE_PASS" if z["G1_pass"] else "NO_QUALIFYING_CELL",
        G2="G2_R3R5_COMPLEMENT_PASS" if z["G2_pass"] else "NO_QUALIFYING_CELL",G3="DIAGNOSTICS_COMPLETE"),
      resource=dict(workers=workers,elapsed_s=round(time.monotonic()-wall,3),
                    maxrss_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    gz, md = rep.pack(z)
    N.emit(src.GZ,gz)
    N.emit(src.MD,md)
    print("ACT114 FORMAL_SEALED",N.digest(gz),N.digest(md),flush=True)


def main():
    a = argparse.ArgumentParser()
    a.add_argument("mode", choices=("freeze","index","canary","formal"))
    a.add_argument("--workers",type=int,default=10)
    cmd = a.parse_args()
    if cmd.mode=="freeze":
        freeze()
    elif cmd.mode=="index":
        index_only(cmd.workers)
    elif cmd.mode=="canary":
        canary()
    else:
        formal(cmd.workers)


if __name__=="__main__":
    main()
