"""Run the offline B1-50 research comparison and package four original files."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import io
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from b1_50_eval import (
    A4, CAP, FULL, SHORT_ARMS, historical, rebuild_daily_overlap, short_code,
    update_daily_pick_overlap,
)
from b1_50_sim import HISTORICAL_ST, LIMIT_UP_HOLD_PROFIT, RESEARCH_ONLY_SIMULATION


STEM = "B1_50_VS_192_193"
FILES = {
    "verdict": f"{STEM}_PK_VERDICT_20261205.json",
    "summary": f"{STEM}_OOS_SUMMARY_20261205.csv",
    "daily": f"{STEM}_DAILY_OVERLAP_AND_NOV_SAMPLE_20261205.csv",
    "brief": f"{STEM}_PK_BRIEF_20261205.md",
}
DEC03 = Path.home() / "Desktop/待删除文件夹/B1_49_20261204/output/B1_49_NEAR_MONTH_DAILY_TOP5_SHADOW.csv"
DEC03_SHA = "b147fe21cc72c46104e6a5801e9a8e218679689f182eb80071eef24b75808a90"
A4_ARCHIVE = Path.home() / "Desktop/待删除文件夹/B1_48_20261204/evidence/B1_48_HISTORY.json"
A4_ARCHIVE_SHA = "2559bcd6a24d94a20e1f26f9b85ed26de9c7805ce29b5ac3aec436bb6f7a7bbf"
BASE = "09306e66508bb4734fedb6d2c98e7fd48e4c0be7"
CONTRACT = {
    "RESEARCH_ONLY_SIMULATION": RESEARCH_ONLY_SIMULATION,
    "historical_ST": HISTORICAL_ST,
    "FIT": 0,
    "NO_PARAMETER_GRID_SEARCH": True,
    "LIMIT_UP_HOLD_PROFIT": LIMIT_UP_HOLD_PROFIT,
    "orders_sent": False,
    "production_allowed": False,
    "buy_gate_updated": False,
    "TDX_WORK": "FORBIDDEN",
    "auction_truth": "UNKNOWN",
    "historical_st_point_in_time_truth": "UNKNOWN",
    "opening_queue_capacity": "UNKNOWN",
    "cancellation_proof": "UNKNOWN",
}
METHOD = {
    "initial_cash_cny": 1_000_000,
    "annualization_sessions": 252,
    "fee_bp": {"40": {"buy_bp": 20, "sell_bp": 20}, "60": {"buy_bp": 30, "sell_bp": 30}},
    "primary": "D+5 open, CAP_2PCT. D+3 is sensitivity.",
    "dates": "D is signal close. Enter next trading session D+1 open and exit D+H open with T+1.",
    "preopen": "Freeze inferred native D close and whole-100-share quantity before observing D+1 quotes. "
               "Use exact static signed coverage and floor 1.02 x D close to cent as frozen lot sizing reference.",
    "account": "H staggered sleeves, equal initial capital, equal preopen sleeve-cash allocation across actual "
               "frozen picks (Top5 A4/192; all native 193 hits), including allocations for failed or unresolved names. Sales can "
               "fund later sessions, and every opening buy is sized/funded from cash before any same-open sale.",
    "no_cap": "Same frozen +2% sizing ruler as capped mode. Release only price inequality and reserve the "
              "whole frozen allocation. A greater-than-ruler open can fill only if the fixed, unresized lot and fee fit.",
    "proxy_tradability": "Use signed daily open and buy/sell proxy flags (one-price up to leave idle; one-price down to "
                        "defer). A missing/unconfirmed daily input stays a separately classified proxy rejection/defer.",
    "corporate_action": "Exit and valuation use signed affine path return proxy when the corporate transform changes. "
                        "Actual share entitlement, distribution cash, auction fills and queue depth remain UNKNOWN.",
    "a4_signal": "Original frozen routings and A4 stress Top2 list. Common sizing allocates up to all available "
                 "cohort cash across the actual picks on those dates. The original A4 archive applied a 50% stress "
                 "cash cap. The unified exit timing also applies to A4.",
    "calendar_labels": "Returns, turnover, invested ratio and order-day coverage are matched by calendar date. "
                       "Matured trade metrics use D signal date. Quote gaps and entry rejection columns use D signal date.",
    "slice_path": "Recompound only selected calendar-day account returns for state slices. "
                  "Keep capital state from the continuous account replay.",
    "trim_rule": "Remove highest positive net account return date(s), ties earliest date. Recompound remaining dates and "
                 "remove from trade statistics only trades with actual realized exit on a removed date.",
    "partial_scope": "Longest contiguous known source span with an initially cash-only account and an as-of cutoff. "
                     "Unknown source dates remain blank, with a source-known flag. Only full OOS sources can qualify.",
    "overlap": "Ranked signal sets by D date. Both-empty is undefined and excluded. One-side empty Jaccard is 0. "
               "Pearson uses aligned capped H5/40bp calendar returns; partial correlation is separately named.",
    "terminal": "No simulated buys beyond the historical cut. Last-date signal is retained as a signal-only row. "
                "Positions at cutoff remain marked, with no inferred future exits.",
}


def _emit(item):
    print(json.dumps(item, ensure_ascii=False, allow_nan=False), flush=True)


def _dump(path, content):
    temp = path.with_suffix(path.suffix + ".partial")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(content, handle, ensure_ascii=False, allow_nan=False, indent=2)
        handle.write("\n")
    temp.replace(path)


def _write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    temp = path.with_suffix(path.suffix + ".partial")
    with temp.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def _check_boundary(workers):
    if os.environ.get("TDX_WORK") != "FORBIDDEN":
        raise RuntimeError("B150_TDX_FORBIDDEN_ENV_REQUIRED")
    if not 1 <= workers <= 18:
        raise RuntimeError("B150_WORKER_BOUNDARY")


def compute(mode, workers, target):
    _check_boundary(workers)
    from b1_49_inputs import load_inputs

    started = time.monotonic()
    bundle = load_inputs(mode, workers=workers)
    data = bundle["data"]
    _emit({"phase": "B150_FROZEN_A4_INPUTS", "stage": mode, "seconds": time.monotonic() - started})
    from b1_50_sources import load_sources

    sources = load_sources(mode, data, workers=workers)
    _emit({"phase": "B150_LEGACY_INPUTS", "stage": mode, "seconds": time.monotonic() - started,
           "sources": {arm: len(days) for arm, days in sources.get("picks", {}).items()}})
    result = historical(data, bundle["predictions"], sources, progress=_emit)
    result["a4_archive_reference"] = _a4_archive(bundle["baseline_history"])
    result["runtime"] = {"mode": mode, "python": sys.executable, "pid": os.getpid(),
                         "workers_requested": workers, "seconds": time.monotonic() - started,
                         "a4_input_receipt": bundle["receipt"]}
    _dump(target, result)
    _emit({"phase": "B150_STAGE_COMPLETE", "stage": mode, "target": str(target),
           "seconds": time.monotonic() - started})


def _verified(path, bytes_expected, sha_expected):
    content = path.read_bytes()
    if len(content) != bytes_expected or hashlib.sha256(content).hexdigest() != sha_expected:
        raise RuntimeError("B150_ARCHIVE_SHA_OR_BYTES_MISMATCH_" + path.name)
    return content


def dec03_a4():
    content = _verified(DEC03, 30578, DEC03_SHA)
    source = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    selected = [row for row in source if row["date"] == "20261203" and row["arm"] == "A4"
                and row["order_rank_in_scope"] == "True"]
    selected.sort(key=lambda row: int(row["rank"]))
    if (len(selected) not in (2, 5) or len({row["breadth"] for row in selected}) != 1
            or len({row["regime_engine"] for row in selected}) != 1
            or [int(row["rank"]) for row in selected] != list(range(1, len(selected) + 1))):
        raise RuntimeError("B150_DEC03_ARCHIVE_SIGNAL_SCOPE")
    details = [{"rank": int(row["rank"]), "symbol": row["symbol"], "display_name": row["name"],
                "display_name_source": row["name_source"], "score": float(row["score"])} for row in selected]
    return {"breadth": float(selected[0]["breadth"]), "engine": selected[0]["regime_engine"],
            "stress_top2": selected[0]["target_cap_pct"] == "50", "details": details,
            "picked": [short_code(item["symbol"]) for item in details],
            "source_sha256": DEC03_SHA, "source_bytes": len(content),
            "source_drive_file_id": "1S04-ZErK2TzWvMiiJWsFY6p-Y5MHzSJF"}


def live_stage(workers, target):
    started = time.monotonic()
    a4 = dec03_a4()
    from b1_50_sources import load_sources
    sources = load_sources("live", None, workers=workers)
    date = "2026-12-03"
    row = {"date": date, "table_section": "20261203_SIGNAL_ONLY",
           "b60": a4["breadth"], "A4_engine": a4["engine"], "A4_stress_top2": a4["stress_top2"],
           f"{A4}_source_known": True, f"{A4}_picks": "|".join(a4["picked"])}
    for arm in SHORT_ARMS[1:]:
        picks = sources["picks"].get(arm, {}).get(date)
        row[f"{arm}_source_known"] = picks is not None
        row[f"{arm}_picks"] = "|".join(picks) if picks is not None else None
    update_daily_pick_overlap(row)
    _dump(target, {"status": "SIGNAL_ONLY_OUTSIDE_HISTORICAL_SIM", "day": date, "row": row,
                   "a4_candidate_details": a4, "strategy_inputs": sources.get("metadata"),
                   "source_coverage": sources.get("coverage"),
                   "runtime": {"workers_requested": workers, "seconds": time.monotonic() - started}})
    _emit({"phase": "B150_DEC03_SIGNAL_COMPLETE", "target": str(target)})


def _a4_archive(baseline=None):
    if baseline is None:
        baseline = json.loads(_verified(A4_ARCHIVE, 3214183, A4_ARCHIVE_SHA))
    result = {}
    for horizon in (5, 3):
        for fee in (40, 60):
            family = baseline["families"][f"light_H{horizon}"][str(fee)]
            a4 = family["accounts"]["A4_THREE_LINE_STRESS_LIGHT"]["slices"]
            result[f"H{horizon}_{fee}bp"] = {scope: a4[scope] for scope in
              (FULL, "BEAR_B60_LT35", "ICE_B60_LT20", "NOV_2026")}
    return {"arm": "A4_ARCHIVE", "method": "Frozen B1-48 original execution including original exit conditions",
            "competes_in_unified_short_gate": False, "historical_archive_sha256": A4_ARCHIVE_SHA,
            "historical_archive_bytes": 3214183, "archive_metrics": result}


def _complement(history):
    short_metrics = {item["arm"]: item["slices"][FULL] for item in history["results"]
                     if item["horizon"] == 5 and item["fee_bp"] == 40 and item["execution_mode"] == CAP
                     and item["scope_status"] == "FULL_OOS"}
    pairs = []
    for row in history["overlap"]:
        names = (A4, row["arm"])
        full, bear = row["full_pearson_h5_40bp"], row["bear_pearson_h5_40bp"]
        if any(name not in short_metrics for name in names) or full is None or bear is None:
            tag = "CANNOT_CONFIRM"
        elif (abs(full) < .30 and abs(bear) < .30
                and all(short_metrics[name]["cagr"] > 0 and (short_metrics[name]["mean_trade_net_bp"] or 0) > 0
                        for name in names)):
            tag = "CANDIDATE_COMPLEMENT"
        else:
            tag = "NO_INDICATION_OF_COMPLEMENT"
        pairs.append({"arm": row["arm"], "tag": tag})
    accepted = [item["arm"] for item in pairs if item["tag"] == "CANDIDATE_COMPLEMENT"]
    history["selection"].update(complement_or_substitute=("CANDIDATE_COMPLEMENT" if accepted else "CANNOT_CONFIRM"),
                                complement_candidates=accepted, complement_diagnostics=pairs,
                                complement_rule="Both books have positive 40bp CAGR and matured mean net bps. Full and "
                                "bear absolute 40bp return correlations are below 0.30 on a complete paired window. "
                                "A label is descriptive and does not test a blend or establish substitution.")


def _summary(history):
    rows = []
    for entry in history["results"]:
        leading = {key: entry[key] for key in ("arm", "horizon", "fee_bp", "execution_mode",
                                               "scope_status", "first", "last")}
        rows.extend({**leading, "slice": scope, **metrics} for scope, metrics in entry["slices"].items())
        for count in ("1", "3"):
            trim = entry["trim"][count]
            numeric = {key: value for key, value in trim.items() if not isinstance(value, list)}
            rows.append({**leading, "slice": f"DROP_TOP{count}_PORTFOLIO_RETURN_DAYS", **numeric,
                         "removed_return_dates": "|".join(trim["removed_dates"])})
        focus = entry["trim"].get("focus_2024_10_17")
        if focus:
            rows.append({**leading, "slice": "FOCUS_2024_10_17", **focus})
    for arm, availability in history["availability"].items():
        if availability["status"] != "FULL_OOS":
            rows.append({"arm": arm, "slice": FULL, "scope_status": availability["status"],
                         "source_covered_sessions": availability["source_covered_sessions"],
                         "source_unknown_sessions": availability["source_unknown_sessions"]})
    archived = history["a4_archive_reference"]
    for key, windows in archived["archive_metrics"].items():
        horizon = int(key.split("_")[0][1:])
        fee = int(key.split("_")[1][:-2])
        for scope, metrics in windows.items():
            rows.append({"arm": "A4_ARCHIVE", "horizon": horizon, "fee_bp": fee,
                         "execution_mode": "ARCHIVED_REFERENCE", "slice": scope,
                         **metrics, "max_drawdown": metrics.get("maxdd"),
                         "matured_n": metrics.get("filled_mature_trades"),
                         "mean_trade_net_bp": (metrics["trade_net_mean"] * 10000
                                               if metrics.get("trade_net_mean") is not None else None)})
    e4 = history.get("e4_reference")
    if isinstance(e4, dict):
        scalars = {key: value for key, value in e4.items() if not isinstance(value, (dict, list))}
        rows.append({"arm": "B1_46_E4_REF", "horizon": 30, "fee_bp": 40,
                     "execution_mode": "ARCHIVED_REFERENCE", "slice": FULL, **scalars,
                     "cagr": e4.get("calendar_cagr"), "max_drawdown": e4.get("maxdd")})
    return rows


def _pct(value):
    return f"{value:.2%}" if value is not None else "—"


def _number(value):
    return f"{value:.3f}" if value is not None else "—"


def _scope_leaders(history):
    output = {}
    for scope in ("BEAR_B60_LT35", "ICE_B60_LT20", "NOV_20261103_20261201"):
        output[scope] = {}
        for fee in (40, 60):
            available = [item for item in history["results"] if
                         item["horizon"] == 5 and item["fee_bp"] == fee and item["execution_mode"] == CAP
                         and item["scope_status"] == "FULL_OOS" and item["slices"][scope]["cagr"] is not None]
            if available:
                best = max(available, key=lambda item: item["slices"][scope]["cagr"])
                output[scope][str(fee)] = {"arm": best["arm"], **best["slices"][scope]}
            else:
                output[scope][str(fee)] = None
    return output


def _brief(history, live):
    selection = history["selection"]
    leaders = selection["raw_cagr_leader_among_full_arms"]
    rows = [
        "# B1-50 现行系统与 192/193 同口径 PK",
        "",
        f"947 个 OOS 交易日。完整窗 40bp CAGR 领跑 {leaders['40']}，60bp CAGR 领跑 {leaders['60']}，"
        f"准入结论 {selection['qualifying_winner']}，互补或替代 {selection['complement_or_substitute']}。"
        f"完整窗覆盖 {selection['coverage_of_declared_family']} 个短线档。",
        "",
        "## H5，盘前 +2% 限价",
        "",
        "| 账户 | 范围 | 成本 | 年化 | 回撤 | Calmar | 绝对胜率 | 出票覆盖 | 去前三日年化 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for entry in history["results"]:
        if entry["horizon"] != 5 or entry["execution_mode"] != CAP:
            continue
        scope = FULL if entry["scope_status"] == "FULL_OOS" else "OBSERVED_CONTIGUOUS_DIAGNOSTIC"
        item = entry["slices"][scope]
        rows.append(f"| {entry['arm']} | {entry['first']} 至 {entry['last']} | "
                    f"{entry['fee_bp']}bp | {_pct(item['cagr'])} | {_pct(item['max_drawdown'])} | "
                    f"{_number(item['calmar'])} | {_pct(item['absolute_win'])} | "
                    f"{_pct(item['issued_buy_order_coverage'])} | {_pct(entry['trim']['3']['cagr'])} |")
    for arm in SHORT_ARMS:
        if history["availability"][arm]["status"] == "UNAVAILABLE_ON_HOST":
            rows.append(f"| {arm} | 来源缺口 | — | — | — | — | — | — | — |")
    archived = history["a4_archive_reference"]["archive_metrics"]
    for fee in (40, 60):
        item = archived[f"H5_{fee}bp"][FULL]
        rows.append(f"| A4_ARCHIVE | 原冻结账本 | {fee}bp | {_pct(item['cagr'])} | {_pct(item['maxdd'])} | "
                    f"{_number(item['calmar'])} | {_pct(item['absolute_win'])} | — | — |")
    e4 = history.get("e4_reference")
    if e4 and e4.get("calendar_cagr") is not None:
        rows.append(f"| B1_46_E4_REF | T+30 原中线账本 | 40bp | {_pct(e4['calendar_cagr'])} | "
                    f"{_pct(e4['maxdd'])} | {_number(e4['calmar'])} | — | — | — |")
    rows.extend(["", "## 熊市、冰点和近月切片", "",
                 "| 切片 | 成本 | 完整来源档年化领跑 | 年化 | 回撤 | 绝对胜率 |",
                 "|---|---:|---|---:|---:|---:|"])
    for scope, fees in history["scope_cagr_leaders_among_full_arms"].items():
        for fee, best in fees.items():
            if best:
                rows.append(f"| {scope} | {fee}bp | {best['arm']} | {_pct(best['cagr'])} | "
                            f"{_pct(best['max_drawdown'])} | {_pct(best['absolute_win'])} |")
    rows.extend(["", "## 去极值和 2024-10-17 复查", "",
                 "| 完整来源账户 | 成本 | 去首日年化 | 去前三日年化 | 2024-10-17 当日 | 正收益名次 |",
                 "|---|---:|---:|---:|---:|---:|"])
    for item in history["results"]:
        if item["scope_status"] != "FULL_OOS" or item["horizon"] != 5 or item["execution_mode"] != CAP:
            continue
        trim = item["trim"]
        focus = trim["focus_2024_10_17"]
        rows.append(f"| {item['arm']} | {item['fee_bp']}bp | {_pct(trim['1']['cagr'])} | "
                    f"{_pct(trim['3']['cagr'])} | {_pct(focus['portfolio_return'])} | "
                    f"{focus.get('positive_return_rank') or '—'} |")
    rows.extend(["", "## 重合度",
        "",
        "| A4 对照 | Jaccard | Jaccard 有效日 | 全窗 Pearson | 熊市 Pearson | 部分窗 Pearson |",
        "|---|---:|---:|---:|---:|---:|"])
    for item in history["overlap"]:
        rows.append(f"| {item['arm']} | {_pct(item['mean_jaccard_observed'])} | {item['jaccard_denominator']} | "
                    f"{_number(item['full_pearson_h5_40bp'])} | {_number(item['bear_pearson_h5_40bp'])} | "
                    f"{_number(item['partial_pearson_h5_40bp'])} |")
    rows.extend(["", "## 12 月 3 日信号快照", ""])
    if live.get("row"):
        for arm in SHORT_ARMS:
            picked = live["row"].get(f"{arm}_picks")
            rows.append(f"- {arm} {'来源未确认' if picked is None else picked or '已证实无信号'}")
    else:
        rows.append(f"快照状态 {live.get('status')}。")
    rows.extend(["", "研究撮合采用签名日线开盘价，历史 ST 使用 STATIC_PROXY。"
                 "真实竞价、排队容量、撤单证据及公司行动应收股款仍为 UNKNOWN。"
                 "A4 压力日沿用原 Top2 名单，共同撮合按实际两只均分该队列可用现金。原 A4_ARCHIVE 同日的现金上限为 50%。"
                 "完整模拟口径、40/60bp、H5/H3、无价格上限对照、近月和切片明细见 JSON/CSV。", "",
                 "## B1-51 复核提交", "",
                 "- 提交原版 193 与冻结 M5 的逐日覆盖清单、实际无信号证明和原件哈希，再做共享区间复跑。",
                 "- 提交历史 ST 身份及 09:25 成交、排队或撤单证据，用于严格 R1 复核。",
                 "- 复核 T+1、开盘卖款隔离和去极值后的结论，保留本轮参数与既有裁决。", ""])
    return "\n".join(rows)


def pack(history_path, live_path, output):
    original = history_path.read_bytes()
    history = json.loads(original)
    live = {"status": "UNAVAILABLE_ON_HOST", "day": "2026-12-03"}
    if live_path and live_path.is_file():
        with live_path.open(encoding="utf-8") as handle:
            live = json.load(handle)
    original_daily = history.pop("daily")
    daily, overlap = rebuild_daily_overlap(original_daily, history["availability"])
    previous_overlap = history["overlap"]
    history["overlap"] = overlap
    history["overlap_recompute"] = {
        "operation": "derive set intersection/Jaccard and Pearson from original checkpoint daily picks and return primitives",
        "published_symbol_spelling_preserved": True,
        "execution_checkpoint_sha256": hashlib.sha256(original).hexdigest(),
        "execution_checkpoint_bytes": len(original),
        "history_rows": len(original_daily),
        "history_row_diagnostics_changed": sum(before != after for before, after in zip(original_daily, daily, strict=True)),
        "aggregate_arm_diagnostics_changed": sum(before != after for before, after in zip(previous_overlap, overlap, strict=True)),
        "portfolio_execution_or_fitting_repeated": False,
    }
    if live.get("row"):
        update_daily_pick_overlap(live["row"])
        daily.append(live["row"])
    if len(daily) not in (947, 948):
        raise RuntimeError("B150_DAILY_FILE_SESSION_COUNT")
    hashes = {}
    for name in ("b1_49_exec_bridge.py", "b1_49_inputs.py", "b1_50_sim.py", "b1_50_eval.py", "b1_50_sources.py", "b1_50_run.py"):
        path = Path(__file__).with_name(name)
        with path.open("rb") as handle:
            hashes[name] = hashlib.file_digest(handle, "sha256").hexdigest()
    _complement(history)
    history["scope_cagr_leaders_among_full_arms"] = _scope_leaders(history)
    verdict = {"task": "B1-50", "round": "4/10", "base_commit": BASE, "contract": CONTRACT,
               "method": METHOD, "source_sha256": hashes, **history, "dec03_signal_only": live}
    _dump(output / FILES["verdict"], verdict)
    _write_csv(output / FILES["summary"], _summary(history))
    _write_csv(output / FILES["daily"], daily)
    (output / FILES["brief"]).write_text(_brief(history, live), encoding="utf-8")
    size = sum((output / file).stat().st_size for file in FILES.values())
    if size > 8_500_000:
        raise RuntimeError("B150_DELIVERY_BYTE_LIMIT")
    _emit({"phase": "B150_PACKED", "files": 4, "total_bytes": size})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("history", "live", "pack"))
    parser.add_argument("--workers", type=int, default=18)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--history", type=Path)
    parser.add_argument("--live", type=Path)
    args = parser.parse_args()
    if args.mode == "pack":
        if args.history is None:
            parser.error("pack requires --history")
        pack(args.history, args.live, args.output)
    elif args.mode == "live":
        _check_boundary(args.workers)
        live_stage(args.workers, args.output)
    else:
        compute(args.mode, args.workers, args.output)


if __name__ == "__main__":
    main()
