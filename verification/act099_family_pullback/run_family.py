#!/usr/bin/env python3
"""ACT099 independent family books and fixed-clock pullback accounts."""
import argparse
from collections import Counter
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act098_cycle_failure_exit"))
import run_cycle as prior
from bound_data import LAST, file_sha
from checks099 import fixtures
from cohort097 import CHAR, assign_temperature
from evaluate099 import account_pairs, account_summary, cohort_summary, f4_counts, h1_gate, h2_gate
from family099 import AW, FT_FIP, K5, FAMILY4, HORIZONS, PURES, F3_20, F3_10, F4_2, F4_5, collect, isolated_plans, raw_signed_pool, schedule_account
from portfolio import pearson
from retest099 import freeze_digest, prepare, raw_pairs

OUT=HERE.parents[2]/"output"
STEM="ACT099_FOUR_FAMILY_AND_PULLBACK_20261202"
DISPATCH=OUT/"ACT099_DRIVE_DISPATCH.txt"
DISPATCH_SHA="aaa38f23d20302eb2a0d60196136176d71f9609f9dfe42709cbb4602e56caec7"
METHOD=HERE/"ACT099_METHOD_FREEZE.md"
METHOD_SHA="b70835e070bbc8737886a323af8a1112e28f45d82a15a753de783cf7433686c3"
BASE="c8652c3700164466b0c79efa78889ff2645ec012"
A98="ACT098_CYCLE_AND_FAILURE_EXIT_20261202.json"
ARCHIVE98=Path("/Users/lexi/Desktop/待删除文件夹/ACT098_CYCLE_AND_FAILURE_EXIT_20261202/output")
BINDINGS={**prior.BINDINGS,A98:(ARCHIVE98,"69ddf8e056f39676552576b6c8e2835052f9a9891832f7c35834faa3c84e4eb2",6458698)}
DRIVE={**prior.DRIVE,A98:"1pZBFDOivukHjq4N5s-AEvd7zHQrtvnql"}
PROFILE,SETUP,CANARY,COMPUTED="ACT099_SCOPE.sb","ACT099_PREFLIGHT.json","ACT099_CANARY.json","ACT099_COMPUTED.json"
GUARDS=prior.GUARDS.copy()
CODE,RSI,BOOKS,WINDOWS,LEGACY=prior.CODE,prior.RSI,prior.BOOKS,prior.WINDOWS,prior.LEGACY
RETEST={FT_FIP:"H2A-FT-RETEST",K5:"H2A-K5-RETEST"}
DIRECT={FT_FIP:"FT-DIRECT-E10",K5:"K5-DIRECT-E10"}


def sandbox():
    quote=lambda p:json.dumps(str(p),ensure_ascii=False)
    policy=RSI.old.prior.sandbox(OUT)
    roots=("act094_four_arms","act095_rsi_v43","act096_apex","act097_taxonomy_audit",
           "act098_cycle_failure_exit","act099_family_pullback")
    allow=[f"(subpath {quote(HERE.parent/n)})" for n in roots]
    allow.extend(f"(literal {quote(p/n)})" for n,(p,_,_) in BINDINGS.items())
    return policy+"\n(allow file-read-data "+" ".join(allow)+")\n"


def must(x,msg):
    if not x:
        raise ValueError(msg)


def scope():
    check=CODE.shadow(RSI.scope,OUT=OUT,BINDINGS=BINDINGS,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                      METHOD=METHOD,METHOD_SHA=METHOD_SHA,GUARDS=GUARDS)
    return check()


