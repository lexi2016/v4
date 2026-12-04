"""Preserve and sign the four B1-47 original deliverables."""

import csv
from hashlib import sha256
import io
import json
from pathlib import Path

from b1_47_eval import DESIGN, FEES


FILES = ("B1_47_ULTRA_SHORT_WEAK_REGIME_VERDICT.json",
         "B1_47_T2_T3_T5_OOS_PK_SUMMARY.csv",
         "B1_47_NOV_DEC03_DAILY_TOP5_PICKS.csv",
         "B1_47_RSI_ULTRA_SHORT_BRIEF.md")
MAX_BYTES = 8_500_000
SAMPLE_FIELDS = (
    "date", "rank", "symbol", "name", "amount20_yi", "b60_pct", "pred_win_prob",
    "hybrid_score", "key_drivers", "d1_open_to_tH_net_ret_40bp", "maturity_status",
    "horizon", "actual_exit_date", "session_status", "name_source",
)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _csv(records, fields=None):
    if fields is None:
        records = tuple(records)
        fields = list(dict.fromkeys(key for row in records for key in row))
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n", extrasaction="raise")
    writer.writeheader()
    for row in records:
        writer.writerow({k: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                         if isinstance(v, (dict, list, tuple)) else v for k, v in row.items()})
    return stream.getvalue().encode("utf-8-sig")


def _portfolio(verdict):
    for arm, account in verdict["accounts"].items():
        identity = {k: account[k] for k in ("horizon", "head", "top_n", "exit", "stress_policy")}
        for fee in FEES:
            for window, metrics in account["fees"][str(fee)]["slices"].items():
                row = {k: v for k, v in metrics.items() if k != "amount20_tiers"}
                gain = account["top_five_gain_share"][window]
                yield {"arm": arm, **identity, "fee_bp_roundtrip": fee, "window": window,
                       "amount20_tier": "ALL", **row, "top_five_native_gain_share": gain}
                for size, tier_metrics in metrics["amount20_tiers"].items():
                    yield {"arm": arm, **identity, "fee_bp_roundtrip": fee, "window": window,
                           "amount20_tier": size, **tier_metrics, "top_five_native_gain_share": gain}


def _ratio(value):
    return f"{value:.2%}" if value is not None else "NA"


def _number(value):
    return f"{value:.3f}" if value is not None else "NA"


def _brief(verdict, manifest):
    chosen = verdict["design_selection"]["winner_horizon"]
    key = verdict["design_selection"]["arm"]
    model = verdict["accounts"][key]
    score = model["fees"]["40"]["slices"]
    sample = verdict["month_sample"]
    ordered = sample["rows"]
    dec3 = [r for r in ordered if r["date"] == 20261203]
    comparison = []
    for h, arm in DESIGN.items():
        rows = verdict["accounts"][arm.key]["fees"]["40"]["slices"]
        for label, title in (("BEAR_B60_LT35", "熊市 <35%"), ("ICE_B60_LT20", "冰点 <20%")):
            row = rows[label]
            comparison.append(f"| T+{h} | {title} | {row['days']} | {_ratio(row['absolute_win'])} | "
                              f"{_ratio(row['cagr'])} | {_ratio(row['maxdd'])} | {_ratio(row['pick_coverage'])} "
                              f"| {_number(row['calmar'])} | {_number(row['bh_q_40bp'])} |")
    universe = (("12 月 3 日 PARTIAL " + "、".join(f"{r['name']}（{r['symbol']}）" for r in dec3))
                if dec3 else "12 月 3 日未取得合格且已验证的样例行。")
    coverage = score["BEAR_B60_LT35"]["pick_coverage"]
    win = score["BEAR_B60_LT35"]["absolute_win"]
    judgement = ("熊市成熟成交的绝对胜率超过五成，个别日及后续日期仍独立核算。"
                 if win is not None and win > .5 else "熊市成熟成交的绝对胜率未超过五成。")
    text = [
        "# B1-47 极端弱市超短选股实证",
        "",
        f"截至 2025 年末的设计窗锁定 T+{chosen}。2026 年样例使用同一折两态模型的冻结权重，样例 FIT=0。",
        f"熊市完整出票 {_ratio(coverage)}。{judgement}",
        "历史回测截至 2026-12-01。12 月 2–3 日只进样例及成熟跟踪，日线增量标为 PARTIAL。",
        "",
        "## 共同对照档",
        "",
        "固定 40bp、HYBRID Top 5、收盘退出、每日 100% 预算，完整出票覆盖以满足当日目标票数计。",
        "",
        "| 期限 | 切片 | 日数 | 绝对赚钱胜率 | 年化 | 最大回撤 | 出票覆盖 | Calmar | BH q |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        *comparison,
        "",
        "## 11 月至 12 月 3 日每日 Top 5",
        "",
        universe,
        "未成熟收益在原始 CSV 保留空值，预测概率不等同于已实现胜率。",
        "",
        "| 日期 | 冻结 Top 5 |",
        "|---|---|",
    ]
    by_date = {}
    for row in ordered:
        by_date.setdefault(row["date"], []).append(row)
    for date in sample["expected_sessions"]:
        rows = by_date.get(date, [])
        names = "、".join(f"{row['name']}（{row['symbol']}）" for row in rows) if rows else "无已验证样例"
        text.append(f"| {date} | {names} |")
    correction = verdict.get("static_proxy_correction")
    if correction:
        text.extend(["", "## 静态 ST 修正", "",
                     f"自 {correction['veto_from']} 起，在计算同伴和池内秩前隔离已知 ST 样本 "
                     f"{correction['veto']['removed_rows']:,} 行。沿用 48 份原权重，修正 FIT=0。"
                     "静态来源缺失仍保留未知，原设计档及截至该快照日的每日 40bp 净值回报已核对。"])
    text.extend(["", "## 其余三件原件", "", "| 文件 | 字节 | SHA-256 |", "|---|---:|---|"])
    text.extend(f"| {row['name']} | {row['bytes']} | `{row['sha256']}` |" for row in manifest)
    return ("\n".join(text) + "\n").encode()


def _write_original(path, raw):
    if len(raw) > MAX_BYTES:
        raise RuntimeError(f"B147_ORIGINAL_EXCEEDS_LIMIT:{path.name}:{len(raw)}")
    with path.open("xb") as f:
        f.write(raw)
    return {"name": path.name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}


def build(verdict, output_dir):
    output_dir = Path(output_dir)
    if any((output_dir / name).exists() for name in FILES):
        raise FileExistsError("B147_OUTPUT_ALREADY_EXISTS_VERIFY_BEFORE_RESUME")
    original_data = (json_bytes(verdict), _csv(_portfolio(verdict)),
                     _csv(verdict["month_sample"]["rows"], SAMPLE_FIELDS))
    manifest_data = [{"name": name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
                     for name, raw in zip(FILES[:3], original_data, strict=True)]
    raw_items = (*original_data, _brief(verdict, manifest_data))
    if any(len(raw) > MAX_BYTES for raw in raw_items):
        raise RuntimeError(f"B147_ORIGINAL_EXCEEDS_LIMIT:{[len(raw) for raw in raw_items]}")
    return [_write_original(output_dir / name, raw) for name, raw in zip(FILES, raw_items, strict=True)]
