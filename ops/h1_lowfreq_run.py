"""Run and package the frozen H1 weak-market experiment."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path


NAME = "H1_LOWFREQ_LIQ_REV_V1"
BASE = "ceb9172998ef88ae41446ee3e118da4519abf051"
FROZEN_SIM_SHA = "e24871301307e4da5646a9c46ddfe7c4c4399295949df4ab76705e3e1c552e5c"
NAMES = {
    "verdict": "H1_LOWFREQ_LIQ_REV_VERDICT_20261205.json",
    "summary": "H1_LOWFREQ_LIQ_REV_SUMMARY_20261205.csv",
    "brief": "H1_LOWFREQ_LIQ_REV_BRIEF_20261205.md",
}
REDLINES = {
    "FIT": 0, "NO_PARAMETER_SEARCH": True, "RESEARCH_ONLY": True, "display_role": "UNIFIED_DAILY_PROXY_SIMULATION",
    "strict_execution_certified": False, "historical_ST": "STATIC_PROXY", "TDX_WORK": "FORBIDDEN",
    "orders": 0, "production_allowed": False, "promotion_allowed": False, "sealed_pool_accesses": 0,
}
CARRYOVER = ["NO_DYNAMIC_PROMOTION", "NO_QUALIFIED_SHORT_TERM_WINNER", "EXECUTION_HOLD"]


def _emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def _dump(path, value):
    destination = Path(path)
    temp = destination.with_suffix(destination.suffix + ".tmp")
    with temp.open("x", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")
    temp.replace(destination)


def _check_env():
    if os.environ.get("TDX_WORK") != "FORBIDDEN":
        raise RuntimeError("H1_TDX_WORK_MUST_BE_FORBIDDEN")


def finish_loaded(bundle, output_path):
    """Compute once from the authenticated frozen native projection and weight recovery."""
    _check_env()
    from h1_lowfreq_eval import evaluate

    proof = bundle["receipt"]["source"]
    if proof["fit_calls"] != 0 or proof["predictions_exact_baseline_hashes_verified"] != 16:
        raise RuntimeError("H1_FROZEN_A4_WEIGHT_RECEIPT_MISMATCH")
    _emit({"phase": "H1_FROZEN_INPUTS_READY", "sessions": len(bundle["days"])})
    result = evaluate(bundle["data"], bundle["predictions"], bundle["days"], bundle["picks"], progress=_emit)
    src = Path(__file__).parent
    files = ("h1_lowfreq_inputs.py", "h1_lowfreq_eval.py", "h1_lowfreq_run.py", "b1_50_sim.py")
    proof = {name: hashlib.sha256((src / name).read_bytes()).hexdigest() for name in files}
    result.update({
        "experiment": NAME,
        "run_date_cn": "2026-12-05",
        "controls": REDLINES,
        "previous_rulings_preserved": CARRYOVER,
        "source_receipt": bundle["receipt"],
        "kernel_lineage": {
            "base_commit": BASE,
            "base_b1_50_sim_sha256": FROZEN_SIM_SHA,
            "actual_scoped_source_sha256": proof,
            "extension": "Optional pooled NAV budget only. Legacy default A4, order pricing, fee, lots, fill, sale order/defer, and marked return accounting retain the B1-50 execution path.",
        },
    })
    _dump(output_path, result)
    _emit({"phase": "H1_COMPUTED", "decision": result["decision"], "checkpoint": str(output_path)})
    return result


def _table(result):
    pairs = result["paired_40bp_H1_relative_log_growth"]
    for case in result["results"]:
        for scope, metrics in case["slices"].items():
            raw = {k: v for k, v in metrics.items() if k not in ("trim", "bootstrap_40bp_vs_cash")}
            fields = {
                "experiment": NAME, "scope": scope, "arm": case["arm"], "horizon": case["horizon"],
                "overnights": case["overnights"], "fee_bp": case["fee_bp"], "first": result["first"],
                "last": result["last"], "display_role": REDLINES["display_role"], "fit": 0,
                "turnover_basis": "252*mean((gross_buy+gross_sell)/NAV_prev)", **raw,
                "full_turnover_reduction_vs_same_horizon_fee_A4": case["full_turnover_reduction_vs_same_horizon_fee_A4"],
                "full_turnover_reduction_vs_fixed_A4_H5_40bp": case["full_turnover_reduction_vs_fixed_A4_H5_40bp"],
                "drop_top1_cagr": metrics["trim"]["1"]["cagr"], "drop_top3_cagr": metrics["trim"]["3"]["cagr"],
                "drop_top1_dates": "|".join(metrics["trim"]["1"]["removed_dates"]),
                "drop_top3_dates": "|".join(metrics["trim"]["3"]["removed_dates"]),
                "cagr_lower_95_40bp": metrics.get("bootstrap_40bp_vs_cash", {}).get("lower_95"),
                "cagr_one_sided_p_40bp": metrics.get("bootstrap_40bp_vs_cash", {}).get("one_sided_p"),
            }
            if case["arm"] == "H1" and case["fee_bp"] == 40:
                subset = pairs[str(case["horizon"])][scope]
                for control, evidence in subset.items():
                    fields[f"paired_lower_95_vs_{control}_40bp"] = evidence["lower_95"]
                    fields[f"paired_one_sided_p_vs_{control}_40bp"] = evidence["one_sided_p"]
            yield fields


def _pct(value):
    return "—" if value is None else f"{value:.2%}".replace("-", "−")


def _coverage_summary(result):
    counts = result["source_receipt"]["date_counts"]
    weak = [row for row in counts if row["b60"] is not None and row["b60"] < .35]
    verified = len(weak) == result["scope_sessions"]["BEAR_B60_LT35"]
    if not verified or len(counts) != result["sessions"]:
        raise RuntimeError("H1_PACK_COVERAGE_AXIS_MISMATCH")
    resolution_fields = (
        "base_uses_prior_signed_list_date",
        "base_uses_native_age_lower_bound",
        "base_uses_all_admissible_main_bands_safe",
    )
    return {
        "weak_dates": len(weak),
        "zero_observed_base_weak_dates": sum(row["amount_observed_pool"] == 0 for row in weak),
        "zero_complete_mechanism_weak_dates": sum(row["oversold_all_mechanism_fields"] == 0 for row in weak),
        "oversold_without_any_complete_mechanism_weak_dates": sum(
            row["oversold"] > 0 and row["oversold_all_mechanism_fields"] == 0 for row in weak
        ),
        "H1_no_pick_weak_dates": sum(row["H1_picks"] == 0 for row in weak),
        "resolved_stock_days_in_observed_weak_base": {
            key: sum(row[key] for row in weak) for key in resolution_fields if all(key in row for row in weak)
        },
    }


def _input_coverage(result, superseded_path):
    summary = {"final": _coverage_summary(result)}
    if superseded_path is not None:
        payload = Path(superseded_path).read_bytes()
        superseded = json.loads(payload)
        axes = ("date", "B60")
        if (superseded["experiment"] != NAME or any(
            superseded["daily_paths"][key] != result["daily_paths"][key] for key in axes
        )):
            raise RuntimeError("H1_PACK_SUPERSEDED_COVERAGE_AXIS_MISMATCH")
        summary["superseded_unpublished"] = {
            "sha256": hashlib.sha256(payload).hexdigest(), **_coverage_summary(superseded)
        }
    return summary


def _coverage_brief(coverage):
    final = coverage["final"]
    weak = final["weak_dates"]
    lines = [
        "## 输入覆盖与无票日",
        "",
        f"最终 {weak} 个弱市日中，基础池无可观测标的 {final['zero_observed_base_weak_dates']} 日，"
        f"超跌池中无完整机制字段候选 {final['zero_complete_mechanism_weak_dates']} 日。"
        f"其中，已有超跌入围股但无完整机制字段 {final['oversold_without_any_complete_mechanism_weak_dates']} 日。"
        f"按本次可观测数据，H1 无票 {final['H1_no_pick_weak_dates']} 日。"
        "缺字段和空池日保留现金，无法据此确认全市场没有达标机会。",
        "",
        "上市年龄采用截至 D 已见的签名上市日期。缺该日期时，同一冻结代码此前有效交易可证明年龄下界。"
        "主板历史 ST 状态未知的旧规则期，收盘须高于普通 10% 跌停价、不等于仍可能适用的 5% 跌停价，"
        "且无已签跌停证据，才确认未发生收盘跌停封锁。"
        "近三日成交量和截至 D 的六十日均量要求完整观测，停牌或缺失日保留为未知。",
    ]
    prior = coverage.get("superseded_unpublished")
    if prior is not None:
        lines.extend([
            "",
            f"已撤回的初跑在同一 {prior['weak_dates']} 日弱市切片中有 "
            f"{prior['zero_observed_base_weak_dates']} 日基础池无可观测标的，"
            f"{prior['zero_complete_mechanism_weak_dates']} 日超跌池无完整机制字段候选。"
            "初跑只作为覆盖修正记录，未交付。",
        ])
    return lines


def _brief(result):
    from h1_lowfreq_eval import A4, BEAR, FULL, ICE

    cases = {(r["arm"], r["horizon"], r["fee_bp"]): r for r in result["results"]}
    short = []
    for h in (3, 5):
        for fee in (40, 60):
            case = cases["H1", h, fee]
            full = case["slices"][FULL]
            bear, ice = [case["slices"][scope] for scope in (BEAR, ICE)]
            lower = full.get("bootstrap_40bp_vs_cash", {}).get("lower_95")
            short.append(f"| H{h} | {fee} | {_pct(full['cagr'])} | {_pct(full['max_drawdown'])} | "
                         f"{full['annual_two_way_turnover']:.2f}× | {_pct(case['full_turnover_reduction_vs_fixed_A4_H5_40bp'])} | "
                         f"{_pct(full['trim']['3']['cagr'])} | {_pct(lower)} | {_pct(bear['cagr'])} | {_pct(ice['cagr'])} |")
    lines = [
        f"# {NAME} 弱市低频流动性反转证伪",
        "",
        f"**{result['decision']}**。事前 H3 主检验通过 {result['gates']['3']['passed']}/{result['gates']['3']['total']} 项。",
        "",
        f"统一日线代理模拟使用 {result['first']} 至 {result['last']} 的 {result['sessions']} 个交易日。"
        "本轮 FIT=0，TDX_WORK=FORBIDDEN，实际下单 0。历史 ST 使用静态代理，严格执行仍未获认证。",
        "",
        "## H1 主表",
        "",
        "| 期限 | 双边成本 bp | 全窗年化 | 最大回撤 | 年化双边换手 | 较固定 A4 降幅 | 去最佳三日年化 | 40bp 单侧下界 | 熊市年化 | 冰点年化 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        *short,
        "",
        "固定比较锚是 B1-50 A4 H5/40bp 的 94.379645 倍换手和 −41.494185% 最大回撤。"
        "同期限同成本 A4 对照及各切片的全部指标见 CSV。",
        "",
        "## 机制反例和现金",
        "",
        "| H3 · 40bp | 全窗年化 | 熊市年化 | 冰点年化 | 全窗成熟交易 | 全窗有票覆盖 | 全窗平均仓位 | 全窗与 E4 相关性 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ("H1", "C1", "C2", A4, "CASH"):
        case = cases[arm, 3, 40]["slices"]
        row = case[FULL]
        corr = f"{row['pearson_E4']:.3f}" if row["pearson_E4"] is not None else "—"
        lines.append(f"| {arm} | {_pct(row['cagr'])} | {_pct(case[BEAR]['cagr'])} | {_pct(case[ICE]['cagr'])} | "
                     f"{row['matured_n']} | {_pct(row['actual_pick_coverage'])} | {_pct(row['mean_stock_utilization'])} | {corr} |")
    lines.extend([
        "",
        "| H3 · 40bp 配对单侧下界 | 全窗 | 熊市 |",
        "|---|---:|---:|",
    ])
    paired = result["paired_40bp_H1_relative_log_growth"]["3"]
    for control in ("C1", "C2"):
        lines.append(f"| H1 对 {control} | {_pct(paired[FULL][control]['lower_95'])} | {_pct(paired[BEAR][control]['lower_95'])} |")
    lines.extend([
        "",
        *_coverage_brief(result["input_coverage_disclosure"]),
        "",
        "## 规则与口径",
        "",
        "- EDGE 使用截止 D 日的 60 个交易日，事前固定，沿用原作者日线估计量。"
        "C1 用未放量且连续阴跌组，保留低价差过滤。C2 用高价差组，保留放量与非持续阴跌条件。",
        "- 无达标股当天新增配置 100% 留现金，已有仓位按固定退出日和延迟卖出规则处置。H1/C1/C2 各用一个研究资金池，"
        "盘前用上日标记净值、实际有票数和已有同标的仓位确定资金，单票上限 NAV_prev/6，单日上限一半。"
        "拒单不补位，盘前先冻结现金和整手。同次卖款继续隔离。",
        "- H3 对应 2 个隔夜，H5 对应 4 个隔夜。双边换手按成交买与卖之和除以 NAV_prev。"
        "熊市和冰点按当天 B60 切片，成熟交易和有票覆盖按信号日。",
        "- 20 日 circular block bootstrap 使用 10,000 个同步抽样，seed=20261204。"
        "熊市比较在抽样后应用相同的 B60 掩码。去极值只从收益序列剔除最佳正收益日，未重跑账户。",
        "- E4 只用于 947 日已签收益路径相关性。B1-51 与 NO_DYNAMIC_PROMOTION、"
        "NO_QUALIFIED_SHORT_TERM_WINNER、EXECUTION_HOLD 原裁决保持有效。",
        "",
        "EDGE 估计量来源为 [Ardia、Guidotti 与 Kroencke（2024）](https://doi.org/10.1016/j.jfineco.2024.103916)。",
        "",
    ])
    return "\n".join(lines)


def pack(computed_path, output_dir, *, superseded_coverage=None):
    result = json.loads(Path(computed_path).read_bytes())
    if result.get("controls") != REDLINES or result.get("experiment") != NAME:
        raise RuntimeError("H1_PACK_CONTRACT_MISMATCH")
    result["input_coverage_disclosure"] = _input_coverage(result, superseded_coverage)
    output = Path(output_dir)
    _dump(output / NAMES["verdict"], result)
    rows = list(_table(result))
    fields = list(dict.fromkeys(field for row in rows for field in row))
    summary = output / NAMES["summary"]
    with summary.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    with (output / NAMES["brief"]).open("x", encoding="utf-8") as handle:
        handle.write(_brief(result))
    originals = {kind: (output / name).stat().st_size for kind, name in NAMES.items()}
    if any(not 0 < length <= 8_500_000 for length in originals.values()):
        raise RuntimeError("H1_DELIVERY_BYTE_LIMIT")
    _emit({"phase": "H1_PACKED", "original_bytes": originals, "summary_rows": len(rows)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compute = commands.add_parser("compute")
    compute.add_argument("--edge-path", type=Path, required=True)
    compute.add_argument("--workers", type=int, default=18)
    compute.add_argument("--output", type=Path, required=True)
    package = commands.add_parser("pack")
    package.add_argument("--computed", type=Path, required=True)
    package.add_argument("--output", type=Path, required=True)
    package.add_argument("--superseded-coverage", type=Path)
    args = parser.parse_args()
    _check_env()
    if args.command == "compute":
        from h1_lowfreq_inputs import load_inputs

        bundle = load_inputs(args.edge_path, workers=args.workers)
        finish_loaded(bundle, args.output)
    else:
        pack(args.computed, args.output, superseded_coverage=args.superseded_coverage)


if __name__ == "__main__":
    main()
