"""ACT093 output-only ablation with one sealed-price read and dual horizon books."""
import argparse
from collections import Counter
from datetime import date,timedelta
from math import fsum
from pathlib import Path
import json
import resource
import time

import numpy as np

from native_evo import HERE,HORIZONS,LAST,LEGACY,act092,collect
from rules_evo import ALL,ARMS,ELITE,FIRST as FIRST_ARM,HIGH,T10_MASK,fixture_tests,heat_state,prepared,run_one,shadow
import run_matrix as prior
from bound_data import ALIGN,DOT_ID,DOT_SHA,FIRST,bind_sources,file_sha

CONTRACT="ACT093_EXECUTION_CONTRACT.json"
CONTRACT_SHA="442a9cdcb3fa3cd7a97ff3173951e8d12fb3c60e0d737b8ea65f74f140a8617b"
PROJECTION="ACT093_DOT_STATIC_L2.json"
PROJECTION_SHA="02c848f76fb61216eb74acf6ca3ba1d00a26c7e38c3671cf1953a3bd500ddf0d"
ROOT_OUT=HERE.parents[2]/"output"
ART=Path("/Users/lexi/Desktop/学习/v4_app/artifacts")
PHANTOM=ART/"_act093_logical_read_anchor_DO_NOT_CREATE"
P092=ART/"ACT092_V4_2_TACTIC_MATRIX_20261202.lgqBFJnx"/"ACT092_TACTIC_REGIME_HABIT_MATRIX_20261202.json"
P092_SHA="69df2303f7caf3734b53a2bf55268e7716758c6d444f399a61786ad0df9852fa"
JSON_OUT="ACT093_EVO_20261202.json"
MD_OUT="ACT093_EVO_20261202.md"
TIE091="V4.2-ELITE-REGIME"
GUARDS=dict(RESEARCH_ONLY=True,S_FIT=0,B_FIT=0,PRODUCTION_ALLOWED=False,buy_gate_updated=False,orders_sent=False)


def output_only(out):
    if out.resolve()!=ROOT_OUT.resolve() or PHANTOM.exists():
        raise ValueError("ACT093 output root changed or logical source pathname unexpectedly exists")


def sandbox(out):
    # Ancestor locators are lexical; PHANTOM is never created. The only write
    # allowlist is the designated sibling output path.
    policy=prior.sandbox(PHANTOM).replace(str(PHANTOM),str(out))
    if policy.count("(allow file-write*")!=1:
        raise ValueError("legacy sandbox has unexpectedly broadened output scope")
    raw=prior.lineage.prior.prev.resolve(PHANTOM)[0]
    detail=lambda p:json.dumps(str(p),ensure_ascii=False)
    return (policy+f"\n(allow file-read-data (subpath {detail(HERE)}) (literal {detail(P092)}))"
            f"\n(deny file-read-data (literal {detail(raw)}))")


