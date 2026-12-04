"""Construct and hash the exact four B1-48 originals before upload."""

from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path

from b1_48_eval import ARMS, FEES, WINDOWS


FILES = ("B1_48_THREE_LINE_V1_VERDICT.json", "B1_48_THREE_LINE_OOS_PK_SUMMARY.csv",
         "B1_48_NOV_DEC03_DAILY_TOP5_PICKS.csv", "B1_48_RSI_INTEGRATION_BRIEF.md")
MAX_BYTES = 8_500_000
SAMPLE_FIELDS = (
    "date", "rank", "symbol", "name", "name_source", "regime_engine", "amount20_yi", "fip_60", "score",
    "b60_pct", "whitebox_bits", "stress_half_new", "order_rank_in_scope", "d1_open_to_exit_net_ret_40bp",
    "early_stop_triggered", "actual_exit_date", "ntb_renewals_asof", "maturity_status", "outcome_basis", "status",
)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _csv(records, fields=None):
    rows = list(records)
    columns = fields or list(dict.fromkeys(k for r in rows for k in r))
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        row = {k: json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
               if isinstance(v, (list, dict, tuple)) else v for k, v in row.items()}
        writer.writerow(row)
    return out.getvalue().encode("utf-8-sig")


def _portfolio(verdict):
    for family, entries in verdict["families"].items():
        pool, horizon = family.split("_H")
        block = "PRIMARY" if family == "light_H5" else "EXPANDED_POOL" if family == "wide_H5" else "EXIT_SENSITIVITY"
        for fee in FEES:
            for arm, book in entries[str(fee)]["accounts"].items():
                for window, row in book["slices"].items():
                    yield {"scope": block, "family": family, "pool": pool, "training_h": 5,
                           "exit_h": int(horizon), "fee_bp": fee, "arm": arm, "window": window, **row}
    for arm, book in verdict["static_non_pit_sector_sensitivity"]["accounts"].items():
        for window, row in book["slices"].items():
            yield {"scope": "RETROSPECTIVE_STATIC_NON_PIT_OUTSIDE_DESIGN",
                   "family": "light_H5", "pool": "light", "training_h": 5, "exit_h": 5, "fee_bp": 40,
                   "arm": arm, "window": window, **row}


def _percent(value):
    return f"{value:.2%}" if value is not None else "NA"


def _pair(metrics):
    return f'{_percent(metrics["cagr"])} / {_percent(metrics["maxdd"])}'


def _brief(verdict, signed_first_three):
    selected = verdict["design_selection"]["arm"]
    accounts = verdict["families"]["light_H5"]["40"]["accounts"]
    chosen = accounts[selected]["slices"]
    replay_rows = []
    for arm in ARMS:
        book = accounts[arm]["slices"]
        replay_rows.append(f"| {arm.split('_', 1)[0]} | " +
                           " | ".join(_pair(book[k]) for k in WINDOWS[:4]) + " | " +
                           _percent(book[WINDOWS[0]]["annual_turnover_reduction_vs_A0"]) + " |")
    samples = verdict["month_sample"]["rows"]
    dec3 = [r for r in samples if r["date"] == 20261203]
    full, bear, ice, non = (chosen[window] for window in WINDOWS[:4])
    state = "已转正" if full["cagr"] > 0. else "仍未转正"
    effect = _percent(full["annual_turnover_reduction_vs_A0"])
    lines = [
        "# B1-48 三线合一全天候短波段集成 V1",
        "",
        f"设计窗截至 2025 年末锁定 {selected}。轻盘 H5 组合扣 40bp 后，全窗年化{state}，"
        f"收益／回撤 {_pair(full)}，两侧年化换手相对 A0 的降幅为 {effect}。",
        f"熊市 {_pair(bear)}，冰点 {_pair(ice)}，震荡／牛市 {_pair(non)}。宏观分裂增益比例为零。",
        "已验收的静态行业映射日期为 2026-12-01。主实证此前计入首次 W>Y 与 B1 回调并使用 FIP 补足。"
        "历史行业热度回填另列非 PIT 敏感性，不参与设计与结论。",
        "",
        "## 五账户轻盘 H5，40bp",
        "",
        "每格为年化净收益／最大回撤。年化换手以两侧真实成交额相对于同日收盘净值计算。",
        "",
        "| 账户 | 全窗 | 熊市 | 冰点 | 震荡／牛市 | 换手降幅 |",
        "|---|---:|---:|---:|---:|---:|",
        *replay_rows,
        "",
        "## 12 月 3 日 Top 5",
        "",
        "已签增量标记 PARTIAL，雷达是盘后独立影子样例。无成交或未成熟字段留空。",
        "",
        "| 排名 | 股票 | 路由 | 得分 | 成熟状态 |",
        "|---:|---|---|---:|---|",
        *[f"| {r['rank']} | {r['name']} {r['symbol']} | {r['regime_engine']} | {r['score']:.6f} | "
          f"{r['maturity_status']} |" for r in dec3],
        "",
        f"近月 {len(verdict['month_sample']['expected_sessions'])} 日，{len(samples)} 行。冻结权重样例 FIT=0。",
        "",
        "## 其余三件原件",
        "",
        "| 文件 | 精确字节 | SHA-256 |",
        "|---|---:|---|",
        *[f"| {x['name']} | {x['bytes']} | `{x['sha256']}` |" for x in signed_first_three],
    ]
    return ("\n".join(lines) + "\n").encode()


def _write_original(path, raw):
    with path.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    actual = path.read_bytes()
    if actual != raw:
        raise RuntimeError(f"B148_LOCAL_ORIGINAL_DIFFERENT:{path.name}")
    return {"name": path.name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}


def build(verdict, output_dir):
    output = Path(output_dir)
    paths = [output / name for name in FILES]
    if any(p.exists() for p in paths):
        raise RuntimeError("B148_ORIGINALS_EXIST")
    originals = [json_bytes(verdict), _csv(_portfolio(verdict)),
                 _csv(verdict["month_sample"]["rows"], SAMPLE_FIELDS)]
    signed = [{"name": path.name, "bytes": len(raw), "sha256": sha256(raw).hexdigest()}
              for path, raw in zip(paths[:3], originals, strict=True)]
    originals.append(_brief(verdict, signed))
    if any(not 0 < len(raw) <= MAX_BYTES for raw in originals):
        # Assess all sizes before publishing even the first original.
        raise RuntimeError(f"B148_SIZE_GATE:{dict(zip(FILES, map(len, originals), strict=True))}")
    return [_write_original(path, raw) for path, raw in zip(paths, originals, strict=True)]
