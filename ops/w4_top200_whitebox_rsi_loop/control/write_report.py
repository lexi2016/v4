"""Render a concise, source-backed owner report after the sole OOS pass."""

import csv
from pathlib import Path

from bind_is_incumbents import ROOT, digest, load


IS = ROOT / "is/full"
OOS = ROOT / "oos/full"
REPORT = ROOT / "delivery/W4_RSI_LOOP_FINAL_REPORT_20261208.md"
LOCK = IS / "W4_RSI_LOOP_FINAL_LOCK.json"
LABEL = {"A": "A 底座排雷", "B_H10": "B 低吸 H10", "B_H20": "B 低吸 H20", "C": "C 强势 H1"}
PAINS = {
    "WHITE_BIAS_OVEREXTENSION": "高位白线乖离过大",
    "VOLUME_UPPER_SHADOW_EXHAUSTION": "放量长上影透支",
    "UNDERWATER_POS250_HIGH": "高位白黄线破位",
    "HIGH_RESID_CHASE": "高位残差涨势追高",
    "HIGH_ILLIQUID_WEAK_CLOSE": "低流动性弱收盘",
}


def table(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def num(value):
    return float(value) if value not in (None, "") else None


def pct(value):
    x = num(value)
    return f"{x:.2%}" if x is not None else "—"


def dec(value):
    x = num(value)
    return f"{x:.3f}" if x is not None else "—"


def compact(row):
    return f"{pct(row['cagr'])} / {dec(row['sharpe'])} / {pct(row['maxdd'])}"


def locate(rows, name, round_stage, cost=60):
    candidates = [row for row in rows if row["arm"] == name and row["round"] == round_stage
                  and int(row["cost_bp"]) == cost]
    if len(candidates) != 1:
        raise ValueError((name, round_stage, cost, len(candidates)))
    return candidates[0]


def produce():
    is_findings = load(IS / "RSI_FINDINGS.json")
    oos_findings = load(OOS / "RSI_FINDINGS.json")
    lock = load(LOCK)
    lock_sha = digest(LOCK)
    assert oos_findings["status"] == "COMPLETE" and oos_findings["lock_sha256"] == lock_sha
    assert lock["safety"]["owner_scope"] == "OWNER_AUTHORIZED_PROXY_RESEARCH" and lock["safety"]["pit_certified"] is False
    assert (lock["IS_2022_plus_read_bytes"] == lock["IS_2022_plus_parquet_footer_bytes"] == 0)
    is_rows, oos_rows = table(IS / "RSI_SCORECARD.csv"), table(OOS / "RSI_SCORECARD.csv")
    pains = is_findings["R1"]["worst_cells"]
    worst = pains[0]
    r3 = is_findings["R3"]
    primary_b = r3["B_primary_horizon"]
    winner = [name for name, detail in oos_findings["verdicts"].items() if detail["verdict"] == "CANDIDATE_FOR_REDTEAM"]
    disposition = "、".join(winner) if winner else "无方案通过红队候选门槛"
    lines = [
        "# V4-W4-TOP200-WHITEBOX-RSI-LOOP-01 最终报告", "",
        "本轮为 `OWNER_AUTHORIZED_PROXY_RESEARCH`，`pit_certified=false`。共同池以 2025–2026 年留存名称和 ST 状态"
        "筛选历史股票，缺值回退至 2024 年，历史名单因此存在前视偏差。现役对照与三套白盒使用同源底板、共同池及严格成交代理。"
        f"Round 1 的最差 H10 左尾来自{PAINS[worst['profile_bucket']]}，Round 2 完成 A/B/C 的 60bp 账户回测，"
        f"Round 3 {'保留' if r3['retained'] else '淘汰'}唯一一次缩量阈值精修（0.90→0.75），B 的主期限冻结为 {primary_b.removeprefix('B_')}。"
        f"锁盘后唯一一次 OOS 的裁决结果为 {disposition}。", "",
        "## IS 与 OOS 的 60bp 账户对比", "",
        "每格前三项依次为 CAGR、Sharpe、MaxDD。P5 取已闭合交易净收益的 5% 分位，Lift 按信号日的可观察 Top200 基准匹配。", "",
        "| 账户 | IS CAGR / Sharpe / MaxDD | OOS CAGR / Sharpe / MaxDD | OOS 交易 P5 | OOS Top200 Lift | OOS 裁决 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for arm in ("V4_DUALCORE", "B1-60", "OLD28_R1", "A", "B_H10", "B_H20", "C"):
        i = locate(is_rows, arm, "R3_FINAL" if arm in LABEL else "R1")
        o = locate(oos_rows, arm, "OOS")
        verdict = o["verdict"] or "冻结对照"
        if arm in {"B_H10", "B_H20"}:
            verdict += "（锁定主期限）" if arm == primary_b else "（次期限）"
        lines.append(f"| {LABEL.get(arm, arm)} | {compact(i)} | {compact(o)} | {pct(o['p5'])} | "
                     f"{dec(o['top200_lift'])} | {verdict} |")
    lines += ["", "## 三轮残差证据", "",
              "| Round 1 底座组合 | 出手数 | H5 净均值 | H10 净均值 | H10 P5 | Top200 Lift |",
              "|---|---:|---:|---:|---:|---:|"]
    for row in pains:
        lines.append(f"| {PAINS[row['profile_bucket']]} | {row['selected']} | {pct(row['H5_mean'])} | "
                     f"{pct(row['H10_mean'])} | {pct(row['H10_p5'])} | {dec(row['top200_lift'])} |")
    lines += ["", "Round 2 逐案复盘已闭合亏损、未命中组左尾及四个指定年份。", "",
              "| 账户 | 亏损单 | 未命中 P5 | 2008 年度收益 | 2015 年度收益 | 2018 年度收益 | 2021 年度收益 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for row in is_findings["R2"]["drawdowns_losses_and_misses"]:
        years = {int(y["year"]): pct(y["annual_return"]) for y in row["drawdown_years"]}
        line = " | ".join(years.get(year, "—") for year in (2008, 2015, 2018, 2021))
        lines.append(f"| {LABEL.get(row['arm'], row['arm'])} | {row['loss_n']} | {pct(row['miss_p5'])} | {line} |")
    b2, b3 = (locate(is_rows, primary_b, round_) for round_ in ("R2", "R3_FINAL"))
    c60, c40, c100 = (locate(oos_rows, "C", phase, cost)
                     for phase, cost in (("OOS", 60), ("OOS", 40), ("OOS_STRESS", 100)))
    lines += ["",
              f"B 主期限的 IS Calmar 由 {dec(b2['calmar'])} 变为 {dec(b3['calmar'])}，CAGR 由 {pct(b2['cagr'])} "
              f"变为 {pct(b3['cagr'])}。精修是否保留只根据 IS 的 Calmar、Sharpe、已闭合交易 P5 字典序。", "",
              f"C 的 OOS 40bp、60bp、100bp CAGR 分别为 {pct(c40['cagr'])}、{pct(c60['cagr'])}、{pct(c100['cagr'])}。"
              f"60bp 开盘涨停拒单 {c60['up_open_rejections']}/{c60['actual_open_intents']}，"
              f"另有开盘状态不明 {c60['unknown_open_rejections']} 笔、开盘缺失 {c60['missing_open_rejections']} 笔。", "",
              "## 白盒研究纪律", "",
              f"1. 高位白线乖离过大的底座票单列复核。该格 H10 P5 为 {pct(worst['H10_p5'])}，样本数为 {worst['H10_n']}。",
              "2. 先核底座的原始排序、日期与名额，再统计排雷影响。A 保留原排行，去掉触发条件的候选并保留空位。",
              "3. 低吸拆开 H10 和 H20。规则精修只更改一个缩量阈值，判断时同时核收益、回撤和左尾。",
              "4. 高位强势脉冲按 H1 独立核算。记录次日开盘拒单和 40/60/100bp 费用敏感性，并要求账户越过冻结门槛。",
              "5. 长历史规模用 AMT20 分位与 ASYM_ILLIQ 表征。行业聚集用静态图谱只作诊断，近期实际市值快照证据不足时保留缺值。", "",
              "## 输入、成交与交付口径", "",
              "- 区间为 2008-01-02 至 2021-12-31 IS，以及 2022-01-04 至 2026-12-04 已揭示 OOS。预热数据只用于历史窗口和状态初始化。",
              "- IS 的混合行情与共同池 2022+ 行和 Parquet Footer 实际读入 0 B。七个受禁路径打开均被沙箱拒绝。10 日严格冒烟有效率 96.83%。",
              "- Top200 标签以 D+1 开盘至 D+2 收盘排序，额外保留沿用 W4 的标签口径供对照。H5/H10 画像采用开盘到对应收盘的代理，账户回放依期限安排开盘退出并延迟不可成交的出口。",
              "- 60bp 为双边往返总成本，各侧 30bp，另列 OOS 40bp 对照。账户按等权独立现金槽位逐日记账。",
              "- 冻结对照沿用 W2 排名与路由，执行本轮统一严格开盘代理。原生 W2 净额交割收益、实际排队成交与历史 PIT 标注仍待认证。",
              "- 白盒模型拟合 0。A/B/C 分别有 2/4/4 条命名逻辑规则，对应 5/9/7 个原子阈值比较，全部可在冻结锁核查。",
              "- 历史市值使用明确的流动性代理。37 类 Dot L2 行业内聚集采用 `STATIC_INDUSTRY_EXPLORATORY_ONLY`，图谱的历史生效日无法确认。近期样本市值字段留空。",
              f"- OOS 只执行一次。冻结锁文件 SHA-256 为 `{lock_sha}`。",
              "- 年度净值收益、换手、胜率、相关性、拒单、画像分位数及行业集中度收录于相应 CSV。原始逐日净值与诊断明细留本机。",
              "- `RESEARCH_ONLY=true`，`production_allowed=false`，`buy_gate_updated=false`，`orders_sent=false`。", ""]
    with REPORT.open("x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(REPORT)


if __name__ == "__main__":
    produce()
