"""Machine-readable originals and a bounded plain-language B1-45 brief."""
import csv
from hashlib import sha256
import io
import json
from pathlib import Path

from b1_45_eval import ACCOUNTS, D0, D1, D2, D3, D4, FEES, OOS, REGIMES

ORIGINALS = (
    "B1_45_DUAL_REGIME_RANK_PEER_VERDICT.json",
    "B1_45_OOS_PORTFOLIO_PK_SUMMARY.csv",
    "B1_45_DUAL_FEATURE_AND_SLICE_ATTRIBUTION.csv",
    "B1_45_RSI_DUAL_ENGINE_BRIEF.md",
)
CAP = 8_500_000


def _csv(rows):
    buf = io.StringIO(newline="")
    names = list(dict.fromkeys(k for row in rows for k in row))
    writer = csv.DictWriter(buf, names, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                         if isinstance(v, (dict, list)) else v for k, v in row.items()})
    return buf.getvalue().encode()


def _portfolio(data):
    fdr = {r["member"]: r for r in data["bh_fdr"]["rows"]}
    dsr = {r["account"]: r for r in data["dsr"]["rows"]}
    decisions = data["promotion"]["decisions"]
    records = []
    for account in ACCOUNTS:
        body = data["accounts"][account]
        for fee in FEES:
            for window, metrics in body["fees"][str(fee)].items():
                row = {"account": account, "fee_bp_roundtrip": fee, "window": window, **metrics}
                if window == OOS:
                    execution = body["execution"][str(fee)]
                    row.update({k: execution[k] for k in (
                        "trade_trace_sha256", "actual_buy_amount20_n", "locked_limit_down_count",
                        "unknown_limit_proxy_blocks", "scheduled_limit_open_sells")})
                    if fee == 40:
                        row.update({k: fdr.get(account, {}).get(k) for k in ("p_raw", "q_bh_fdr")})
                        row.update({k: dsr[account][k] for k in ("dsr", "daily_sharpe", "pearson_kurtosis", "skewness")})
                        row.update(n_trials_cum=data["dsr"]["n_trials_cum"])
                        action = decisions.get(account, {})
                        row.update(promoted_gate_pass=action.get("passed"), gate_branch_a=action.get("path_a"),
                                   gate_branch_b=action.get("path_b"), **action.get("gates", {}))
                records.append(row)
    return records


def _attribution(data):
    rows = []
    for account, windows in data["rank_quality"].items():
        for diagnostic in windows.values():
            metric = diagnostic.copy()
            corr = metric.pop("corr_vs_core")
            rows.append({"row_type": "RANK_QUALITY", "account": account, **metric,
                         "corr_vs_core": corr["daily_mean"], "corr_vs_core_days": corr["days"]})
    for regime, group in data["feature_importance"]["regimes"].items():
        for rank, row in enumerate(group["all_features"], 1):
            rows.append({"row_type": "D3_REGIME_GAIN", "account": D3, "regime": regime,
                         "feature_rank": rank, **row})
    for fold in data["feature_importance"]["per_fold"]:
        for rank, row in enumerate(fold["features"], 1):
            rows.append({"row_type": "D3_FOLD_GAIN", "account": D3, "regime": fold["regime"],
                         "year": fold["year"], "train_rows": fold["train_rows"], "test_rows": fold["test_rows"],
                         "feature_rank": rank, **row})
    for row in data["six_feature_coverage"]:
        rows.append({"row_type": "D3_FEATURE_COVERAGE", "account": D3, **row})
    for row in data["bleeding_slices"]["all"]:
        rows.append({"row_type": "YEAR_REGIME_BLEEDING", **row})
    return rows


def _percent(number):
    return f"{number * 100:.2f}%" if number is not None else "CANNOT_CONFIRM"


def _number(number, precision=4):
    return f"{number:.{precision}f}" if number is not None else "CANNOT_CONFIRM"


