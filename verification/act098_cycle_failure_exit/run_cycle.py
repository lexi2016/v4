#!/usr/bin/env python3
"""ACT098 frozen H1 same-entry and H2 exit-only bounded replay."""
import argparse
from collections import Counter
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act097_taxonomy_audit"))
import run_audit as prior
from bound_data import LAST, file_sha
from cash098 import simulate_joint, simulate_locked
from checks098 import fixtures
from cohort097 import CHAR, HORIZONS, assign_temperature
from evaluate098 import best_h2, counterfactual, h1_gate, h2_gate, measures
from evaluation import dynamic_pairs, fixed_pairs
from extension import benchmark_for
from routes098 import AW, CYCLE, FLAT, FT_FIP, H2, K5, collect, route_days, routes, signed_parent_recipe
from rules095 import brake_days, simulate_fixed

OUT=HERE.parents[2]/"output"
STEM="ACT098_CYCLE_AND_FAILURE_EXIT_20261202"
DISPATCH=OUT/"ACT098_DRIVE_DISPATCH.txt"
DISPATCH_SHA="87c815d9b33a409d07089a916b6abdd1d37508c4dbaf74e88be1d9ae68057212"
METHOD=HERE/"ACT098_METHOD_FREEZE.md"
METHOD_SHA="c655ed797e94795d4339bf48311ecc90d0dd9be1d8c83ca97b6aaf55d4350055"
A97="ACT097_TACTIC_TAXONOMY_AUDIT_20261202.json"
ARCHIVE97=Path("/Users/lexi/Desktop/待删除文件夹/ACT097_TAXONOMY_AUDIT_20261202/output")
BINDINGS={**prior.BINDINGS,A97:(ARCHIVE97,"3cc5a252ed708ddb41e18e2274ff1402e6fb84ba088c54f26a5a72e22d8b8ce6",1783241)}
DRIVE={**prior.DRIVE,A97:"1KyLFYV3S1x2u5QFBJzrwu3tqMwC5AOR1"}
PROFILE,SETUP,CANARY,STAGING="ACT098_SCOPE.sb","ACT098_PREFLIGHT.json","ACT098_CANARY.json","ACT098_COMPUTED.json"
GUARDS=prior.prior.GUARDS.copy()
BASE="8603a9b8a3e155b7a19a6f0bbb4cf5700af1552d"
CODE=prior.CODE
SIGNED=prior.prior
RSI=SIGNED.prior
LEGACY=RSI.LEGACY
BOOKS=prior.BOOKS
WINDOWS=RSI.WINDOWS


def sandbox():
    policy=RSI.old.prior.sandbox(OUT)
    source=[HERE.parent/x for x in ("act094_four_arms","act095_rsi_v43","act096_apex","act097_taxonomy_audit",
                                     "act098_cycle_failure_exit")]
    quote=lambda p:json.dumps(str(p),ensure_ascii=False)
    allow=[f"(subpath {quote(d)})" for d in source]
    allow.extend(f"(literal {quote(p/n)})" for n,(p,_,_) in BINDINGS.items())
    return policy+"\n(allow file-read-data "+" ".join(allow)+")\n"


def scope():
    locked=CODE.shadow(RSI.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                        METHOD=METHOD,METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS,GUARDS=GUARDS)
    return locked()


def must(value,error):
    if not value:
        raise ValueError(error)