def admit(contract):
    stage=CODE.shadow(prior.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox,HERE=HERE)
    state,entries,candidates,mapping,refs,anchors,probes,sealed=stage(contract)
    a98=json.loads((OUT/A98).read_bytes())
    must(a98["gates"]["G0"]=="PASS" and {k:a98[k] for k in GUARDS}==GUARDS and
         a98["qa"]["source"]==anchors[-1]["qa"]["source"] and
         a98["qa"]["formal_combined_2024_plus_bytes"]==0 and
         a98["qa"]["original_consolidated_dot_BYTES_read"]==a98["qa"]["provisional_status_bytes_read"]==0
         and a98["inputs"]["ACT084_frozen_signal_tape_sha256"]==sealed,
         "ACT098 signed guard lineage mismatch")
    for n,h in a98["inputs"]["code_sha256"].items():
        must(file_sha(HERE.parent/"act098_cycle_failure_exit"/n)==h,"signed ACT098 code changed "+n)
    source,_=CODE.act092.module_refs()
    probes["ACT099_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    must(all(probes.values()),"ACT099 sandbox probes failed")
    return state,entries,candidates,mapping,refs,(*anchors,a98),probes,sealed


def canary(data):
    state,entries,candidates,_,_,anchors,probes,_=data
    tests=fixtures()
    px,features,acc,source=collect(state,entries,candidates,3,examples=True)
    for h in HORIZONS:
        for d,n in enumerate(acc[h]["paired_counts"]):
            g=[p["close"][d+h]/p["open"][d+1] for p in px.values() if p["buy"][d+1] and p["sell"][d+h]]
            must(len(g)==n and np.isclose(sum(g),acc[h]["gross"][d],rtol=1e-15,atol=1e-15),
                 "four-prefix H2/H5/H10/H11/H20 benchmark mismatch")
    must(source["symbols"]==4 and source["latest_record_date"]<=LAST and
         source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,
         "ACT099 sample prefix boundary did not close")
    a93,a94,a95,a96,a97,a98=anchors
    must(a93["benchmark_by_horizon"]["10"]==a94["benchmark_H10"]==a95["benchmark_H10"]==a96["benchmark_H10"]
         ==a97["all_A_benchmarks"]["10"]==a98["benchmark_H10"],"signed H10 anchor mismatch")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",
        checks=[*tests,"four real prefixes; signed H10 plus synthetic H11 actual E10 cases",
                "all six signed H10 benchmark objects exact"],
        source=source,sandbox=probes))
    print(f"ACT099 CANARY_PASS checks={len(tests)+2}",flush=True)


def audit_account(book,trace,pairs,dates,origins=None):
    entry=[]
    for signal,c,price in book["fills"]:
        original=signal if origins is None else origins[(signal,c)]
        entry.append([dates[original],dates[signal],dates[signal+1],c,price])
    reported_pairs=[[dates[d],dates[a+1],c,net,benchmark] for d,a,c,net,benchmark in pairs]
    trace.update(attempts=book["attempts"],rejected=book["rejected"],
                 cash_identity_error_cny=book["largest_cash_identity_error"],
                 forced_settlement_delay_market_sessions=book["delayed_total_sessions"],
                 ending_positions=book["closing_inventory_count"],
                 actual_filled_count=len(entry),
                 opening_identity_columns=["original_D","approval_D","actual_E_open","ticker","open_adjusted"],
                 entry_rows=entry,nominal_pair_columns=["original_D","actual_E_open","ticker","net","benchmark_net"],
                 by_trade_paired=reported_pairs,exit_journal=book["journal"],
                 daily_nav=[r[0] for r in book["daily"]])
    return trace



