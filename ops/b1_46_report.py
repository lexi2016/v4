"""Build and locally sign the four B1-46 originals."""

import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path

from b1_46_eval import ACCOUNTS, E0, E1, E2, E3, E4, FEES, OOS

ORIGINALS = (
    "B1_46_SPLIT_TARGET_AND_BOOK_BLEND_VERDICT.json",
    "B1_46_OOS_PORTFOLIO_PK_SUMMARY.csv",
    "B1_46_REGIME_SLICE_AND_FEATURE_ATTRIBUTION.csv",
    "B1_46_RSI_WINDOW_CLOSURE_BRIEF.md",
)
CAP = 8_500_000


def _csv(rows):
    output = io.StringIO(newline="")
    fields = list(dict.fromkeys(key for row in rows for key in row))
    writer = csv.DictWriter(output, fields, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                         if isinstance(value, (list, dict)) else value for key, value in row.items()})
    return output.getvalue().encode()


def _portfolio(data):
    fdr = {r["member"]: r for r in data["bh_fdr"]["rows"]}
    dsr = {r["account"]: r for r in data["dsr"]["rows"]}
    gates = data["promotion"]["decisions"]
    rows = []
    for account in ACCOUNTS:
        entry = data["accounts"][account]
        for fee in FEES:
            for window, metrics in entry["fees"][str(fee)].items():
                row = {"account": account, "account_label": data["account_labels"][account],
                       "fee_bp_roundtrip": fee, "window": window, **metrics}
                if window == OOS:
                    audit = entry["execution"][str(fee)]
                    row.update({k: audit[k] for k in ("trade_trace_sha256", "actual_buy_amount20_n",
                                "locked_limit_down_count", "unknown_limit_proxy_blocks", "scheduled_limit_open_sells")})
                    if fee == 40:
                        row.update({k: fdr.get(account, {}).get(k) for k in ("p_raw", "q_bh_fdr")})
                        row.update({k: dsr[account][k] for k in ("dsr", "daily_sharpe", "pearson_kurtosis", "skewness")})
                        rule = gates.get(account, {})
                        row.update(n_trials_cum=data["dsr"]["n_trials_cum"],
                                   promoted_gate_pass=rule.get("passed"),
                                   gate_branch_a=rule.get("path_a"), gate_branch_b=rule.get("path_b"),
                                   **rule.get("gates", {}))
                rows.append(row)
    return rows


def _attribution(data):
    rows = []
    for account, windows in data["rank_quality"].items():
        for metric in windows.values():
            result = metric.copy()
            corr = result.pop("corr_vs_core")
            rows.append({"row_type": "RANK_QUALITY", "account": account, **result,
                         "corr_vs_core": corr["daily_mean"], "corr_vs_core_days": corr["days"]})
    for group in data["feature_importance"]["summary"]:
        for rank, feature in enumerate(group["all_features"], 1):
            rows.append({"row_type": "FEATURE_GAIN", "account": group["account"], "regime": group["regime"],
                         "feature_rank": rank, **feature})
    for fold in data["feature_importance"]["per_fold"]:
        for rank, feature in enumerate(fold["features"], 1):
            rows.append({"row_type": "FOLD_GAIN", **{k: v for k, v in fold.items() if k != "features"},
                         "feature_rank": rank, **feature})
    rows.extend({"row_type": "REGIME_SLICE", **s} for s in data["regime_slices"]["rows"])
    return rows


def _pct(n):
    return "NA" if n is None else f"{100 * n:.2f}%"


def _num(n):
    return "NA" if n is None else f"{n:.3f}"


