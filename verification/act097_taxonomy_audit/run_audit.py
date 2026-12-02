#!/usr/bin/env python3
"""ACT097 13-family taxonomy on 4,451 byte-pinned native prefixes."""
import argparse
from collections import Counter
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act096_apex"))
import run_apex as prior
from bound_data import LAST, file_sha
from checks097 import fixtures
from cohort097 import CHAR, TACTICS, FAMILIES, FIELDS, FLAGS, HORIZONS, YEARS, assign_temperature, collect, flatten, hot_paths, l2_paths
from maps097 import maps, structure

OUT=HERE.parents[2]/"output"
STEM="ACT097_TACTIC_TAXONOMY_AUDIT_20261202"
DISPATCH=OUT/"ACT097_DRIVE_DISPATCH.txt"
DISPATCH_SHA="8d69237e191d5134ca85fdf2e8ff02a88e6d880c6b54d7d8f631db7a1a02c9df"
METHOD=HERE/"ACT097_METHOD_FREEZE.md"
METHOD_SHA="b1c0cbd709ade3e438e90cb501e7f4c230963878436f7e792bdc56a64fdd6459"
BASE="13ac1ee7a2100e5dce140a54bec8d547c95b2ce9"
A96="ACT096_V43_APEX_20261202.json"
ARCHIVE96=Path("/Users/lexi/Desktop/待删除文件夹/ACT096_V43_APEX_20261202/output")
BINDINGS={name:v for name,v in prior.BINDINGS.items() if name!=prior.A95_MD}
BINDINGS[A96]=(ARCHIVE96,"2ffede648b004ae187a54db5a0ca58d5046a5141d8741c1bb72348a251e8e2ae",2435053)
DRIVE={**prior.DRIVE,A96:"1sGknoVuouOjtzb2ruLP1eiaLC63q9Fa6"}
PROFILE,SETUP,CANARY,INTERIM="ACT097_SCOPE.sb","ACT097_PREFLIGHT.json","ACT097_CANARY.json","ACT097_COMPUTED.json"
GUARDS={**prior.GUARDS,"AUDIT_ONLY":True}
CODE=prior.CODE
BOOKS=prior.BOOKS


def sandbox():
    quote=lambda p:json.dumps(str(p),ensure_ascii=False)
    policy=prior.prior.old.prior.sandbox(OUT)
    source=(HERE,HERE.parent/"act094_four_arms",HERE.parent/"act095_rsi_v43",HERE.parent/"act096_apex")
    allow=[f"(subpath {quote(d)})" for d in source]
    allow.extend(f"(literal {quote(p/n)})" for n,(p,_,_) in BINDINGS.items())
    return policy+"\n(allow file-read-data "+" ".join(allow)+")\n"


def scope():
    locked=CODE.shadow(prior.prior.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                        METHOD=METHOD,METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS)
    if GUARDS!=dict(**prior.GUARDS,AUDIT_ONLY=True):
        raise ValueError("audit-only zero-FIT guard changed")
    return locked()


def want(condition,message):
    if not condition:
        raise ValueError(message)


def admit(contract):
    bind=CODE.shadow(prior.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox,HERE=HERE)
    state,entries,candidates,mapping,refs,a93,a94,a95,probes,sealed=bind(contract)
    a96=json.loads((OUT/A96).read_bytes())
    want({k:a96[k] for k in prior.GUARDS}==prior.GUARDS
         and a96["inputs"]["ACT084_frozen_signal_tape_sha256"]==sealed
         and a96["inputs"]["Dot_V580_projection_sha256"]==prior.prior.old.prior.PROJECTION_SHA
         and a96["qa"]["source"]==a93["qa"]["source"] and a96["qa"]["formal_total_2024_plus_bytes"]==0
         and a96["qa"]["provisional_status_bytes_read"]==0
         and a96["qa"]["original_consolidated_dot_BYTES_read"]==0,
         "ACT096 signed source, guard, or anchor mismatch")
    for name,expected in a96["inputs"]["source_code_sha256"].items():
        want(file_sha(HERE.parent/"act096_apex"/name)==expected,"ACT096 source pin changed: "+name)
    source,_=CODE.act092.module_refs()
    probes["taxonomy_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    want(all(probes.values()) and len(state["dates"])==1214 and state["dates"][-1]==LAST,
         "ACT097 physical sandbox or formal calendar has drifted")
    return state,entries,candidates,mapping,refs,(a93,a94,a95,a96),probes,sealed


