"""Package the four B1-49 originals from the signed replay and shadow evidence."""

from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path

from b1_48_eval import WINDOWS
from b1_48_report import _csv
from b1_49_eval import ARMS, FEES, FULL, HORIZONS


FILES = (
    "B1_49_KB08_UPGRADE_V2_VERDICT.json",
    "B1_49_SIX_ARM_OOS_PK_SUMMARY.csv",
    "B1_49_NEAR_MONTH_DAILY_TOP5_SHADOW.csv",
    "B1_49_RSI_UPGRADE_BRIEF.md",
)
MAX_BYTES = 8_500_000
SAMPLE_FIELDS = (
    "date", "arm", "rank", "symbol", "name", "name_source", "score", "fip_60", "amount20_yi",
    "breadth", "B60_3d", "B60_3d_state", "regime_engine", "crash", "target_cap_pct",
    "KB08_diagnostic_cap_pct", "ice_funnel_active", "ice_funnel_survivors", "ice_funnel_stage_counts",
    "ice_funnel_diagnostic_survivors", "radar_count", "order_rank_in_scope", "shadow_status",
    "maturity_status", "d1_open_to_exit_net_ret_40bp", "actual_exit_date", "early_stop_triggered",
    "ntb_renewals_asof",
)


def _portfolio_rows(verdict):
    for horizon in HORIZONS:
        family = f"light_H{horizon}"
        for fee in FEES:
            accounts = verdict["families"][family][str(fee)]["accounts"]
            for arm in ARMS:
                for window, row in accounts[arm]["slices"].items():
                    yield {"scope": "PRIMARY" if horizon == 5 else "EXIT_SENSITIVITY", "family": family,
                           "pool": "light", "training_h": 5, "exit_h": horizon, "fee_bp": fee,
                           "arm": arm, "window": window, **row}


def _sample_rows(sample):
    daily, rows = sample["daily"], sample["rows"]
    by_date = defaultdict(list)
    for row in rows:
        by_date[row["date"]].append(row)
    dates = [row["date"] for row in daily]
    if (not dates or dates != sorted(set(dates)) or set(dates) != set(by_date)
            or len(dates) != sample["trade_days"] or (dates[0], dates[-1]) != (sample["first"], sample["last"])):
        raise RuntimeError("B149_ORIGINAL_SHADOW_CALENDAR_MISMATCH")
    candidates = 0
    for session in daily:
        entries = by_date[session["date"]]
        count = session["radar_count"]
        ranks = list(range(1, count + 1)) if count else [None]
        if (not 0 <= count <= 5 or [r["rank"] for r in entries] != ranks
                or any(any(r[key] != value for key, value in session.items()) for r in entries)
                or (count and len({r["symbol"] for r in entries if r["symbol"]}) != count)
                or (not count and (entries[0]["symbol"] or entries[0]["maturity_status"] != "NO_ELIGIBLE_PICK"))):
            raise RuntimeError(f"B149_ORIGINAL_SHADOW_ROW_MISMATCH:{session['date']}")
        candidates += count
    if candidates != sample["candidates"]:
        raise RuntimeError("B149_ORIGINAL_SHADOW_TOTAL_MISMATCH")
    return rows


def _pct(value):
    return "NA" if value is None else f"{value:.2%}"


def _pp(value):
    return "NA" if value is None else f"{value * 100:+.2f} 个百分点"


def _decimal(value):
    return "NA" if value is None else f"{value:.4f}"


def _pair(row):
    return f'{_pct(row["cagr"])}／{_pct(row["maxdd"])}'