def load_pins(out):
    path=out/CONTRACT
    if file_sha(path)!=CONTRACT_SHA:
        raise ValueError("ACT093 prespecified experiment contract changed")
    c=json.loads(path.read_bytes())
    if not (c["task"]=="ACT-093-EVO" and c["anchor_ACT091"]["json_sha256"]==prior.ACT091_SHA
            and {k:c["guards"][k] for k in GUARDS}==GUARDS
            and c["guards"]["historical_st_filter"] is False and c["guards"]["pit_preflight"] is False
            and c["guards"]["max_market_date"]==LAST and tuple(c["arms"])==ARMS
            and tuple(c["execution"]["horizons"])==HORIZONS and c["delivery"]==[JSON_OUT,MD_OUT]
            and c["windows"]==dict(main=[FIRST,LAST],pft=[ALIGN,LAST])
            and c["sources"]["dot_static_projection_sha256"]==DOT_SHA
            and c["sources"]["native_codes"]==4451 and c["sources"]["native_prefix_bytes"]==416898976):
        raise ValueError("ancestral scope or existing rule pins changed")
    dot=out/PROJECTION
    if file_sha(dot)!=PROJECTION_SHA:
        raise ValueError("permitted symbol and static L2 projection changed")
    keys=json.loads(dot.read_bytes())
    if (set(keys)!={"map","schema","source_file_id","source_sha256"}
            or keys["source_file_id"]!=DOT_ID or keys["source_sha256"]!=DOT_SHA
            or keys["schema"]!="DOT_STATIC_SYMBOL_L2_ONLY" or len(keys["map"])!=5579
            or any(not isinstance(v,str) or not v for v in keys["map"].values())):
        raise ValueError("static Dot projection includes an out-of-scope field")

    raw,p088=prior.lineage.prior.prev.resolve(PHANTOM)
    anchors=(
        ("ACT092",P092,P092_SHA,"act092_tactic_matrix"),
        ("ACT091",prior.path091(PHANTOM),prior.ACT091_SHA,"act091_elite_regime"),
        ("ACT090",prior.lineage.old_path(PHANTOM),prior.lineage.ACT090_SHA,"act090_tie_crowding_amplitude"),
        ("ACT089",prior.lineage.prior.old_path(PHANTOM),prior.lineage.prior.OLD_SHA,"act089_positive_ranking"),
        ("ACT088",p088,prior.lineage.prior.prev.GO_SHA,"act088_evo_ablation"),
    )
    reports={}
    for label,p,expect,directory in anchors:
        if file_sha(p)!=expect:
            raise ValueError(f"original receipt SHA drift: {label}")
        ref=json.loads(p.read_bytes())
        for name,expected in ref["inputs"]["software_sha256"].items():
            if file_sha(HERE.parent/directory/name)!=expected:
                raise ValueError(f"ancestor source changed: {label}/{name}")
        reports[label]=ref
    return c,keys["map"],reports,raw


def benchmark_view(days,report,h):
    net={str(bp):LEGACY.net_ratio(report["gross"]/report["paired_counts"],rate).tolist()
         for bp,rate in LEGACY.COSTS.items()}
    return shadow(prior.lineage.prior.prev.benchmark_export,HORIZON=h)(days,report,net)


def high_slice(days,breadth,result,benchmark,first):
    xs=[]
    high_seen=0
    for i,day in enumerate(days):
        if day<first or not np.isfinite(breadth[i]) or breadth[i]<HIGH:
            continue
        high_seen+=1
        rows=result["nominal"][i]
        if rows:
            if i>=len(benchmark) or not np.isfinite(benchmark[i]):
                raise ValueError("missing high-only common-day AllA observation")
            xs.append((day,fsum(v for _,v in rows)/len(rows),float(benchmark[i]),len(rows)))
    c=len(xs)
    if not c:
        return dict(temperature="ACT093_D_MA60_at_least_55.46%",high_dates_in_window=high_seen,
                    paired_signal_days=0,nominal_trades=0,net_T=None,AllA_T=None,excess_T=None,
                    matched_D=[],status="N_A_NO_PAIRED_HIGH_DATES")
    a=fsum(m[1] for m in xs)/c
    b=fsum(m[2] for m in xs)/c
    return dict(temperature="ACT093_D_MA60_at_least_55.46%",high_dates_in_window=high_seen,
                paired_signal_days=c,nominal_trades=sum(m[3] for m in xs),net_T=a,AllA_T=b,
                excess_T=fsum(m[1]-m[2] for m in xs)/c,matched_D=[m[0] for m in xs],status="OBSERVED")


