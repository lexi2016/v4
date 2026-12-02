"""ACT092 signed Part A tactic views and prior-maturity Part B comparisons."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import resource
import time
from zoneinfo import ZoneInfo

import numpy as np

from native import (
    CENSORED, COMPLETE, EVENT, HERE, HORIZON, LEGACY,
    TACTICS, collect, fills, lineage, module_refs,
)
from matrix import FIELDS, PROFILES, SHORT, TEMP, describe, fields, scope, temp
from router import ARMS, DYNAMIC, STATIC_ELITE, STATIC_IND, STATIC_TIE, annual, build_rules, dynamic_book, fixture_tests, planned
from bound_data import ALIGN, DOT_ID, DOT_SHA, FIRST, LAST, bind_sources, dot_l2, file_sha

CONTRACT = "ACT092_EXECUTION_CONTRACT.json"
CONTRACT_SHA = "815fdcbe414be43eacf50527266972869e1cdf4e3f53a7c73a6901eb2bf62622"
METHOD = "ACT092_METHOD_FREEZE_V2.json"
METHOD_SHA = "0772e4baa31a7be8d2977ac566f5620f3bd8ee1a50821863f5cd09ddb8097638"
DISPATCH_SHA = "ab9f7ed11356a6727054ee270cbb961cbe84550db789efb032fa50f4a9ebad8d"
ACT091_ID = "ACT091_V4_2_ELITE_20261202.IhEJDSb1"
ACT091_NAME = "ACT091_V4_2_ELITE_REGIME_ABLATION_20261202.json"
ACT091_SHA = "079a1b7010afc6d307da885ba07353b205a8e2d6ba11a24cedcfe71da50f41dc"
JSON_OUT = "ACT092_TACTIC_REGIME_HABIT_MATRIX_20261202.json"
MD_OUT = "ACT092_TACTIC_REGIME_HABIT_SUMMARY_20261202.md"
GUARDS = dict(RESEARCH_ONLY=True,S_FIT=0,B_FIT=0,PRODUCTION_ALLOWED=False,orders_sent=False,buy_gate_updated=False)
ORIGINAL = lineage.prior.prev.original
CACHED = {
    STATIC_IND:("ACT090","IND-BASE"),
    STATIC_TIE:("ACT090","V4.2-TIE-HABIT"),
    STATIC_ELITE:("ACT091","V4.2-ELITE-REGIME"),
}


def path091(out):
    return out.parent/ACT091_ID/ACT091_NAME


def sandbox(out):
    p = json.dumps(str(path091(out)),ensure_ascii=False)
    new = json.dumps(str(HERE),ensure_ascii=False)
    st_result = json.dumps(str(out/"ST_ASOF_PROJECTION.json"),ensure_ascii=False)
    st_work = json.dumps(str(out/"status_source"),ensure_ascii=False)
    return (lineage.sandbox(out)+f"\n(allow file-read-data (literal {p}) (subpath {new}))"
            +f"\n(deny file-read-data (literal {st_result}) (subpath {st_work}))")


def pinned(out):
    if file_sha(out/METHOD)!=METHOD_SHA or file_sha(out/"DRIVE_DISPATCH.txt")!=DISPATCH_SHA:
        raise ValueError("ACT092 pre-registered contract or Drive dispatch changed")
    if file_sha(out/CONTRACT)!=CONTRACT_SHA:
        raise ValueError("ACT092 amended execution contract changed")
    auth=json.loads((out/CONTRACT).read_bytes())
    contract=json.loads((out/METHOD).read_bytes())
    lineage.act090.require_tactics()
    if not (contract["task"]=="ACT-092" and tuple(contract["a"]["tactics"])==SHORT
            and contract["a"]["temperature_boundaries"]==["0.20","0.3491","0.5546"]
            and contract["b"]["window"]==[ALIGN,LAST] and contract["b"]["slots"]==LEGACY.SLOTS
            and contract["b"]["l2_cap"]==LEGACY.SLOTS_PER_L2 and contract["delivery"]==[JSON_OUT,MD_OUT]
            and auth["method_sha256"]==METHOD_SHA and auth["method_file"]==METHOD
            and auth["historical_ST_projection_sha256"] is None
            and auth["historical_st_filter"] is False and auth["pit_preflight"] is False
            and all(contract["guards"][k]==v for k,v in GUARDS.items() if k!="buy_gate_updated")):
        raise ValueError("ACT092 experiment definition changed")
    p090=lineage.old_path(out)
    p089=lineage.prior.old_path(out)
    dot,go=lineage.prior.prev.resolve(out)
    if file_sha(dot)!=DOT_SHA:
        raise ValueError("static L2 input mismatch")
    refs={}
    for label,p,expected,dirname in (
        ("ACT091",path091(out),ACT091_SHA,"act091_elite_regime"),
        ("ACT090",p090,lineage.ACT090_SHA,"act090_tie_crowding_amplitude"),
        ("ACT089",p089,lineage.prior.OLD_SHA,"act089_positive_ranking"),
        ("ACT088",go,lineage.prior.prev.GO_SHA,"act088_evo_ablation"),
    ):
        if file_sha(p)!=expected:
            raise ValueError(f"sealed prior artifact changed: {label}")
        x=json.loads(p.read_bytes())
        for file,h in x["inputs"]["software_sha256"].items():
            if file_sha(HERE.parent/dirname/file)!=h:
                raise ValueError(f"prior code source changed: {label}/{file}")
        refs[label]=x
    return dot_l2(dot),refs


def canary(out,mapping,state,entries,orders):
    _, px, ref, _, raw, ind, proof = collect(state,entries,orders,mapping,3,examples=True)
    cases=fixture_tests()+lineage.fixture_tests()
    for i,count in enumerate(ref["paired_counts"]):
        direct=[x["close"][i+HORIZON]/x["open"][i+1] for x in px.values() if x["buy"][i+1] and x["sell"][i+HORIZON]]
        if len(direct)!=count or not np.isclose(sum(direct),ref["gross"][i],rtol=1e-15,atol=1e-15):
            raise ValueError("same-date execution proxy differs from direct sample value")
    if (not len(raw) or not len(ind) or "st" in EVENT.names
            or np.any(raw["status"][raw["d"]+HORIZON>=len(state["dates"])]!=CENSORED)):
        raise ValueError("canary independent tactic/status/cutoff checks failed")
    if len({(int(row["d"]),int(row["stock"]),int(row["tactic"])) for row in raw}) != len(raw):
        raise ValueError("tape joins duplicated same-tactic history rows")
    synthetic_px=dict(good=np.ones(22,bool),buy=np.ones(22,bool),sell=np.ones(22,bool),
                      open=np.full(22,10.),close=np.full(22,11.))
    synthetic_px["buy"][2]=False
    synthetic_px["sell"][12]=False
    states,values=fills(np.array([0,1,2,12]),synthetic_px)
    if states.tolist()!=[COMPLETE,2,3,CENSORED] or values[0]!=1.1 or np.any(np.isfinite(values[1:])):
        raise ValueError("outcome maturity, no-entry and no-exit audit categories collapsed")
    cases += ["exact benchmark over four bound native symbols including frozen IND case","no historical ST field or filter",
              "independent frozen tactic membership has no duplicate","execution outcome status taxonomy"]
    cases += integrated_fixture()
    data=dict(status="CANARY_PASS",cases=cases,source=proof,raw_flagged_events=len(raw),frozen_ind_comparison_events=len(ind))
    ORIGINAL.write_json(out/"ACT092_CANARY.json",data)
    print(f"ACT092 CANARY PASS {len(cases)} checks",flush=True)


def integrated_fixture():
    dates=[20190301+i for i in range(25)]+[20200301+i for i in range(25)]
    days=len(dates)
    rows=np.zeros(7,dtype=EVENT)
    rows["d"]=[1,1,2,3,30,30,31]
    rows["tactic"]=[0,0,0,1,0,1,0]
    rows["stock"]=[0,1,0,1,0,1,1]
    rows["ratio"]=[1.0,.98,1.10,1.20,5.,.01,5.]
    rows["shape"]=[.04,.04,.04,.04,.04,.04,.04]
    raw=rows[:3]
    assert len(raw)==3
    bench=np.zeros(days)
    x=fields(raw,days,bench,LEGACY.COSTS[40])
    correct=LEGACY.net_ratio((1.0+.98)/4+1.10/2,LEGACY.COSTS[40])
    if x[:3]!=[3,3,2] or not np.isclose(x[3],correct) or x[5]!=x[3]:
        raise ValueError("nominal events were not averaged within day then across dates")
    codes=("600000.SH","600001.SH")
    level=np.full(days,.15)
    state=temp(level)
    books,trace=build_rules(rows,dates,state,bench)
    chosen=trace["2020"]["cells"]["Q1/COLD"]["selected"]
    if [v["tactic"] for v in chosen]!=["T03","T06"] or any(v["tactic_training"]["last_maturity"]>=20200101 for v in chosen):
        raise ValueError("integrated rulebook did not isolate prior realized tactic cohort")
    routed,audit=planned(rows,codes,dates,state,books)
    if any(routed[:25]) or [r[1] for r in routed[30]]!=[codes[1],codes[0]]:
        raise ValueError("dynamic order plan used pre-start inventory or failed to prioritize locked tactic")
    prices={c:dict(good=np.ones(days,bool),buy=np.ones(days,bool),sell=np.ones(days,bool),
                  one_price_up=np.zeros(days,bool),open=np.full(days,100.),close=np.full(days,106.)) for c in codes}
    q=dynamic_book(40,dates,level,routed,prices,dict.fromkeys(codes,"BANK"))
    if q["attempts"]["BOUGHT"]!=2 or len(q["nominal"][30])!=2 or not np.isclose(q["nominal"][30][0][1],LEGACY.net_ratio(1.06,LEGACY.COSTS[40])):
        raise ValueError("integrated dynamic execution did not preserve fixed rule or actual maturity")
    if q["closed"] and any(b-a!=HORIZON for a,b,v in q["closed"]):
        raise ValueError("integrated nominal horizon drift")
    return ["equal trades within equal dates independent statistic","exact season-temperature historical scoring",
            "no 2019 execution and exact locked dynamic book economics"]


def compare_static(refs,benchmark):
    for k,x in refs.items():
        if x["benchmark"]!=benchmark:
            raise ValueError(f"unchanged executable same-day AllA differs vs {k}")
    code=refs["ACT090"]["arm_daily_columns"]
    if any(x["arm_daily_columns"]!=code for x in refs.values()):
        raise ValueError("cached prior static daily ledger schema differs")
    return code


def part_b(events,codes,days,temp_codes,benchmark,state,prices,mapping,refs):
    keys=compare_static(refs,benchmark)
    rule, trace=build_rules(events,days,temp_codes,np.asarray(benchmark["net_by_cost"]["40"]))
    routed,routed_audit=planned(events,codes,days,temp_codes,rule)
    evaluations={}
    daily={}
    annuals={}
    lineage_receipt={}
    for bp in LEGACY.COSTS:
        fee=str(bp)
        bench=np.array(benchmark["net_by_cost"][fee])
        pft={}
        year={}
        for arm in ARMS:
            if arm==DYNAMIC:
                x=dynamic_book(bp,days,state["breadth"],routed,prices,mapping)
                if not any(x["nominal"]):
                    raise ValueError("exact prior rulebook generated no observable dynamic evaluation")
                daily_rows=list(ORIGINAL.daily_rows(x,days,bench))
                m=LEGACY.summarize(x,days,bench,bp,ALIGN)
                from ranking import trim_excess
                m["top1_daily_excess_trim"]=trim_excess(x,days,bench,ALIGN)
                receipt=dict(ledger=x["shortlist_sha256"],attempts=x["attempts"],rejected=x["rejected"],
                             terminal_positions=x["closing_inventory_count"],delay_trade_sessions=x["delayed_total_sessions"])
            else:
                ref,label=CACHED[arm]
                pinned=refs[ref]["arm_and_fee_audit"][f"{bp}_{label}"]
                pft_expected=refs[ref]["windows"]["pft"][fee][label]
                m=pft_expected
                daily_rows=pinned["account_daily"]
                if [z[0] for z in daily_rows]!=days or m["first"]!=ALIGN or m["last"]!=LAST:
                    raise ValueError("cached static control does not match exact carried PFT")
                if not all(row[keys.index("same_signal_all_A_net")]==(bench[i] if i<len(bench) else None)
                           for i,row in enumerate(daily_rows)):
                    raise ValueError("cached static path has mismatch with exact common benchmark")
                receipt=dict(source=ref,label=label,ledger=pinned["shortlist_sha256"],
                             exact_frozen_metrics_and_1214_daily_path=True)
            lineage_receipt[f"{fee}_{arm}"]=receipt
            pft[arm]=m
            daily[f"{fee}_{arm}"]=daily_rows
            for y in range(2020,2024):
                first=ALIGN if y==2020 else y*10000+101
                last=min(LAST,y*10000+1231)
                year.setdefault(str(y),{})[arm]=annual(daily_rows,keys,days,first,last)
            if arm==DYNAMIC and year["2020"][arm]["prior_positions"]!=0:
                raise ValueError("dynamic router startup contains positions predating the PFT contract")
        evaluations[fee]=pft
        annuals[fee]=year
        print(f"ACT092 completed static parity and actual dynamic execution for {bp} bp",flush=True)
    for y, r in trace.items():
        cutoff=int(y)*10000+101
        for cell in r["cells"].values():
            if cell.get("last_exit") is not None and cell["last_exit"]>=cutoff:
                raise ValueError("future label leak in router lineage")
    return dict(pft=evaluations,annual=annuals,chronology=trace,route_audit=routed_audit,
                daily_columns=keys,account_daily=daily,execution_audit=lineage_receipt)


def render_md(result):
    md=["# ACT-092 · 子战法分解与动态季节温度切换","",
        "采用 40bp 独立子战法名义 T+10 事件窗和 20bp/40bp 十槽账户对比。Part A 前置于全市场高温禁买、黄金矩阵及槽位配置，Part B 动态仅使用信号与结局都在当年之前的严格历史窗。高温只观察，不发送路由新单。",""]
    report=result["part_A"]["panels"]["PRE_R2_PRE_GOLDEN"]
    a=result["part_A"]["scope"]
    md += [f"共独立记录 {a['tactic_events']:,} 条战法命中，其中 {a['completed_event_pairs']:,} 条有完整配对结局。每条同股多战法命中按各自战法独立纳入，不相互抢槽。本轮不读取或过滤历史 ST 状态，不设置 PIT 预检拦截。", ""]
    md += ["## 温度与时间窗口的历史超额领先","",
           "| 视图 | 单元 | 领先战法 | 配对超额 | 样本日 / 笔 |",
           "| --- | --- | --- | ---: | ---: |"]
    for title,groups in (("温度",report["leaders"]["temperatures"]),("季节",report["leaders"]["quarters"]),
                         ("季节×温度",report["leaders"]["quarter_temperature"])):
        for cell,v in groups.items():
            val="— | — | —" if v is None else f"{v['tactic']} | {v['excess_T10']:.4%} | {v['paired_signal_days']} / {v['trades']}"
            md.append(f"| {title} | {cell} | {val} |")
    md += ["","## 战法股性与行业历史适配","",
           "以下股性按各维度中最高已观测配对超额列示。行业需累计至少 30 个独立完成股票日，单战法行业子单元仍可能稀疏，表内显示实际笔数。代表股票与信号日在 JSON 中，均为回顾性例子。","",
           "| 原子战法 | 750日分位 | 振幅 | 大阳线 | 企稳率 | 正超额最高行业 / 笔 | 负净收益最低行业 / 笔 |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    for k in SHORT:
        best=[]
        for f in ("rank","amp","big","support"):
            rows=[(j,lev,report["habits"][f][lev][k]) for j,lev in enumerate(PROFILES[f])
                  if report["habits"][f][lev][k][5] is not None]
            pick=min(rows,key=lambda v:(-v[2][5],v[0]),default=None)
            best.append("—" if pick is None else f"{pick[1]} ({pick[2][5]:.2%}, {pick[2][1]})")
        ranks=report["industry"]["per_tactic_rankings"][k]
        ranked=[(f"{r[0]['industry']} / {r[0]['metrics'][1]}" if r else "—") for r in ranks.values()]
        # JSON renderer sorts keys but the in-memory object preserves deliberate top/bottom columns.
        md.append("| " + " | ".join([k,*best,*ranked]) + " |")
    md += ["","## PFT 对齐窗账户对比","",
           "| 往返 | 对照臂 | T+10 净 | 全 A 超额 | 去 Top1% 超额 | 日 ES05 | CAGR | MaxDD |",
           "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    b=result["part_B"]
    for bp in ("40","20"):
        for k in ARMS:
            m=b["pft"][bp][k]
            row=[m["net_return_T10"],m["excess_vs_all_A_T10"],m["top1_daily_excess_trim"]["trimmed_excess_T10"],
                 m["ES05_daily_T10"],m["account_CAGR"],m["MaxDD"]]
            md.append("| "+" | ".join([bp+"bp",k,*[f"{v:.4%}" for v in row]])+" |")
    d=b["pft"]["40"][DYNAMIC]
    md += ["","### 40bp 动态相对控制臂差值","",
           "| 对照 | 配对超额变化 | CAGR 变化 | MaxDD 变化 |",
           "| --- | ---: | ---: | ---: |"]
    for k in (STATIC_IND,STATIC_TIE,STATIC_ELITE):
        m=b["pft"]["40"][k]
        fields=("excess_vs_all_A_T10","account_CAGR","MaxDD")
        md.append("| "+" | ".join([k,*[f"{d[c]-m[c]:+.4%}" for c in fields]])+" |")
    md += ["","### 逐年 40bp","",
           "| 年度 | 对照臂 | 全 A 超额 | CAGR | MaxDD | 配对日 |",
           "| --- | --- | ---: | ---: | ---: | ---: |"]
    for y,a in b["annual"]["40"].items():
        for k in ARMS:
            m=a[k]
            excess=f"{m['excess_T10']:.4%}" if m["excess_T10"] is not None else "—"
            md.append("| "+" | ".join([y,k,excess,f"{m['CAGR']:.4%}",f"{m['MaxDD']:.4%}",str(m["signal_days"])])+" |")
    g=result["qa"]["source"]
    md += ["","## 口径与限制","",
           "- 市场温度边界按任务正文的 20%、34.91%、55.46%。账户沿用已有 R2 全市场 55.459% 禁止新单阈值。退出名义 D+10，不可执行的账号退出按原规则延后，Part A 固定期限事件记缺失。",
           "- 路由以当前年度之前同一季节和同一温度的已配对净超额排序，取可用的前两种；缺已观测同单元则不新开仓。两档费用用同一个 40bp 规则表。固定分箱及择优的已成熟日期数量可逐年审计，样本可少至一日，先前样本表现不能视为稳健提升。",
           "- 静态臂沿用 ACT090／091 已核验冻结的 1,214 日流水，PFT 起点带仓。动态臂从空仓开始，臂间差值也包含起点状态影响。IND 和 TIE 的无槽位子战法事件池相同，改变名次不改变等权统计。",
           "- 日 ES05 是最差 5% 配对信号日净收益均值。年表按信号 D 分年度归属，账户统计按实际净值所在日归属，窗口内延续已有持仓。行业标签为用户允许的静态回溯画像。",
           f"- 合法日线前缀 {g['symbols']:,} 只、{g['actual_prefix_bytes']:,} B，最后记录 {g['latest_record_date']}，2024–2026 行情 0 B。S_FIT=0、B_FIT=0、RESEARCH_ONLY=true、PRODUCTION_ALLOWED=false、orders_sent=false。"]
    return "\n".join(md)+"\n"


def run(out,mapping,refs,state,entries,candidates,probes,freeze_sha,workers):
    begin=time.monotonic()
    canary_path=out/"ACT092_CANARY.json"
    if json.loads(canary_path.read_bytes())["status"]!="CANARY_PASS":
        raise ValueError("targeted canary was not approved")
    days=state["dates"]
    codes,prices,b,group,raw,ind,receipt=collect(state,entries,candidates,mapping,workers)
    if not len(raw) or not np.any(raw["status"]==COMPLETE):
        raise ValueError("no completed independent tactic observations")
    ids=(raw["stock"].astype(np.int64)*len(days)+raw["d"])*len(SHORT)+raw["tactic"]
    if len(np.unique(ids))!=len(raw):
        raise ValueError("raw tactic stock-signal date keys are not unique")
    ratios=b["gross"]/b["paired_counts"]
    profiles=lineage.prior.prev
    fees={str(bp):LEGACY.net_ratio(ratios,c).tolist() for bp,c in LEGACY.COSTS.items()}
    bm=profiles.benchmark_export(days,b,fees)
    compare_static(refs,bm)
    old=refs["ACT089"]["industry_breadth"]
    valid,above,l2=group
    if (valid.tolist()!=old["whole_A_observed"] or above.tolist()!=old["whole_A_above_MA60"]
            or set(l2)!=set(old["L2_daily"]) or any(den.tolist()!=old["L2_daily"][k]["observed"] or
                                                  num.tolist()!=old["L2_daily"][k]["above_MA60"]
                                                  for k,(den,num) in l2.items())):
        raise ValueError("inherited L2 evidence diverged")
    x=temp(state["breadth"])
    bench40=np.array(fees["40"])
    a=describe(raw,ind,codes,mapping,days,x,bench40,LEGACY.COSTS[40])
    pft=part_b(raw,codes,days,x,bm,state,prices,mapping,refs)
    result=dict(
        task="ACT-092",status="COMPUTED_SELF_QA_PASS",**GUARDS,
        inputs=dict(**state["pins"],method_sha256=METHOD_SHA,dispatch_sha256=DISPATCH_SHA,
                    execution_contract_sha256=file_sha(out/CONTRACT),Dot_V580_file_id=DOT_ID,
                    Dot_V580_sha256=DOT_SHA,ACT084_tape_sha256=freeze_sha,
                    ACT090_sha256=lineage.ACT090_SHA,ACT091_sha256=ACT091_SHA,
                    ACT082_feature_tape_sha256=state["act082_feature_sha256"],
                    software_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))}),
        methodology=dict(
            measurement="Nominal T+10 paired outcomes, equal finite trades inside each D then equal signal dates. One-price and suspended endpoints use the unchanged authorized day-bar proxy.",
            trade_win_rate="fraction of completed trade events with net > 0",
            tail="worst ceil(.05*paired D) nominal equal-date returns",
            industry="Static Dot L2 and signed leader/worst per observed cell; taxonomy minimum by 30 distinct completed D×ticker rows per industry. Sparse cells explicitly marked by n.",
            high_and_R2="A heat cut .554600; legacy account .554590, routing separately bars HIGH. Only existing signal-date eligible six flags before R2 and golden the raw A view.",
            prior_maturity="Per calendar-year first day; both D and its executable D+10 paired benchmark/control endpoints must precede cutoff. AllA common benchmark retrospective paired exact.",
            start_state="Static B controls exact cached frozen paths and carry prior state; dynamic PFT begins without earlier positions.",
            fixed_grid="40bp exact cell paired daily excess. Top two tactics, frozen tactic tie. Per tactic ANY/4 fixed amp bins crossed with ANY or one known habit bin; >=1 matured day, exact ties fewer constraints then prespecified index. No separate 20bp rule fit.",
            dynamic_order="Use the published top-2 tactic order, then each tactic's original ascending D shape and ticker; one ticker/slot across overlapping tactics. No known-future fill flag in selection.",
            historical_status="No historical ST filter or PIT precheck. No provider ST sidecar is opened or joined. Static cached controls keep their historical execution model.",
            fit="S_FIT=0 and B_FIT=0. Prespecified deterministic fixed-grid prior realized cell choice, no continuous fitting, no model training or tuning.",
        ),
        part_A=dict(columns=list(FIELDS),tactics=dict(zip(SHORT,TACTICS,strict=True)),scope=scope(raw),
                    IND_TIE_HABIT_alias="IDENTICAL_INDEPENDENT_EQUAL_WEIGHT_COHORTS; only order differs when slots bind",
                    panels=a),
        part_B=pft,benchmark=bm,
        per_day_environment=dict(D=days,MA60_breadth=state["breadth"].tolist(),temperature=[TEMP[i] for i in x]),
        qa=dict(source=receipt,probes=probes,canary_sha256=file_sha(canary_path),
                exact_AllA_four_ancestors=True,exact_frozen_L2_breadth=True,
                static_control_mode="validated frozen exact reuse: two fee cases, PFT metrics and 1214 daily ledger",
                historical_st_filter=False,historical_st_provider_bytes_read=0,PIT_precheck_gate=False,
                rulebook_cut_before_current_year=True),
        resources=dict(wall_seconds=time.monotonic()-begin,workers=workers,
                       max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    ORIGINAL.write_json(out/JSON_OUT,result)
    ORIGINAL.write_new(out/MD_OUT,render_md(result))
    for k,m in pft["pft"]["40"].items():
        print(k,*(f"{m[metric]:.6%}" for metric in ("net_return_T10","excess_vs_all_A_T10","account_CAGR","MaxDD")),flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--workers",type=int,default=10)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--profile",action="store_true")
    mode.add_argument("--canary",action="store_true")
    args=p.parse_args()
    out=args.out.resolve()
    if args.profile:
        print(sandbox(out))
        return
    if not 1<=args.workers<=14:
        raise ValueError("unapproved worker concurrency")
    mapping,refs=pinned(out)
    state,entries,orders,_,probes,freeze=bind_sources(out/"_binding")
    inp,_=module_refs()
    probes["provisional_ST_sidecar_denied"]=inp.sandbox_check("file-read-data",out/"status_source")==1
    if not probes["provisional_ST_sidecar_denied"]:
        raise ValueError("disavowed metadata source is still readable")
    if args.canary:
        canary(out,mapping,state,entries,orders)
    else:
        run(out,mapping,refs,state,entries,orders,probes,freeze,args.workers)


if __name__=="__main__":
    main()
