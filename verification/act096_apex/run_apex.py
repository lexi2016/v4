#!/usr/bin/env python3
"""ACT096 strict signed replay and APEX two-book experiment."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act095_rsi_v43"))
import run_rsi as prior
from apex_rules import APEX, APEX_FB, AW, BASES, FAILED, FT, FT_FIP, K5, VARIANTS, collect, routed_plans, simulate
from bound_data import LAST, file_sha
from checks096 import fixtures, promotion
from evaluation import common_excess, fixed_pairs
from portfolio import pearson
from rules095 import simulate_fixed

OUT = HERE.parents[2]/"output"
STEM = "ACT096_V43_APEX_20261202"
DISPATCH = OUT/"ACT096_DRIVE_DISPATCH.txt"
DISPATCH_SHA = "ba1e36dc220087e4cc807fec989ed6e74d3eba7a4419111964eba4521c4d68fe"
METHOD = HERE/"ACT096_METHOD_FREEZE.md"
METHOD_SHA = "65494e276771a48ea21f7e0e76e8d6228436a5e5558c9f75cbd428f346b4dc18"
BASE = "42edd2466338558a4c1c1dd498e0d2152ed6eddb"
A95 = "ACT095_RSI_V43_20261202.json"
A95_MD = "ACT095_RSI_V43_20261202.md"
ARCHIVE95 = Path("/Users/lexi/Desktop/待删除文件夹/ACT095_RSI_V43_20261202/output")
BINDINGS = {**prior.BINDINGS,
            A95:(ARCHIVE95,"2c785fb3f06edad0c0c8f8108469147b90f6282e3395ec956463f40d23530cac",3373062),
            A95_MD:(ARCHIVE95,"6509e070fa01795be01441cc8e0605ec89bedbb2dc3577b837b787fb97e32cef",3813)}
DRIVE = {
    prior.old.ANCHOR:"1JyqFjk_uxo1qIw9bB_eX-n5l7xo6jh9n",
    "ACT094_V43_FOUR_ARMS_20261202.json":"1RnyZqPMncCf8f5prla5fosPIAN9oouOO",
    A95:"1yfGDe7A50lrprKDbnSM_q-RAkX9thlj-",
    A95_MD:"1sahc6OLE_zYA-vn9JeIQZplZqFyo2r8K",
}
PROFILE, SETUP, CANARY, COMPUTED = "ACT096_SCOPE.sb","ACT096_PREFLIGHT.json","ACT096_CANARY.json","ACT096_COMPUTED.json"
GUARDS = dict(RESEARCH_ONLY=True,S_FIT=0,B_FIT=0,PRODUCTION_ALLOWED=False,buy_gate_updated=False,orders_sent=False)
CODE = prior.old.old
BOOKS, LEGACY = prior.BOOKS,prior.LEGACY
WINDOWS = prior.WINDOWS


def sandbox():
    quote = lambda p:json.dumps(str(p),ensure_ascii=False)
    profile = prior.old.prior.sandbox(OUT)
    allow = [f"(subpath {quote(d)})" for d in (HERE,HERE.parent/"act094_four_arms",HERE.parent/"act095_rsi_v43")]
    allow.extend(f"(literal {quote(p/name)})" for name,(p,_,_) in BINDINGS.items())
    return profile+"\n(allow file-read-data "+" ".join(allow)+")\n"


def demand(ok, message):
    if not ok:
        raise ValueError(message)


def scope():
    checked = CODE.shadow(prior.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                          METHOD=METHOD,METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS,GUARDS=GUARDS)
    return checked()


def admit(contract):
    checked = CODE.shadow(prior.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox)
    state,entries,candidates,mapping,refs,a93,a94,probes,sealed = checked(contract)
    a95 = json.loads((OUT/A95).read_bytes())
    demand({k:a95[k] for k in GUARDS}==GUARDS
           and a95["inputs"]["ACT084_frozen_signal_tape_sha256"]==sealed
           and a95["inputs"]["Dot_V580_projection_sha256"]==prior.old.prior.PROJECTION_SHA
           and a95["qa"]["source"]==a93["qa"]["source"]==a94["qa"]["source"]
           and a95["qa"]["original_consolidated_dot_BYTES_read"]==0
           and a95["qa"]["provisional_status_bytes_read"]==0
           and a95["promotion_40bp"][FT_FIP]["status"]=="PASS",
           "ACT095 signed baseline mode or input identity mismatch")
    for filename,digest in a95["inputs"]["source_code_sha256"].items():
        demand(file_sha(HERE.parent/"act095_rsi_v43"/filename)==digest,"ACT095 signed source changed: "+filename)
    source,_ = prior.old.prior.act092.module_refs()
    probes["apex_source_write_denied"] = source.sandbox_check("file-write-data",HERE)==1
    demand(all(probes.values()),"Apex physical isolation is not closed")
    return state,entries,candidates,mapping,refs,a93,a94,a95,probes,sealed


def canary(data):
    state,entries,candidates,_,_,a93,a94,a95,probes,_ = data
    checks = fixtures()
    px,facts,bm,receipt = collect(state,entries,candidates,3,examples=True)
    acc = bm[10]
    for d,count in enumerate(acc["paired_counts"]):
        vals = [q["close"][d+10]/q["open"][d+1] for q in px.values()
                if q["buy"][d+1] and q["sell"][d+10]]
        demand(count==len(vals) and np.isclose(acc["gross"][d],sum(vals),rtol=1e-15,atol=1e-15),
               "real-prefix canary benchmark parity failed")
    checks.append("four real signed prefix quotes reproduce same-D executable D+10 benchmark")
    deposits = 0
    for code,q in px.items():
        for d in range(20,len(q["close"])):
            history = q["close"][d-20:d+1]
            value = facts[code]["id20"][d]
            if np.isfinite(history).all():
                direct = -np.sign(history[-1]-history[0])*np.sum(np.sign(np.diff(history)))/20.
                demand(direct==value,"real FIP path changed")
                deposits += 1
            else:
                demand(np.isnan(value),"incomplete real market path falsely assigned FIP")
    demand(deposits>0 and receipt["symbols"]==4 and receipt["latest_record_date"]<=LAST
           and receipt["prohibited_2024_plus_bytes"]==0 and receipt["synthetic_bars"]==0,
           "ACT096 actual canary data-bound proof failed")
    checks.append("real signed four-prefix FIP formula, exact clock, sample physical bounds")
    demand(a93["benchmark_by_horizon"]["10"]==a94["benchmark_H10"]==a95["benchmark_H10"],
           "signed common T+10 benchmark disagrees")
    checks.append("the three signed anchors share one exact D+10 executable benchmark")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",checks=checks,source=receipt,
                                    observed_real_FIP_windows=deposits,sandbox=probes))
    print(f"ACT096 CANARY_PASS {len(checks)} checks",flush=True)


def recorded(book,audit,days,benchmark):
    tape = prior.old.cash_tape(book,days,benchmark)
    audit["cash_ledger_sha256"] = prior.trace_digest(tape)
    audit["attempts"] = book["attempts"]
    audit["rejected"] = book["rejected"]
    audit["fill_delay_total_sessions"] = book["delayed_total_sessions"]
    audit["terminal_inventory"] = book["closing_inventory_count"]
    audit["maximum_cash_identity_error_cny"] = book["largest_cash_identity_error"]
    pair = fixed_pairs(book,benchmark)
    audit["days"] = [[row[0],*pair.get(i,(None,None,0))] for i,row in enumerate(book["daily"])]
    return pair



def canonical_pairing(value):
    """Keep numeric values and sequence order, treating JSON tuples as arrays."""
    return json.dumps(value,sort_keys=True,allow_nan=False,separators=(",",":"))

def historical_pearson(dates,bp,a94,real_ft,real_aw):
    """ACT094 AW's optionally emitted correlation fields are exact as well."""
    verified = {}
    for w,first in WINDOWS.items():
        i=dates.index(first)
        expected=a94["windows"][w][str(bp)][AW]["daily_nav_return_pearson"]
        calc={arm:pearson(real_aw,book,i) for arm,book in ((AW,real_aw),(FT,real_ft))}
        demand(calc==expected,"ACT094 AW signed daily Pearson differs")
        verified[w]=calc
    return verified


