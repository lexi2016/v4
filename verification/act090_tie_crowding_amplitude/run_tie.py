"""Run four fixed ACT090 ablations on one pinned ACT089 source snapshot."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import resource
import time
from zoneinfo import ZoneInfo

import numpy as np

from gates import (
    ARMS, BASE, HERE, TACTIC_ORDER, TIE, fixture_tests,
    legacy, prepare, prior, require_tactics, run_arm, source,
)
import run_ranking as prev
from bound_data import ALIGN, DOT_ID, DOT_SHA, FIRST, HORIZON, LAST, bind_sources, dot_l2, file_sha

ACT089_RUN = "ACT089_V4_2_RANK_20261202.jnXqW6pE"
OLD_STEM = "ACT089_V4_2_POSITIVE_RANKING_ABLATION_20261202"
OLD_SHA = "affef37366cbc88b80ccb8e803f921e24a7c8b16181edffafd6baeb10e651baf"
OUT_STEM = "ACT090_V4_2_TIE_CROWDING_AMPLITUDE_ABLATION_20261202"
BASE_COMMIT = "0cad026f8523dcf50f981e5eb8b0008abb461eca"
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False)
CONTRACT = "ACT090_EXECUTION_CONTRACT.json"


def old_path(out):
    return out.parent / ACT089_RUN / (OLD_STEM+".json")


def sandbox(out):
    read_old = json.dumps(str(old_path(out)),ensure_ascii=False)
    new_src = json.dumps(str(HERE),ensure_ascii=False)
    return prev.sandbox(out) + f"\n(allow file-read-data (literal {read_old}) (subpath {new_src}))"


def load_pins(out):
    c = json.loads((out/CONTRACT).read_bytes())
    if not (c["task"] == "ACT-090" and c["baseline_commit"] == BASE_COMMIT and c["guards"] == GUARDS
            and c["prior_report_sha256"] == OLD_SHA and tuple(c["tactic_first_key"]) == TACTIC_ORDER
            and tuple(c["arms"]) == ARMS and c["shared"]["fees_bp"] == list(legacy.COSTS)
            and c["shared"]["main_window"] == [FIRST,LAST] and c["shared"]["pft_window"] == [ALIGN,LAST]
            and c["shared"]["static_dot_l2_sha256"] == DOT_SHA
            and c["delivery"] == [OUT_STEM+".json",OUT_STEM+".md"]):
        raise ValueError("ACT090 arm or no-fit contract differs")
    require_tactics()
    path = old_path(out)
    if file_sha(path) != OLD_SHA:
        raise ValueError("validated published ACT089 report identity changed")
    old = json.loads(path.read_bytes())
    dot, go = prev.resolve(out)
    if file_sha(go) != prev.GO_SHA:
        raise ValueError("ACT088 GO ancestor report changed")
    go_report = json.loads(go.read_bytes())
    ancestry = (("act089_positive_ranking",old),("act088_evo_ablation",go_report))
    for directory, anchor in ancestry:
        if not all(file_sha(HERE.parent/directory/name) == v for name,v in anchor["inputs"]["software_sha256"].items()):
            raise ValueError(f"immutable inherited code in {directory} changed")
    return dot_l2(dot), old


def run_canary(out, mapping):
    state, entries, _, counts, probes, _ = bind_sources(out/"_binding")
    prices, market, breadth, proof = source.collect(state,entries,counts,mapping,3,canary=True)
    cases = fixture_tests()
    prior_habits = prev.fixture_tests()
    opportunities = 0
    for i,n in enumerate(market["paired_counts"]):
        examples = [q["close"][i+HORIZON]/q["open"][i+1] for q in prices.values()
                    if q["buy"][i+1] and q["sell"][i+HORIZON]]
        if len(examples) != n or not np.isclose(sum(examples),market["gross"][i],rtol=1e-15,atol=1e-15):
            raise ValueError("representative endpoint benchmark differs")
        opportunities += bool(examples)
    if opportunities != 1204 or not breadth["grouped"]:
        raise ValueError("representative benchmark coverage differs")
    cases.append("exact 1204 signal dates across representative native endpoint canary")
    data = dict(status="CANARY_PASS",ACT090_cases=cases,ACT089_causal_habit_cases=prior_habits,
                source=proof,probes=probes,completed_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat())
    prev.original.write_json(out/"ACT090_CANARY.json",data)
    print(f"ACT090 CANARY PASS {len(cases)+len(prior_habits)} checks",flush=True)


def collect_breadth(breadth, days):
    return {
        "dates":days,
        "universe_symbol_counts_by_L2":breadth["source_groups"],
        "whole_A_observed":breadth["whole_valid"].tolist(),
        "whole_A_above_MA60":breadth["whole_above"].tolist(),
        "L2_daily":{k:{"observed":d.tolist(),"above_MA60":n.tolist(),"mainline_priority":breadth["hot_l2"][k].tolist()}
                    for k,(d,n) in sorted(breadth["grouped"].items())},
    }


def methodology(old):
    return {
        "source_reuse":"ACT089 validated native prefixes, CORE tape, exact All A benchmark and Dot V5-80 static L2. Reuses ACT089 fact collector and immutable ACT088 IND execution.",
        "unchanged":"IND-BASE uses original IND eligibility, D+1-open attempt, D+10 nominal sell, close retries, 3/10 L2 cap, no refill, carried-state PFT window, accounting and 20/40 bp both sides.",
        "primary_tactic":"T06 > T03 > T01 > T04 > T09 > T07A; strongest bit of multi-tactic mask. This is the first key for all arms.",
        "tie_habit":"Only within the same primary tactic, prioritize prior ACT089 HABIT eligibility (at least one 5% bullish bar and defined mature W/Y support), then descending stabilized/mature ratio, then frozen shape and code. No new name fails its gate.",
        "prior_habit_provenance":old["methodology"]["habit"],
        "anti_crowd":"Keep original rank and veto otherwise amp-qualified names in known L2 with D MA60 breadth ≥.554600. Compare 5000×above ≥2773×observed where observed >0; unknown/missing stays eligible. This is distinct from the inherited broad-market R2 gate of .554590.",
        "amplitude_band":"Keep original rank and require finite .022 ≤ D-close trailing mean daily range ≤.065. D-close data only. Lower floor is inherited.",
        "benchmark_fees":old["methodology"]["economics"],
        "risk":old["methodology"]["risk"],
        "trim":old["methodology"]["trim"],
        "scope":old["methodology"]["scope"],
    }


def compute(out, workers):
    start = time.monotonic()
    mapping, old = load_pins(out)
    state, entries, candidates, counts, probes, freeze_sha = bind_sources(out/"_binding")
    check = out/"ACT090_CANARY.json"
    if json.loads(check.read_bytes())["status"] != "CANARY_PASS":
        raise ValueError("targeted sandbox canary did not pass")
    prices, counts_all, breadth, receipt = source.collect(state,entries,counts,mapping,workers)
    days = state["dates"]
    ratios = counts_all["gross"]/counts_all["paired_counts"]
    bench = {str(bp):legacy.net_ratio(ratios,fees).tolist() for bp,fees in legacy.COSTS.items()}
    benchmark = prev.benchmark_export(days,counts_all,bench)
    if benchmark != old["benchmark"]:
        raise ValueError("ACT090 ACT089 exact All A benchmark parity failed")
    group_data = collect_breadth(breadth,days)
    if group_data != old["industry_breadth"]:
        raise ValueError("ACT090 ACT089 exact known L2 and whole market breadth parity failed")
    cohorts, heat, gate_rows = prepare(candidates,prices,mapping,breadth["grouped"],days)
    for name, label in (("baseline",BASE),("tie_habit",TIE)):
        if cohorts[label] is not candidates:
            raise ValueError(f"ACT090 {name} must retain the exact full pool")

    summaries = {"main":{},"pft":{}}
    audits = {}
    exact = []
    for bp in legacy.COSTS:
        bm = np.array(bench[str(bp)])
        for arm in ARMS:
            x = run_arm(arm,bp,days,state["breadth"],cohorts[arm],prices,mapping)
            key = f"{bp}_{arm}"
            rows = list(prev.original.daily_rows(x,days,bm))
            audit = dict(
                account_daily=rows, attempts=x["attempts"], rejected=x["rejected"],
                cash_identity_error_cny=x["largest_cash_identity_error"],terminal_positions=x["closing_inventory_count"],
                trade_delay_sessions=x["delayed_total_sessions"],shortlist_sha256=x["shortlist_sha256"],
            )
            audits[key] = audit
            if arm == BASE and audit != old["arm_and_fee_audit"][key]:
                raise ValueError(f"IND-BASE day-level or shortlist parity failed at {bp} bp")
            for window,first in (("main",FIRST),("pft",ALIGN)):
                m = legacy.summarize(x,days,bm,bp,first)
                m["top1_daily_excess_trim"] = prior.trim_excess(x,days,bm,first)
                if arm == BASE:
                    if m != old["windows"][window][str(bp)][BASE]:
                        raise ValueError(f"IND-BASE exact statistic parity failed {window}/{bp}")
                    exact.append(dict(window=window,round_trip_bp=bp,matched_fields=len(m),daily_rows=len(rows),
                                      shortlist_sha256=audit["shortlist_sha256"],status="EXACT_EQUAL"))
                summaries[window].setdefault(str(bp),{})[arm] = m
        print(f"ACT090 completed all four arms at {bp} bp",flush=True)
    if len(exact) != 4:
        raise ValueError("missing baseline parity cross-product")

    evidence_columns = ["D","frozen_CORE","base_amp_eligible","habit_priority_before_slots","unknown_or_unobserved_L2",
                        "anti_crowd_removals","amp_band_removals","known_L2_equals_crowd_threshold","amplitude_equals_upper_threshold"]
    result = dict(
        task="ACT-090",status="COMPUTED_SELF_QA_PASS",**GUARDS,
        inputs=dict(
            **state["pins"],ACT089_report_sha256=OLD_SHA,ACT089_code_sha256=old["inputs"]["software_sha256"],
            ACT088_frozen_IND_tape_sha256=freeze_sha,Dot_V580_file_id=DOT_ID,Dot_V580_sha256=DOT_SHA,
            contract_sha256=file_sha(out/CONTRACT),software_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))},
            frozen_core_candidates=sum(counts.values()),candidate_symbols=len(counts),
        ),
        qa=dict(source=receipt,probes=probes,canary_sha256=file_sha(check),primary_tactic_first=list(TACTIC_ORDER),
                ACT089_IND_BASE_exact_parity=exact,ACT089_AllA_exact_parity=True,ACT089_L2_breadth_exact_parity=True,
                TIE_HABIT_pool_unchanged=True,additional_filters_applied_only_to_respective_arms=True),
        methodology=methodology(old),windows=summaries,benchmark=benchmark,arm_and_fee_audit=audits,
        arm_daily_columns=old["arm_daily_columns"],
        gate_evidence={"columns":evidence_columns,"rows":gate_rows,
                       "totals":{k:int(sum(v[i] for v in gate_rows)) for i,k in enumerate(evidence_columns) if i}},
        industry_crowding={
            "threshold":.5546,"numerator_multiplier":5000,"denominator_multiplier":2773,"dates":days,
            "legacy_R2_market_threshold":legacy.R2_HIGH_THRESHOLD,"unknown":"RETAIN",
            "ACT089_breadth_reproduction_sha256":old["inputs"]["software_sha256"]["features.py"],
            "L2_daily":{k:{"observed":d.tolist(),"above_MA60":n.tolist(),"veto":heat[k].tolist()}
                        for k,(d,n) in sorted(breadth["grouped"].items())},
        },
        resources=dict(wall_seconds=time.monotonic()-start,workers=workers,
                       max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    prev.original.write_json(out/(OUT_STEM+".json"),result)
    prev.original.write_new(out/(OUT_STEM+".md"),report_md(result))
    for arm in ARMS:
        a = summaries["pft"]["40"][arm]
        values = [a[k] for k in ("net_return_T10","excess_vs_all_A_T10","ES05_daily_T10","MaxDD",
                                  "max_single_L2_slot_fraction")]
        values.append(a["top1_daily_excess_trim"]["trimmed_excess_T10"])
        print(arm,*(f"{v:.6%}" for v in values),flush=True)


def report_md(data):
    md = [
        "# ACT-090 · IND 战法内排序及风险阈值消融",
        "",
        "四臂均把 T06、T03、T01、T04、T09、T07A 的原优先级放在排序首位。IND-BASE 保持 ACT089 原样并逐值复核两费率、两窗口和对应 1,214 日账。全 A 基准与原 ACT089 完全一致。",
        "",
    ]
    for window,title in (("pft","PFT 对齐窗 2020-01-17 至 2023-12-29"),
                         ("main","主窗 2019-01-02 至 2023-12-29")):
        md += [f"## {title}","",
               "| 往返 | 版本 | T+10净收益 | 同日全A | 超额 | 去Top1%超额 | 日ES05 | MaxDD | 单L2占槽 | 单L2净值权重 | 配对日 / 剔除日 |",
               "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for fee in ("40","20"):
            for arm in ARMS:
                m = data["windows"][window][fee][arm]
                t = m["top1_daily_excess_trim"]
                nums = [m[k] for k in ("net_return_T10","benchmark_T10","excess_vs_all_A_T10")]
                nums += [t["trimmed_excess_T10"]]
                nums += [m[k] for k in ("ES05_daily_T10","MaxDD","max_single_L2_slot_fraction","max_single_L2_nav_weight")]
                md.append("| "+" | ".join([fee+"bp",arm,*[f"{n:.4%}" for n in nums],
                                            f"{t['paired_days']} / {t['count_removed']}"])+" |")
        md.append("")
    g = data["gate_evidence"]["totals"]
    p = data["qa"]["source"]
    md += [
        "## 口径与验收",
        "",
        "- V4.2-TIE-HABIT 只在同一主战法内优先有近期 5% 阳线且已知企稳率的候选，按 ACT089 已成熟 W/Y 支撑率降序。中性或同分者保持原形态和代码顺序，合格池保持原样。",
        f"- V4.2-ANTI-CROWD 在 D 收盘剔除已知 L2 行业站上 MA60 比例达到 55.46% 的候选，恰等阈值也剔除，共 {g['anti_crowd_removals']:,} 个合格候选股日。缺失分类或分母的 {g['unknown_or_unobserved_L2']:,} 个合格股日维持资格。全市场 R2 原阈值 55.459% 单独保留。",
        f"- V4.2-AMP-BAND 将有限的 60 根有效日线平均振幅限制在 2.2% 至 6.5%，两端纳入。原合格池剔除 {g['amp_band_removals']:,} 个股日。",
        "- T+10 配对超额、去 Top1%、日 ES05、账户 MaxDD 和 L2 槽位口径与 ACT089 一致。日 ES05 取组合净收益最差 5% 信号日均值。去 Top1% 按配对日超额降序剔除向上取整的 1%，并列先剔历日较早者。PFT 窗携带主窗账户状态。",
        f"- 单次读取 {p['symbols']:,} 个锁定日线前缀，共 {p['actual_prefix_bytes']:,} B，最晚记录 {p['latest_record_date']}。2024–2026 行情读取 0 B，S_FIT=0，B_FIT=0，RESEARCH_ONLY=true，PRODUCTION_ALLOWED=false，orders_sent=false。",
        "- 仅用于已研究历史样本的影子对照。历史一字板仍采用冻结日线代理，行业标签为明确授权的静态回溯标签。",
    ]
    return "\n".join(md)+"\n"


def main():
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--workers",type=int,default=10)
    options=p.add_mutually_exclusive_group()
    options.add_argument("--profile",action="store_true")
    options.add_argument("--canary",action="store_true")
    x=p.parse_args()
    out=x.out.resolve()
    if x.profile:
        print(sandbox(out))
        return
    if x.canary:
        mapping,_ = load_pins(out)
        run_canary(out,mapping)
    else:
        if not 1<=x.workers<=14:
            raise ValueError("worker pool outside verified 1..14 bound")
        compute(out,x.workers)


if __name__ == "__main__":
    main()