def admit(contract):
    binder=CODE.shadow(prior.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,HERE=HERE,sandbox=sandbox)
    state,entries,candidates,mapping,refs,anchors,probes,sealed=binder(contract)
    a97=json.loads((OUT/A97).read_bytes())
    must(a97["AUDIT_ONLY"] and all(a97["qa"]["gates"].values())
         and {k:a97[k] for k in GUARDS}==GUARDS and a97["qa"]["source"]==anchors[-1]["qa"]["source"]
         and a97["qa"]["original_consolidated_dot_BYTES_read"]==0
         and a97["qa"]["provisional_status_bytes_read"]==0
         and a97["inputs"]["ACT084_frozen_signal_tape_sha256"]==sealed,
         "signed ACT097 isolation or conditional taxonomy input changed")
    for n,h in a97["inputs"]["code_sha256"].items():
        must(file_sha(HERE.parent/"act097_taxonomy_audit"/n)==h, "signed ACT097 code changed "+n)
    source,_=CODE.act092.module_refs()
    probes["ACT098_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    must(all(probes.values()),"ACT098 physical sandbox closure failed")
    return state,entries,candidates,mapping,refs,(*anchors,a97),probes,sealed


def canary(data):
    state,entries,candidates,_,_,anchors,probes,_=data
    tests=fixtures()
    px,facts,b,r=collect(state,entries,candidates,3,examples=True)
    for h in HORIZONS:
        for d,n in enumerate(b[h]["paired_counts"]):
            gross=[q["close"][d+h]/q["open"][d+1] for q in px.values() if q["buy"][d+1] and q["sell"][d+h]]
            must(len(gross)==n and np.isclose(b[h]["gross"][d],sum(gross),rtol=1e-15,atol=1e-15),
                 "ACT098 actual bounded prefix/benchmark canary changed")
    for code,q in px.items():
        for d in range(20,len(q["close"])):
            rel=q["close"][d-20:d+1]
            value=facts[code]["id20"][d]
            if np.isfinite(rel).all():
                must(value==-np.sign(rel[-1]-rel[0])*np.sum(np.sign(np.diff(rel)))/20.,
                     "real-prefix FIP did not reproduce")
            else:
                must(np.isnan(value),"unknown FIP path was filled")
    must(r["symbols"]==4 and r["latest_record_date"]<=LAST
         and r["prohibited_2024_plus_bytes"]==r["synthetic_bars"]==0,
         "ACT098 real canary escaped permitted market prefix")
    a93,a94,a95,a96,a97=anchors
    must(a93["benchmark_by_horizon"]["10"]==a94["benchmark_H10"]==a95["benchmark_H10"]
         ==a96["benchmark_H10"]==a97["all_A_benchmarks"]["10"],"upstream H10 canary mismatch")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",source=r,sandbox=probes,
                                    tests=[*tests,"four exact real prefixes; H2/5/10/20 and original FIP",
                                           "all five signed H10 benchmark objects match"]))
    print(f"ACT098 CANARY_PASS checks={len(tests)+2}",flush=True)


def baseline_replay(bp,state,px,facts,mapping,plans,promoted,bench,a95,a96):
    days,breadth=state["dates"],state["breadth"]
    books={}
    audits={}
    pairs={}
    fee=str(bp)
    for label in (AW,FT_FIP,K5):
        account,trace,engine=simulate_fixed(label,bp,days,breadth,plans,px,facts,mapping,promoted)
        books[label]=account
        audits[label]=dict(**trace,engine_sha256=engine)
        pairs[label]=SIGNED.recorded(account,audits[label],days,bench)
    proof={}
    signed_metrics={w:{} for w in WINDOWS}
    for label in (FT_FIP,K5):
        current=SIGNED.canonical_pairing(audits[label])
        proof[label]=dict(status="EXACT_EQUAL",canonical_full_daily_audit_sha256=RSI.trace_digest(audits[label]),
                          daily_rows=len(days),complete_signed_ACT095_and_ACT096_control_scope=True,windows={})
        for k,anchor in ((95,a95),(96,a96)):
            must(current==SIGNED.canonical_pairing(anchor["account_audits"][fee][label]),
                 f"ACT{k} {fee} {label} daily cash or ordered approval mismatch")
        for w,first in WINDOWS.items():
            q=SIGNED.metrics_all(books[label],pairs[label],days,breadth,bench,bp,label,first,pairs[AW])
            for k,anchor in ((95,a95),(96,a96)):
                must(q==anchor["windows"][w][fee][label],f"ACT{k} {fee} {w} {label} metric mismatch")
            proof[label]["windows"][w]=dict(status="EXACT_EQUAL",fields=len(q))
            signed_metrics[w][label]=q
    return books,audits,proof,signed_metrics