def canary(out,state,entries,candidates,mapping,probes):
    prices,facts,book,receipt=collect(state,entries,candidates,3,examples=True)
    cases=fixture_tests()+prior.fixture_tests()
    days=state["dates"]
    for h,report in book.items():
        for d,count in enumerate(report["paired_counts"]):
            made=[q["close"][d+h]/q["open"][d+1] for q in prices.values() if q["buy"][d+1] and q["sell"][d+h]]
            if len(made)!=count or not np.isclose(sum(made),report["gross"][d],rtol=1e-15,atol=1e-15):
                raise ValueError("dual horizon benchmark differs vs direct admitted endpoint canary")
        if len(report["gross"])!=len(days)-h:
            raise ValueError("dual horizon canary dates do not match bound cash windows")
    tested=0
    for c,q in prices.items():
        r=facts[c]["stock_R20"][20:]
        ok=(q["good"][20:]&q["good"][:-20])
        if not np.array_equal(np.isfinite(r),ok):
            raise ValueError("causal section used a nonmarket or missing D-20 observation")
        verify=q["close"][20:][ok]/q["close"][:-20][ok]-1.
        if not np.array_equal(r[ok],verify):
            raise ValueError("aligned 20-session close returns changed")
        tested+=int(ok.sum())
    if not tested:
        raise ValueError("canary has no observed D-20 endpoints")
    _,_,hot = heat_state(prices,facts,mapping,len(days))
    cases += ["both horizon benchmarks checked on four real admitted symbols",
              "aligned exactly 20 market sessions on observed symbol endpoints"]
    cases += json_render_canary(hot,receipt)
    rec=dict(status="CANARY_PASS",cases=cases,source=receipt,sandbox=probes)
    prior.ORIGINAL.write_json(out/"ACT093_CANARY.json",rec)
    print(f"ACT093 CANARY PASS {len(rec['cases'])} checks",flush=True)


def json_render_canary(hot,receipt):
    from ranking import trim_excess
    days=[int((a+timedelta(days=k)).strftime("%Y%m%d")) for a in (date(2019,1,2),date(2020,1,17)) for k in range(50)]
    m=len(days)
    code="600000.SH"
    board={code:"BANK"}
    facts={code:dict(good=np.ones(m,bool),buy=np.ones(m,bool),sell=np.ones(m,bool),one_price_up=np.zeros(m,bool),
                     open=np.full(m,100.),close=np.full(m,103.),amplitude=np.full(m,.03),
                     mature60=np.zeros(m),big_yang20=np.zeros(m),stabilized60=np.zeros(m))}
    breadth=np.full(m,.4)
    preferred=[set() for _ in days]
    rec=dict(windows={"main":{},"pft":{}},hot_L2=hot,qa=dict(source=receipt),ledger={},
             signal_evidence=dict(T10_raw_opportunities=2,ALL_high_candidate_rows=0))
    for bp in LEGACY.COSTS:
        for view in rec["windows"].values():
            view[str(bp)]={}
        for h in HORIZONS:
            for view in rec["windows"].values():
                view[str(bp)][str(h)]={}
            bench=np.zeros(m-h)
            for a in ARMS:
                pool=[[] for _ in days]
                for i in (0,50):
                    pool[i]=[(i,code,T10_MASK if a in (FIRST_ARM,ALL) else 1,.05)]
                book,fills,_=run_one(a,h,bp,days,breadth,pool,facts,board,preferred)
                rec["ledger"][f"{bp}_H{h}_{a}"]=dict(account_daily=list(prior.ORIGINAL.daily_rows(book,days,bench)),
                                                      actual_fills=fills)
                for w,beg in (("main",FIRST),("pft",ALIGN)):
                    q=shadow(LEGACY.summarize,HORIZON=h)(book,days,bench,bp,beg)
                    q["top1_daily_excess_trim"]=trim_excess(book,days,bench,beg)
                    if h==30:
                        q={k.replace("_T10","_T30"):v for k,v in q.items()}
                        tr=q["top1_daily_excess_trim"]
                        tr["trimmed_excess_T30"]=tr.pop("trimmed_excess_T10")
                    q["high_slice"]=high_slice(days,breadth,book,bench,beg)
                    rec["windows"][w][str(bp)][str(h)][a]=q
    # PFT has just one paired day here. The top 1% trim consumes that day.
    if rec["windows"]["pft"]["40"]["30"][ELITE]["top1_daily_excess_trim"]["trimmed_excess_T30"] is not None:
        raise ValueError("fixture expected an empty trimmed PFT cell")
    encoded=json.dumps(rec,ensure_ascii=False,sort_keys=True,allow_nan=False)
    md=render(rec)
    if '"excess_T": null' not in encoded or md.count("N/A / 0")!=32:
        raise ValueError("explicit null high-slice or Markdown formatter fixture failed")
    return ["full dual-horizon four-arm strict JSON specimen and N/A high Markdown"]


