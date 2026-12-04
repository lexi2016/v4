"""Render the four immutable B1-44 originals from the two isolated results."""

from collections import Counter
import csv
from hashlib import sha256
import io
import json
from pathlib import Path

from b1_44_eval import ACCOUNTS, C0, C2, C3, C4, FEES, NAMES, TACTICS, YEARS


ORIGINALS = ("B1_44_NEW_PA_TACTICS_VERDICT.json", "B1_44_TACTIC_SCREENING_AND_PK_SUMMARY.csv",
             "B1_44_NEW_TACTIC_ATTRIBUTION_AND_1203_PICKS.csv", "B1_44_RSI_NEW_TACTICS_BRIEF.md")
BYTE_CAP = 8_500_000


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _csv(rows):
    keys = list(dict.fromkeys(k for row in rows for k in row))
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=keys, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _json(v) if isinstance(v, (list, dict)) else v for k, v in row.items()})
    return stream.getvalue().encode()


def _percentage(value):
    return "—" if value is None else f"{value * 100:.3f}%"


def _number(value):
    return "—" if value is None else f"{value:.4f}"


def _trade_summary(history):
    def index(tests):
        return {r["member"]: r for r in tests["rows"]}

    rows = []
    screen_tests = {window: index(test) for window, test in history["screening_bh_fdr"].items()}
    gate = history["diagnostic_gate"]["decisions"]
    for row in history["screening_rows"]:
        p = screen_tests.get(row["window"], {}).get(row["tactic"])
        is_bh_scope = row["horizon"] == 30 and row["fee_bp"] == 40 and row["weather"] == "ALL"
        rows.append({"row_type": "independent_tactic_screen", **row,
                     "p_raw": p["p_raw"] if p and is_bh_scope else None,
                     "q_bh_fdr": p["q_bh_fdr"] if p and is_bh_scope else None,
                     "diagnostic_admitted_new": gate[row["tactic"]]["survived_new"],
                     "diagnostic_admitted_low": gate[row["tactic"]]["survived_weak"]})
    comparison = index(history["account_bh_fdr"])
    for name in ACCOUNTS:
        values = history["accounts"][name]
        eligible = history["selection"]["gates"].get(name)
        for fee in FEES:
            scoped = values[str(fee)]
            for window, metrics in scoped["metrics"].items():
                bh = comparison.get(name) if (fee, window) == (40, "OOS_2023_2026") else None
                record = {"row_type": "strict_portfolio_pk", "account": name, "maturity_window": window,
                          "fee_bp": fee, "p_raw": bh["p_raw"] if bh else None,
                          "q_bh_fdr": bh["q_bh_fdr"] if bh else None, **metrics}
                if window == "OOS_2023_2026":
                    record["trade_trace_sha256"] = scoped["execution"]["trade_trace_sha256"]
                    record["dynamic_trigger_lots"] = scoped["execution"]["dynamic_trigger_lots"]
                    record["locked_limit_down_count"] = scoped["execution"]["locked_limit_down_count"]
                if window == "OOS_2023_2026" and fee == 40 and eligible:
                    record |= {"all_promotion_conditions_passed": eligible["passed"], **eligible["gates"]}
                rows.append(record)
    return rows


def _attribution(history, live):
    trades = [{"row_type": "portfolio_tactic_attribution", "account": arm, "fee_bp": fee,
               "overlap_allocation": "equal_fractional_additive", **row}
              for arm in (C2, C3, C4) for fee in FEES
              for row in history["accounts"][arm][str(fee)]["attribution"]]
    picks = [{"row_type": "20261203_native_panel_pick", **row} for row in live["picks"]]
    observed = [(p["tactic"], p["code"]) for p in picks]
    if (len(observed) != len(set(observed)) or any(t not in TACTICS for t, _ in observed)
            or any(p["date"] not in (20261203, "20261203", "2026-12-03") for p in picks)):
        raise RuntimeError("B144_LIVE_PICK_DUPLICATES_UNSUPPORTED_TACTIC_OR_DATE")
    return trades + picks


def _recommendation(gate, winner):
    if winner != C0:
        return "B1-45 只封存该研究胜出臂的参数、候选路由与筛选证据，开始独立的新日期前瞻影子验证。"
    if gate["DIAG_SURVIVED_NEW"]:
        return "B1-45 只把诊断胜出的新战法放进固定公式的前瞻影子观察表，累计独立样本。"
    return "B1-45 只积累五套固定规则的前瞻命中与实际成交证据，等待独立样本成熟。"