def sample(data):
    state,entries,candidates,_,_,anchors,probes,_=data
    checks=fixtures()
    px,facts,book,r=collect(state,entries,candidates,3,examples=True)
    for h in HORIZONS:
        for d,n in enumerate(book[h]["paired_counts"]):
            values=[q["close"][d+h]/q["open"][d+1] for q in px.values() if q["buy"][d+1] and q["sell"][d+h]]
            want(n==len(values) and np.isclose(sum(values),book[h]["gross"][d],rtol=1e-15,atol=1e-15),
                 "bounded real subset independent H benchmark mismatch")
    checks.append("4 real frozen prefixes, direct H2/5/10/20 benchmark arithmetic")
    want(r["symbols"]==4 and r["prohibited_2024_plus_bytes"]==0 and r["latest_record_date"]<=LAST
         and r["synthetic_bars"]==0 and any(np.any(m["bits"]) for m in facts.values()),
         "real prefix evidence is not observed or escaped bounds")
    actual=anchors[-1]["benchmark_H10"]
    want(actual==anchors[-2]["benchmark_H10"]==anchors[-3]["benchmark_H10"]==anchors[0]["benchmark_by_horizon"]["10"],
         "four signed baseline H10 objects differ")
    checks.append("four signed H10 benchmark objects identical, both fees and all observation counts")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",checks=checks,source=r,sandbox=probes))
    print(f"ACT097 CANARY_PASS checks={len(checks)}",flush=True)


def verify_completeness(classification,falsification):
    overlap=classification["class_overlap"]
    temp=classification["temperature_by_class"]
    rhythm=classification["horizon_by_class"]
    known=set(TACTICS)
    full=set(overlap)==set(temp)==set(rhythm)==known
    for t in TACTICS:
        full=(full and set(overlap[t])==known
              and set(temp[t])=={f"R{i}" for i in range(1,6)}
              and all(set(rhythm[t][fee])=={str(h) for h in HORIZONS} for fee in ("40","20")))
    stability=set(falsification["families"])==set(FAMILIES)
    all_years={str(y) for y in YEARS}
    for x in falsification["families"].values():
        stability=(stability and set(x["structure"])==set(FIELDS) and set(x["failure"])==set(FLAGS)
                   and all(set(j["by_year"])==all_years for j in x["structure"].values())
                   and all(set(j["by_year"])==all_years and all("Recall" in z and "False_Alarm" in z
                                                                 for z in j["by_year"].values())
                           for j in x["failure"].values()))
    if not full or not stability:
        raise ValueError("ACT097 one or more requested matrix or falsifiability rows are absent")
    return dict(G2_three_complete_maps=full,G3_all_family_structure_and_failure_years=stability)