def cash_evidence(book,dates,pair):
    return dict(daily_columns=["close_NAV","largest_L2_position_count","largest_L2_name","largest_L2_NAV_weight",
                               "largest_NAV_weight_L2","largest_unknown_L2_count","close_held_count"],
                book_daily=book["daily"],attempts=book["attempts"],rejected=book["rejected"],
                cash_identity_error_cny=book["largest_cash_identity_error"],
                forced_sell_delay_market_sessions=book["delayed_total_sessions"],
                terminal_positions=book["closing_inventory_count"],
                approved_hash=book["shortlist_sha256"],
                nominal_exit_columns=["D","ticker","triggered","first_flag_D","planned_D","planned_offset",
                                      "planned_mode","actual_D","actual_mode","nominal_status"],
                exit_journal=book["journal"],
                opening_identities=[[dates[s],c,dates[s+1],price] for s,c,price in book["fills"]],
                per_D_nominal_pairs=[[dates[d],*row] for d,row in pair.items()])


def compute(data,workers):
    start=time.monotonic()
    state,entries,candidates,mapping,refs,anchors,probes,sealed=data
    a93,a94,a95,a96,a97=anchors
    can=json.loads((OUT/CANARY).read_bytes())
    must(can["status"]=="CANARY_PASS" and can["sandbox"]==probes,"ACT098 actual sandbox canary required")
    dates,b=state["dates"],state["breadth"]
    temp,delta=assign_temperature(b)
    px,facts,acc,source=collect(state,entries,candidates,workers)
    must(source==a96["qa"]["source"]==a97["qa"]["source"],"ACT098 exact physical source ledger diverged")
    bm=RSI.old.prior.benchmark_view(dates,acc[10],10)
    bench_sha=RSI.old.digest_bench(bm,refs,a93)
    must(bm==a94["benchmark_H10"]==a95["benchmark_H10"]==a96["benchmark_H10"]==a97["all_A_benchmarks"]["10"],
         "ACT098 signed H10 full-field baseline drift")
    veto,promoted,_=CODE.heat_state(px,facts,mapping,len(dates))
    original,_,_=CODE.prepared(candidates,px,facts,b,veto,promoted)
    must(sum(len(original[AW][d]) for d in range(len(dates)) if b[d]>=CODE.HIGH)==a97["trigger_source_counts"]["signed_HOT_STAGNANT_raw"]
         and sum(int(((f["bits"]&CHAR[12])!=0).sum()) for f in facts.values())==218,
         "signed taxonomy HOT or FB trigger identity differs")
    planned,primary=routes(original,px,facts,b,promoted,temp)
    r0=route_days(primary,temp)
    must(all(x[0]==i and set(x[1])<=allowed for x,i,allowed in zip(
             r0,list(map(int,temp)),[set(("FB",)) if j==1 else set(("T01","T02","T03","T06","T10")) if j<4
                                     else {"HOT"} if j==4 else {"HOT","T02","T03","T06"} for j in temp],strict=True)),
         "pre-registered class/regime routes escaped allowed tags")
    all_books={}
    controls={}
    parity={}
    execution={}
    cf={}
    for bp in LEGACY.COSTS:
        k=str(bp)
        fixed=np.asarray(bm["net_by_cost"][k])
        parents,trace,parity[k],controls[k]=baseline_replay(bp,state,px,facts,mapping,original,promoted,fixed,a95,a96)
        first,second,joint=simulate_joint(bp,dates,b,planned,primary,temp,px,mapping)
        a={CYCLE:first,FLAT:second}
        execution[k]=dict(shared_H1=joint,H2={})
        cf[k]={}
        for arm,(base,rule) in H2.items():
            lock=a96["account_audits"][k][base]
            a[arm],stop,pins=simulate_locked(bp,dates,b,px,facts,mapping,parents[base],signed_parent_recipe(base,original),lock,rule,
                                             brake_days(b) if base==K5 else None)
            pins.update(signed_baseline=base,condition=rule,
                        signed_cash_audit_sha256=trace[base]["cash_ledger_sha256"],
                        inherited_locked_order_count=sum(len(row[2]) for row in lock["decision_trace"]),
                        nominal_H2_equals_baseline_entry_identity="EXACT_EQUAL")
            execution[k]["H2"][arm]=pins
            cf[k][arm]=counterfactual(a[arm],stop,px,dates,bp)
        all_books[k]=a
        print(f"ACT098 {bp}bp two exact controls and six entry-matched cases",flush=True)
    dynamic=benchmark_for([z["endpoints"] for fee in all_books.values() for z in fee.values()],px,bm)
    out={w:{} for w in WINDOWS}
    for fee,books in all_books.items():
        benchmark=np.asarray(bm["net_by_cost"][fee])
        for w,first in WINDOWS.items():
            out[w][fee]=dict(controls[fee][w])
        execution[fee]["cash"]={}
        for label,book in books.items():
            pair,_=dynamic_pairs(book,dynamic,benchmark,int(fee))
            # Every FLAT10 nominal outcome must be the exact fixed-mode pair.
            if label==FLAT:
                must(pair==fixed_pairs(book,benchmark),"shared H1B fixed comparator endpoints drift")
            execution[fee]["cash"][label]=cash_evidence(book,dates,pair)
            for w,first in WINDOWS.items():
                out[w][fee][label]=measures(book,pair,dates,first)
    gate_inputs=dict(native_416898976_B_fourdigit_cutoff=source["actual_prefix_bytes"]==416898976 and
                     source["symbols"]==4451 and source["latest_record_date"]==LAST,
                     future_and_synthetic_zero=source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,
                     both_signed_over_both_costs_exact=all(x["status"]=="EXACT_EQUAL"
                                                          for v in parity.values() for x in v.values()),
                     all_entry_matches=all(e["shared_H1"]["same_approved_orders_and_filled_D1"]=="EXACT_EQUAL"
                                           and all(z["exact_base_entries"]=="EXACT_EQUAL" for z in e["H2"].values())
                                           for e in execution.values()),
                     all_sandbox_guards=all(probes.values()),zero_fit=GUARDS["S_FIT"]==GUARDS["B_FIT"]==0,
                     no_production_orders_or_buy_gate=GUARDS["RESEARCH_ONLY"] and
                     not any(GUARDS[x] for x in ("PRODUCTION_ALLOWED","orders_sent","buy_gate_updated")))
    must(all(gate_inputs.values()),"ACT098 pre-final G0 guard failed")
    checkpoint=dict(task="ACT-098",status="COMPUTED_SELF_QA_PASS",**GUARDS,
                    methodology=METHOD.read_text(),
                    inputs=dict(base_commit=BASE,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                                bound_inputs=state["pins"],ACT084_frozen_signal_tape_sha256=sealed,
                                anchor={n:dict(file_id=DRIVE[n],bytes=s,sha256=h) for n,(_,h,s) in BINDINGS.items()},
                                static_l2_map_file_id=RSI.old.prior.DOT_ID,
                                static_l2_map_sha256=RSI.old.prior.PROJECTION_SHA,
                                code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))}),
                    qa=dict(source=source,benchmark_H10_SHA256=bench_sha,benchmark_H10_all_anchors="EXACT_EQUAL",
                            exact_controls=parity,canary_sha256=file_sha(OUT/CANARY),
                            profile_sha256=file_sha(OUT/PROFILE),isolation_probes=probes,
                            original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0,
                            V1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],gate_inputs=gate_inputs),
                    candidates=dict(columns=["D","breadth","regime","deltaB5","eligible_primary_tags"],
                                    day_rows=[[D,float(b[i]),tag,
                                               float(delta[i]) if np.isfinite(delta[i]) else None,breakdown]
                                               for i,(D,(tag,breakdown)) in enumerate(zip(dates,r0,strict=True))],
                                    regime_days=dict(Counter(map(str,temp))),
                                    narrow_days=int(((b>=.554590)&(b<.5546)).sum()),
                                    rejected_strategy_ids=["T04","T05","T07A","T07B","T08","T09"]),
                    benchmark_H10=bm,
                    dynamic_endpoint_columns=["D","mean_gross_all_A","executable_all_A_count"],
                    dynamic_endpoint_benchmark={f"{h}_{mode}":[[dates[d],r,n] for d,(r,n) in cells.items()]
                                                for (h,mode),cells in dynamic.items() if (h,mode)!=(10,"close")},
                    windows=out,execution_by_fee=execution,H2_counterfactual=cf,
                    resources=dict(runtime=sys.executable,wall_seconds=time.monotonic()-start,
                                   max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,workers=workers))
    recovered=OUT/"ACT098_FIRST_ATTEMPT_DIAGNOSTIC.json"
    recovery=json.loads(recovered.read_bytes())
    must(recovery["first_pass_source"]==source and recovery["state"]=="H2_PARENT_RECIPE_LOOKUP_ONLY"
         and recovery["stopped_compute_log_sha256"]==file_sha(OUT/"ACT098_COMPUTE.log"),
         "ACT098 formal recovery evidence did not match actual read and original stop")
    checkpoint["qa"]["formal_stopped_passes"]=1
    checkpoint["qa"]["formal_successful_passes"]=1
    checkpoint["qa"]["formal_combined_legal_prefix_bytes"]=source["actual_prefix_bytes"]+recovery["first_pass_source"]["actual_prefix_bytes"]
    checkpoint["qa"]["formal_combined_2024_plus_bytes"]=source["prohibited_2024_plus_bytes"]+recovery["first_pass_source"]["prohibited_2024_plus_bytes"]
    checkpoint["qa"]["targeted_retry_receipt"]=recovery
    checkpoint["qa"]["targeted_retry_receipt_sha256"]=file_sha(recovered)
    BOOKS.write_json(OUT/STAGING,checkpoint)
    print("ACT098 audited actual and nominal endpoint evidence complete",flush=True)