def _brief(data, manifest):
    decision = data["promotion"]
    a40 = {name: data["accounts"][name]["fees"]["40"][OOS] for name in ACCOUNTS}
    leader, winner = (decision[key] for key in ("leader_by_40bp_calmar", "winner"))
    lines = [
        "# B1-46 窗口收官",
        "",
        f"CODEX_MAC 本窗已满 10/10。40bp Calmar 首位 {leader}，"
        f"研究晋级裁决 {winner}。本轮固定拟合 16 次。",
        "",
        "## 对齐隔离带与新增特征",
        "",
    ]
    for previous, current, topic in ((E0, E1, "对齐 30 日实际退出隔离带"), (E1, E2, "新增 6 项量价特征")):
        a, b = a40[previous], a40[current]
        lines.append(f"- {topic}后，{current} 相对 {previous} 的 CAGR "
                     f"{(b['calendar_cagr'] - a['calendar_cagr']) * 100:+.2f} 个百分点，"
                     f"MaxDD {_pct(a['maxdd'])} → {_pct(b['maxdd'])}，"
                     f"Calmar {_num(a['calmar'])} → {_num(b['calmar'])}。")
    old, new = a40[E0], a40[E2]
    lines.extend(["", f"E2 相对原 S5 的 CAGR {_pct(old['calendar_cagr'])} → {_pct(new['calendar_cagr'])}，"
                      f"Calmar {_num(old['calmar'])} → {_num(new['calmar'])}，"
                      f"完整晋级门{'通过' if decision['decisions'][E2]['passed'] else '未通过'}。",
                  "", "## 双态分工与独立复利", ""])
    for name in (E3, E4):
        score = a40[name]
        gate = decision["decisions"][name]["gates"]["cagr_drawdown_path_a_or_b"]
        high_and_tight = score["calendar_cagr"] >= .22 and abs(score["maxdd"]) < .18
        lines.append(f"- {name} 的 40bp CAGR {_pct(score['calendar_cagr'])}，MaxDD {_pct(score['maxdd'])}，"
                     f"Calmar {_num(score['calmar'])}。22% 年化和严格小于 18% 的回撤"
                     f"{'同时达到' if high_and_tight else '未同时达到'}，"
                     f"完整收益回撤路径门{'通过' if gate else '未通过'}。")
    lines.extend(["", "E4 的两本账从各 50 万元开始，独立承担进出场和成本，按日相加人民币净值。"
                      "个股排名及相关性保留在各自袖套。", "",
                  "| 年份 | 体制 | E0 收益 / 回撤 | E3 收益 / 回撤 | E4 收益 / 回撤 |",
                  "|---|---|---:|---:|---:|"])
    slices = {(r["account"], r["year"], r["regime"]): r for r in data["regime_slices"]["rows"] if r["fee_bp"] == 40}
    for year in (2023, 2024, 2025, 2026):
        for regime in ("BEAR", "NON_BEAR"):
            vals = [slices[name, year, regime] for name in (E0, E3, E4)]
            cells = [f"{_pct(r['compounded_return'])} / {_pct(r['maxdd_on_slice_sessions'])}" for r in vals]
            lines.append(f"| {year} | {regime} | " + " | ".join(cells) + " |")
    lines.extend(["", "## B1-47 唯一建议", ""])
    if decision["promoted"]:
        lines.append(f"在新窗将 {winner} 与原 S5 并列登记为固定账户，使用同一候选池和费率进入独立前瞻影子复核。")
    else:
        challenger = decision["best_challenger"]
        lines.append(f"在新窗预登记原 S5 与 {challenger} 的独立前瞻影子对照，沿用现有成交边界和费率。")
    lines.extend(["", "## 其余三件原件", "", "| 文件 | 字节 | SHA-256 |", "|---|---:|---|"])
    lines.extend(f"| {r['name']} | {r['bytes']} | `{r['sha256']}` |" for r in manifest)
    return ("\n".join(lines) + "\n").encode()


def build(history, output_dir):
    directory = Path(output_dir)
    if {p.name for p in directory.iterdir()} - set(ORIGINALS):
        raise RuntimeError("B146_UNEXPECTED_OUTPUT_ITEM")
    contents = ((json.dumps(history, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode(),
                _csv(_portfolio(history)), _csv(_attribution(history)))
    first = [{"name": name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
             for name, raw in zip(ORIGINALS[:3], contents, strict=True)]
    contents += (_brief(history, first),)
    if any(not 0 < len(raw) <= CAP for raw in contents):
        raise RuntimeError("B146_ORIGINAL_FILE_SIZE_BOUND")
    receipt = []
    for name, raw in zip(ORIGINALS, contents, strict=True):
        path = directory / name
        if not path.exists():
            pending = path.with_suffix(".writing")
            with pending.open("xb") as stream:
                try:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                    os.link(pending, path)
                finally:
                    pending.unlink(missing_ok=True)
        if path.is_symlink() or path.read_bytes() != raw:
            raise RuntimeError(f"B146_LOCAL_ORIGINAL_SIGNATURE_FAILED:{name}")
        receipt.append({"name": name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()})
    if {p.name for p in directory.iterdir()} != set(ORIGINALS):
        raise RuntimeError("B146_FOUR_ORIGINAL_FILE_COUNT_FAILED")
    return receipt
