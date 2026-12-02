"""Run the isolated ACT-105 research batch and emit exactly the three SOP products."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import time

import numpy as np
import pandas as pd
import pyarrow as pa

from .engine import ARMS, benchmark, breadth, compute_features, event_tape, net_return, stage as market_stage
from .fixtures import run_fixtures
from .local_daily import read_local_tape
from .metrics import BENCHMARK_FIELDS, METRICS, assess, build_sample, event_outcomes
from .source import (COLUMNS, PANEL_ROOT, DecodeFence, GateError, authenticate_market, fingerprint,
                     market_tape, require, signed_inputs)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PREFIX = "ACT105_QGQM_V31_DYNAMIC_EXIT_"
FILE_NAMES = {"summary_json": PREFIX + "SUMMARY_20261202.json",
              "events_csv": PREFIX + "EVENTS_20261202.csv",
              "report_md": PREFIX + "REPORT_20261202.md"}
PROXIES = ("ALLOWED_POOL_3875_MA60_BREADTH_PROXY", "STATIC_V5_80_L2_PROXY_NON_PIT")
TECHNIQUES = {
    "indicators": "Close-based first-observation EMA seed (10,10), yellow MA(14,28,57,114), current-session "
                  "vol20 median and amount20 mean, KDJ D/K seed 50 and 50 RSV for flat 9-observation range. "
                  "Known halts skip observation-based windows. Unexplained gaps reset finite windows "
                  "and end recursive White/KDJ. The source does not establish the missing state. Missing amount stays null.",
    "price_and_volume": "For local TDX daily archive HFQ = same-day raw OHLC × cumulative backward slope "
                        "+ cumulative backward offset, calculated from cash/split ex-date factors. "
                        "For Ventoy's frozen adj_factor format use same-day raw OHLC × same-day factor. "
                        "Use source raw volume. "
                        "AMP uses 60 valid exchange sessions immediately preceding the decision, with the "
                        "previous exchange-session HFQ close in the denominator. No partial AMP60.",
    "seasonal": "Join only allowed IDs. Defensive lookup uses exact Dot L2 display labels. Starting in 2019, "
                "rank unrounded monthly HFQ returns on exact consecutive exchange month-end closes. "
                "Require both endpoints trading and break equal-return ties by canonical security ID. "
                "For each prior-calendar year month, pool top-200 and monthly-universe counts then divide "
                "their group shares to get Month Lift. Normalize by all 12 calendar months' mean Lift. "
                "2019 has no seasonal lift and uses nondefensive L2 breadth only.",
    "benchmark": "Pool_EW is the daily arithmetic mean of admitted stocks' valid HFQ gross returns, "
                 "chained through prior-close levels with the same opening or closing execution endpoints. "
                 "A known halt is unavailable to that daily rebalance. An unexplained gap breaks the previous "
                 "close link. Arm net minus uncharged Pool_EW.",
    "cooldown": "At a decision close, require ≥10 exchange sessions since the same security's last executed "
                "entry open. Skipped or unfillable decisions do not reset the cooldown.",
    "exit_conventions": "T+H is exchange session signal_index+H, so the entry open is holding day 1. A cap-day "
                        "close can trigger an S1/line/drawdown exit for the next eligible open. Delayed open "
                        "exit uses each attempted session's last available traded close for its gap cap. "
                        "S1's down-day component uses the previous exchange-session close when available. "
                        "At an armed expiry, a legal halt moves the close order to the next tradable close. "
                        "Use holding-window daily HFQ highs for peaks, and evaluate the 8% drawdown at close. "
                        "Count both entry and exit sessions in cash-occupancy days, including halted sessions.",
    "cost_and_stat": "Each double-sided cost is split equally at purchase/sale; "
                     "net=(exit/buy)*(1-cost_side)/(1+cost_side)-1. Win means net>0; ES05 is mean of "
                     "worst ceil(5% × N) events. Each window is assigned by signal year. Bootstrap uses "
                     "entry calendar-month blocks, with weighted event metrics and identical blocks per arm.",
    "pairing": "Six-arm matched complete cases for overview, annual, cell and bootstrap comparisons. "
               "Retain every recognized decision and each arm's status in CSV. "
               "total_events counts executed entries before common-case and benchmark exclusions.",
}
ZERO = {"FIT": 0, "cumulative_FIT_frozen": 291, "2024_plus_decoded_bytes": 0,
        "later_market_rows_decoded": 0, "PFT_contact": False, "PFT_V4_ZERO_CONTACT": True,
        "minute_payloads_read": 0, "RESEARCH_ONLY": True, "production_allowed": False,
        "buy_gate_updated": False, "orders_sent": False, "OOS_UNLOCK_ALLOWED": False}
COMMON_FIELDS = ("status", "decision_date", "security_id", "tactic", "market_stage", "pool_breadth",
                 "pool_breadth_valid_n", "l2_industry", "industry_breadth", "industry_season",
                 "relative_seasonal_lift", "seasonal_state", "amp60", "amp_bucket", "entry_date", "entry_hfq_open")
ARM_FIELDS = ("status", "date", "phase", "hfq_price", "signal_date", "reason", "delayed_sessions",
              *BENCHMARK_FIELDS, "net_20bps", "net_40bps")


def stamp():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data):
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False, allow_nan=False)
        file.write("\n")


def cache_inventory(cache):
    require(cache.is_dir() and not cache.is_symlink(), "TEMP_CACHE_PATH_INVALID")
    paths = list(cache.rglob("*"))
    require(not any(item.is_symlink() for item in paths), "TEMP_CACHE_PATH_SYMLINK")
    files = [item for item in paths if item.is_file()]
    return {"files": len(files), "bytes": sum(item.stat().st_size for item in files)}


def _pct(value):
    return "NOT_RUN" if value is None else f"{100 * value:.3f}%"


def csv_events(path, real):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*COMMON_FIELDS, *(f"E{i}_{field}" for i in range(6) for field in ARM_FIELDS)))
        if real is None:
            return
        tape, feature, pool, valid, groups, bmark, events = real
        for event in events:
            day, col = event.day, event.col
            date = tape.dates[day]
            l2 = tape.l2[col]
            group = groups[l2][day] if l2 in groups else None
            filled = event.entry_status == "FILLED"
            states = event_outcomes(tape, event, bmark)
            season_state = ("SEASONAL_WARMUP_NA" if date.startswith("2019-") else
                            "OBSERVED" if event.lift is not None else "RELATIVE_LIFT_UNAVAILABLE")
            fields = [event.entry_status, date, tape.ids[col], event.pattern, event.regime, pool[day], valid[day],
                      l2, group if group is not None and np.isfinite(group) else None, event.season,
                      event.lift, season_state, feature.amp60[day, col] if event.amp else None,
                      event.amp, tape.dates[day + 1] if filled else None,
                      tape.opening[day + 1, col] if filled else None]
            if not filled:
                writer.writerow(fields + [None] * (len(ARMS) * len(ARM_FIELDS)))
                continue
            for exit_row, (baseline, gross, hold) in zip(event.exits, states, strict=True):
                dates = tape.dates
                fields.extend([exit_row.status, dates[exit_row.day] if exit_row.day is not None else None,
                               exit_row.phase, exit_row.price,
                               dates[exit_row.signal_day] if exit_row.signal_day is not None else None,
                               exit_row.reason, exit_row.delays, baseline, gross, hold,
                               net_return(gross, 20) if gross is not None else None,
                               net_return(gross, 40) if gross is not None else None])
            writer.writerow(fields)


def _table(lines, header, rows):
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    for row in rows:
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|") for cell in row) + " |")
    lines.append("")


def record_coverage_boundary(state):
    source = state["source_authentication"]
    if source.get("kind") != "ATTESTED_LOCAL_TDX_PROJECTION" or "coverage" not in source:
        return
    fields = source["coverage"]
    missing_factor = source["rehab_symbol_status"].get("UNKNOWN_FACTOR_NO_VERIFIED_HISTORY", 0)
    state["coverage_boundary"] = {
        "daily_numeric_value_window": [source["market_source_boundary"][key] for key in ("first", "last")],
        "pre_warmup_corporate_action_rows_used_for_HFQ_initialization_only": fields.get("rehab_events_from_pre_warmup", 0),
        "later_market_numeric_decoded_bytes": 0,
        "later_rehab_numeric_values_decoded": 0,
        "physical_allowed_archive_members": source["archive_primary_members"],
        "with_verified_hfq_history_and_in_window_rows": fields.get("symbols_hfq_eligible", 0),
        "allowed_ids_with_missing_verified_hfq_history": missing_factor,
        "allowed_ids_with_no_Dot_L2": state["inputs"]["dot_l2_projection"]["unmapped_count"],
        "legal_full_session_halt_table_status": source["halt_evidence"],
        "sensitivity_boundary": "Main estimates require observable prices and six-arm completion on the same event. "
                                "Missing-factor stocks do not enter the daily observable breadth denominator. "
                                "Missing Dot tags or support can remove events from the matched statistics. "
                                "Absent trading rows without independent halt evidence stay UNKNOWN and may "
                                "censor entries or exits. The excluded observations can differ systematically "
                                "from matched events. No extrapolation to all allowed stocks.",
    }


def _scope_report(state, lines):
    lines += ["", "## 治理与数据来源", ""]
    lines += [f"- {name}" for name in PROXIES]
    lines += ["- FIT=0，累计 291。2024+ 行情解码 0 B，PFT 接触 0，分钟载荷读取 0。",
              "- 允许池排除依据为托管方签名声明，读取阶段按已验签清单限制数据应用层投影。"]
    dot = state["inputs"].get("dot_l2_projection")
    if dot:
        lines.append(f"- Dot 行业映射覆盖 {dot['mapped_count']:,}/3,875。精确防守 L2 与股数为 "
                     f"{dot['defensive_l2_exact_matches']}。")
        lines.append(f"- 行业冻结字典缺少逐字匹配的标签为 {dot['frozen_defensive_labels_without_exact_match']}。"
                     f"保留原行业定义的近似项及股数为 {dot['near_l2_labels_not_merged']}。")
    source = state["source_authentication"]
    lines.append(f"- 行情验签状态为 {source['status']}。入口路径为 `{source['declared_archive_root']}`。"
                 f"应用层行情行数 {source['application_rows']}。")
    if "coverage" in source and "rehab_symbol_status" in source:
        lines.append(f"- 本地日线覆盖为 {source['coverage']}。"
                     f"逐股复权来源状态为 {source['rehab_symbol_status']}。")
        lines.append(f"- 停牌证据状态为 `{source['halt_evidence']}`。缺少已证实状态的缺条记为 UNKNOWN。")
        lines.append(f"- 本地复权使用 Futu 官方后复权公式与离线已验签事件记录。 [Futu API](<{source['rehab_formula_source']}>)")
    scope = state.get("coverage_boundary")
    if scope:
        first, last = scope["daily_numeric_value_window"]
        prior = scope["pre_warmup_corporate_action_rows_used_for_HFQ_initialization_only"]
        lines.append(f"- 沪深 A 股股价及日线数值的解码范围为 {first} 至 {last}。另有 {prior:,} 条 "
                     f"{first} 前的公司行动因子，仅用于初始化首日 HFQ 的绝对口径。"
                     "2024+ 公司行动因子数值和行情数值均为零解码。")
        lines.append(f"- 允许池原档覆盖 {scope['physical_allowed_archive_members']:,} 只，"
                     f"有有效历史且可验签复权的股票 {scope['with_verified_hfq_history_and_in_window_rows']:,} 只。"
                     f"缺可信复权 {scope['allowed_ids_with_missing_verified_hfq_history']} 只，"
                     f"缺 Dot L2 {scope['allowed_ids_with_no_Dot_L2']} 只。")
        lines.append("- 主估计适用于有可确认行情与完整六臂路径的配对事件。缺复权逐日从广度分母剔除，"
                     "缺行业标签或因果支持可减少行业臂样本。真实停牌表缺失，未获合法停牌证据的空条会截断相应执行路径。"
                     "缺证事件可能具有不同表现，配对统计的适用范围限于完整样本。")
    if "pool_breadth" in state:
        counts = state["pool_breadth"]
        lines.append(f"- 广度有效分母的最小值、中位数、最大值分别为 {counts['valid_n_min']}、"
                     f"{counts['valid_n_median']}、{counts['valid_n_max']}。"
                     f"阶段会话计数 {counts['stage_sessions']}。逐日有效分母随 Summary JSON 交付。")
    lines += ["", "## 执行口径", ""]
    for name, description in TECHNIQUES.items():
        lines.append(f"- **{name}** {description}")
    lines.append("")


def report_md(path, state):
    lines = ["# ACT-105 QGQM V3.1 六臂退出研究", "",
             f"执行状态 **{state['status']}**。",
             f"T1–T3 合成门禁通过 {state['T1_T3_pass_count']}/3。", ""]
    for gate, result in state["gates"].items():
        lines.append(f"- {gate} **{result['status']}**，{len(result['passed_checks'])} 项断言。")
    if state["failure"]:
        failure = state["failure"]
        lines += ["", f"本轮在 **{failure['stage']}** 中止，错误为 `{failure['error']}`。",
                  "E0–E5 实测结果、事件数、收益、ES05 和置信区间均为 **NOT_RUN**。"]
    _scope_report(state, lines)
    if state["windows"]:
        lines += ["## 统一配对样本", "",
                  f"候选信号 {state['candidate_signals']:,}，采用同一开盘买点的成交事件 "
                  f"{state['total_events']:,}，完整六臂事件 {state['complete_paired_events']:,}。",
                  f"未进入配对的原因计数为 {state['incomplete_reasons']}。一个事件可计入多个不同原因。", ""]
        main = state["windows"].get("2020-2023", {}).get("by_cost_bps", {}).get("40")
        if main and main["overview"][ARMS[5]]["n"]:
            lines += ["## 主窗双边 40 bps 的 E5 配对检验", ""]
            e5 = main["overview"][ARMS[5]]
            comparisons = main["month_bootstrap_95ci"]["comparisons"]
            for arm in (0, 1):
                reference = main["overview"][ARMS[arm]]
                ci = comparisons[f"E5_minus_E{arm}"]
                tail_gain = 100 * (e5["ES05"] - reference["ES05"])
                efficiency = 100 * (e5["mean_daily_capital_efficiency"] - reference["mean_daily_capital_efficiency"])
                tail_interval = ", ".join(map(_pct, ci["ES05"])) if ci["ES05"] else "NOT_RUN"
                eff_interval = ", ".join(map(_pct, ci["mean_daily_capital_efficiency"])) if ci["mean_daily_capital_efficiency"] else "NOT_RUN"
                lines.append(f"- 相对 E{arm}，E5 的 ES05 变化 {tail_gain:+.3f} 个百分点，"
                             f"月块 95% CI [{tail_interval}]。日均资金效率变化 {efficiency:+.3f} 个百分点，"
                             f"月块 95% CI [{eff_interval}]。")
            lines.append("")
    for window, window_data in state["windows"].items():
        lines += [f"## {window} 数据窗", "", f"可比较事件 {window_data['paired_count']:,}。", ""]
        for cost, group in window_data["by_cost_bps"].items():
            lines += [f"### 双边 {cost} bps", ""]
            _table(lines, ("退出臂", "N", "均值", "中位数", "相对 Pool_EW", "日均资金效率", "胜率", "ES05"),
                   ([arm, x["n"], *[_pct(x[key]) for key in METRICS]]
                    for arm, x in group["overview"].items()))
            _table(lines, ("年度", "退出臂", "N", "赢", "输", "平", "净收益均值", "ES05"),
                   ([year, arm, x["n"], x["wins"], x["losses"], x["flat"], _pct(x["mean_net"]), _pct(x["ES05"])]
                    for year, arms in group["annual"].items() for arm, x in arms.items()))
            _table(lines, ("阶段/行业/股性", "N", "E0 均值/ES05", "E1 均值/ES05", "E5 均值/ES05"),
                   ([label, next(iter(arms.values()))["n"],
                     *[f'{_pct(x["mean_net"])}/{_pct(x["ES05"])}' for x in arms.values()]]
                    for label, arms in group["strata"].items()))
            boot = group["month_bootstrap_95ci"]
            lines += [f"配对月块 Bootstrap 共 {boot['draws']} 次，入场月份 {len(boot['months'])} 个。", ""]
            _table(lines, ("相对退出臂", "净收益均值", "净收益中位数", "相对 Pool_EW",
                           "日均资金效率", "胜率", "ES05"),
                   ([name, *[f'[{_pct(value[0])}, {_pct(value[1])}]' if value else "NOT_RUN"
                             for value in metrics.values()]]
                    for name, metrics in boot["comparisons"].items()))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args):
    begin = time.perf_counter()
    controller = args.root / "controller"
    out = args.root / "deliverables"
    state = {
        "task": "ACT-105", "status": "FAIL_CLOSED", "started_utc": stamp(), "governance": ZERO,
        "inputs": {}, "source_authentication": {
            "status": "NOT_RUN", "declared_archive_root": str(args.local_authority or args.archive),
                                        "verified": {}, "application_rows": dict.fromkeys(COLUMNS, 0)},
        "proxy_tags": PROXIES, "implementation_conventions": TECHNIQUES, "gates": {},
        "T1_T3_pass_count": 0, "candidate_signals": None, "total_events": None,
        "complete_paired_events": None, "windows": {}, "failure": None,
        "environment": {"python": platform.python_version(), "numpy": np.__version__,
                        "pandas": pd.__version__, "pyarrow": pa.__version__},
    }
    real = None
    synthetic_seconds = real_compute_seconds = 0.0
    fence = None
    stage = "CHECK_FROZEN_SOURCE_INPUTS"
    try:
        state["inputs"]["SOP.txt"] = fingerprint((args.root / "contracts" / "SOP.txt").read_bytes())
        master, ids, labels = signed_inputs(args.root / "contracts", state["inputs"])
        stage = "SYNTHETIC_T1_T3"
        synthetic_start = time.perf_counter()
        state["gates"] = run_fixtures()
        synthetic_seconds = time.perf_counter() - synthetic_start
        state["T1_T3_pass_count"] = sum(outcome["status"] == "PASS" for outcome in state["gates"].values())
        write_json(controller / "writer_fixtures.json", state["gates"])
        require(state["T1_T3_pass_count"] == 3, "T1_T3_HARD_GATE_FAILED")
        def progress(days, total, rows):
            write_json(controller / "writer_decode_progress.json", {"sessions": days, "total": total, "rows": rows})
        source = state["source_authentication"]
        stage = "AUTHENTICATE_AND_READ_SIGNED_DAILY_SOURCE"
        if args.local_authority:
            require(args.local_config is not None and bool(args.rehab_root), "LOCAL_SOURCE_ARGUMENTS_MISSING")
            calendar = tuple(master["calendar_common"])
            source["kind"] = "ATTESTED_LOCAL_TDX_PROJECTION"
            tape = read_local_tape(calendar, ids, labels, args.local_authority, args.local_config,
                                   args.rehab_root, source, progress)
            source["application_rows"] = {"daily": source["daily_numeric_records_decoded"],
                                          "hfq_valid": source["coverage"].get("valid_hfq_daily_rows", 0)}
        else:
            source["kind"] = "SIGNED_VENTOY"
            require(args.ingress is not None, "FROZEN_VENTOY_INGRESS_PATH_MISSING")
            calendar, payloads = authenticate_market(master, args.archive, args.ingress, source["verified"])
            fence = DecodeFence(frozenset(ids), frozenset(day.replace("-", "") for day in calendar))
            tape = market_tape(calendar, payloads, ids, labels, fence, progress)
            source["application_rows"] = fence.rows
            source["source_scope"] = master["archive_projection_scope"]
        source["sessions"] = len(calendar)
        source["status"] = "PASS"
        write_json(controller / "writer_source_gate.json", source)
        stage = "MEASURE_SIX_EXIT_ARMS"
        calculation_start = time.perf_counter()
        feature = compute_features(tape)
        pool, n, groups = breadth(tape, feature)
        mstage = [market_stage(frac) for frac in pool]
        selected_n = n[n > 0]
        state["pool_breadth"] = {
            "valid_n_min": int(selected_n.min()) if len(selected_n) else None,
            "valid_n_median": float(np.median(selected_n)) if len(selected_n) else None,
            "valid_n_max": int(selected_n.max()) if len(selected_n) else None,
            "stage_sessions": dict(Counter(item or "UNKNOWN" for item in mstage)),
            "columns": ("trade_date", "valid_n", "fraction_above_ma60", "regime"),
            "days": [(day, int(count), float(pct) if label else None, label)
                     for day, count, pct, label in zip(calendar, n, pool, mstage, strict=True)],
        }
        bmark = benchmark(tape, feature)
        events = event_tape(tape, feature, pool, groups)
        sample, exclusions = build_sample(tape, events, bmark)
        real = tape, feature, pool, n, groups, bmark, events
        state["candidate_signals"] = len(events)
        state["total_events"] = sum(e.entry_status == "FILLED" for e in events)
        state["entry_status_counts"] = dict(Counter(e.entry_status for e in events))
        state["incomplete_reasons"] = exclusions
        state["complete_paired_events"] = len(sample.years) if sample is not None else 0
        state["windows"] = assess(sample)
        record_coverage_boundary(state)
        real_compute_seconds = time.perf_counter() - calculation_start
        require(state["windows"].get("2020-2023", {}).get("paired_count", 0) > 0, "NO_STRICT_WINDOW_PAIRED_EVENTS")
        state["status"] = "SUCCESS"
    except (OSError, GateError, RuntimeError, ValueError, TypeError, KeyError, IndexError) as exc:
        if stage == "AUTHENTICATE_AND_READ_SIGNED_DAILY_SOURCE":
            state["source_authentication"]["status"] = "FAIL_CLOSED"
        if fence is not None:
            state["source_authentication"]["application_rows"] = fence.rows
        state["failure"] = {"stage": stage, "error": f"{type(exc).__name__}: {exc}"}
    state["elapsed"] = {"wall_clock_seconds": time.perf_counter() - begin,
                        "pure_calc_seconds": synthetic_seconds + real_compute_seconds,
                        "pure_synthetic_seconds": synthetic_seconds,
                        "pure_real_calc_seconds": real_compute_seconds}
    state["cache_before_upload"] = cache_inventory(args.root / "temp_cache")
    state["finished_utc"] = stamp()
    csv_events(out / FILE_NAMES["events_csv"], real)
    report_md(out / FILE_NAMES["report_md"], state)
    state["elapsed"]["wall_clock_seconds"] = time.perf_counter() - begin
    write_json(out / FILE_NAMES["summary_json"], state)
    facts = {k: {"name": filename, **fingerprint((out / filename).read_bytes())}
             for k, filename in FILE_NAMES.items()}
    write_json(controller / "writer_delivery_fingerprints.json", facts)
    print(json.dumps({"state": state["status"], "T1_T3_pass_count": state["T1_T3_pass_count"],
                      "elapsed": state["elapsed"], "failure": state["failure"], "local": facts}, ensure_ascii=False))
    return 0 if state["status"] == "SUCCESS" else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--archive", type=Path, default=PANEL_ROOT)
    parser.add_argument("--ingress", type=Path)
    parser.add_argument("--local-authority", type=Path)
    parser.add_argument("--local-config", type=Path)
    parser.add_argument("--rehab-root", type=Path, action="append", default=[])
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