def pct(value,sign=False):
    return "NA" if value is None else (f"{value:+.4%}" if sign else f"{value:.4%}")


def dec(value):
    return "NA" if value is None else f"{value:.4f}"


def report(x):
    win=x["windows"]
    rows=["# ACT-098 分周期路由与失效退出", "",
          "主窗 2019-01-02..2023-12-29，PFT 对齐窗 2020-01-17..2023-12-29。每个数据格先 40bp、后 20bp。动态名义出口匹配同 D、同持有间距和同开收盘类型的可执行全 A。",
          "",
          "## H1 同入场对照", "",
          "| 臂 | 主窗配对超额 | PFT 配对超额 | 主窗 MaxDD/Calmar | PFT MaxDD/Calmar | 2022 年化 | G-H1 |",
          "|---|---:|---:|---|---|---:|---|"]
    def dual(w,a,key,fmt):
        return " / ".join(fmt(win[w][fee][a][key]) for fee in ("40","20"))
    def nav(w,a):
        return " / ".join(pct(win[w][fee][a]["MaxDD"])+"·"+dec(win[w][fee][a]["Calmar"]) for fee in ("40","20"))
    signed=lambda v:pct(v,True)
    for arm in (CYCLE,FLAT):
        annual=" / ".join(signed(win["main"][fee][arm]["annual"]["2022"]["account_CAGR"]) for fee in ("40","20"))
        result=x["gates"]["G-H1"]["status"] if arm==CYCLE else "对照"
        rows.append(f"| {arm} | {dual('main',arm,'paired_excess',signed)} | {dual('pft',arm,'paired_excess',signed)} "
                    f"| {nav('main',arm)} | {nav('pft',arm)} | {annual} | {result} |")
    counts=[x["execution_by_fee"][fee]["shared_H1"]["matched_orders"] for fee in ("40","20")]
    rows+=["",f"H1 实际开盘交易逐笔完全相同，40/20bp 各 {counts[0]}/{counts[1]} 笔。较慢退出的库存会收紧共有入场容量，数量仍按各自开盘 NAV。不同策略重合以唯一首要标签定义出场期限。H1 机械门使用同一指标双窗严格胜出，派工未给提升幅度门。",
           "",
           "## H2 四臂与锁定底座", "",
           "| 臂 | 主窗 MaxDD/Calmar | PFT MaxDD/Calmar | PFT CAGR | 主窗 ES05 | PFT ES05 | G-H2 |",
           "|---|---|---|---:|---:|---:|---|"]
    for arm in (FT_FIP,K5,*H2):
        g=x["gates"]["G-H2"].get(arm)
        status="EXACT_EQUAL" if g is None else g["status"]
        short=arm if g is None else arm+" / "+H2[arm][1]
        rows.append(f"| {short} | {nav('main',arm)} | {nav('pft',arm)} | {dual('pft',arm,'account_CAGR',pct)} "
                    f"| {dual('main',arm,'ES05_paired_nominal_daily',signed)} | {dual('pft',arm,'ES05_paired_nominal_daily',signed)} | {status} |")
    rows+=["","## H2 反事实净贡献", "",
           "| 臂 | 触发笔数/比例 | 实际早出/CF 配对 | 实际早出净收益 | T+10 反事实净收益 | 单笔差 | 40bp 2019→2023 单笔差 | 正年/5（40/20bp） |",
           "|---|---|---|---:|---:|---:|---|---|"]
    for arm in H2:
        a,b=(x["H2_counterfactual"][k][arm] for k in ("40","20"))
        dual_cf=lambda key:" / ".join(signed(q[key]) for q in (a,b))
        triggered=" / ".join(f"{q['triggered']} ({pct(q['trigger_fraction'])})" for q in (a,b))
        pair=" / ".join(f"{q['actual_early']}/{q['matched']}" for q in (a,b))
        annual=" / ".join(signed(a["by_year"][str(y)]["mean_early_minus_T10"]) for y in range(2019,2024))
        rows.append(f"| {arm} | {triggered} | {pair} | {dual_cf('mean_early_net')} | {dual_cf('mean_counterfactual_T10_net')} "
                    f"| {dual_cf('mean_early_minus_T10')} | {annual} | {a['positive_years']}/5 · {b['positive_years']}/5 |")
    rows+=["",
           f"H2 最优 {x['gates']['best_H2_40bp']}。先比较整门是否通过，再比较反事实贡献、PFT MaxDD 改善、臂 ID。反事实主样本同时要求实际早于 D+10 开盘卖出及原 T+10 可成交。实际提前强制重试、末端未成熟和 T+10 不可成交分别登记。",
           "",
           "G0 PASS。两底座逐日与 ACT095/ACT096 完全一致，ACT086 V1 前后指纹一致。每轮读取 4,451 个前缀、416,898,976 B。首次在 H2 基准 ID 映射阶段停止，无发布结果，修正后复跑。正式两轮合计 833,797,952 B，2024+ 合计 0 B，FIT=0。"]
    return "\n".join(rows)+"\n"