def pure_annual_intake(pool,cash,dates,first):
    acceptance={D:len(placed) for D,_,_,placed,_ in cash["approvals"]}
    staged=Counter(r[0] for r in cash["entry_rows"])
    paired=Counter(r[0] for r in cash["by_trade_paired"])
    buckets={str(y):dict(eligible=0,approved=0,filled=0,nominal=0) for y in range(2019,2024)}
    for k,D in enumerate(dates):
        if D>=first:
            row=buckets[str(D//10000)]
            row["eligible"]+=len(pool[k])
            row["approved"]+=acceptance.get(D,0)
            row["filled"]+=staged[D]
            row["nominal"]+=paired[D]
    must(all(v["eligible"]>=v["approved"]>=v["filled"]>=v["nominal"] for v in buckets.values()),
         "purity account annual acquisition funnel did not reconcile")
    return buckets

def raw_trace(raw,eligible,signals,origin,trace,dates):
    def count(rows):
        return sum(map(len,rows))
    key=freeze_digest(raw)
    rows=[]
    for d,D in enumerate(dates):
        active=[signals[(d,o[1])] for o in eligible[d]]
        confirmations=sum(q["first"] is not None for q in active)
        rows.append([D,len(raw[d]),len(active),confirmations,trace["duplicate_confirmations_by_day"][d]])
    return dict(exact_original_pool_D_rank_sha256=key,
                direct_before_delay_sha256=key,retest_before_delay_sha256=key,
                D_observable_admissible_pool_sha256=freeze_digest(eligible),
                raw_D_count=count(raw),original_D_observable_qualified_count=count(eligible),
                total_first_confirmation_n=sum(trace["observed_first_by_offset"]),
                first_confirmation_counts_after_D1_D2_D3=trace["observed_first_by_offset"],
                independent_origin_confirmation_candidates_after_daily_dedup=len(origin),
                Dclose_duplicate_lost= sum(trace["duplicate_confirmations_by_day"]),
                daily_count_columns=["D","raw_frozen_ordered_n","D_admissible_n","ever_confirmed_from_D_n",
                                     "same_decision_day_duplicate_ticker_n"],
                by_day=rows,
                raw_source_has_no_original_slot_filter=True,
                maturity_censor_original_no_Dplus1=int(sum(1 for (d,c) in signals if d+1>=len(dates))))


def compute(data,workers):
    start=time.monotonic()
    state,entries,candidates,mapping,refs,anchors,probes,sealed=data
    a93,a94,a95,a96,a97,a98=anchors
    allow=json.loads((OUT/CANARY).read_bytes())
    must(allow["status"]=="CANARY_PASS" and allow["sandbox"]==probes,"actual bounded canary not proved")
    dates,b=state["dates"],state["breadth"]
    regimes,delta=assign_temperature(b)
    px,facts,acc,source=collect(state,entries,candidates,workers)
    must(source==a98["qa"]["source"],"formal protected prefix receipt differs from ACT098")
    market={str(h):RSI.old.prior.benchmark_view(dates,acc[h],h) for h in HORIZONS}
    b10=market["10"]
    benchmark_sha=RSI.old.digest_bench(b10,refs,a93)
    must(b10==a94["benchmark_H10"]==a95["benchmark_H10"]==a96["benchmark_H10"]
         ==a97["all_A_benchmarks"]["10"]==a98["benchmark_H10"],"ACT099 actual H10 signed exact mismatch")
    veto,promoted,_=CODE.heat_state(px,facts,mapping,len(dates))
    original,_,_=CODE.prepared(candidates,px,facts,b,veto,promoted)
    f3,f4,blocked=isolated_plans(facts,px,b,promoted,regimes)
    must(sum(int(((q["bits"]&CHAR[12])!=0).sum()) for q in facts.values())==218
         and int((regimes==1).sum())==85,"signed extreme-window FB definition or date partition drift")
    must(all(not f3[d] for d in range(len(dates)) if regimes[d] not in (2,3,5))
         and all(not f4[d] for d in range(len(dates)) if regimes[d]!=1),"family route leaked another regime")
    delayed={}; base_raw={}; observation_map={}; origins={}; intake={}; observation_results={}
    for base in (FT_FIP,K5):
        raw,eligible=raw_signed_pool(base,original,px,facts,b,promoted)
        confirmation,source_D,states,attr=prepare(eligible,px,facts,dates)
        base_raw[base]=eligible
        delayed[base]=confirmation
        observation_map[base]=states
        origins[base]=source_D
        observation_results[base]=raw_pairs(states,px,len(dates))
        intake[base]=raw_trace(raw,eligible,states,source_D,attr,dates)
    windows={w:{} for w in WINDOWS}
    matrices={w:{} for w in WINDOWS}
    cohorts={w:{} for w in WINDOWS}
    traces={}; proof={}; oracle_nav={}
    for bp in LEGACY.COSTS:
        k=str(bp)
        bench=np.asarray(b10["net_by_cost"][k])
        parents,parent_audit,proof[k],base_numbers=prior.baseline_replay(bp,state,px,facts,mapping,original,promoted,bench,a95,a96)
        for base in (FT_FIP,K5):
            dig=RSI.trace_digest(parent_audit[base])
            oracle=a98["qa"]["exact_controls"][k][base]
            must(oracle["status"]=="EXACT_EQUAL" and oracle["canonical_full_daily_audit_sha256"]==dig,
                 "ACT098 signed daily cash/order replay disagrees "+base)
            for w in WINDOWS:
                must(a98["windows"][w][k][base]==base_numbers[w][base],"ACT098 signed window metrics disagree "+base)
            proof[k][base]["ACT098_exact_daily_and_windows"]="EXACT_EQUAL"
        books={base:parents[base] for base in (FT_FIP,K5)}
        oracle_nav[k]={base:[r[0] for r in books[base]["daily"]] for base in books}
        traces[k]={}
        paired={}
        for arm,h in PURES.items():
            pool=f3 if arm in (F3_20,F3_10) else f4
            books[arm],trace=schedule_account(bp,dates,b,pool,px,mapping,h,
                                    direction_ones=facts if arm in (F3_20,F3_10) else None)
            paired[arm]=account_pairs(books[arm],market,bp)
            traces[k][arm]=audit_account(books[arm],trace,paired[arm],dates)
        for base in (FT_FIP,K5):
            for arm,pool,org in ((RETEST[base],delayed[base],origins[base]),(DIRECT[base],base_raw[base],None)):
                books[arm],trace=schedule_account(bp,dates,b,pool,px,mapping,11,k5=base==K5)
                paired[arm]=account_pairs(books[arm],market,bp,org)
                for origin,a,c,_,_ in paired[arm]:
                    must(a==origin if org is None else origin<a<=origin+3,"H2 executed pool wrong original D clock")
                traces[k][arm]=audit_account(books[arm],trace,paired[arm],dates,org)
                filled_origins={a if org is None else org[(a,c)] for a,c,p in books[arm]["fills"]}
                traces[k][arm]["distinct_original_signal_dates_filled"]=len(filled_origins)
                traces[k][arm]["same_frozen_D_candidate_sha256"]=intake[base]["exact_original_pool_D_rank_sha256"]
        for w,first in WINDOWS.items():
            i=dates.index(first)
            windows[w][k]=dict(base_numbers[w])
            for arm,p in paired.items():
                windows[w][k][arm]=account_summary(books[arm],p,dates,first)
                if arm in PURES:
                    windows[w][k][arm]["annual_acquisition_funnel"]=pure_annual_intake(
                        f3 if arm in (F3_20,F3_10) else f4,traces[k][arm],dates,first)
                if arm in (F4_2,F4_5):
                    windows[w][k][arm]["cold_FB_sample"]=f4_counts(f4,books[arm],p,dates,first)
            matrices[w][k]={a:{c:pearson(books[a],books[c],i) for c in FAMILY4} for a in FAMILY4}
            cohorts[w][k]={}
            for base in (FT_FIP,K5):
                actual_pairs={(d,c) for d,a,c,net,bx in paired[RETEST[base]]}
                raw11=market["11"]["net_by_cost"][k]
                cohorts[w][k][base]=cohort_summary(observation_results[base],observation_map[base],
                                                   dates,first,raw11,bp,actual_pairs)
        print(f"ACT099 {bp}bp two exact parents, four pure horizon runs, four direct/retest E+10 books",flush=True)
    gate_inputs=dict(raw_source_pinned=source["actual_prefix_bytes"]==416898976 and source["symbols"]==4451 and
                     source["latest_record_date"]==LAST,
                     zero_future_synthetic_and_fit=source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==GUARDS["S_FIT"]==GUARDS["B_FIT"]==0,
                     fixed_reference_exact=all(x["status"]=="EXACT_EQUAL" and x["ACT098_exact_daily_and_windows"]=="EXACT_EQUAL"
                                               for g in proof.values() for x in g.values()),
                     no_research_production_or_orders=GUARDS["RESEARCH_ONLY"] and
                     not any(GUARDS[k] for k in ("PRODUCTION_ALLOWED","buy_gate_updated","orders_sent")),
                     verified_sandbox=all(probes.values()))
    must(all(gate_inputs.values()),"ACT099 pre-final G0 audit failed")
    z=dict(task="ACT-099",status="COMPUTED_SELF_QA_PASS",**GUARDS,
           methodology=METHOD.read_text(),
           inputs=dict(base_commit=BASE,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                       source_pins=state["pins"],ACT084_frozen_signal_tape_sha256=sealed,
                       upstream={n:dict(bytes=s,sha256=h,file_id=DRIVE[n]) for n,(_,h,s) in BINDINGS.items()},
                       static_L2_projection_sha256=RSI.old.prior.PROJECTION_SHA,static_L2_file_id=RSI.old.prior.DOT_ID,
                       code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))}),
           qa=dict(source=source,baseline_exact=proof,H10_all_anchors="EXACT_EQUAL",benchmark_H10_sha256=benchmark_sha,
                   canary_sha256=file_sha(OUT/CANARY),sandbox_profile_sha256=file_sha(OUT/PROFILE),sandbox=probes,
                   protected_v1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                   original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0,gate_inputs=gate_inputs),
           dates=dates,window_market_days={w:dates[dates.index(first):] for w,first in WINDOWS.items()},
           taxonomy_regimes={str(j):int((regimes==j).sum()) for j in range(1,6)},
           all_A_endpoint_benchmarks=market,windows=windows,orthogonality_4x4=matrices,declared_four_families=FAMILY4,
           H1=dict(F3_eligible_triggers=sum(map(len,f3)),F3_same_D_one_price_excluded=blocked,
                   F3_fixed_horizon_controls_pool_sha256=freeze_digest(f3),
                   F4_eligible_extreme_FB_triggers=sum(map(len,f4)),F4_fixed_horizon_controls_pool_sha256=freeze_digest(f4)),
           H2=dict(intake_per_base=intake,three_cohorts=cohorts),account_traces=traces,
           signed_F1_F2_daily_NAV=oracle_nav,initial_NAV=LEGACY.INITIAL,
           resources=dict(runtime=sys.executable,workers=workers,wall_seconds=time.monotonic()-start,
                          max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    BOOKS.write_json(OUT/COMPUTED,z)
    print("ACT099 completed formal source and cohort accounting",flush=True)


def pct(value,sign=False):
    return "NA" if value is None else (f"{value:+.4%}" if sign else f"{value:.4%}")


def dec(value):
    return "NA" if value is None else f"{value:.4f}"


def report(x):
    w=x["windows"]
    short={FT_FIP:"F1",K5:"F2",F3_20:"F3",F4_2:"F4"}
    rows=["# ACT-099 四族与回踩", "",
          "主窗 2019-01-02..2023-12-29，PFT 2020-01-17..2023-12-29。双值先 40bp 后 20bp。F1/F2 为原签名调度。H2 交易期均为实际开盘日 E 至 E+10 收盘。",
          "", "## 四族独立总表", "",
          "| 族/时钟 | 主窗超额 | PFT 超额 | 主窗 Calmar/MaxDD | PFT Calmar/MaxDD | 40bp 计数 |",
          "|---|---:|---:|---|---|---|"]
    for a in (FT_FIP,K5,F3_20,F3_10,F4_2,F4_5):
        base=a in (FT_FIP,K5)
        win_key="paired_excess"
        dual=lambda n:" / ".join(pct(w[n][fee][a][win_key],True) for fee in ("40","20"))
        risk=lambda n:" / ".join(dec(w[n][fee][a]["Calmar"])+"·"+pct(w[n][fee][a]["MaxDD"]) for fee in ("40","20"))
        z=w["main"]["40"][a]
        hit=f"{z['fixed_horizon_signed_conventions']['bought']}成交" if base else f"{z['trades']}配对"
        if a in (F4_2,F4_5):
            s=z["cold_FB_sample"]
            hit=f"{s['raw']}触发/{s['actual_D1_fills']}成交，年均{s['annualized_mean_triggers_full_year_basis']:.1f}"
        rows.append(f"| {a} | {dual('main')} | {dual('pft')} | {risk('main')} | {risk('pft')} | {hit} |")
    h=x["gates"]["G-H1"]
    f4=w["main"]["40"][F4_2]["cold_FB_sample"]["by_year"]
    rows += ["",f"G-H1 点胜＋相关门 {h['status']}。F4 40bp T2 年触发 2019→2023 为 "+
             "/".join(str(f4[str(q)]["eligible_trigger_rows"]) for q in range(2019,2024))+
             "；单笔超额、胜率、盈亏比与分年数见 JSON。F3 两窗 T20−T10 超额/Calmar 见门槛逐项。",
             "", "## 四族同日 NAV 收益 Pearson", "",
             "每格主窗 40/20bp；PFT 40/20bp。F3 取 T20、F4 取 T2。",
             "", "| | F1 | F2 | F3 | F4 |","|---|---:|---:|---:|---:|"]
    for a in FAMILY4:
        cells=[]
        for b in FAMILY4:
            q=x["orthogonality_4x4"]
            p=["/".join(dec(q[n][bp][a][b]["value"]) for bp in ("40","20")) for n in ("main","pft")]
            cells.append(" · ".join(p))
        rows.append("| "+short[a]+" | "+" | ".join(cells)+" |")
    rows+=["", "## H2 三分层原信号比较（40bp 主窗）","",
           "| 族 | 分层 | 实际名义配对 | 超额 | 胜率 | 盈亏比 | 日 ES05 |",
           "|---|---|---:|---:|---:|---:|---:|"]
    for a in (FT_FIP,K5):
        z=x["H2"]["three_cohorts"]["main"]["40"][a]
        groups=(("全部原 D+1 直买",z["all_signal_direct"]),
                ("同批回踩股原 D+1 直买",z["same_batch"]["direct_same_keys"]),
                ("同批回踩股确认次日买",z["same_batch"]["retest_same_keys"]),
                ("三天已判定未回踩且直接走强",z["direct_strength_missed"]))
        for label,v in groups:
            rows.append(f"| {short[a]} | {label} | {v['trades']} | {pct(v['paired_excess'],True)} "
                        f"| {pct(v['net_trade_win_rate'])} | {dec(v['payoff_ratio'])} | {pct(v['ES05_nominal_daily'],True)} |")
        g=x["gates"]["G-H2"][a]
        lift=z["same_batch"]["same_D_day_weighted_excess_lift"]
        s=x["account_traces"]["40"][RETEST[a]]
        r=w["main"]["40"][RETEST[a]]; t=w["pft"]["40"][RETEST[a]]
        rows.append(f"| {short[a]} | 同批净增量/逐年正向/门 | {z['same_batch_positive_years']}/5 | {pct(lift,True)} | "
                    f"{g['status']} | {s['actual_filled_count']} 笔账户成交 | {dec(r['Calmar'])}/{dec(t['Calmar'])} Calmar |")
    rows+=["", "观察池用原 D 固定排行，回踩批准只用当前收盘与额度。两条同持有期直买现金账本及原签名对照另列 JSON；踏空统计用分层全样本，非挑选可实现账户。双向一字 F3 的额外筛除只作用于自身，签名全 A 基准维持原执行约定。",
           "", "G0 PASS。签名双底座三锚点双窗/双成本逐值相等。4,451 前缀读取 416,898,976 B，2024+ 0 B，ACT086 V1 哈希前后一致，FIT=0。"]
    return "\n".join(rows)+"\n"


def finish(contract):
    x=json.loads((OUT/COMPUTED).read_bytes())
    end=RSI.v1(contract)
    p=x["qa"]
    must(p["protected_v1_before"]==end,"ACT099 ACT086 V1 fingerprint changed during job")
    p["protected_v1_after"]=end
    p["gate_inputs"]["V1_before_after_exact"]=True
    p["gate_inputs"]["original_dot_provisional_both_zero"]=p["original_consolidated_dot_BYTES_read"]==p["provisional_status_bytes_read"]==0
    must(all(p["gate_inputs"].values()),"ACT099 final G0 check failed")
    x["gates"]={"G0":"PASS","G-H1":h1_gate(x["windows"],x["orthogonality_4x4"]),
                "G-H2":{base:h2_gate(x["windows"],x["H2"]["three_cohorts"],base,arm) for base,arm in RETEST.items()}}
    md=report(x)
    must(len(md.encode("utf-8"))<=8000,"ACT099 MD bound 8000 UTF-8 bytes exceeded")
    BOOKS.write_json(OUT/(STEM+".json"),x)
    BOOKS.write_new(OUT/(STEM+".md"),md)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    p.add_argument("--workers",type=int,default=10)
    args=p.parse_args()
    c=scope()
    if args.phase=="preflight":
        initial=RSI.v1(c)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=initial,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.phase=="finalize":
        finish(c)
    else:
        must(1<=args.workers<=14,"ACT099 exceeds approved bounded concurrency")
        data=admit(c)
        if args.phase=="canary":
            canary(data)
        else:
            compute(data,args.workers)


if __name__=="__main__":
    main()