def metrics_all(book,pair,dates,breadth,benchmark,bp,label,first,pair_aw):
    value = prior.build_metrics(book,pair,dates,breadth,benchmark,bp,label,first)
    value["2022_common_D_diagnostic_vs_AW"] = common_excess(pair,pair_aw,dates,20220101,20221231)
    return value


def hash_routes(base,merged,high):
    def digest(rows):
        return prior.trace_digest(rows)
    a = [plan for plan,x in zip(base,high,strict=True) if x]
    b = [plan for plan,x in zip(merged,high,strict=True) if x]
    demand(a==b,"high temperature planned candidate spine differs")
    return dict(high_APEX_plan_sha256=digest(a),high_APEX_FB_plan_sha256=digest(b),
                fixed_rule_at_same_state="EXACT_EQUAL",
                fixed_high_rank="signed AW rank",fixed_nonhigh_rank="signed FT-FIP rank",
                all_APEX_plan_sha256=digest(base),all_APEX_FB_plan_sha256=digest(merged))


def compute(data,workers):
    start = time.monotonic()
    state,entries,candidates,mapping,refs,a93,a94,a95,probes,sealed = data
    can = json.loads((OUT/CANARY).read_bytes())
    demand(can["status"]=="CANARY_PASS" and can["sandbox"]==probes,"actual source canary missing or differs")
    days,breadth = state["dates"],state["breadth"]
    px,facts,acc,read = collect(state,entries,candidates,workers)
    demand(read==a95["qa"]["source"],"bounded source bytes/count/time changed")
    bm = prior.old.prior.benchmark_view(days,acc[10],10)
    bench_hash = prior.old.digest_bench(bm,refs,a93)
    demand(bm==a94["benchmark_H10"]==a95["benchmark_H10"],"signed same-D benchmark differs")
    veto,promoted,_ = CODE.heat_state(px,facts,mapping,len(days))
    frozen,_,_ = CODE.prepared(candidates,px,facts,breadth,veto,promoted)
    base,with_fb,new,high,brake,narrow = routed_plans(candidates,px,facts,breadth,veto,promoted,frozen)
    demand(sum(map(len,new))==a94["candidate_rows_by_arm"][FAILED],
           "ACT094 signed FB inventory did not exactly reproduce")
    route = hash_routes(base,with_fb,high)
    route["raw_signed_fb_rows_exact"] = sum(map(len,new))
    route["per_day_columns"] = ["D","B","high","brake","narrow","APEX_eligible","APEX_FB_eligible","FB_raw","FB_distinct"]
    route["per_day"] = [[d,float(breadth[i]),bool(high[i]),bool(brake[i]),bool(narrow[i]),len(base[i]),
                        len(with_fb[i]),len(new[i]),len(with_fb[i])-len(base[i])] for i,d in enumerate(days)]
    route["route_counts_by_window"] = {}
    for w,first in WINDOWS.items():
        lo=days.index(first)
        route["route_counts_by_window"][w]=dict(high_days=int(high[lo:].sum()),brake_days=int(brake[lo:].sum()),
                                                 narrow_days=int(narrow[lo:].sum()))
    output = {w:{} for w in WINDOWS}
    audits = {}
    proofs = {}
    for bp in LEGACY.COSTS:
        fee = str(bp)
        benchmark = np.asarray(bm["net_by_cost"][fee])
        books = {}
        audit = {}
        for label in BASES:
            b,trace,digest = simulate_fixed(label,bp,days,breadth,frozen,px,facts,mapping,promoted)
            books[label]=b
            audit[label]=dict(**trace,engine_sha256=digest)
        # This signed auxiliary FT book verifies the AW comparator's prior
        # Pearson and historical pre/post-CD5 replay. It is not a tested arm.
        pure_ft,_,_ = simulate_fixed(FT,bp,days,breadth,frozen,px,facts,mapping,promoted)
        ancestors = prior.exact_match(bp,state,px,mapping,frozen,promoted,benchmark,a93,a94,{AW:books[AW],FT:pure_ft})
        proofs[fee] = {AW:dict(ACT093=ancestors[AW]["ACT093"],ACT094=ancestors[AW]["ACT094"]),
                       FT_FIP:{},K5:{}}
        proofs[fee][AW]["ACT094"]["daily_nav_pearson"] = historical_pearson(
            days,bp,a94,pure_ft,books[AW])
        for label,plan in ((APEX,base),(APEX_FB,with_fb)):
            books[label],audit[label] = simulate(label,bp,days,breadth,plan,px,facts,mapping,promoted,high,brake)
        pairs = {label:recorded(b,audit[label],days,benchmark) for label,b in books.items()}
        for label in BASES:
            reference = a95["account_audits"][fee][label]
            unequal = [k for k in sorted(set(audit[label])|set(reference))
                       if k not in audit[label] or k not in reference
                       or canonical_pairing(audit[label][k])!=canonical_pairing(reference[k])]
            demand(not unequal and canonical_pairing(audit[label])==canonical_pairing(reference),
                   f"ACT095 exact serialized cash/daily audit changed {fee} {label} {unequal}")
            proofs[fee][label]["ACT095"] = dict(status="EXACT_EQUAL",daily_rows=len(audit[label]["days"]),
                                                complete_audit_fields=len(reference),
                                                exact_method="canonical compact JSON byte equality, preserving order and values",
                                                cash_ledger_sha256=audit[label]["cash_ledger_sha256"],windows={})
        for w,first in WINDOWS.items():
            row = {}
            for label,b in books.items():
                z=metrics_all(b,pairs[label],days,breadth,benchmark,bp,label,first,pairs[AW])
                if label in BASES:
                    signed=a95["windows"][w][fee][label]
                    demand(z==signed,f"ACT095 signed numerical windows mismatch {fee} {w} {label}")
                    proofs[fee][label]["ACT095"]["windows"][w] = dict(status="EXACT_EQUAL",fields=len(z),
                                                                      metrics=prior.static_numbers(z["fixed_horizon_signed_conventions"]))
                else:
                    pos=days.index(first)
                    z["daily_NAV_return_Pearson"] = {k:pearson(b,books[k],pos) for k in BASES}
                    z.update(route["route_counts_by_window"][w])
                row[label]=z
            row[APEX_FB]["increment_vs_APEX"] = {
                k:row[APEX_FB][k]-row[APEX][k] for k in ("paired_excess","account_CAGR","MaxDD","Calmar","account_total_return")
                if row[APEX_FB][k] is not None and row[APEX][k] is not None
            }
            output[w][fee]=row
        audits[fee]=audit
        print(f"ACT096 {bp}bp complete, 3 signed exact, 2 candidates T+10",flush=True)
    guards = dict(research_only=GUARDS["RESEARCH_ONLY"],zero_fit=(GUARDS["S_FIT"]==GUARDS["B_FIT"]==0),
                  no_production_and_no_orders=not any(GUARDS[k] for k in ("PRODUCTION_ALLOWED","buy_gate_updated","orders_sent")),
                  source_bound=(read["actual_prefix_bytes"]==416898976 and read["symbols"]==4451 and read["latest_record_date"]==LAST),
                  zero_future_and_synthetic=(read["prohibited_2024_plus_bytes"]==read["synthetic_bars"]==0),
                  sandbox_verified=all(probes.values()),
                  legacy_and_3_comparators_exact=all(record["status"]=="EXACT_EQUAL"
                                                     for group in proofs.values() for checks in group.values() for record in checks.values()),
                  no_high_FB_orders=all(group[APEX_FB]["high_new_FB_approvals"]==0 for group in audits.values()),
                  no_non_T10_exit=all(group[arm]["exit_policy"]=="EXIT_1_T10" for group in audits.values() for arm in VARIANTS))
    demand(all(guards.values()),"one or more primary G4 audit inputs failed")
    result = dict(task="ACT-096",status="COMPUTED_SELF_QA_PASS",**GUARDS,
                  inputs=dict(**state["pins"],base_commit=BASE,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                              bindings={name:dict(file_id=DRIVE[name],bytes=size,sha256=digest)
                                        for name,(_,digest,size) in BINDINGS.items()},
                              Dot_V580_file_id=prior.old.prior.DOT_ID,
                              Dot_V580_original_sha256=prior.old.prior.DOT_SHA,
                              Dot_V580_projection_sha256=prior.old.prior.PROJECTION_SHA,
                              ACT084_frozen_signal_tape_sha256=sealed,
                              source_code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))}),
                  methodology=METHOD.read_text(),dates=days,breadth=breadth.tolist(),benchmark_H10=bm,route=route,
                  audit_daily_columns=["close_NAV","nominal_mean_net","paired_all_A_mean","nominal_count"],
                  account_audits=audits,windows=output,qa=dict(source=read,canary_sha256=file_sha(OUT/CANARY),
                    sandbox=probes,profile_sha256=file_sha(OUT/PROFILE),benchmark_sha256=bench_hash,
                    signed_replays=proofs,original_consolidated_dot_BYTES_read=0,
                    provisional_status_bytes_read=0,protected_v1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                    gate_inputs=guards),
                  resources=dict(workers=workers,max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                                 wall_seconds=time.monotonic()-start,runtime=sys.executable))
    recovery_path=OUT/"ACT096_FIRST_ATTEMPT_DIAGNOSTIC.json"
    recovery=json.loads(recovery_path.read_bytes())
    demand(recovery["state"]=="REPRESENTATION_ONLY" and recovery["first_pass_source"]==read
           and recovery["stopped_compute_log_sha256"]==file_sha(OUT/"ACT096_COMPUTE.log"),
           "formal recovery baseline and legal read evidence changed")
    result["qa"]["successful_full_pass_count"]=1
    result["qa"]["stopped_full_pass_count"]=1
    result["qa"]["formal_total_legal_prefix_bytes"]=read["actual_prefix_bytes"]+recovery["first_pass_source"]["actual_prefix_bytes"]
    result["qa"]["formal_total_2024_plus_bytes"]=read["prohibited_2024_plus_bytes"]+recovery["first_pass_source"]["prohibited_2024_plus_bytes"]
    result["qa"]["targeted_retry_receipt"]=recovery
    result["qa"]["targeted_retry_receipt_sha256"]=file_sha(recovery_path)
    BOOKS.write_json(OUT/COMPUTED,result)


