"""Run frozen ACT091 0-FIT ablation using one approved ACT089 native prefix pass."""
import argparse
from collections import Counter
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import resource
import time
from zoneinfo import ZoneInfo

import numpy as np

from elite_gates import (
    AMP_BASE, ARMS, COLD, HERE, TIE_BASE, act090, classify, fixture_tests,
    legacy, regime_key, run_arm,
)
import run_tie as prior
from bound_data import ALIGN, DOT_ID, DOT_SHA, FIRST, HORIZON, LAST, bind_sources, dot_l2, file_sha

BASE_COMMIT = "d757f6e8826a11011eddef01c7e628b0f5dd5612"
ACT090_RUN = "ACT090_V4_2_TIE_20261202.ZCY2ykBB"
ACT090_REPORT = "ACT090_V4_2_TIE_CROWDING_AMPLITUDE_ABLATION_20261202.json"
ACT090_SHA = "00889543ee7675eec0b67c3b80e9b3c713b3f5e593a73edfa8e60ceb68e78e70"
OUT_STEM = "ACT091_V4_2_ELITE_REGIME_ABLATION_20261202"
CONTROL = {TIE_BASE:act090.TIE, AMP_BASE:act090.BAND}
CONTRACT = "ACT091_EXECUTION_CONTRACT.json"
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False)


def old_path(out):
    return out.parent/ACT090_RUN/ACT090_REPORT


def sandbox(out):
    old = json.dumps(str(old_path(out)),ensure_ascii=False)
    src = json.dumps(str(HERE),ensure_ascii=False)
    return prior.sandbox(out) + f"\n(allow file-read-data (literal {old}) (subpath {src}))"


def load_pins(out):
    c = json.loads((out/CONTRACT).read_bytes())
    if not (c["task"] == "ACT-091" and c["baseline_commit"] == BASE_COMMIT
            and all(c["guards"].get(k) == v for k,v in GUARDS.items() if k != "buy_gate_updated")
            and c["guards"]["market_data_last_session"] == "2023-12-29"
            and c["source"]["ACT090_result_sha256"] == ACT090_SHA
            and c["source"]["dot_v580_static_projection_sha256"] == DOT_SHA
            and tuple(c["rules"]["arms"]) == ARMS and tuple(c["rules"]["tactic_priority"]) == act090.TACTIC_ORDER
            and c["rules"]["slots"] == legacy.SLOTS and c["rules"]["static_L2_max_slots"] == legacy.SLOTS_PER_L2
            and c["published"] == [OUT_STEM+".json", OUT_STEM+".md"]):
        raise ValueError("ACT091 contract changed")
    act090.require_tactics()
    dot, go = prior.prev.resolve(out)
    anchors = (
        (old_path(out),ACT090_SHA,"act090_tie_crowding_amplitude"),
        (prior.old_path(out),prior.OLD_SHA,"act089_positive_ranking"),
        (go,prior.prev.GO_SHA,"act088_evo_ablation"),
    )
    evidence = []
    for p, expected, d in anchors:
        if file_sha(p) != expected:
            raise ValueError(f"validated report changed: {p.name}")
        record = json.loads(p.read_bytes())
        for py, h in record["inputs"]["software_sha256"].items():
            if file_sha(HERE.parent/d/py) != h:
                raise ValueError(f"unchanged ancestor code failed pin: {d}/{py}")
        evidence.append(record)
    return dot_l2(dot), evidence[0], evidence[1]


def check_canary(out, mapping):
    state, entries, _, counts, probes, _ = bind_sources(out/"_binding")
    prices, market, breadth, proof = act090.source.collect(state,entries,counts,mapping,3,canary=True)
    cases = fixture_tests() + act090.fixture_tests() + prior.prev.fixture_tests()
    observed = 0
    for i,n in enumerate(market["paired_counts"]):
        pairs = [p["close"][i+HORIZON]/p["open"][i+1] for p in prices.values()
                 if p["buy"][i+1] and p["sell"][i+HORIZON]]
        if len(pairs) != n or not np.isclose(sum(pairs),market["gross"][i],atol=1e-15,rtol=1e-15):
            raise ValueError("inherited three-stock date benchmark changed")
        observed += bool(pairs)
    if observed != 1204 or not breadth["grouped"]:
        raise ValueError("representative market coverage changed")
    cases.append("1204 complete benchmark dates on three locked native fixtures")
    outdata = dict(status="CANARY_PASS",cases=cases,source=proof,probes=probes,
                   completed_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat())
    prior.prev.original.write_json(out/"ACT091_CANARY.json",outdata)
    print(f"ACT091 CANARY PASS {len(cases)} checks",flush=True)