def compute(data,workers):
    start=time.monotonic()
    state,entries,candidates,mapping,refs,anchors,probes,sealed=data
    a93,a94,_,a96=anchors
    canary=json.loads((OUT/CANARY).read_bytes())
    want(canary["status"]=="CANARY_PASS" and canary["sandbox"]==probes,"actual bounded canary required")
    dates=np.asarray(state["dates"])
    b=state["breadth"]
    regime,b5=assign_temperature(b)
    px,facts,acc,read=collect(state,entries,candidates,workers)
    want(read==a96["qa"]["source"],"actual native read budget or date differs from ACT096")
    benchmark={str(h):prior.prior.old.prior.benchmark_view(dates.tolist(),acc[h],h) for h in HORIZONS}
    exact=prior.prior.old.digest_bench(benchmark["10"],refs,a93)
    want(benchmark["10"]==a96["benchmark_H10"],"full signed ACT096 H10 differing date/cost/count")
    hot=hot_paths(facts,px,mapping,b)
    raw_t10=sum(int(((f["bits"]&CHAR[10])!=0).sum()) for f in facts.values())
    raw_fb=sum(int(((f["bits"]&CHAR[12])!=0).sum()) for f in facts.values())
    want(hot==a93["signal_evidence"]["ALL_high_candidate_rows"]
         and raw_t10==a93["signal_evidence"]["T10_raw_opportunities"]
         and raw_fb==a94["candidate_rows_by_arm"]["V43_FAILED_BREAKDOWN_RECLAIM"]==218,
         "signed T10/HOT/FB raw triggers changed")
    breadth=l2_paths(facts,mapping,len(dates))
    ev=flatten(px,facts,breadth,mapping,b)
    print(f"ACT097 prepared frozen classes=13 exact bounded native batch, distinct D/symbol={len(ev['d'])}",flush=True)
    classification=maps(ev,benchmark,dates,regime)
    falsification=structure(ev,benchmark["10"],dates,regime)
    complete=verify_completeness(classification,falsification)
    counter=Counter(int(v) for v in regime)
    want(sum(counter.values())==1214 and set(counter)=={1,2,3,4,5},"five-way temperature partition incomplete")
    by_date=[[int(d),float(b[i]),int(regime[i]),float(b5[i]) if np.isfinite(b5[i]) else None]
             for i,d in enumerate(dates)]
    counts_by_year={str(y):{f"R{i}":int(((dates//10000==y)&(regime==i)).sum()) for i in range(1,6)} for y in YEARS}
    known_l2_universe=sum(c in mapping for c in facts)
    result=dict(task="ACT-097",status="COMPUTED_SELF_QA_PASS",**GUARDS,
                methodology=METHOD.read_text(),windows=dict(main=[int(dates[0]),int(dates[-1])],days=1214),
                inputs=dict(base_commit=BASE,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                            bound_source_pins=state["pins"],
                            upstream={n:dict(file_id=DRIVE[n],sha256=h,bytes=sz) for n,(_,h,sz) in BINDINGS.items()},
                            static_l2_map_sha256=prior.prior.old.prior.PROJECTION_SHA,
                            static_l2_map_file_id=prior.prior.old.prior.DOT_ID,
                            original_dot_metadata_sha256=prior.prior.old.prior.DOT_SHA,
                            ACT084_frozen_signal_tape_sha256=sealed,
                            code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))}),
                qa=dict(source=read,benchmark_H10_SHA256=exact,benchmark_H10_vs_ACT096="EXACT_EQUAL",
                        actual_sandbox_probes=probes,profile_sha256=file_sha(OUT/PROFILE),canary_sha256=file_sha(OUT/CANARY),
                        original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0,PIT_CERTIFIED=False,
                        protected_v1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                        gates=complete),
                trigger_source_counts=dict(signed_T10_raw=raw_t10,signed_HOT_STAGNANT_raw=hot,signed_FB_raw=raw_fb,
                                           unique_D_symbol_rows=len(ev["d"]),one_price_D_both_directions_rows=int(ev["one_d"].sum())),
                temperature=dict(columns=["D","MA60_market_breadth","regime","delta_B5"],
                                 daily=by_date,days={f"R{i}":counter[i] for i in range(1,6)},
                                 days_by_year=counts_by_year,
                                 first_five_nonhigh=True,first_five_preceding_breadth_imputed=False),
                industry_breadth_denominator=dict(known_static_L2_stock_count=known_l2_universe,
                    unknown_static_L2_stock_count=len(facts)-known_l2_universe,
                    static_group_count=len(breadth),daily_columns=["market_session_index","n_MA60_valid","n_C_above_MA60"],
                    daily_group_members={g:[[int(i),int(k[i]),int(a[i])] for i in np.flatnonzero(k)] for g,(k,a) in breadth.items()}),
                all_A_benchmarks=benchmark,class_order=TACTICS,class_maps=classification,
                falsification=falsification,
                resources=dict(max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                               runtime=sys.executable,wall_seconds=time.monotonic()-start,workers=workers))
    BOOKS.write_json(OUT/INTERIM,result)
    print("ACT097 G2+G3 structural audit complete",flush=True)


def fmt(x,digits=1,multiplier=100.):
    return "·" if x is None else f"{x*multiplier:.{digits}f}"


def report(x):
    m=x["class_maps"]
    order=x["class_order"]
    labels={k:k if k not in ("HOT_STAGNANT","FAILED_BREAKDOWN") else "HOT" if k=="HOT_STAGNANT" else "FB"
            for k in order}
    summary=m["summary"]
    head=["# ACT-097 分类体检", "",
          "2019–2023，1,214 日，40bp 主测，20bp、完整数值与逐年分母见 JSON。HOT=HOT_STAGNANT，FB=FAILED_BREAKDOWN。",
          "",
          "## 类间 Jaccard（%）",
          "M=重合，O=原式正交，MO=同时成立。主表为因果触发集合，实际 T10 可配对集合、双向包含率及日超额 Pearson 见 JSON。",
          "",
          "| 类 | "+" | ".join(labels[k] for k in order)+" |",
          "|---|"+"---:|"*len(order)]
    for a in order:
        sequence=[]
        for b in order:
            q=m["class_overlap"][a][b]
            tag=q["trigger_classification"]
            tail="" if a==b else ("M" if tag["merge"] else "")+("O" if tag["orthogonal"] else "")
            sequence.append(fmt(q["triggers"]["Jaccard"])+tail)
        head.append("| "+labels[a]+" | "+" | ".join(sequence)+" |")
    best=summary["highest_nonself_trigger_Jaccard"]
    temp=x["temperature"]["days"]
    head+=["",
           f"最高非自身重合 {best['classes'][0]}–{best['classes'][1]}，{fmt(best['Jaccard'],2)}%，{best['intersection']}/{best['union']}。",
           "",
           "## 温度 × 战法（灯 / 配对超额% / 笔数）",
           "G 绿，R 红，Y 黄，L 样本<30。红优先。R1 极寒、R2 低温、R3 中温、R4 高温扩张、R5 高温退潮。",
           f"各档日数 R1–R5 为 {'/'.join(str(temp[f'R{i}']) for i in range(1,6))}。绿格 {summary['traffic_light_counts_40bp'].get('GREEN',0)}，红绿相撞 {summary['red_green_collisions']}。",
           "", "| 类 | R1 | R2 | R3 | R4 | R5 |","|---|---:|---:|---:|---:|---:|"]
    for a in order:
        cols=[]
        for cell in (m["temperature_by_class"][a][f"R{i}"] for i in range(1,6)):
            z=cell["40"]
            cols.append(f"{cell['light']['tag'][0]}/{fmt(z['paired_excess'],2)}/{z['paired_trades']}")
        head.append("| "+labels[a]+" | "+" | ".join(cols)+" |")
    head+=["","## 持有节奏（配对超额% / 单笔超额 IR）",
           "SP 短线脉冲，SW 标准波段，TR 趋势发酵，U 无法归类。",
           "",
           "| 类 | T+2 | T+5 | T+10 | T+20 | 节奏 |", "|---|---:|---:|---:|---:|---|"]
    alias={"SHORT_PULSE":"SP","SWING_T10":"SW","TREND_T20":"TR","UNRESOLVED":"U"}
    for a in order:
        z=m["horizon_by_class"][a]
        cells=[f"{fmt(z['40'][str(h)]['paired_excess'],2)}/{fmt(z['40'][str(h)]['trade_excess_IR'],3,1.)}"
               for h in HORIZONS]
        head.append("| "+labels[a]+" | "+" | ".join(cells)+" | "+alias[z["rhythm_40bp"]["label"]]+" |")
    head+=["","## 早期失效判据",
           "TURN=非高温初翻多/低吸并集；LOW/W/Y=跌破信号日低/白线/黄线；VOL=放量大阴。分母为可判定大亏或牛股，逐年同向为与全期 Recall−FAR 符号相同。低样本与未观察保留。",
           "",
           "| 族 | 旗 | 捕捉% (分母) | 误杀% (分母) | LR | 旗后余程% | 同向/5 |",
           "|---|---|---:|---:|---:|---:|---:|"]
    for name,val in x["falsification"]["families"].items():
        family=labels[name] if name in labels else "TURN"
        for fidx,flag in enumerate(FLAGS):
            z=val["failure"][flag]
            lr="∞" if z["LR_status"]=="UNBOUNDED" else fmt(z["LR"],2,1.)
            head.append(f"| {family} | {('LOW','W','Y','VOL')[fidx]} | {fmt(z['Recall'])} ({z['failures_observed']}) "
                        f"| {fmt(z['False_Alarm'])} ({z['bulls_observed']}) | {lr} "
                        f"| {fmt(z['mean_remaining_net_after_first_flag'],2)} | {z['same_direction_years']}/5 |")
    w=x["falsification"]["strongest"]
    head+=["",
           f"本窗捕捉率−误杀率最大为 {w['family']} / {w['flag']}，{fmt(w['Recall'],2)}% vs {fmt(w['False_Alarm'],2)}%。"
           "三族 8 项结构特征的均值、中位数、SMD 与逐年方向均见 JSON。",
           "",
           "G1–G3 PASS。4,451 前缀读取 416,898,976 B，2024+ 为 0 B，ACT096 全 A T+10 完全复现。ACT086 V1 三件套未改，AUDIT_ONLY，FIT=0。"]
    return "\n".join(head)+"\n"


def finish(contract):
    x=json.loads((OUT/INTERIM).read_bytes())
    before=x["qa"]["protected_v1_before"]
    after=prior.prior.v1(contract)
    safe=after==before and x["qa"]["source"]["prohibited_2024_plus_bytes"]==0 and x["qa"]["source"]["synthetic_bars"]==0
    safe=(safe and x["qa"]["original_consolidated_dot_BYTES_read"]==0
          and x["qa"]["provisional_status_bytes_read"]==0 and x["qa"]["benchmark_H10_vs_ACT096"]=="EXACT_EQUAL"
          and all(x["qa"]["actual_sandbox_probes"].values())
          and {k:x[k] for k in GUARDS}==GUARDS)
    want(safe,"G1 isolation/source/hash gate failed")
    x["qa"]["protected_v1_after"]=after
    x["qa"]["gates"]["G1_zero_fit_exact_benchmark_and_isolation"]=safe
    body=report(x)
    want(len(body.encode("utf-8"))<=8000,"ACT097 markdown exceeds mandatory 8,000 UTF-8 bytes")
    BOOKS.write_json(OUT/(STEM+".json"),x)
    BOOKS.write_new(OUT/(STEM+".md"),body)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    p.add_argument("--workers",type=int,default=10)
    args=p.parse_args()
    c=scope()
    if args.phase=="preflight":
        first=prior.prior.v1(c)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=first,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.phase=="finalize":
        finish(c)
    else:
        want(1<=args.workers<=14,"ACT097 workers exceed native budget")
        data=admit(c)
        if args.phase=="canary":
            sample(data)
        else:
            compute(data,args.workers)


if __name__=="__main__":
    main()