def report(result):
    win = result["windows"]
    routes = result["route"]["route_counts_by_window"]
    lines = ["# ACT-096 V4.3-APEX 合成", "",
             "主窗 2019-01-02 至 2023-12-29（1,214 日），PFT 2020-01-17 至 2023-12-29（959 日）。表中费率均按 40/20bp。双行指标先主窗再 PFT。相关系数按 AW / FT-FIP / AW-BRAKE-K5 排列。",
             "",
             "| 基准/候选 | 主窗超额 | PFT 超额 | 去 Top1% 超额 | 日名义 ES05 | MaxDD | CAGR | Calmar | 逐年超额 2019→2023 | 日 NAV Pearson | 高温/刹车日数 | 40bp G1–G4 与判定 |",
             "|---|---:|---:|---|---|---|---|---|---|---|---|---|"]
    for label in (*BASES,*VARIANTS):
        dual = lambda w,key,fmt: "/".join(fmt(win[w][bp][label][key]) for bp in ("40","20"))
        stack = lambda key,fmt=prior.pct: dual("main",key,fmt)+"<br>"+dual("pft",key,fmt)
        signed_pct = lambda x:prior.pct(x,True)
        annual = " · ".join(f"{y} "+"/".join(signed_pct(win["main"][fee][label]["annual"][str(y)]["paired_excess"])
                                          for fee in ("40","20")) for y in range(2019,2024))
        correlated = "·"
        brake = "·"
        decision = "EXACT_EQUAL"
        if label in VARIANTS:
            pieces=[]
            for w in ("main","pft"):
                for fee in ("40","20"):
                    correlations=win[w][fee][label]["daily_NAV_return_Pearson"]
                    pieces.append(f"{w} {fee} "+"/".join(prior.calmar(correlations[k]["value"]) for k in BASES))
            correlated="<br>".join(pieces)
            brake="<br>".join(f"{w} {routes[w]['high_days']}/{routes[w]['brake_days']}" for w in ("main","pft"))
            gates=result["promotion_40bp"][label]
            decision=" / ".join(k+" "+("PASS" if v else "FAIL") for k,v in gates["combined"].items())+"<br>"+gates["status"]
            if gates["status"]=="PASS":
                decision+=" V4.3-APEX-CHAMPION"
        lines.append(f"| {label} | {dual('main','paired_excess',signed_pct)} | {dual('pft','paired_excess',signed_pct)} "
                     f"| {stack('paired_excess_trim_top1',signed_pct)} | {stack('ES05_paired_nominal_daily')} "
                     f"| {stack('MaxDD')} | {stack('account_CAGR')} | {stack('Calmar',prior.calmar)} | {annual} "
                     f"| {correlated} | {brake} | {decision} |")
    lines += [
        "",
        f"合成切点 0.554590，窄区间 [0.554590,0.5546) 的真实日数为主窗 {routes['main']['narrow_days']}、PFT {routes['pft']['narrow_days']}。高温两臂共享计划与竞价前账户审批规则，实际持仓可随非高温入场历史而异。",
        "",
        "均用固定 EXIT_1_T10 名义出口，未达到可执行 D+10 端点的单仅在 NAV 账本逐日重试。全 A D+10 基准与三份既有签名精确相等。2022 硬门使用各自当年与全 A 配对超额和当年 NAV 年化。Calmar 冲击目标单列于 JSON。",
        "",
        "4,451 个已签名日线前缀，每次完整运行读取 416,898,976 B。首次账本因内存元组与 JSON 数组类型差异停止，规范化严比后的复跑通过。两次合法前缀读取合计 833,797,952 B，均截止 2023-12-29，2024+ 行情读取合计 0 B。ACT086 V1 前后指纹一致，S_FIT=B_FIT=0，生产关闭。",
    ]
    return "\n".join(lines)+"\n"


