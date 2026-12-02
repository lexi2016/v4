"""Execute one ACT-088-GO report from the four fixed predeclared arms."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

from bound_data import (
    ALIGN, ALLOWED_NATIVE, DOT_ID, DOT_SHA, FIRST, HERE, HORIZON, LAST, PREDECESSOR,
    benchmark_outcomes, bind_sources, causal_features, dot_l2, file_sha, load_prices, module_refs,
)
from simulation import (
    ARMS, COSTS, PULLBACK_MASK, net_ratio, run_book, shortlist, summarize,
)

GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              orders_sent=False, buy_gate_updated=False)
REPORT_JSON = "ACT088_GO_V4_2_EVO_ABLATION_20261202.json"
REPORT_MD = "ACT088_GO_V4_2_EVO_ABLATION_20261202.md"

# Source paths are explicit. The inherited source kernel runs inside this
# sandbox under the same prefix controls as Step 1B and ACT084.
def sandbox(out):
    base = out.parent.parent
    old = base / PREDECESSOR
    native_root = Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据"
                       "/runtime/cache/data_layer_daily_formula_increment_update_v1/native_archive_members")
    pinned = [
        old / n for n in ("X_FREEZE.json", "METHOD_FREEZE.json", "Y_IMPLEMENTATION_FREEZE.json", "FROZEN_SIGNAL_INPUTS.zip")
    ]
    step1 = base / "ACT078_STEP1B_20261129" / "full"
    pinned.extend(step1 / n for n in ("ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip",
                                     "NATIVE_PREFIX_INDEX.json", "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json"))
    pinned.append(base / "ACT081_IS_OUTCOME_20261130.Ho1ibiXR" / "ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip")
    act082 = base / "ACT082_MULTI_TACTIC_20261130.e3BUPBcT"
    for n in ("ACT082_MULTI_TACTIC_PERCENTILE_BACKTEST_PACK_20261130.zip", "STAGE_A_FEATURES.zip"):
        pinned.append(act082 / n)
    act083 = base / "ACT083_GOLDEN_PORTFOLIO_20261201.ZYdBOoer"
    for n in ("ACT083_GOLDEN_PORTFOLIO_BACKTEST_AND_RADAR_PACK_20261201.zip", "STAGE_A_FEATURES.zip"):
        pinned.append(act083 / n)
    subdirs = [HERE.parent / d for d in (
        "act081_is_outcome", "act082_multi_tactic", "act083_golden_portfolio", "act084_refined_account",
        HERE.name,
    )]
    subdirs.extend([native_root / ALLOWED_NATIVE, out,
                    Path("/Users/lexi/Library/Application Support/com.lexi.v4.local/runtime")])
    reads = [f"(literal {json.dumps(str(p), ensure_ascii=False)})" for p in pinned]
    reads.extend(f"(subpath {json.dumps(str(p), ensure_ascii=False)})" for p in subdirs)
    quoted_out = json.dumps(str(out), ensure_ascii=False)
    return "\n".join([
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        f"(allow file-write* (subpath {quoted_out}))",
        "(deny file-read-data (subpath \"/Users/lexi\") (subpath \"/Volumes\"))",
        "(allow file-read-data " + " ".join(reads) + ")",
    ])


def write_new(path, body):
    with path.open("x", encoding="utf-8") as f:
        f.write(body)


def write_json(path, value):
    write_new(path, json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n")


def synthetic_checks():
    _, native = module_refs()
    q = np.zeros(110, dtype=native.NATIVE)
    for field, price in (("open",100), ("close",102), ("high",105), ("low",98)):
        q[field].fill(price)
    q["volume"].fill(100)
    q["volume"][81] = 250
    q["close"][81] = 99
    f = causal_features(q, np.ones(110), np.arange(110), 110, 0)
    partial = causal_features(q[:81], np.ones(81), np.arange(81), 81, 0)
    if not (np.array_equal(f["s1_recent"][:81],partial["s1_recent"])
            and not f["s1_recent"][80] and all(f["s1_recent"][81:91]) and not f["s1_recent"][91]
            and np.isclose(f["leg"][81],1.3) and np.isclose(f["amplitude"][80],7/102)):
        raise ValueError("S1/volume/amplitude time-boundary fixture failed")

    size=13
    active = np.ones(size, dtype=bool)
    blocked = np.zeros(size, dtype=bool)
    m = dict(open=np.full(size, 100.),close=np.full(size, 105.),good=active,buy=active,sell=active,
             one_price_up=blocked,amplitude=np.full(size,.022),leg=np.full(size,.85),
             s1_recent=blocked,qgqm_known=active)
    c = "600000.SH"
    p = {c:m, "600001.SH":m}
    con = {c:"BANK","600001.SH":"TELECOM"}
    batch=[(0,c,PULLBACK_MASK,.02),(0,"600001.SH",PULLBACK_MASK,.03)]
    cases = ["S1 D-inclusive ten-session boundary", "S1 prefix causality", "leg ratio and amplitude units"]
    enough = shortlist(batch, 0, {"600010.SH":None,"600011.SH":None,"600012.SH":None},
                       p, dict(con, **{"600010.SH":"BANK","600011.SH":"BANK","600012.SH":"BANK"}),
                       {}, True, True, Counter())
    if [x[1] for x in enough] != ["600001.SH"]:
        raise ValueError("industry cap did not include incumbent positions")
    if shortlist(batch[:1], 10, {}, p, con, {c:0}, False, True, Counter()):
        raise ValueError("cooldown did not include the tenth subsequent session")
    if not shortlist(batch[:1], 11, {}, p, con, {c:0}, False, True, Counter()):
        raise ValueError("cooldown exceeded exactly ten subsequent sessions")
    signal = [batch[:1]] + [[] for _ in range(size-1)]
    breadth = np.r_[.4,.6,np.full(size-2,.6)]
    x = run_book("V4.1-BASE", 40, list(range(size)), breadth, signal, p, con)
    if not (x["closed"][0][:2] == (0,10) and x["attempts"]["BOUGHT"] == 1
            and np.isclose(x["nominal"][0][0][1],105*.997/(100*1.001)-1)):
        raise ValueError("literal expiry, original BASE ranking or bilateral fee parity failed")
    no_d = active.copy()
    no_d[0] = False
    ratio, at_d, at_open, can_buy, eligible = benchmark_outcomes(dict(m,good=no_d))
    if at_d[0] or not (at_open[0] and can_buy[0] and eligible[0] and ratio[0] == 1.05):
        raise ValueError("benchmark improperly requires observed D bar for D+1 entry")
    cases.extend(["incumbent L2 cap", "ten subsequent cooldown sessions", "D+1 opening/D+10 close",
                  "no inherited HIGH early exit in GO", "40bp buy/sell returns", "same-open benchmark without D bar"])
    return cases


def canary(state, entries, counts, mapping, out):
    prices, ref, receipt = load_prices(state, entries, counts, 3, canary=True)
    cases = synthetic_checks()
    opportunities = 0
    for d, n in enumerate(ref["paired"]):
        trial = [q["close"][d+HORIZON]/q["open"][d+1] for q in prices.values()
                 if q["buy"][d+1] and q["sell"][d+HORIZON]]
        if n != len(trial) or not np.isclose(ref["sum_gross_ratio"][d],sum(trial),rtol=1e-15,atol=1e-15):
            raise ValueError("independent daywise benchmark canary reconciliation failed")
        opportunities += bool(trial)
    if opportunities <= 1000 or any(code not in mapping for code in prices):
        raise ValueError("insufficient representative canary coverage")
    cases.append("direct all-A canary on three authorized symbols and all dates")
    write_json(out / "GO_CANARY.json", dict(status="CANARY_PASS",probes=cases,
                                           source=receipt,benchmark_days_tested=opportunities))
    print(f"GO CANARY PASS {len(cases)} cases, {opportunities} dates", flush=True)


def methodology():
    return {
        "signal": "ACT084 immutable MODE_A_CORE materialized mask and priority with D-close signals and exact .554590 HIGH gate; GO does not inherit HIGH forced exit.",
        "entry": "D+1 open from frozen ranked D-close shortlist, no refill. Positive traded quote and directional H=L proxy checked identically for benchmark and arm.",
        "sell": "Nominal D+10 close eligibility; if account close is blocked retry legal later close, with all residual marked to last valid in-domain close. Primary paired metric only actual buys with exact nominal close eligibility.",
        "cost": {"20bp_total": {"buy_bp": 5, "sell_bp": 15}, "40bp_total": {"buy_bp": 10, "sell_bp": 30},
                 "net_formula": "(sell_close / buy_open) * (1 - sell_fee) / (1 + buy_fee) - 1"},
        "benchmark": "Equal weight the frozen SH/SZ Main+ChiNext source population over the same D+1 open and D+10 close. Requires both executable proxy endpoints only, without a D trading-bar gate, candidate filter, market-HIGH filter or separate listing gate. Suspended D stocks and newly observed stocks qualify if endpoints pass. Average benchmark on each arm's matched dates.",
        "features": {"amplitude": "Mean adjusted (H-L)/previous comparable adjusted close on 60 latest valid stock trading observations, threshold 2.2%.",
                     "S1": "Any occurrence in latest 10 market sessions including D. Volume ≥2.5× median of prior 20 valid stock traded volume values and either bearish body or upper wick ≥45% of range. Unknown history fails gate.",
                     "leg": "Mean volume of last 5 valid stock trading observations / preceding 15 ≤0.85. Otherwise remove T01/T03/T06 legs only and rerank by original mechanical mask priority.",
                     "cooldown": "Following 10 market sessions after actual D-close shortlist placement; applies if entry blocked."},
        "cap": "A maximum of three nominal slots of ten per static L2 including positions already held and planned entries. Unknown classifications pool in one explicit UNKNOWN_L2 bucket rather than inferring labels.",
        "account": "1,000,000 CNY start and ten slots with fractional adjusted exposure. MaxDD on daily close NAV including initial prior anchor. PFT view inherits existing positions and cooldown and rebases to preceding close.",
        "tail": "Nominal return ES05 is mean worst ceil(5%×N) matched daily portfolio outcomes; trade ES05 and NAV daily ES05 are separate fields.",
        "L2_measure": "Headline is maximum simultaneous industry positions divided by ten slots, tracked at opening and close for every date. Separate maximum marked industry value / account NAV.",
        "historical_scope": "2019–2023 in sample, exact permitted financial source byte prefixes with earlier in-domain indicator warm-up. The static Dot symbol/L2 map is an explicitly authorized retrospective label map; no announcement, calendar event or seasonality inputs.",
        "execution_limit": "One-price up/down determinations are legacy positive-volume whole-bar direction proxies, not official historical exchange limit flags or proof of execution.",
    }


def daily_rows(result, days, bench):
    for i,(nav,slots,l2,weight,weight_l2,unknown,hold) in enumerate(result["daily"]):
        r = result["nominal"][i]
        ba = bench[i] if i < len(bench) else np.nan
        mean = sum(x[1] for x in r)/len(r) if r else None
        yield [days[i],nav,slots,l2,weight,weight_l2,unknown,hold,result["selected_per_day"][i],
               result["bought_per_d"][i],len(r),mean,float(ba) if np.isfinite(ba) else None]


def generate(out, workers):
    start = time.monotonic()
    state, entries, candidates, counts, probes, freeze_sha = bind_sources(out)
    mapping = dot_l2(out / "dot_v580_binding.json")
    path = out / "GO_CANARY.json"
    c = json.loads(path.read_bytes())
    if c["status"] != "CANARY_PASS":
        raise ValueError("real-source singleton/canary did not attest PASS")
    prices, ref, read_receipt = load_prices(state, entries, counts, workers)
    main = state["dates"]
    breadth = state["breadth"]
    if set(prices) != set(counts):
        raise ValueError("bound engine did not build all CORE candidate quotes")
    gross = ref["sum_gross_ratio"]/ref["paired"]
    summaries = {"main": {}, "pft": {}}
    full_tapes = {}
    price_cost = {}
    for bp, fees in COSTS.items():
        bench = net_ratio(gross, fees)
        price_cost[str(bp)] = bench.tolist()
        for arm in ARMS:
            data = run_book(arm,bp,main,breadth,candidates,prices,mapping)
            key = str(bp) + "_" + arm
            full_tapes[key] = dict(
                account_daily=list(daily_rows(data,main,bench)), attempts=data["attempts"],
                rejected=data["rejected"], cash_identity_error_cny=data["largest_cash_identity_error"],
                terminal_positions=data["closing_inventory_count"], trade_delay_sessions=data["delayed_total_sessions"],
                shortlist_sha256=data["shortlist_sha256"],
            )
            for view, first in (("main",FIRST),("pft",ALIGN)):
                summaries[view].setdefault(str(bp),{})[arm] = summarize(data,main,bench,bp,first)
    for arm in ARMS:
        if full_tapes[f"20_{arm}"]["shortlist_sha256"] != full_tapes[f"40_{arm}"]["shortlist_sha256"]:
            # Costs can change affordable fills and thus incumbent states, but
            # report that explicitly instead of treating it as a hidden cross-cost fit.
            full_tapes[f"40_{arm}"]["cross_cost_shortlist_parity"] = False
        else:
            full_tapes[f"40_{arm}"]["cross_cost_shortlist_parity"] = True

    result = dict(
        task="ACT-088-GO", status="COMPUTED_SELF_QA_PASS", **GUARDS,
        guard_receipt=dict(probes=probes, **read_receipt, canary_sha256=file_sha(path)),
        inputs=dict(
            GO_contract_sha256=file_sha(out/"GO_EXECUTION_CONTRACT.json"), **state["pins"],
            ACT084_frozen_signal_input_sha256=freeze_sha, ACT083_tape_sha256=state["act083_tape_sha"],
            ACT082_feature_sha256=state["act082_feature_sha256"],
            dot_static_l2_file_id=DOT_ID, dot_static_l2_sha256=DOT_SHA, dot_projected_columns=["symbol","l2"],
            core_pre_ablation_signals=sum(counts.values()), core_signal_dates=sum(map(bool,candidates)),
            core_symbol_count=len(counts), mapped_core_symbols=sum(k in mapping for k in counts),
            unmapped_core_symbols=sum(k not in mapping for k in counts),
            software_sha256={p.name:file_sha(p) for p in sorted(HERE.glob("*.py"))},
        ),
        methodology=methodology(), windows=summaries, arm_and_fee_audit=full_tapes,
        arm_daily_columns=["D","NAV","largest_L2_slots","largest_slots_L2","largest_L2_NAV_weight","largest_weight_L2",
                           "unknown_L2_slots","open_positions_at_close","shortlisted","bought","nominal_exit_count",
                           "signal_equal_net","same_signal_all_A_net"],
        benchmark=dict(
            signal_dates=main[:-HORIZON],raw_covered_counts=ref["covered_at_signal"].tolist(),
            entry_observed_counts=ref["observed_opening"].tolist(),buyable_counts=ref["buyable"].tolist(),
            paired_counts=ref["paired"].tolist(),paired_without_D_bar=ref["paired_without_D_bar"].tolist(),
            net_by_cost=price_cost,
        ),
        resource=dict(wall_seconds=time.monotonic()-start,workers=workers,max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
    )
    write_json(out/REPORT_JSON,result)
    write_new(out/REPORT_MD, summarize_md(result))
    print("GO COMPUTED_SELF_QA_PASS 4 arms × 2 fee levels × 2 windows", flush=True)
    for arm, m in summaries["main"]["40"].items():
        print(arm,*(f"{m[k]:.6%}" for k in ["net_return_T10","excess_vs_all_A_T10","ES05_daily_T10","MaxDD",
                                           "max_single_L2_slot_fraction"]),flush=True)


def summarize_md(r):
    lines = [
        "# ACT-088-GO 四臂消融实测",
        "",
        "本次为 2019–2023 样本内 0-FIT 对照。沿用冻结 MODE_A_CORE 候选及排序，研究分支统一在 D+1 开盘尝试买入、D+10 收盘到期，HIGH 继续禁止新信号。两档成本在策略与基准完全同扣，40bp 为买入 10bp 加卖出 30bp，20bp 为买入 5bp 加卖出 15bp。",
        "",
        "净收益为信号日等权 T+10 净收益，每只股票先等权汇总到信号日。全 A 为同一 D+1 开盘可买、D+10 收盘可卖的沪深主板及创业板等权组合，允许 D 无成交但买入日恢复，并逐臂在相同信号日对比。ES05 主列为最差 5% 配对信号日净收益的均值，逐笔 ES05 与账户日净值 ES05 另列于 JSON。MaxDD 按账户日终净值计算，集中度主列为最大单 L2 同时占用槽位数除以 10，按开仓后和收盘后最大值计。",
        "",
    ]
    for win, title in (("main","2019-01-02 至 2023-12-29"),("pft","2020-01-17 至 2023-12-29 PFT 切片")):
        lines += [f"## {title}","",
                  "| 往返成本 | 臂 | T+10净收益 | 全A | 超额 | 日ES05 | 逐笔ES05 | MaxDD | 单L2占槽 | 单L2峰值净值权重 | 配对日/笔 |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for bp, arms in r["windows"][win].items():
            for arm,m in arms.items():
                vals = [f"{m[k]:.4%}" for k in ("net_return_T10","benchmark_T10","excess_vs_all_A_T10",
                        "ES05_daily_T10","ES05_trade_T10","MaxDD","max_single_L2_slot_fraction","max_single_L2_nav_weight")]
                lines.append("| "+" | ".join([bp+"bp",arm,*vals,f"{m['signal_dates_paired']}/{m['nominal_exits']}"])+" |")
        lines.append("")
    p = r["inputs"]
    g = r["guard_receipt"]
    lines += [
        "## 样本边界与风险解释",
        "",
        f"冻结底座 {p['core_pre_ablation_signals']:,} 条 CORE 候选分布于 {p['core_signal_dates']:,} 日，涉及 {p['core_symbol_count']:,} 只股票。Dot 静态 L2 映射覆盖 {p['mapped_core_symbols']:,} 只，{p['unmapped_core_symbols']:,} 只无映射并归入显式未知组。IND 与 COMBO 对未知组也施加三槽上限。L2 是回溯分组标签，季节性和公告窗均未入模。",
        "",
        "最后十个信号日无法在域内观测完整 T+10，账户尾仓保留最后可用估值。到期卖出因停牌、报价或一字下跌约束受阻时，账户顺延至下一合法收盘，主表的固定期限指标只使用有真实域内日线的名义 T+10 代理结果。PFT 段直接切片同一账户，继承切点前已有仓位和冷却，以上一日收盘净值为锚。",
        "",
        f"单次隔离运行读取沪深主板及创业板 {g['symbols']:,} 个核准前缀，{g['actual_prefix_bytes']:,} 字节，与源账本逐成员字节和 SHA 匹配。最晚记录 {g['latest_record_date']}，2024–2026 行情读取 0 B，S_FIT=0，B_FIT=0，RESEARCH_ONLY=true，PRODUCTION_ALLOWED=false，orders_sent=false。",
        "",
        "一字板识别为继承的有成交日线 H=L 与相对前一有效复权收盘方向代理，不代表历史逐日交易所确证或真实成交。读数属于已暴露研究样本的对照，未跑独立样本外。"
    ]
    return "\n".join(lines)+"\n"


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
    if args.canary:
        state, entries, _, counts, _, _ = bind_sources(out)
        canary(state,entries,counts,dot_l2(out/"dot_v580_binding.json"),out)
        return
    if not 1 <= args.workers <= 14:
        raise ValueError("bounded pool must use 1..14 workers")
    generate(out,args.workers)


if __name__ == "__main__":
    main()
