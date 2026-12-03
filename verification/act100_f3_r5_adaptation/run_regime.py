#!/usr/bin/env python3
"""ACT100 fixed F3 regime-cap experiment, driven by pinned ACT099 entry/exit engines."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act099_family_pullback"))
import run_family as OLD
from bound_data import LAST, file_sha
from evaluate099 import account_pairs, account_summary
from evaluation import account_window, check
from family099 import F3_20, FT_FIP, K5, LEGACY, isolated_plans
from cohort097 import assign_temperature
from portfolio import pearson
from retest099 import freeze_digest
from ledger100 import (
    ALL, ARMS, BASE, HORIZON, PERIODS, R5, REGIMES, attribution, capped, choose_shadow,
    rejection_audit, require, run, sliced, valuations,
)

OUT=HERE.parents[2]/"output"
STEM="ACT100_F3_R5_REGIME_ADAPTATION_20261203"
DISPATCH=OUT/"ACT100_DRIVE_DISPATCH.txt"
DISPATCH_SHA="b35bf81fe37e57389bead74d5ed8b0a3281b546ce55797c1f2aef680c1e0e4e2"
METHOD=HERE/"ACT100_METHOD_FREEZE.md"
METHOD_SHA="6645e4636cac3edd4900758ea0a7d59d87f23509026eafa8d58554d271d96e0d"
BASE_COMMIT="9207f2703642f2de60bb43490c8c42e28fedb7f5"
A99=OLD.STEM+".json"
ARCHIVE99=Path("/Users/lexi/Desktop/待删除文件夹")/OLD.STEM/"output"
BINDINGS={**OLD.BINDINGS,A99:(ARCHIVE99,"d0efbe02245c4f9be455055265a36f178f827e9a537112e69d1dd64014f5ebb2",6713734)}
DRIVE={**OLD.DRIVE,A99:"1P5lzCLNevjlLUv-wI_U1sJZyFn7GfEP8"}
PROFILE,SETUP,CANARY,COMPUTED="ACT100_SCOPE.sb","ACT100_PREFLIGHT.json","ACT100_CANARY.json","ACT100_COMPUTED.json"
GUARDS=OLD.GUARDS.copy()
CODE,RSI,BOOKS,WINDOWS=OLD.CODE,OLD.RSI,OLD.BOOKS,OLD.WINDOWS
FAMILIES=(FT_FIP,K5)


def sandbox():
    base=CODE.shadow(OLD.sandbox,OUT=OUT,HERE=HERE,BINDINGS=BINDINGS)()
    return base+"\n(allow file-read-data (subpath "+json.dumps(str(HERE),ensure_ascii=False)+"))\n"


def scope():
    return CODE.shadow(OLD.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                       METHOD=METHOD,METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS,GUARDS=GUARDS)()


def admit(contract):
    state,entries,candidates,mapping,refs,anchors,probes,sealed=CODE.shadow(
        OLD.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox,HERE=HERE)(contract)
    a99=json.loads((OUT/A99).read_bytes())
    require(a99["gates"]["G0"]=="PASS" and {k:a99[k] for k in GUARDS}==GUARDS
            and a99["qa"]["source"]==anchors[-1]["qa"]["source"]
            and a99["qa"]["original_consolidated_dot_BYTES_read"]==a99["qa"]["provisional_status_bytes_read"]==0
            and a99["inputs"]["ACT084_frozen_signal_tape_sha256"]==sealed,"signed ACT099 guard/data lineage changed")
    for name,digest in a99["inputs"]["code_sha256"].items():
        require(file_sha(HERE.parent/"act099_family_pullback"/name)==digest,"signed ACT099 source changed "+name)
    source,_=CODE.act092.module_refs()
    probes["ACT100_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    require(all(probes.values()),"ACT100 actual sandbox probes failed")
    return state,entries,candidates,mapping,refs,(*anchors,a99),probes,sealed


def collect(state,entries,candidates,workers,*,examples=False):
    narrow=CODE.shadow(OLD.collect,HORIZONS=(HORIZON,))
    return narrow(state,entries,candidates,workers,examples=examples)


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def same(got,wanted,label):
    local=canonical(got)
    require(local==canonical(wanted),"signed ACT099 mismatch: "+label)
    return sha256(local).hexdigest()


def series(nav):
    return {"daily":[[v] for v in nav]}


def gate(windows,correlation):
    lines={}
    for w in WINDOWS:
        books=windows[w]["40"]
        k,r,a=(books[x] for x in ARMS)
        corr={c:correlation[w]["40"][R5][c] for c in FAMILIES}
        lines[w]=dict(MaxDD=check(r["MaxDD"],.22,"<="),
                      Calmar_vs_K10=check(r["Calmar"],k["Calmar"],">"),
                      Calmar_vs_ALLK5=check(r["Calmar"],a["Calmar"],">"),
                      CAGR_vs_K10_budget=check(r["account_CAGR"],.90*k["account_CAGR"],">="),
                      **{c:dict(value=x["value"],n=x["n"],boundary=.70,comparison="<",
                                passed=x["value"] is not None and x["value"]<.70)
                         for c,x in corr.items()})
    yes=all(v["passed"] for row in lines.values() for v in row.values())
    return dict(status="PASS" if yes else "FAIL",by_window=lines,nested_windows=True,
                research_disposition=("R5K5_QUALIFIES_FOR_RESEARCH_MAP" if yes else "KEEP_K10_ARCHIVE_R5K5"))


def actual_peak(dates,nav):
    values=np.r_[LEGACY.INITIAL,np.asarray(nav)]
    peak=np.maximum.accumulate(values)
    j=int(np.argmax(1.-values/peak))
    i=int(np.argmax(values[:j+1]))
    return dates[i-1] if i else None,dates[j-1] if j else None,float(1.-values[j]/peak[j])


def fixtures():
    day=list(range(20200101,20200131))
    n=len(day)
    regime=np.array([2,5,5]+[3]*(n-3))
    b=np.zeros(n)
    px={}; features={}; mapping={}
    tickers=[f"C{i:02}" for i in range(13)]
    for i,c in enumerate(tickers):
        close=np.linspace(10.,11.,n)
        close[2]=np.nan
        good=np.isfinite(close)
        sell=good.copy()
        if i==0:
            sell[20]=False
        px[c]=dict(open=np.full(n,10.),close=close,good=good,buy=np.ones(n,dtype=bool),
                   sell=sell,one_price_up=np.zeros(n,dtype=bool))
        features[c]={"one_direction":np.zeros(n,dtype=bool)}
        mapping[c]=str(i//2)
    features["C06"]["one_direction"][1]=True
    pool=[[(d,c,1,float(i)) for i,c in enumerate(names)] for d,names in
          enumerate([tickers[:7],tickers[6:],tickers[6:],[],[],[],[tickers[6]]]+[[]]*(n-7))]
    raw,bare=OLD.schedule_account(40,day,b,pool,px,mapping,HORIZON,direction_ones=features)
    signed,proof,tap,caps=run(40,day,b,regime,pool,px,mapping,features,BASE)
    same(signed,raw,"synthetic uninstrumented kernel")
    same(proof,bare,"synthetic uninstrumented audit")
    benchmark=[0.]*n
    tape,daily=valuations(40,day,regime,px,signed,tap,benchmark)
    require(any(v["status"]=="FORCED_SETTLEMENT" and v["ticker"]=="C00" for v in tape)
            and all(abs(x["CNY_residual"])<1e-5 for x in daily)
            and attribution(day,daily,{"carried":(day[1],day[22])})["carried"]["R"]["2"]["start_count"]==6,
            "synthetic suspended mark, delayed exit, or anchor-carry accounting failed")
    r5,audit,obs,brakes=run(40,day,b,regime,pool,px,mapping,features,R5)
    rejs=rejection_audit(40,day,regime,pool,mapping,px,features,benchmark,audit,brakes)
    require(audit["approvals"][1][1]==5 and len(audit["approvals"][1][2])==6
            and not audit["approvals"][1][3] and rejs["cap_brake"]
            and all(x["R"]==5 for x in rejs["cap_brake"]),"synthetic R5 carry/rejected prefix failed")
    a5,approval,obs,brakes=run(40,day,b,regime,pool,px,mapping,features,ALL)
    require(approval["approvals"][0][1:4]==[5,[],[[c,1] for c in tickers[:5]]]
            and capped(ALL,np.array([1,2,3,4,5])).tolist()==[False,True,True,False,True]
            and len(choose_shadow([(6,"C06",1,1.)],set(),{"C06":1},mapping,6,10))==0,
            "synthetic ALLK5 or CD5 inclusive edge failed")
    g={"40":{BASE:dict(Calmar=1.,account_CAGR=.20),R5:dict(Calmar=1.1,account_CAGR=.90*.20,MaxDD=.22),
             ALL:dict(Calmar=1.05)}}
    c={"40":{R5:{q:dict(value=.6999,n=1214) for q in FAMILIES}}}
    ws={w:g for w in WINDOWS}; cs={w:c for w in WINDOWS}
    require(gate(ws,cs)["status"]=="PASS", "threshold equality test failed")
    g["40"][ALL]["Calmar"]=1.1
    require(gate(ws,cs)["status"]=="FAIL", "Calmar strict boundary test failed")
    g["40"][ALL]["Calmar"]=1.05
    c["40"][R5][FT_FIP]["value"]=.70
    require(gate(ws,cs)["status"]=="FAIL", "Pearson strict boundary test failed")
    return ["exact uninstrumented cash and approvals", "forced settlement and suspended mark",
            "origin valuation and carried attribution", "R5K5 carry without sale, shadow rejection ledger",
            "ALLK5 regime mask and CD5 edge", "inclusive DD/CAGR and strict correlation/Calmar"]


def canary(data):
    state,entries,candidates,_,_,anchors,probes,_=data
    checks=fixtures()
    px,_,acc,source=collect(state,entries,candidates,3,examples=True)
    for d,count in enumerate(acc[HORIZON]["paired_counts"]):
        z=[p["close"][d+HORIZON]/p["open"][d+1] for p in px.values()
           if p["buy"][d+1] and p["sell"][d+HORIZON]]
        require(len(z)==count and np.isclose(sum(z),acc[HORIZON]["gross"][d],rtol=1e-15,atol=1e-15),
                "real bounded H20 pair canary changed")
    require(source["symbols"]==4 and source["latest_record_date"]<=LAST
            and source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,"real prefix canary boundary failed")
    require(anchors[-1]["all_A_endpoint_benchmarks"]["20"]["signal_dates"]==state["dates"][:-HORIZON],
            "signed H20 signal-day calendar drift")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",checks=[*checks,"four real bounded H20 prefixes"],
                                    source=source,sandbox=probes))
    print(f"ACT100 CANARY_PASS checks={len(checks)+1}",flush=True)


def compute(data,workers):
    start=time.monotonic()
    state,entries,candidates,mapping,_,anchors,probes,sealed=data
    previous=anchors[-1]
    canary_receipt=json.loads((OUT/CANARY).read_bytes())
    require(canary_receipt["status"]=="CANARY_PASS" and canary_receipt["sandbox"]==probes,
            "actual sandbox canary evidence missing")
    dates,breadth=state["dates"],state["breadth"]
    require(dates==previous["dates"] and {w:dates[dates.index(first):] for w,first in WINDOWS.items()}
            ==previous["window_market_days"],"signed evaluation calendars changed")
    regimes,_=assign_temperature(breadth)
    require({str(i):int((regimes==i).sum()) for i in range(1,6)}==previous["taxonomy_regimes"],
            "signed ACT097 regime coverage changed")
    px,facts,acc,source=collect(state,entries,candidates,workers)
    require(source==previous["qa"]["source"] and source["symbols"]==4451 and source["actual_prefix_bytes"]==416898976
            and source["latest_record_date"]==LAST and source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,
            "formal native bounded source differs from ACT099")
    print("ACT100 protected source receipt "+json.dumps(source,sort_keys=True),flush=True)
    recovery=json.loads((OUT/"ACT100_CANONICAL_RECOVERY.json").read_bytes())
    require(file_sha(OUT/"ACT100_COMPUTE.log")==recovery["stopped_log_sha256"]
            and file_sha(OUT/"ACT100_CANONICAL_REPRO.log")==recovery["targeted_fixture_log_sha256"]
            and source==recovery["stopped_full_pass_source"],
            "retained comparator recovery evidence changed")
    recovery.update(successful_full_pass_source=source,
                    combined_formal_prefix_bytes=2*source["actual_prefix_bytes"],
                    combined_formal_2024_plus_bytes=2*source["prohibited_2024_plus_bytes"])
    market=RSI.old.prior.benchmark_view(dates,acc[HORIZON],HORIZON)
    market_digest=same(market,previous["all_A_endpoint_benchmarks"]["20"],"full H20 comparator")
    _,promoted,_=CODE.heat_state(px,facts,mapping,len(dates))
    pool,_,blocked=isolated_plans(facts,px,breadth,promoted,regimes)
    pool_digest=freeze_digest(pool)
    require(pool_digest==previous["H1"]["F3_fixed_horizon_controls_pool_sha256"]
            and blocked==previous["H1"]["F3_same_D_one_price_excluded"],"F3 exact pool digest changed")
    windows={w:{} for w in WINDOWS}
    correlations={w:{} for w in WINDOWS}
    sleeve={w:{} for w in WINDOWS}
    audit={}; exact={}; attribution_ranges={}; refs_peak={}
    for bp in LEGACY.COSTS:
        k=str(bp)
        h20=market["net_by_cost"][k]
        audit[k]={}; exact[k]={}; attribution_ranges[k]={}
        signed={c:series(previous["signed_F1_F2_daily_NAV"][k][c]) for c in FAMILIES}
        for w in WINDOWS:
            windows[w][k]={}
            correlations[w][k]={}
        for arm in ARMS:
            book,tape,tap,limits=run(bp,dates,breadth,regimes,pool,px,mapping,facts,arm)
            paired=account_pairs(book,{"20":market},bp)
            cash=OLD.audit_account(book,tape,paired,dates)
            if arm==BASE:
                exact[k]["full_daily_audit_sha256"]=same(cash,previous["account_traces"][k][F3_20],
                                                         k+"bp full cash/approval/mark/nominal ledger")
                refs_peak[k]=actual_peak(dates,cash["daily_nav"])
            origin_trades,by_date=valuations(bp,dates,regimes,px,book,tap,h20)
            rejections=rejection_audit(bp,dates,regimes,pool,mapping,px,facts,h20,cash,limits)
            atrib=attribution(dates,by_date)
            attribution_ranges[k][arm]=atrib
            audit[k][arm]=dict(signed_format_cash=cash,origin_trade_ledger=origin_trades,
                               daily_mark_attribution=by_date,cap_brake_audit=rejections,
                               max_day_CNY_recon_error=max(abs(v["CNY_residual"]) for v in by_date))
            for w,first in WINDOWS.items():
                band=account_summary(book,paired,dates,first)
                band["annual_acquisition_funnel"]=OLD.pure_annual_intake(pool,cash,dates,first)
                d=dates.index(first)
                if arm==BASE:
                    exact[k][w+"_full_metrics_sha256"]=same(band,previous["windows"][w][k][F3_20],
                                                            k+"bp "+w+" every baseline metric")
                band["origin_R_metrics"]=sliced(origin_trades,dates,first)
                band["cap_brake_counterfactual"]=sliced(rejections["cap_brake"],dates,first,rejected=True)
                band["max_observed_close_invested_NAV_fraction"]=max(
                    sum(row["end_value"] for row in value["R"].values())/value["NAV_after"] for value in by_date[d:])
                windows[w][k][arm]=band
                correlations[w][k][arm]={c:pearson(book,signed[c],d) for c in FAMILIES}
                if arm==BASE:
                    for c in FAMILIES:
                        same(correlations[w][k][arm][c],previous["orthogonality_4x4"][w][k][F3_20][c],
                             k+"bp "+w+" signed daily NAV alignment "+c)
                if arm==R5:
                    static=series([LEGACY.INITIAL*(sum(v/LEGACY.INITIAL for v in marks)/3.)
                                   for marks in zip(cash["daily_nav"],
                                      *(previous["signed_F1_F2_daily_NAV"][k][c] for c in FAMILIES),strict=True)])
                    sleeve[w][k]=account_window(static,dates,d,len(dates)-1)
                    if w=="main":
                        audit[k][arm]["equal_third_static_inception_NAV"]=static["daily"]
            print(f"ACT100 {bp}bp {arm} audited {len(origin_trades)} actual fills",flush=True)
    require(tuple(refs_peak["40"][:2])==PERIODS["drawdown_20220119_20221031"]
            and refs_peak["40"][2]==windows["main"]["40"][BASE]["MaxDD"],
            "fixed 2022 K10 main drawdown dates disagree with exact ACT099 40bp NAV")
    require(max(D for D in dates if D<20220101)==PERIODS["2022Q1"][0],"Q1 anchor is not prior-year last close")
    z=dict(task="ACT-100",status="COMPUTED_SELF_QA_PASS",**GUARDS,
           methodology=METHOD.read_text(), dates=dates, window_market_days=previous["window_market_days"],
           upstream_pins={name:dict(bytes=s,sha256=h,file_id=DRIVE[name]) for name,(_,h,s) in BINDINGS.items()},
           source_code=dict(base_commit=BASE_COMMIT,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                            code_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))},
                            state_pins=state["pins"],ACT084_frozen_signal_tape_sha256=sealed,
                            static_L2_projection_sha256=RSI.old.prior.PROJECTION_SHA),
           qa=dict(source=source,canonical_comparison_recovery=recovery,
                   F3_pool_sha256=pool_digest,H20_exact_sha256=market_digest,
                   K10_exact=exact,K10_actual_maxDD_pivots=refs_peak,
                   canary_sha256=file_sha(OUT/CANARY),sandbox_profile_sha256=file_sha(OUT/PROFILE),
                   sandbox=probes,protected_v1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                   original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0),
           baseline_H20=market, orthogonality=correlations, windows=windows, attribution_ranges=attribution_ranges,
           static_equal_initial_thirds=sleeve, account_audits=audit, source_regimes=[int(x) for x in regimes],
           signed_F1_F2_daily_NAV=previous["signed_F1_F2_daily_NAV"],
           resources=dict(runtime=sys.executable,workers=workers,wall_seconds=time.monotonic()-start,
                          maximum_RSS_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    BOOKS.write_json(OUT/COMPUTED,z)
    print("ACT100 completed formal exact rebuild, attribution and allocation diagnostics",flush=True)


def display(x,fmt=".2%"):
    return "NA" if x is None else format(x,fmt)


def report(z):
    w=z["windows"]
    table=["# ACT-100 F3×R5 状态适配", "",
           "40bp 为主测，20bp 为对照；每格按主窗 / PFT 窗。两窗嵌套，门槛用于同一历史样本的一致性检查。",
           "", "|费率/账本|CAGR|MaxDD|Calmar|配对超额|名义笔数|",
           "|---|---:|---:|---:|---:|---:|"]
    for fee in ("40","20"):
        for arm in ARMS:
            columns=[" / ".join(display(w[a][fee][arm][key],style) for a in WINDOWS)
                     for key,style in (("account_CAGR",".2%"),("MaxDD",".2%"),("Calmar",".4f"),
                                       ("paired_excess","+.3%"),("trades","d"))]
            table.append(f"|{fee}bp {arm}|"+"|".join(columns)+"|")
    table+=["","## G-A 逐项，40bp","","|项目|主窗|PFT 窗|","|---|---|---|"]
    gates=z["gates"]["G-A"]
    labels={"MaxDD":"MaxDD ≤ 22%","Calmar_vs_K10":"Calmar > K10",
            "Calmar_vs_ALLK5":"Calmar > ALLK5","CAGR_vs_K10_budget":"CAGR ≥ 90% K10",
            **{k:"Pearson < .70 对 "+k for k in FAMILIES}}
    for key,title in labels.items():
        parts=[]
        for a in WINDOWS:
            g=gates["by_window"][a][key]
            fmt=".4f" if key.startswith("Calmar") or key in FAMILIES else ".2%"
            result="过" if g["passed"] else "未过"
            parts.append(f"{display(g['value'],fmt)} 对 {display(g['boundary'],fmt)} {result}")
        table.append(f"|{title}|"+"|".join(parts)+"|")
    action="R5K5 符合研究地图替换门" if gates["status"]=="PASS" else "保留 K10，R5K5 归档墓碑"
    table+=["",f"G0 PASS，G-A {gates['status']}，{action}。","","## 按入场信号日 R 分桶，40bp 主窗",
            "","|账本/R|成交/名义|逐笔净收益|逐笔超额|胜率|盈亏比|逐笔 ES05|",
            "|---|---:|---:|---:|---:|---:|---:|"]
    for arm in ARMS:
        for r in map(str,REGIMES):
            g=w["main"]["40"][arm]["origin_R_metrics"]["window"][r]
            table.append(f"|{arm}/R{r}|{g['rows']}/{g['nominal_executable']}|"
                         f"{display(g['mean_nominal_net'],'+.2%')}|{display(g['trade_mean_excess'],'+.2%')}|"
                         f"{display(g['net_trade_win_rate'])}|{display(g['payoff_ratio'],'.2f')}|"
                         f"{display(g['ES05_nominal_trade'],'+.2%')}|")
    table+=["","## 2022 实际账本归因，40bp",
            "","记为起始净值百分点，括号内为区间新开/结算笔数。费用随入场 R，期初承接仓的变动计入；按原标记持有，分项逐日与 NAV 守恒。",
            "","|区间/账本|R2|R3|R5|总变动|","|---|---:|---:|---:|---:|"]
    for period,desc in (("drawdown_20220119_20221031","01/19→10/31"),("2022Q1","Q1")):
        for arm in ARMS:
            item=z["attribution_ranges"]["40"][arm][period]
            cols=[f"{r['net_NAV_change_pp']:+.2f} ({r['open_count']}/{r['settlement_count']})"
                  for r in item["R"].values()]
            table.append(f"|{desc} {arm}|"+"|".join(cols)+f"|{item['total_NAV_delta_pp']:+.2f}|")
    table+=["","## 限流反事实，40bp 主窗","",
            "同一真实持仓和当时冷却，K10 比 K5 多批准的候选；用名义可执行股票收益，不占实际资金。",
            "","|账本/R|cap_brake / 名义|逐笔净收益|逐笔超额|超额正/负|",
            "|---|---:|---:|---:|---:|"]
    for arm in (R5,ALL):
        for r in (*map(str,REGIMES),"all"):
            g=w["main"]["40"][arm]["cap_brake_counterfactual"]["window"][r]
            table.append(f"|{arm}/{r}|{g['rows']}/{g['nominal_executable']}|{display(g['mean_nominal_net'],'+.2%')}|"
                         f"{display(g['trade_mean_excess'],'+.2%')}|{g['excess_positive']}/{g['excess_negative']}|")
    table+=["","## 三族静态初始等权参考","",
            "初始每袖套 1/3，F1/F2 使用签名 NAV，F3 为 R5K5。全程不再平衡，PFT 沿用期初实际净值。", ""]
    for fee in ("40","20"):
        refs=[" / ".join(display(z["static_equal_initial_thirds"][a][fee][key],fmt) for a in WINDOWS)
              for key,fmt in (("account_CAGR",".2%"),("MaxDD",".2%"),("Calmar",".4f"),("ES05_nav_daily","+.2%"))]
        table.append(f"{fee}bp CAGR {refs[0]}，MaxDD {refs[1]}，Calmar {refs[2]}，日 ES05 {refs[3]}。")
    table+=["","每笔开盘预算为 NAV 的 1/10，实际持仓占比可随市场变化；超过新上限的在仓持有至原退出。年度逐 R、配对缺失、强制结算、限流当日候选及完整归因在 JSON。",
            "","签名 K10 全账本、双窗双费率及全 A H20 精确相等。首次正式计算按对象键顺序比对时停止，修复 JSON 规范化后重跑；两次均读取 4,451 只 416,898,976 B 至 20231229，累计 833,797,952 B、2024+ 读取 0 B。原始 Dot/临时状态/合成行情/FIT 为零，ACT086 V1 三哈希不变。"]
    return "\n".join(table)+"\n"


def finish(contract):
    z=json.loads((OUT/COMPUTED).read_bytes())
    require(z["status"]=="COMPUTED_SELF_QA_PASS","full computation unavailable")
    qa=z["qa"]
    qa["protected_v1_after"]=RSI.v1(contract)
    g0=dict(protected_V1_identical=qa["protected_v1_before"]==qa["protected_v1_after"],
            bounded_zero=qa["source"]["prohibited_2024_plus_bytes"]==qa["source"]["synthetic_bars"]
                         ==qa["original_consolidated_dot_BYTES_read"]==qa["provisional_status_bytes_read"]==0,
            signed_K10_two_fees_two_windows_and_H20=bool(qa["H20_exact_sha256"]) and
              set(qa["K10_exact"])=={"20","40"} and all(len(v)==3 for v in qa["K10_exact"].values()),
            guarded=all(qa["sandbox"].values()) and {k:z[k] for k in GUARDS}==GUARDS)
    require(all(g0.values()),"ACT100 final fail-closed governance gate failed")
    qa["G0_inputs"]=g0
    z["gates"]={"G0":"PASS","G-A":gate(z["windows"],z["orthogonality"])}
    md=report(z)
    require(len(md.encode("utf-8"))<=8000,"ACT100 compact MD exceeds 8000 bytes")
    BOOKS.write_json(OUT/(STEM+".json"),z)
    BOOKS.write_new(OUT/(STEM+".md"),md)
    print("ACT100 finalized G0 PASS / G-A "+z["gates"]["G-A"]["status"],flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    parser.add_argument("--workers",type=int,default=10)
    args=parser.parse_args()
    contract=scope()
    if args.phase=="preflight":
        before=RSI.v1(contract)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=before,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.phase=="finalize":
        finish(contract)
    elif args.phase=="canary":
        canary(admit(contract))
    else:
        require(1<=args.workers<=14,"ACT100 concurrency exceeds bounded contract")
        compute(admit(contract),args.workers)


if __name__=="__main__":
    main()