def summarize(state,cohorts,prices,mapping,promoted,books,old):
    from ranking import trim_excess
    days=state["dates"]
    breadth=state["breadth"]
    evaluations={"main":{},"pft":{}}
    ledgers={}
    parity=[]
    hash_engine={}
    for fee in LEGACY.COSTS:
        bps=str(fee)
        for label in evaluations:
            evaluations[label][bps]={}
        for h in HORIZONS:
            bm=np.array(books[str(h)]["net_by_cost"][bps])
            sample=shadow(LEGACY.summarize,HORIZON=h)
            for label in evaluations:
                evaluations[label][bps][str(h)]={}
            for arm in ARMS:
                x,details,k=run_one(arm,h,fee,days,breadth,cohorts[arm],prices,mapping,promoted)
                hash_engine[f"H{h}"]=k
                rows=list(prior.ORIGINAL.daily_rows(x,days,bm))
                tape=dict(account_daily=rows,attempts=x["attempts"],rejected=x["rejected"],
                          cash_identity_error_cny=x["largest_cash_identity_error"],
                          terminal_positions=x["closing_inventory_count"],trade_delay_sessions=x["delayed_total_sessions"],
                          shortlist_sha256=x["shortlist_sha256"])
                if arm==ELITE and h==10:
                    if tape!=old["arm_and_fee_audit"][f"{fee}_{TIE091}"]:
                        raise ValueError("ELITE H10 cached 1214-day account and shortlist diverged")
                ledgers[f"{fee}_H{h}_{arm}"]=dict(**tape,fact_fills=details,recorded_actual_fills=len(x["fills"]))
                for label,first in (("main",FIRST),("pft",ALIGN)):
                    q=sample(x,days,bm,fee,first)
                    q["top1_daily_excess_trim"]=trim_excess(x,days,bm,first)
                    if arm==ELITE and h==10:
                        ref=old["windows"][label][bps][TIE091]
                        if q!=ref:
                            raise ValueError("ELITE H10 cached 35-field benchmark metrics did not reproduce")
                        parity.append(dict(arm=arm,fee=fee,window=label,
                                           matched_fields=len(ref),daily_rows=len(rows),status="EXACT_EQUAL"))
                    if h==30:
                        q={k.replace("_T10","_T30"):v for k,v in q.items()}
                        tr=q["top1_daily_excess_trim"]
                        tr["trimmed_excess_T30"]=tr.pop("trimmed_excess_T10")
                    q["high_slice"]=high_slice(days,breadth,x,bm,first)
                    if arm!=ALL and q["high_slice"]["paired_signal_days"]!=0:
                        raise ValueError("high-only trades appeared outside ALL")
                    evaluations[label][bps][str(h)][arm]=q
            print(f"ACT093 actual {fee}bp H{h} independently for 4 arms",flush=True)
    if len(parity)!=4:
        raise ValueError("ELITE exact oracle not checked on all paired baseline windows/costs")
    return evaluations,ledgers,parity,hash_engine


def row_values(m,h):
    t="T"+h
    return [m["net_return_"+t],m["excess_vs_all_A_"+t],m["top1_daily_excess_trim"]["trimmed_excess_"+t],
            m["ES05_daily_"+t],m["MaxDD"],m["account_CAGR"]]