def _brief(history, live, manifest, hits, advice):
    choices = history["diagnostic_gate"]
    winner = history["selection"]["research_pk_winner"]
    leader = history["selection"]["leader_by_40bp_calmar"]
    best = history["accounts"][leader]["40"]["metrics"]["OOS_2023_2026"]
    status = "通过本轮研究晋级线" if winner != C0 else "保留冻结 S5"
    msg = [
        "# B1-44 价格行为学海选与扩池复盘", "",
        f"新窗第 8/10 轮，先验过线 {len(choices['DIAG_SURVIVED_NEW'])}/5，"
        f"40bp Calmar 第一为 {leader}，CAGR {_percentage(best['calendar_cagr'])}，"
        f"MaxDD {_percentage(best['maxdd'])}，Calmar {_number(best['calmar'])}，成交额中位数 "
        f"{_number(best['amount20_median_rmb'] / 10000 if best['amount20_median_rmb'] is not None else None)} 万元。"
        f"研究裁决为 {status}。", "",
        "## 独立海选", "",
        "同一标的、战法和持有期按真实退出日期做独立清洗。同日等权比较使用相同流动性门槛，"
        "只计在各自评估截止前已经成交并退出的路径。先验结果在计算样本外统计前独立存证。", "",
        "| 战法 | 诊断期 40bp T+30 净超额 | 独立样本 | 先验过线 | LOW 子集 |",
        "|---|---:|---:|---|---|",
    ]
    for tactic, label in zip(TACTICS, NAMES, strict=True):
        d = choices["decisions"][tactic]
        admitted = "过线" if d["survived_new"] else "未过线"
        low = "通过" if d["survived_weak"] else "未入"
        msg.append(f'| {tactic} {label} | {_percentage(d["diagnostic_net_excess"])} | '
                   f'{d["diagnostic_independent_n"]} | {admitted} | {low} |')
    msg += ["", "## 五账户样本外", "",
            f"冻结 S5 使用签名四折原权重，真实回放对三档费率逐次验签。"
            f"新增排序实际拟合 {history['FIT']} 次，本次执行实际拟合 {history['current_fit_calls']} 次。"
            "所有训练使用 30 个交易日隔离带。",
            "BH-FDR 在预先指定的比较族内报告。多个账户共享 S5 锚点，统计依赖条件尚未认证。", "",
            "| 账户 | 40bp CAGR | MaxDD | Calmar | 40bp OOS 买入笔数 |",
            "|---|---:|---:|---:|---:|"]
    for name in ACCOUNTS:
        m = history["accounts"][name]["40"]["metrics"]["OOS_2023_2026"]
        msg.append(f'| {name} | {_percentage(m["calendar_cagr"])} | {_percentage(m["maxdd"])} | '
                   f'{_number(m["calmar"])} | {m["buys"]} |')
    msg += ["", "## 12 月 3 日盘后样例", "",
            "增量 Reader 在独立进程执行。命中名单是盘后观测样例，D+1 执行状态未评估。",
            "回执覆盖与静态 ST 提醒保留在原件。", "",
            "| 战法 | 命中行数 | 代表股（按代码前五） |",
            "|---|---:|---|"]
    for tactic in TACTICS:
        picks = sorted((row for row in live["picks"] if row["tactic"] == tactic), key=lambda p: p["code"])
        preview = "、".join(f'{p["code"]} {p.get("name") or ""}'.strip() for p in picks[:5]) or "—"
        msg.append(f"| {tactic} | {hits[tactic]} | {preview} |")
    execution = history["compute"]["history"]
    live_execution = live["compute"]
    prior = history.get("recovery_provenance")
    recovered = []
    if prior is not None:
        recovered = [
            f"首次历史运行完成 {prior['source_attempt_fit_calls']} 次拟合，回放初始化受临时目录限制中止。"
            f"首次用时 {prior['original_attempt_wall_seconds']:.2f} 秒，累计 CPU "
            f"{prior['original_attempt_cpu_seconds']:.2f} 秒。"
            "恢复阶段逐折重建变换、核对训练及测试行数并验签原权重，再生成预测和回放。"
        ]
    msg += ["", "## 算力与证据", "",
            f"历史阶段 {execution['wall_seconds']:.2f} 秒，独立实扫 {live_execution['wall_seconds']:.2f} 秒。"
            f"历史回放实际 {len(history['compute']['replay']['actual_worker_pids'])} 个 CPU 进程。", "",
            *recovered,
            advice, "",
            "| 本轮其余原件 | 字节数 | SHA-256 |",
            "|---|---:|---|"]
    msg.extend(f'| {r["name"]} | {r["bytes"]} | {r["sha256"]} |' for r in manifest)
    msg += ["", "历史回测保留板块 PIT、静态 ST 及退市覆盖限制。"]
    return ("\n".join(msg) + "\n").encode()


def _record(name, payload):
    return {"name": name, "bytes": len(payload), "sha256": sha256(payload).hexdigest()}


def build(history, live, directory):
    directory = Path(directory)
    candidates = _attribution(history, live)
    picks_by_tactic = Counter(p["tactic"] for p in live["picks"])
    hits = {tactic: picks_by_tactic[tactic] for tactic in TACTICS}
    advice = _recommendation(history["diagnostic_gate"], history["selection"]["research_pk_winner"])
    results = {
        "run_id": "B1-44", "CODEX_MAC_window": "8/10", "next_run_id": "B1-45",
        **history, "live_1203": {k: live[k] for k in ("date", "coverage", "live_pid", "compute")}
        | {"tactic_memberships": hits, "total_tactic_memberships": len(live["picks"]),
           "distinct_stocks": len({p["code"] for p in live["picks"]}),
           "separate_process": history["historical_pid"] != live["live_pid"]},
        "only_next_research_recommendation": advice, "originals": list(ORIGINALS)}
    summary = _trade_summary(history)
    payloads = [(_json(results) + "\n").encode(), _csv(summary), _csv(candidates)]
    manifest = [_record(name, raw) for name, raw in zip(ORIGINALS[:3], payloads, strict=True)]
    payloads.append(_brief(history, live, manifest, hits, advice))
    out = [_record(name, raw) for name, raw in zip(ORIGINALS, payloads, strict=True)]
    if any(r["bytes"] > BYTE_CAP for r in out):
        raise RuntimeError("B144_ONE_OR_MORE_ORIGINALS_EXCEEDS_8500000_BYTES")
    for name, raw in zip(ORIGINALS, payloads, strict=True):
        path = directory / name
        if path.is_file() and path.read_bytes() != raw:
            raise RuntimeError(f"B144_EXISTING_ORIGINAL_DIFFERS:{name}")
    for name, raw in zip(ORIGINALS, payloads, strict=True):
        path = directory / name
        if not path.is_file():
            with path.open("xb") as handle:
                handle.write(raw)
    return out