def regime_evidence(days, breadth, band, prices):
    cold = Counter()
    changes = 0
    ordinary_checks = 0
    rows = []
    key = regime_key(prices,breadth)
    ordinary = act090.tie_key(prices)
    for d, day in enumerate(days):
        regime = classify(breadth[d])
        c = Counter()
        for order in band[d]:
            p = prices[order[1]]
            if not act090.amplitude_band(p["amplitude"][d]):
                continue
            old = ordinary(order)
            new = key(order)
            if old[0] != new[0]:
                raise ValueError("REGIME changed primary tactic")
            if regime == "COLD":
                changes += old != new
            elif old == new:
                ordinary_checks += 1
            else:
                raise ValueError("non-cold regime key did not equal ELITE")
            c["band_eligible"] += 1
            if p["mature60"][d] > 0:
                c["observable_mature_support"] += 1
                c["observable_without_big_yang"] += int(p["big_yang20"][d] <= 0)
            else:
                c["support_undefined"] += 1
        rows.append([day,float(breadth[d]) if isfinite(breadth[d]) else None,regime,
                     c["band_eligible"],c["observable_mature_support"],c["observable_without_big_yang"],c["support_undefined"]])
        if regime == "COLD":
            cold.update(c)
    return dict(
        source="Frozen ACT090 broad-market D-close MA60 breadth from inherited ACT084/Step1B state, identical input to R2",
        cold_threshold=COLD,comparison="strict_lt",days_by_regime=dict(Counter(r[2] for r in rows)),
        cold_candidate_totals=dict(cold),cold_key_changes=changes,ordinary_exact_key_checks=ordinary_checks,
        daily_columns=["D","breadth","regime","band_eligible_before_slots_and_incumbents",
                       "support_observable","support_observable_without_big_yang","support_undefined"],
        daily=rows,
    )


def methodology(old):
    return {
        "unchanged":"All arms share original IND execution: D+1-open attempt, D+10 nominal sell, close retries, three of ten L2 slots, no refill, carried-state PFT window, and prior fee accounting.",
        "primary_tactic":old["methodology"]["primary_tactic"],
        "tiebreak":old["methodology"]["tie_habit"],
        "amplitude_band":old["methodology"]["amplitude_band"],
        "controls":{"TIE-BASE":"ACT090 V4.2-TIE-HABIT, only its inherited lower amplitude floor",
                    "AMP-BASE":"ACT090 V4.2-AMP-BAND, unchanged primary tactic and original shape/code tie"},
        "elite":"Both existing gates: identical ACT090 AMP-BAND candidate eligibility plus the ACT090 TIE-HABIT same-tactic order. No extra sizing or concentration rules.",
        "elite_regime":"ELITE eligibility. Below .20 in D-close full-market MA60 breadth, prioritize defined mature W/Y support and rank its stabilization ratio descending even if there were no +5% big-yang bars; ties and undefined use original shape/code. At .20 or above and when breadth is unknown, use identical ELITE TIE-HABIT ranking. Tactic remains first in every case.",
        "breadth_source":"Use exactly state[breadth], the locked ACT090 full-market R2 feature. Do not use alternative L2-group reconstructed market breadth or future observations.",
        "benchmark_fees":old["methodology"]["benchmark_fees"],
        "risk":old["methodology"]["risk"],
        "trim":old["methodology"]["trim"],
        "scope":old["methodology"]["scope"],
    }