def _brief(data, manifest):
    promotion = data["promotion"]
    challenger, leader, chosen = (promotion[k] for k in ("best_challenger", "leader_by_40bp_calmar", "winner"))
    metrics = {name: data["accounts"][name]["fees"]["40"][OOS] for name in ACCOUNTS}
    ranking = {name: data["rank_quality"][name][f"{OOS}:ALL"] for name in ACCOUNTS}
    comparison = data["feature_importance"]["regimes"]
    gates = "通过全部研究晋级门" if promotion["promoted"] else "沿用老 S5"
    lines = [
        "# B1-45 S5 双态、池内秩与同伴传导",
        "",
        f"CODEX_MAC 第 9/10 轮。五账户 40bp Calmar 第一为 {leader[:2]}，"
        f"最佳挑战为 {challenger[:2]}，研究裁决为 {chosen[:2]}，{gates}。",
        "",
        "## 消融",
        "",
    ]
    for baseline, current, description in ((D0, D1, "截面秩"), (D1, D2, "双态分流"),
                                            (D2, D3, "同伴与路径"), (D0, D4, "50/50 融合")):
        old, new = metrics[baseline], metrics[current]
        lines.append(f"- {current[:2]} 相对 {baseline[:2]}（{description}）的 CAGR 变化 "
                     f"{(new['calendar_cagr'] - old['calendar_cagr']) * 100:+.2f} 个百分点，"
                     f"最大回撤变化 {(new['maxdd'] - old['maxdd']) * 100:+.2f} 个百分点，"
                     f"Calmar {_number(old['calmar'], 3)} → {_number(new['calmar'], 3)}。")
    lines += ["", "D1–D3 的实际退出日也避开最后 30 个训练边界交易日。D0 签名权重沿用其原始"
              "信号日隔离带，成熟退出可至上一年最后交易日。D1/D0 的差值同时包含这个样本差异。",
              "", "## D3 看重的特征", ""]
    for regime in REGIMES:
        panel = comparison[regime]
        top = "、".join(f"{r['feature']} {_percent(r['mean_fold_gain_share'])}" for r in panel["top5"])
        peer = next(i for i, r in enumerate(panel["all_features"], 1) if r["feature"] == "peer_ret5_spread")
        lines.append(f"- {regime} 的前五为 {top}。同伴传导排第 {peer}，平均折内 Gain 占比 "
                     f"{_percent(panel['all_features'][peer - 1]['mean_fold_gain_share'])}。")
    for name in (D0, D2, D3):
        row = ranking[name]
        lines.append(f"- {name[:2]} 日均 RankIC {_number(row['rank_ic'])}，RankICIR "
                     f"{_number(row['rank_ic_ir'])}，Top3−Bottom3 "
                     f"{_percent(row['top3_minus_bottom3_same_pool_net_excess'])}。")
    ic, spread = "rank_ic", "top3_minus_bottom3_same_pool_net_excess"
    d3, d2, legacy = (ranking[name] for name in (D3, D2, D0))
    ordered = all(r[k] is not None for r in (d3, d2, legacy) for k in (ic, spread))
    if ordered:
        deltas = {k: d3[k] - d2[k] for k in (ic, spread)}
        improved = all(deltas[k] > 0 and d3[k] > legacy[k] for k in (ic, spread))
        readout = "两项均超过 D2 与老 S5，头部区分度改善。" if improved else "两项未同时超过 D2 与老 S5，稀释问题未获完整改善证据。"
        lines.append(f"- 六项增量相对 D2 的 RankIC 变化 {deltas[ic]:+.4f}，"
                     f"Top3−Bottom3 变化 {deltas[spread] * 100:+.2f} 个百分点。{readout}")
    else:
        lines.append("- 六项增量的完整排序对照为 CANNOT_CONFIRM。")
    result = "。".join(f"{name[:2]}{'通过全部研究晋级门' if promotion['decisions'][name]['passed'] else '未通过全部研究晋级门'}"
                      for name in (D3, D4))
    lines += ["", result + "。",
              "", "## B1-46 唯一建议", ""]
    if promotion["promoted"]:
        lines.append(f"冻结 {chosen[:2]}，用同一候选池、成交规则与成本假设做独立前瞻影子复核。")
    else:
        lines.append("在相同实际退出隔离带下预登记 D0 原口径与 D1 秩口径的单变量对照，优先确认截面秩的独立贡献。")
    lines += ["", "## 其余三件原件", "",
              "| 文件 | 字节 | SHA-256 |", "|---|---:|---|"]
    lines.extend(f"| {row['name']} | {row['bytes']} | `{row['sha256']}` |" for row in manifest)
    return ("\n".join(lines) + "\n").encode()


def build(history, output_dir):
    directory = Path(output_dir)
    if set(p.name for p in directory.iterdir()) - set(ORIGINALS):
        raise RuntimeError("B145_UNEXPECTED_OUTPUT_ITEM")
    contents = (json.dumps(history, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False).encode() + b"\n",
                _csv(_portfolio(history)), _csv(_attribution(history)))
    entries = [{"name": name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
               for name, raw in zip(ORIGINALS[:3], contents, strict=True)]
    contents += (_brief(history, entries),)
    if any(not 0 < len(raw) <= CAP for raw in contents):
        raise RuntimeError("B145_ORIGINAL_FILE_SIZE_BOUND")
    manifest = []
    for name, raw in zip(ORIGINALS, contents, strict=True):
        path = directory / name
        if path.is_file():
            if path.read_bytes() != raw:
                raise RuntimeError(f"B145_EXISTING_ORIGINAL_CONTENT_CONFLICT:{name}")
        else:
            with path.open("xb") as stream:
                stream.write(raw)
        signature = sha256(raw).hexdigest()
        if path.stat().st_size != len(raw) or sha256(path.read_bytes()).hexdigest() != signature:
            raise RuntimeError(f"B145_LOCAL_ORIGINAL_SIGNATURE_FAILED:{name}")
        manifest.append({"name": name, "bytes": len(raw), "sha256": signature})
    if {p.name for p in directory.iterdir()} != set(ORIGINALS):
        raise RuntimeError("B145_FOUR_ORIGINAL_FILE_COUNT_FAILED")
    return manifest