def finish(contract):
    x=json.loads((OUT/COMPUTED).read_bytes())
    after=prior.v1(contract)
    demand(x["qa"]["protected_v1_before"]==after,"ACT086 V1 changed during run")
    x["qa"]["protected_v1_after"]=after
    guard=x["qa"]["gate_inputs"]
    guard["protected_v1_before_after_exact"]=True
    guard["full_dot_and_provisional_status_zero"]=(
        x["qa"]["original_consolidated_dot_BYTES_read"]==x["qa"]["provisional_status_bytes_read"]==0)
    demand(all(guard.values()),"final G4 protected input check failed")
    x["qa"]["candidate_g4_bound_to_final_fingerprints"]=True
    main,pft=x["windows"]["main"]["40"],x["windows"]["pft"]["40"]
    x["promotion_40bp"]={label:promotion(pft[label],main[label],main[AW]["annual"]["2022"],guard)
                         for label in VARIANTS}
    BOOKS.write_json(OUT/(STEM+".json"),x)
    BOOKS.write_new(OUT/(STEM+".md"),report(x))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    p.add_argument("--workers",type=int,default=10)
    args=p.parse_args()
    contract=scope()
    if args.phase=="preflight":
        before=prior.v1(contract)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=before,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.phase=="finalize":
        finish(contract)
    else:
        demand(1<=args.workers<=14,"ACT096 workers exceeded frozen range")
        data=admit(contract)
        if args.phase=="canary":
            canary(data)
        else:
            compute(data,args.workers)


if __name__=="__main__":
    main()