def compute(out, mapping, old, before, workers):
    start = time.monotonic()
    state, entries, candidates, counts, probes, freeze_sha = bind_sources(out/"_binding")
    check = out/"ACT091_CANARY.json"
    if json.loads(check.read_bytes())["status"] != "CANARY_PASS":
        raise ValueError("required three-symbol causal canary missing")
    prices, market, breadth, receipt = act090.source.collect(state,entries,counts,mapping,workers)
    days = state["dates"]
    d_close = state["breadth"]
    ratios = market["gross"]/market["paired_counts"]
    bench = {str(bp):legacy.net_ratio(ratios,fees).tolist() for bp,fees in legacy.COSTS.items()}
    benchmark = prior.prev.benchmark_export(days,market,bench)
    if benchmark != old["benchmark"] or benchmark != before["benchmark"]:
        raise ValueError("exact same-day AllA benchmark lineage failed")
    groups = prior.collect_breadth(breadth,days)
    if groups != before["industry_breadth"]:
        raise ValueError("inherited L2 or alternate breadth collateral changed")
    cohorts, _, gate_rows = act090.prepare(candidates,prices,mapping,breadth["grouped"],days)
    if gate_rows != old["gate_evidence"]["rows"]:
        raise ValueError("ACT090 candidate eligibility changed")
    band = cohorts[act090.BAND]
    regimes = regime_evidence(days,d_close,band,prices)

    results = {"main":{},"pft":{}}
    audits = {}
    exact = []
    for bps in legacy.COSTS:
        bm = np.array(bench[str(bps)])
        for arm in ARMS:
            book = run_arm(arm,bps,days,d_close,candidates,band,prices,mapping)
            rows = list(prior.prev.original.daily_rows(book,days,bm))
            audit = dict(
                account_daily=rows,attempts=book["attempts"],rejected=book["rejected"],
                cash_identity_error_cny=book["largest_cash_identity_error"],
                terminal_positions=book["closing_inventory_count"],trade_delay_sessions=book["delayed_total_sessions"],
                shortlist_sha256=book["shortlist_sha256"],
            )
            audits[f"{bps}_{arm}"] = audit
            if arm in CONTROL and audit != old["arm_and_fee_audit"][f"{bps}_{CONTROL[arm]}"]:
                raise ValueError(f"{arm} control 1214-day ledger or shortlist changed at {bps}bp")
            for window,first in (("main",FIRST),("pft",ALIGN)):
                m = legacy.summarize(book,days,bm,bps,first)
                m["top1_daily_excess_trim"] = act090.prior.trim_excess(book,days,bm,first)
                if arm in CONTROL:
                    orig = old["windows"][window][str(bps)][CONTROL[arm]]
                    if m != orig:
                        raise ValueError(f"{arm} control exact metrics changed at {bps}bp in {window}")
                    exact.append(dict(arm=arm,prior_label=CONTROL[arm],bp=bps,window=window,
                                      matched_fields=len(m),daily_rows=len(rows),status="EXACT_EQUAL",
                                      shortlist_sha256=audit["shortlist_sha256"]))
                results[window].setdefault(str(bps),{})[arm] = m
        print(f"ACT091 complete 4 arms at {bps} bp",flush=True)
    if len(exact) != 8:
        raise ValueError("incomplete exact control audit")

    artifact = dict(
        task="ACT-091",status="COMPUTED_SELF_QA_PASS",**GUARDS,
        inputs=dict(
            **state["pins"],ACT090_report_sha256=ACT090_SHA,
            ACT090_code_sha256=old["inputs"]["software_sha256"],ACT089_report_sha256=prior.OLD_SHA,
            ACT088_frozen_IND_tape_sha256=freeze_sha,Dot_V580_file_id=DOT_ID,Dot_V580_sha256=DOT_SHA,
            contract_sha256=file_sha(out/CONTRACT),software_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))},
            frozen_core_candidates=sum(counts.values()),candidate_symbols=len(counts),
        ),
        qa=dict(
            source=receipt,probes=probes,canary_sha256=file_sha(check),primary_tactic_first=list(act090.TACTIC_ORDER),
            ACT090_control_results_exact_parity=exact,ACT090_AllA_exact_parity=True,
            ACT090_candidate_eligibility_exact_parity=True,ACT089_L2_and_market_collateral_exact_parity=True,
            same_amp_band_universe_for_AMP_BASE_ELITE_REGIME=True,
        ),
        methodology=methodology(old),windows=results,benchmark=benchmark,arm_and_fee_audit=audits,
        arm_daily_columns=old["arm_daily_columns"],regime_evidence=regimes,
        resources=dict(wall_seconds=time.monotonic()-start,workers=workers,
                       max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    prior.prev.original.write_json(out/(OUT_STEM+".json"),artifact)
    prior.prev.original.write_new(out/(OUT_STEM+".md"),report_md(artifact))
    for win, fees in results.items():
        for a in ARMS:
            m=fees["40"][a]
            nums = [m[k] for k in ("net_return_T10","excess_vs_all_A_T10","ES05_daily_T10","MaxDD",
                                  "account_CAGR","max_single_L2_slot_fraction")]
            nums += [m["top1_daily_excess_trim"]["trimmed_excess_T10"]]
            print(win,a,*(f"{v:.6%}" for v in nums),flush=True)


def report_md(data):
    md = [
        "# ACT-091 · V4.2-ELITE 组合及低广度排序消融",
        "",
        "两控制臂逐值复现 ACT090 的 TIE-HABIT 和 AMP-BAND，两档费率和两窗口的指标、1,214 日账和选单均一致，固定同日全 A 基准一致。",
        "",
    ]
    for win,title in (("pft","PFT 对齐窗 2020-01-17 至 2023-12-29"),("main","主窗 2019-01-02 至 2023-12-29")):
        md += [f"## {title}","",
               "| 往返 | 版本 | T+10净收益 | 同日全A | 超额 | 去Top1%超额 | 日ES05 | MaxDD | CAGR | 单L2占槽 | 配对日 / 剔除日 |",
               "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for bp in ("40","20"):
            for arm in ARMS:
                m = data["windows"][win][bp][arm]
                t = m["top1_daily_excess_trim"]
                nums = [m[k] for k in ("net_return_T10","benchmark_T10","excess_vs_all_A_T10")]
                nums += [t["trimmed_excess_T10"]]
                nums += [m[k] for k in ("ES05_daily_T10","MaxDD","account_CAGR","max_single_L2_slot_fraction")]
                formatted = [f"{v:.4%}" for v in nums]
                md.append("| "+" | ".join([bp+"bp",arm,*formatted,f"{t['paired_days']} / {t['count_removed']}"])+" |")
        md.append("")
    q = data["qa"]["source"]
    g = data["regime_evidence"]
    md += [
        "## 口径与验收",
        "",
        "- 所有臂的首键均为 T06、T03、T01、T04、T09、T07A，保留固定十槽、同 L2 最多三槽及开仓、到期退出和未成交顺延规则。",
        "- TIE-BASE 沿用原 IND 振幅下限和同主战法 HABIT 顺序。AMP-BASE 使用完整 [2.2%, 6.5%] 振幅带并沿用原形态及代码顺序。ELITE 把完整振幅带与同主战法 HABIT 顺序结合。",
        "- ELITE-REGIME 使用相同完整振幅带。原全市场 D 收盘 MA60 广度严格低于 20% 时，同一主战法优先已观测 W/Y 支撑率并按企稳率降序，无需大阳线。缺失企稳率为中性并排在已观测者之后，分数相等时沿用原形态及代码顺序。等于或高于 20% 与未知广度都使用普通 ELITE 顺序。",
        f"- 主窗低广度 {g['days_by_regime'].get('COLD',0)} 日，普通 {g['days_by_regime'].get('NORMAL',0)} 日，未知 {g['days_by_regime'].get('UNKNOWN_FALLBACK',0)} 日。只使用 ACT090 原 R2 全市场广度，无额外行业门控。",
        "- 20bp 为买入 5bp 和卖出 15bp，40bp 为买入 10bp 和卖出 30bp。日 ES05 为最差 5% 配对信号日净收益平均，CAGR 与 MaxDD 使用带仓净值路径。去 Top1% 按日配对超额删除最高的向上取整 1% 日，并列时先删较早信号日。PFT 为主窗实跑带仓切片。",
        f"- 读取 {q['symbols']:,} 个核准日线前缀，共 {q['actual_prefix_bytes']:,} B，最晚 {q['latest_record_date']}。2024–2026 行情读取 0 B，S_FIT=0，B_FIT=0，RESEARCH_ONLY=true，PRODUCTION_ALLOWED=false，orders_sent=false。",
        "- 仅用于已研究历史样本的研究对照。行业使用授权的静态回溯标签，一字板、停牌及终止日期采用原冻结代理。",
    ]
    return "\n".join(md)+"\n"


def main():
    p=argparse.ArgumentParser()
    p.add_argument("out",type=Path)
    p.add_argument("--workers",type=int,default=10)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--profile",action="store_true")
    mode.add_argument("--canary",action="store_true")
    a=p.parse_args()
    out=a.out.resolve()
    if a.profile:
        print(sandbox(out))
        return
    if not 1<=a.workers<=14:
        raise ValueError("worker count outside allowed compute envelope")
    mapping,old,before=load_pins(out)
    if a.canary:
        check_canary(out,mapping)
    else:
        compute(out,mapping,old,before,a.workers)


if __name__ == "__main__":
    main()
