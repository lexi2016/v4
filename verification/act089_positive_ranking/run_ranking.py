"""Run ACT089 four ranking-only arms on one pinned ACT088 stock population."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import resource
import time
from zoneinfo import ZoneInfo

import numpy as np

from features import HERE, collect, habits, support_from_touches
from ranking import ARMS, key_for, legacy, run_arm, shadow, trim_excess
from bound_data import (
    ALIGN, DOT_ID, DOT_SHA, FIRST, HORIZON, LAST, UNKNOWN, bind_sources, dot_l2, file_sha, module_refs,
)
import run_ablation as original

GO = "ACT088_V4_2_EVO_20261202.4R8nrr60"
REPORT = "ACT088_GO_V4_2_EVO_ABLATION_20261202.json"
GO_SHA = "4e41b416ce4f771dafda242b0b3d2a3cf440174953662427ee3ab7103609b170"
OUT_STEM = "ACT089_V4_2_POSITIVE_RANKING_ABLATION_20261202"
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              orders_sent=False, buy_gate_updated=False)


def resolve(out):
    go = out.parent / GO / "go"
    return go/"dot_v580_binding.json", go/REPORT


def sandbox(out):
    phantom = out / "_binding"
    base = original.sandbox(phantom).replace(str(phantom), str(out))
    dot, report = resolve(out)
    attrs = (f'(literal {json.dumps(str(p), ensure_ascii=False)})' for p in (dot,report))
    scope = f'(subpath {json.dumps(str(HERE), ensure_ascii=False)})'
    return base + "\n(allow file-read-data " + scope + " " + " ".join(attrs) + ")"


def load_contract(out):
    c = json.loads((out/"ACT089_EXECUTION_CONTRACT.json").read_bytes())
    if not (c["task"] == "ACT-089" and c["go_report_sha256"] == GO_SHA and
            c["static_dot_v580_sha256"] == DOT_SHA and c["guards"] == GUARDS and
            c["delivery"] == [OUT_STEM+".json",OUT_STEM+".md"]):
        raise ValueError("ACT089 task contract drifted")
    dot, report = resolve(out)
    mapping = dot_l2(dot)
    if file_sha(report) != GO_SHA:
        raise ValueError("published ACT088 GO report changed")
    ref = json.loads(report.read_bytes())
    for name,digest in ref["inputs"]["software_sha256"].items():
        if file_sha(HERE.parent/"act088_evo_ablation"/name) != digest:
            raise ValueError(f"pinned ACT088 engine file changed: {name}")
    return mapping, ref


def fixture_tests():
    _, src = module_refs()
    w = np.full(11,10.)
    y = np.full(11,9.)
    low = np.array([9,9.1,9.2,9.3,9.2,8.8,9.3,10,10.2,10.2,10.2])
    slots = np.arange(11)
    tw = np.isin(slots,[0,7])
    ty = np.isin(slots,[0,4])
    num,den = support_from_touches(tw,ty,w,y,low,slots)
    if not ((num[2],den[2]) == (0,0) and (num[3],den[3]) == (1,1)
            and (num[8],den[8]) == (1,2) and (num[9],den[9]) == (1,2)
            and (num[10],den[10]) == (2,3)):
        raise ValueError("maturity, deduplicated touch or either fixed line support failed")
    gaps = slots.copy()
    gaps[6:] += 1
    _, censored = support_from_touches(tw,ty,w,y,low,gaps)
    if (den[9],censored[9]) != (2,1):
        raise ValueError("missing market confirmation must be censored")

    close = np.full(140,100.)
    op = close.copy()
    low = close.copy()
    close[120] = 105.
    big,hits,mature = habits(close,op,low,np.arange(140),src.moving_mean_exact)
    for limit in (119,121,122,123,124,135):
        expected = habits(close[:limit],op[:limit],low[:limit],np.arange(limit),src.moving_mean_exact)
        for full,part in zip((big,hits,mature),expected,strict=True):
            if not np.array_equal(full[:limit],part):
                raise ValueError("HABIT changes when later bars are deleted")
    if not (big[119] == 0 and big[120] == 1 and big[139] == 1):
        raise ValueError("exact inclusive +5% bullish body or trailing-20 window failed")
    features = {
        "a": dict(amplitude=np.array([.022]),big_yang20=np.array([0]),mature60=np.array([1]),stabilized60=np.array([1])),
        "b": dict(amplitude=np.array([.029]),big_yang20=np.array([1]),mature60=np.array([3]),stabilized60=np.array([1])),
        "c": dict(amplitude=np.array([.031]),big_yang20=np.array([1]),mature60=np.array([2]),stabilized60=np.array([1])),
        "d": dict(amplitude=np.array([.0219]),big_yang20=np.array([1]),mature60=np.array([1]),stabilized60=np.array([1])),
    }
    orders = [(0,c,1,i/10) for i,c in enumerate(features)]
    group = {"a":"A","b":"A","c":"B","d":"B"}
    hot = {"A":np.array([True]),"B":np.array([False])}
    from collections import Counter
    expected = {"IND-BASE":"abc","V4.2-L2MAIN":"abc","V4.2-HABIT":"cba","V4.2-NEXT":"bac"}
    frozen = legacy.shortlist
    for arm, exact in expected.items():
        pick = shadow(legacy.shortlist,rank_key=key_for(arm,features,group,hot))
        got = pick(orders,0,{},features,group,{},True,False,Counter())
        if "".join(x[1] for x in got) != exact:
            raise ValueError("positive ranking changed the eligible cohort or priority")
    if legacy.shortlist is not frozen:
        raise ValueError("private priority injection altered original module")
    trim = trim_excess(dict(nominal=[[("a",.2)],[("a",.3)],[("c",.3)]]),
                       [20200102,20200103,20200106],[0,0,0],20200102)
    if trim["removed"] != [dict(D=20200103,daily_excess=.3)] or trim["trimmed_excess_T10"] != .25:
        raise ValueError("top1% excess stable date tie policy failed")
    return ["known D-3 and censored D-2/D-1", "one touch and either frozen line",
            "missing market session censored", "HABIT prefix truncation stability",
            "exact 5% bullish bar", "sorting only within unchanged amplitude gate",
            "private rank binding does not mutate inherited runtime", "top1% trim excess tie rule"]


def benchmark_export(days, raw, bench):
    return dict(
        signal_dates=days[:-HORIZON], net_by_cost=bench,
        **{name:raw[name].tolist() for name in (
            "raw_covered_counts","entry_observed_counts","buyable_counts","paired_counts","paired_without_D_bar",
        )},
    )


def canary(out, state, entries, counts, mapping):
    prices, market, breadth, proof = collect(state,entries,counts,mapping,3,canary=True)
    cases = fixture_tests()
    opportunities = 0
    for i,n in enumerate(market["paired_counts"]):
        values = [q["close"][i+HORIZON]/q["open"][i+1] for q in prices.values()
                  if q["buy"][i+1] and q["sell"][i+HORIZON]]
        if n != len(values) or not np.isclose(market["gross"][i],sum(values),rtol=1e-15,atol=1e-15):
            raise ValueError("representative prefix price links changed")
        opportunities += bool(values)
    for k,(den,num) in breadth["grouped"].items():
        day = np.flatnonzero((den > 0)&(breadth["whole_valid"] > 0))
        for d in day:
            lhs = int(num[d])*int(breadth["whole_valid"][d])
            rhs = int(den[d])*int(breadth["whole_above"][d])
            if bool(breadth["hot_l2"][k][d]) != (lhs > rhs):
                raise ValueError("strict same-day breadth tie rule failed")
    if opportunities != 1204:
        raise ValueError("representative native benchmark coverage changed")
    cases += ["three locked stock benchmark across 1204 dates", "integer strict L2 comparison and no tie promotion"]
    result = dict(status="CANARY_PASS", cases=cases, prefixes=proof, direct_endpoint_days=opportunities,
                  completed_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat())
    original.write_json(out/"ACT089_CANARY.json",result)
    print(f"ACT089 CANARY PASS {len(cases)} checks",flush=True)


def policy():
    return {
        "source_reuse":"ACT088-GO Board universe, native prefix pins, CORE tape, action adjustments and static Dot V5-80 symbol/L2 join.",
        "retained_engine":"ACT088 V4.2-IND all gates, 2.2% trailing mean amplitude minimum, 3 of 10 L2 slots cap including held names, exact settings and original tie-break. Private engine call has only its shortlist sort key replaced.",
        "l2main":"On D, count C>MA60 among valid D traded bars with 60 traded closes in frozen SH/SZ Main+ChiNext board universe. Total includes unknown static L2; L2 uses its known group. Strict integer ratio comparison; missing or tied neutral, no additional filter.",
        "habit":"Bullish C>O and adjusted close >=105% of previous traded adjusted close at least once in last 20 traded bars. This plus a defined support ratio ranks ahead of neutral; descending stabilized/mature W/Y touch ratio. Use ACT082 EMA(EMA(C,10),10) and mean MA14/28/57/114. A valid low within ±2% of at least one line is one touch. Require each of the next three market-session lows known by D; stabilized iff all three lows hold at least one fixed touched line. Censor D-2/D-1/D and missing confirmations from the last 60 traded touch dates. Undefined and unqualified neutral.",
        "next":"Lexicographic L2 mainline then HABIT eligibility/rate, then unchanged frozen IND rank. No access to later confirmation in D preference ordering.",
        "economics":"Frozen D+1 open attempts, nominal D+10 close, no refill. Daily net equals equal-weight nominal outcomes and matched all-A same endpoints. Portfolio close retries and right-censoring follow ACT088. 20 bp is 5 buy + 15 sell; 40 bp is 10 buy + 30 sell, both strategy and all-A.",
        "risk":"Day-end NAV MaxDD; signal-day nominal ES05 is worst ceil(5% of count) average. Slot concentration is max simultaneously held L2 slots / 10 across open and close; separate NAV weight. PFT slice carries positions from full path.",
        "trim":"Remove ceil(0.01×n) highest same-signal-day strategy net minus benchmark net among paired dates, earlier signal date first on tie. Mean remaining daily excess; no fit.",
        "scope":"Sample-in 2019–2023; static current industry labels as allowed source projection, not a historical point-in-time classification. No seasonality, risk announcement model or new trading action.",
    }


def candidate_evidence(days, candidates, prices, hot, mapping):
    values = []
    for d,rows in enumerate(candidates):
        admissible = [c for _,c,_,_ in rows if prices[c]["amplitude"][d] >= legacy.MIN_AMPLITUDE]
        main = 0
        habits = 0
        unknown = 0
        for c in admissible:
            l2 = mapping.get(c,UNKNOWN)
            main += l2 in hot and bool(hot[l2][d])
            p = prices[c]
            habits += bool(p["big_yang20"][d]>0 and p["mature60"][d]>0)
            unknown += l2 == UNKNOWN
        values.append([days[d],len(rows),len(admissible),main,habits,unknown])
    return {
        "columns":["D","frozen_CORE","passes_amplitude_before_incumbent_and_L2_slot_state",
                   "MAINLINE_priority","HABIT_priority","unknown_L2"],
        "rows":values,
    }


def read_and_run(out, workers):
    wall = time.monotonic()
    mapping, old = load_contract(out)
    # The inherited loader expects its stage path to be two levels under the
    # shared artifacts holder. The child below is only a logical anchor.
    state, entries, candidates, counts, probes, freeze_sha = bind_sources(out/"_binding")
    receipt_file = out/"ACT089_CANARY.json"
    check = json.loads(receipt_file.read_bytes())
    if check["status"] != "CANARY_PASS":
        raise ValueError("run is missing approved canary")
    prices, ref, breadth, receipt = collect(state,entries,counts,mapping,workers)
    days = state["dates"]
    old_market = state["breadth"]
    means = ref["gross"]/ref["paired_counts"]
    bench = {str(bp):legacy.net_ratio(means,fees).tolist() for bp,fees in legacy.COSTS.items()}
    benchmark = benchmark_export(days,ref,bench)
    if benchmark != old["benchmark"]:
        raise ValueError("ACT088 GO All A benchmark difference")
    summaries = {"main":{},"pft":{}}
    audits = {}
    parity = []
    for bp in legacy.COSTS:
        bm = np.array(bench[str(bp)])
        for arm in ARMS:
            x = run_arm(arm,bp,days,old_market,candidates,prices,mapping,breadth["hot_l2"])
            key = f"{bp}_{arm}"
            rows = list(original.daily_rows(x,days,bm))
            audit = dict(
                account_daily=rows, attempts=x["attempts"], rejected=x["rejected"],
                cash_identity_error_cny=x["largest_cash_identity_error"],
                terminal_positions=x["closing_inventory_count"], trade_delay_sessions=x["delayed_total_sessions"],
                shortlist_sha256=x["shortlist_sha256"],
            )
            audits[key] = audit
            if arm == "IND-BASE":
                frozen = old["arm_and_fee_audit"][f"{bp}_V4.2-IND"]
                if any(frozen[k] != v for k,v in audit.items()):
                    raise ValueError(f"IND-BASE daily/ledger differs at {bp} bp")
            for window,first in (("main",FIRST),("pft",ALIGN)):
                m = legacy.summarize(x,days,bm,bp,first)
                if arm == "IND-BASE":
                    frozen = old["windows"][window][str(bp)]["V4.2-IND"]
                    if frozen != m:
                        raise ValueError(f"IND-BASE summary differs in {window} at {bp} bp")
                    parity.append(dict(window=window,round_trip_bp=bp,summary_fields=len(m),daily_rows=len(rows),
                                       shortlist_sha256=audit["shortlist_sha256"],status="EXACT_EQUAL"))
                m["top1_daily_excess_trim"] = trim_excess(x,days,bm,first)
                summaries[window].setdefault(str(bp),{})[arm] = m
        print(f"ACT089 completed 4 arms at {bp} bp",flush=True)
    if len(parity) != 4:
        raise ValueError("incomplete IND-BASE parity receipt")

    result = dict(
        task="ACT-089", status="COMPUTED_SELF_QA_PASS", **GUARDS,
        inputs=dict(
            **state["pins"], go_report_sha256=GO_SHA, go_frozen_tape_sha256=freeze_sha,
            dot_static_l2_file_id=DOT_ID, dot_static_l2_sha256=DOT_SHA,
            ACT089_contract_sha256=file_sha(out/"ACT089_EXECUTION_CONTRACT.json"),
            software_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))},
            frozen_core_candidates=sum(counts.values()), candidate_symbols=len(counts),
        ),
        qa=dict(source=receipt, probes=probes, canary_sha256=file_sha(receipt_file),
                ACT088_GO_IND_exact_parity=parity, ACT088_GO_AllA_exact_parity=True,
                unchanged_frozen_arm="V4.2-IND",
                ranking_changes_only="original shortlist receives private rank key only"),
        methodology=policy(), windows=summaries, benchmark=benchmark, arm_and_fee_audit=audits,
        arm_daily_columns=old["arm_daily_columns"],
        candidate_evidence=candidate_evidence(days,candidates,prices,breadth["hot_l2"],mapping),
        industry_breadth={
            "dates":days,
            "universe_symbol_counts_by_L2":breadth["source_groups"],
            "whole_A_observed":breadth["whole_valid"].tolist(),
            "whole_A_above_MA60":breadth["whole_above"].tolist(),
            "L2_daily":{k:{"observed":d.tolist(),"above_MA60":n.tolist(),"mainline_priority":breadth["hot_l2"][k].tolist()}
                        for k,(d,n) in sorted(breadth["grouped"].items())},
        },
        resources=dict(wall_seconds=time.monotonic()-wall,workers=workers,max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    original.write_json(out/(OUT_STEM+".json"),result)
    original.write_new(out/(OUT_STEM+".md"),report_text(result))
    for arm,m in summaries["pft"]["40"].items():
        trim = m["top1_daily_excess_trim"]["trimmed_excess_T10"]
        print(arm,*(f"{m[k]:.6%}" for k in ("net_return_T10","excess_vs_all_A_T10","ES05_daily_T10","MaxDD",
                                           "max_single_L2_slot_fraction")),f"trim={trim:.6%}",flush=True)


def report_text(x):
    md = [
        "# ACT-089 · V4.2-IND 正向排序消融",
        "",
        "四臂共用 ACT088-GO 的 IND 资格、2.2% 振幅门槛、同 L2 三槽上限、D+1 开盘尝试及 D+10 名义收盘。变化只发生在合格候选排序，持仓与槽位随各臂交易自然演化。IND-BASE 和基准已逐值复现 ACT088 成品，两档费用均核对 1,214 日账。",
        "",
    ]
    for window,title in (("pft","PFT 对齐 2020-01-17 至 2023-12-29"),("main","主窗 2019-01-02 至 2023-12-29")):
        md += [f"## {title}", "",
               "| 往返 | 排序臂 | T+10净收益 | 同日全A | 超额 | 日ES05 | MaxDD | 单L2占槽 | 单L2净值权重 | 去Top1%超额 | 配对日 / 剔除日 |",
               "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for bp in ("40","20"):
            for arm in ARMS:
                m = x["windows"][window][bp][arm]
                t = m["top1_daily_excess_trim"]
                fields = [m[k] for k in (
                    "net_return_T10","benchmark_T10","excess_vs_all_A_T10","ES05_daily_T10","MaxDD",
                    "max_single_L2_slot_fraction","max_single_L2_nav_weight",
                )] + [t["trimmed_excess_T10"]]
                record = [bp+"bp",arm,*[f"{v:.4%}" if v is not None else "—" for v in fields],
                          f"{t['paired_days']} / {t['count_removed']}"]
                md.append("| " + " | ".join(record) + " |")
        md.append("")
    qa = x["qa"]["source"]
    md += [
        "## 排序与验收口径",
        "",
        "- V4.2-L2MAIN 优先当日行业站上 MA60 占比严格超过全市场的候选，行业缺档、中性或相等保持原序。静态 Dot V5-80 只投影股票和 L2。",
        "- V4.2-HABIT 优先过去 20 根有效日线有至少一次收阳且较前一收盘涨幅达 5%、同时 W/Y 支撑率可观测的候选，按支撑率从高到低。过去 60 根有效日线内，低点在 W 或 Y 的 ±2% 算一次触线。后三个市场交易日均有有效低点并守住至少一条原触线才算企稳。D-2、D-1、D 及缺观测触线不计分母。",
        "- V4.2-NEXT 依次按 V4.2-L2MAIN、V4.2-HABIT、冻结优先级排序。逐臂超额以各自配对的同一信号日全 A 为对照。去 Top1% 删除日超额最大的 ceil(1%×配对日数) 日，日历早者先打破并列，统计剩余均值。",
        "- 单 L2 占槽为同时持有的行业名额除以固定 10 槽，开盘与收盘均检查。净值权重另列。日 ES05 取配对信号日组合净收益最差 5% 均值，逐笔和账户日 ES05 另见 JSON。PFT 为原账户带仓切片。",
        f"- 共读取 {qa['symbols']:,} 个合法日线前缀，{qa['actual_prefix_bytes']:,} 字节，最晚 {qa['latest_record_date']}，2024–2026 行情 0 B。S_FIT=0，B_FIT=0，RESEARCH_ONLY=true，PRODUCTION_ALLOWED=false，orders_sent=false。",
        "- 本报告是已研究历史样本的影子排序对照。一字板判断采用冻结日线方向代理，当前静态行业标签只作为明确授权的回溯分组。",
    ]
    return "\n".join(md)+"\n"


def main():
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--workers",type=int,default=10)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--profile",action="store_true")
    mode.add_argument("--canary",action="store_true")
    opt=p.parse_args()
    out=opt.out.resolve()
    if opt.profile:
        print(sandbox(out))
        return
    if opt.canary:
        mapping,_ = load_contract(out)
        state,entries,_,counts,_,_ = bind_sources(out/"_binding")
        canary(out,state,entries,counts,mapping)
    else:
        if not 1 <= opt.workers <= 14:
            raise ValueError("bounded pool must use between 1 and 14 workers")
        read_and_run(out,opt.workers)


if __name__ == "__main__":
    main()