def finish(contract):
    x=json.loads((OUT/STAGING).read_bytes())
    after=RSI.v1(contract)
    p=x["qa"]
    must(after==p["V1_before"],"ACT098 ACT086 V1 fingerprint changed")
    p["V1_after"]=after
    guards=p["gate_inputs"]
    guards["ACT086_V1_before_after_exact"]=True
    guards["original_dot_or_provisional_zero"]=p["original_consolidated_dot_BYTES_read"]==p["provisional_status_bytes_read"]==0
    must(all(guards.values()),"ACT098 G0 guard failed")
    defs=lambda label:{w:x["windows"][w]["40"][label] for w in WINDOWS}
    h1=h1_gate(defs(CYCLE),defs(FLAT),defs(K5)["main"])
    cf=x["H2_counterfactual"]["40"]
    h2={arm:h2_gate(defs(arm),defs(base),cf[arm]) for arm,(base,_) in H2.items()}
    x["gates"]={"G0":"PASS","G-H1":h1,"G-H2":h2,"best_H2_40bp":best_h2(h2,cf)}
    md=report(x)
    must(len(md.encode("utf-8"))<=8000,"ACT098 MD budget 8000 UTF-8 bytes exceeded")
    BOOKS.write_json(OUT/(STEM+".json"),x)
    BOOKS.write_new(OUT/(STEM+".md"),md)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    p.add_argument("--workers",type=int,default=10)
    a=p.parse_args()
    contract=scope()
    if a.phase=="preflight":
        initial=RSI.v1(contract)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=initial,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif a.phase=="finalize":
        finish(contract)
    else:
        must(1<=a.workers<=14,"ACT098 native worker request out of bounds")
        data=admit(contract)
        if a.phase=="canary":
            canary(data)
        else:
            compute(data,a.workers)


if __name__=="__main__":
    main()