def _brief(verdict, earlier):
    choice = verdict["ablation"]
    arm, winner = choice["shadow_arm"], choice["winner"]
    main = verdict["families"]["light_H5"]["40"]["accounts"]
    stress = verdict["families"]["light_H5"]["60"]["accounts"]
    selected = main[arm]["slices"]
    selected_stress = stress[arm]["slices"][FULL]
    sample = verdict["month_shadow"]
    last = sample["daily"][-1]
    endpoint = [r for r in sample["rows"] if r["date"] == last["date"] and r["rank"] is not None]
    if winner:
        decision = f"{winner} 通过预设红线，按 40bp 全窗 Calmar 排序胜出。"
        next_round = f"B1-50 在固定样本和执行口径下比较 {winner}、192、193 与 B1-46 E4。"
    else:
        decision = "没有动态账户通过全部预设红线，近月影子沿用 A4。"
        next_round = "B1-50 在固定样本和执行口径下比较 A4、192、193 与 B1-46 E4。本轮动态账户不晋级。"
    guards = ("maxdd_improves_at_least_5pp", "positive_60bp_full", "sharpe_beats_static", "calmar_beats_static",
              "sa_ir_gate")
    guard_labels = ("回撤", "60bp", "夏普", "Calmar", "SA")
    lines = [
        "# B1-49 三线合一短波段双深研止血升级 V2 实证",
        "",
        f"{decision} 轻盘 T+5、40bp 的全窗、熊市、冰点、震荡／牛市净年化／最大回撤依次为 "
        f"{'、'.join(_pair(selected[k]) for k in WINDOWS[:4])}，60bp 全窗为 {_pair(selected_stress)}。",
        f"SA 的全窗配对净年化 IR 为 {_decimal(choice['sa_full_window_paired_net_annual_ir'])}，"
        f"门槛为 {choice['sa_gate_required']:+.2f}。冻结权重复用 FIT={verdict['actual_FIT']}。",
        "",
        "| 轻盘 T+5 | 40bp 全窗 | 60bp 全窗 | 40bp 对 A4 年化／回撤差 | 40bp 对 S0 年化／回撤差 | 未过红线 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for account in ARMS:
        row = main[account]["slices"][FULL]
        gate_evidence = choice["arms"].get(account)
        failed = "、".join(label for key, label in zip(guards, guard_labels, strict=True)
                          if gate_evidence and not gate_evidence["gates"][key])
        lines.append(f"| {account} | {_pair(row)} | {_pair(stress[account]['slices'][FULL])} | "
                     f"{_pp(row['cagr_delta_vs_A4'])}／{_pp(row['maxdd_improvement_vs_A4'])} | "
                     f"{_pp(row['cagr_delta_vs_S0'])}／{_pp(row['maxdd_improvement_vs_S0'])} | {failed or '—'} |")
    lines += [
        "",
        f"## {last['date']} 近月样例终点",
        "",
        f"状态 {last['shadow_status']}，B60 三日均值 {_pct(last['B60_3d'])}，状态 {last['B60_3d_state']}，"
        f"影子目标上限 {last['target_cap_pct']}%，KB-08 诊断档 {last['KB08_diagnostic_cap_pct']}%，"
        f"实际出票 {last['radar_count']} 只。近月覆盖 {sample['trade_days']} 日、{sample['candidates']} 条候选，"
        f"历史重叠收盘信号核对 {verdict['shadow_overlap']['rows']} 行。",
        "",
    ]
    if endpoint:
        lines += ["| 排名 | 候选 | 成熟状态 |", "|---:|---|---|"]
        for row in endpoint:
            name = row["name"].replace("|", "\\|")
            lines.append(f"| {row['rank']} | {name} {row['symbol']} | {row['maturity_status']} |")
    else:
        lines.append("终点随文件保留空选股记录，实际候选数为零。")
    lines += [
        "",
        "## B1-50 衔接",
        "",
        next_round,
        "主表沿用轻盘 T+5，并列 T+3、40bp 与 60bp、相同成熟截止日、分态切片及既定审计阈值。"
        "历史 OOS 的晋级裁决属于研究筛选，近月清单是盘后影子记录。",
        "",
        "## 其余三件原件",
        "",
        "| 文件 | 字节 | SHA-256 |",
        "|---|---:|---|",
        *[f"| {item['name']} | {item['bytes']} | `{item['sha256']}` |" for item in earlier],
    ]
    return ("\n".join(lines) + "\n").encode()


def _manifest(name, payload):
    return {"name": name, "bytes": len(payload), "sha256": sha256(payload).hexdigest()}


def build(verdict, output_dir):
    """Validate publication gates before writing and verify the original bytes on disk."""
    output = Path(output_dir)
    if any(output.iterdir()):
        raise RuntimeError("B149_OUTPUT_NOT_EMPTY")
    shadow = verdict["month_shadow"]
    decision = verdict["ablation"]
    if (verdict["actual_FIT"] != 0 or shadow["fit"] != 0
            or shadow["arm"] != decision["shadow_arm"] or shadow["arm"] != (decision["winner"] or "A4")
            or verdict["shadow_overlap"]["matched_rate"] != 1.):
        raise RuntimeError("B149_ORIGINAL_CONTRACT_MISMATCH")
    raw = [
        (json.dumps(verdict, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode(),
        _csv(_portfolio_rows(verdict)),
        _csv(_sample_rows(shadow), SAMPLE_FIELDS),
    ]
    receipts = [_manifest(name, payload) for name, payload in zip(FILES[:3], raw, strict=True)]
    raw.append(_brief(verdict, receipts))
    receipts.append(_manifest(FILES[3], raw[3]))
    if any(not 0 < entry["bytes"] <= MAX_BYTES for entry in receipts):
        raise RuntimeError(f"B149_OUTPUT_SIZE_GATE:{dict(zip(FILES, map(len, raw), strict=True))}")
    for manifest, payload in zip(receipts, raw, strict=True):
        path = output / manifest["name"]
        with path.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != payload:
            raise RuntimeError(f"B149_OUTPUT_READBACK_MISMATCH:{path.name}")
    return receipts