def render(x):
    md=["# ACT-093-EVO · 热行业补涨、初翻多与高温放行","",
        "在同一 4,451 股票母池、静态 Dot L2 与既有交易代理下，分别实跑四臂的十槽 D+10、D+30 账户，单行业最多三槽。ELITE-BASE 的 T+10 两费率和两窗口均逐值复现 ACT091，两份 1,214 日账户及选单相同。T+30 独立计算，不由 T+10 外推。",""]
    for window,name in (("pft","PFT 2020-01-17 至 2023-12-29"),("main","主窗 2019-01-02 至 2023-12-29")):
        md += [f"## {name}","",
               "| 往返 | 到期 | 版本 | 净收益 | 全A配对超额 | 去Top1%超额 | 日ES05 | MaxDD | CAGR | 高温配对超额 / 日 |",
               "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for fee in ("40","20"):
            for h in ("10","30"):
                for a in ARMS:
                    z=x["windows"][window][fee][h][a]
                    high=z["high_slice"]
                    vv="N/A / 0" if not high["paired_signal_days"] else f"{high['excess_T']:.4%} / {high['paired_signal_days']}"
                    md.append("| "+" | ".join([fee+"bp","D+"+h,a,*[f"{v:.4%}" if v is not None else "N/A" for v in row_values(z,h)],vv])+" |")
        md.append("")
    u=x["qa"]["source"]
    d=x["signal_evidence"]
    md += ["## 口径与信号证据","",
           f"- T10_FIRST_TURN 记录 {d['T10_raw_opportunities']:,} 个 D 日股票机会。组合组高温候选 {d['ALL_high_candidate_rows']:,} 个股票日。按各账户分别统计实际 T10 主战法成交、带 T10 重叠标签成交与独立高温成交。",
           "- HOT 用 D 和 D−20 市场交易日两个正量复权收盘计算个股涨幅，按行业内有效股票等权。在可观测 L2 中选前向上取整 30%，热行业剔除涨幅最高的向上取整 20%，后 60% 通过排除前向上取整 40% 确定。优先档还要求 C/W−1 严格低于 15%。无 L2 或缺端点保留旧顺序，行业和股票的并列按代码标签稳定打破。",
           "- 初翻多要求市场日 D 至 D−9 内有一次相邻有效个股 W≤Y 到 W>Y 翻多，D 收盘仍 W>Y，含 D 的 VR5≤0.90 且 |C/W−1|≤3%。金额、振幅及 V01 资格保持原口径。除基准外三臂清除 T07A 位，其它共现信号保留。",
           "- 热补涨优先层先于旧排序，层内仍按原战法和股性次序，T10 排在旧战法之后。仅 ALL-WEATHER 在原广度达到 55.46% 时允许热行业滞涨且低乖离的原始确认 T03 和 T10，其余版本保留 55.459% 原 R2 门。",
           "- 高温超额独立以 D 收盘广度 ≥55.46% 的有效配对信号日计算，零配对日为 N/A。全 A 比较使用同一个 D、同一到期和手续费。40bp 按买十和卖三十，20bp 按买五和卖十五。日 ES05 看最差 5% 配对信号日，MaxDD 和 CAGR 用各自账户净值。",
           f"- {u['symbols']:,} 个锁定日线前缀共 {u['actual_prefix_bytes']:,} B，最晚 {u['latest_record_date']}。2024–2026 行情 0 B，未读取历史 ST 状态，未设 PIT 门。S_FIT=0、B_FIT=0、RESEARCH_ONLY=true、PRODUCTION_ALLOWED=false、orders_sent=false。",
           "- 已研究历史样本的隔离对照，一字板和可执行端点采用既有日线代理，不能确认逐笔真实成交。"]
    return "\n".join(md)+"\n"


def formal(out,c,mapping,refs,state,entries,candidates,probes,freeze,workers):
    start=time.monotonic()
    canary_path=out/"ACT093_CANARY.json"
    if json.loads(canary_path.read_bytes())["status"]!="CANARY_PASS":
        raise ValueError("dual horizon actual input canary missing")
    px,facts,accr,receipt=collect(state,entries,candidates,workers)
    if receipt["actual_prefix_bytes"]!=416898976 or receipt["symbols"]!=4451:
        raise ValueError("locked method 4451 equity source budget changed")
    days=state["dates"]
    bench={str(h):benchmark_view(days,accr[h],h) for h in HORIZONS}
    if any(i["benchmark"]!=bench["10"] for i in refs.values()):
        raise ValueError("ACT093 D+10 benchmark did not reproduce exact ancestor paired market")
    veto,promoted,groups=heat_state(px,facts,mapping,len(days))
    plan,counts,series=prepared(candidates,px,facts,state["breadth"],veto,promoted)
    windows,ledgers,parity,engine_hash=summarize(state,plan,px,mapping,promoted,bench,refs["ACT091"])
    artifact=dict(
        task="ACT-093-EVO",status="COMPUTED_SELF_QA_PASS",**GUARDS,
        inputs=dict(**state["pins"],contract_sha256=CONTRACT_SHA,
                    source_code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))},
                    ACT091_sha256=prior.ACT091_SHA,ACT092_sha256=P092_SHA,ACT084_sealed_tape_sha256=freeze,
                    Dot_V580_projection_sha256=PROJECTION_SHA,Dot_V580_original_sha256=DOT_SHA,
                    Dot_V580_file_id=DOT_ID,eligible_tactic_warmup="ACT082 immutable daily eligible flags",
                    user_instruction_sha256=file_sha(out/"USER_SCOPE.txt")),
        methodology=dict(**c["arms"],horizons=c["execution"],heat=c["rank"],
                         trace_clone="Pinned ACT088 cash program with the existing fills list exposed in return. Separate private HORIZON binding and shortlist order. Exact ELITE H10 parity verified.",
                         high_cut=.5546,market_R2_unchanged=LEGACY.R2_HIGH_THRESHOLD,
                         data_scope="No historical ST/PIT gate, no live or sealed raw market data, static mapped L2 only."),
        qa=dict(source=receipt,sandbox=probes,canary_sha256=file_sha(canary_path),
                ELITE_ACT091_H10_exact_parity=parity,H10_AllA_exact_ancestor_parity=True,
                reported_engine_instrumentation_sha256=engine_hash,provisional_status_bytes_read=0,
                original_consolidated_dot_BYTES_read=0),
        windows=windows,benchmark_by_horizon=bench,ledger=ledgers,account_daily_columns=refs["ACT091"]["arm_daily_columns"],
        signal_evidence=dict(
            candidate_inventory={k:dict(v) for k,v in counts.items()},
            per_day_columns=["D","actual_MA60_breadth","T10_raw_opportunities","all_raw_T03_opportunities",
                             "ALL_high_candidate_rows","ALL_high_T10_rows"],
            per_day=[[days[i],float(state["breadth"][i]),*q] for i,q in enumerate(series)],
            T10_raw_opportunities=sum(q[0] for q in series),ALL_high_candidate_rows=sum(q[2] for q in series),
            raw_all_stock_fact_totals=dict(sum((Counter(v["extra"]) for v in facts.values()),Counter())),
        ),
        hot_L2=groups,
        resources=dict(wall_seconds=time.monotonic()-start,workers=workers,
                       max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    prior.ORIGINAL.write_json(out/JSON_OUT,artifact)
    prior.ORIGINAL.write_new(out/MD_OUT,render(artifact))
    for h,data in windows["pft"]["40"].items():
        for arm,z in data.items():
            high=z["high_slice"]
            print(f"PFT H{h} {arm}",*(f"{r:.7%}" for r in row_values(z,h)),
                  "high",f"{high['excess_T']:.7%}" if high["excess_T"] is not None else "N/A",high["paired_signal_days"],flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--workers",type=int,default=10)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--profile",action="store_true")
    mode.add_argument("--canary",action="store_true")
    a=p.parse_args()
    out=a.out.resolve()
    output_only(out)
    if a.profile:
        print(sandbox(out))
        return
    if not 1<=a.workers<=14:
        raise ValueError("out-of-scope worker count")
    c,mapping,refs,raw=load_pins(out)
    state,entries,candidates,_,probes,freeze=bind_sources(PHANTOM/"logical_child")
    inp,_=act092.module_refs()
    probes["original_Dot_non_L2_metadata_denied"]=inp.sandbox_check("file-read-data",raw)==1
    if not probes["original_Dot_non_L2_metadata_denied"]:
        raise ValueError("full original Dot metadata remains readable")
    if a.canary:
        canary(out,state,entries,candidates,mapping,probes)
    else:
        formal(out,c,mapping,refs,state,entries,candidates,probes,freeze,a.workers)


if __name__ == "__main__":
    main()
