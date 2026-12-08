"""Build the owner report from the frozen selection and one-pass diagnostics."""

from custody_r07 import IS, LOCK, OOS, digest, load
from package_r07 import DELIVERY, REPORT, SCORE, rows


BASE = "V4_DUALCORE"
BLEND = "BLEND_50_50"


def pct(value):
    return f"{float(value):.2%}" if value not in (None, "") else "—"


def dec(value, n=3):
    return f"{float(value):.{n}f}" if value not in (None, "") else "—"


def brief(row):
    return f"{pct(row['cagr'])} / {dec(row['sharpe'])} / {pct(row['maxdd'])}"


def by_cost(phase, cost):
    table = [row for row in rows(phase / SCORE)[1] if int(row["cost_bp"]) == cost]
    result = {row["arm"]: row for row in table}
    if len(table) != len(result) or len(result) != 11:
        raise ValueError(f"Unexpected R07 scorecard count for {phase.name} {cost}bp")
    return result


def write_report():
    lock = load(LOCK)
    is_stage = load(IS / "STAGE_RECEIPT.json")
    oos_stage = load(OOS / "STAGE_RECEIPT.json")
    selected = is_stage["selection"]
    if selected != oos_stage["selection"] or lock.get("FIT") != 0:
        raise ValueError("Report requires unchanged IS selection and FIT=0")
    ledger = load(IS / "TRIAL_LEDGER.json")
    trials = [x["trial_id"] for x in ledger["trials"]]
    assert len(trials) == len(set(trials)) == 10 and BLEND in trials
    primary = selected["selected_arm"] or BASE
    diag = selected["blend_whitebox_arm"]
    is60, oos60, oos40 = by_cost(IS, 60), by_cost(OOS, 60), by_cost(OOS, 40)
    assert set(is60) == set(oos60) == set(oos40) == set(trials) | {BASE}
    lines = ["# W4 R07 白盒仓位风控与降换手", "",
             "本轮为 `OWNER_AUTHORIZED_PROXY_RESEARCH`，`pit_certified=false`，`POST_REVEAL_EXPLORATION=true`。"
             "复用已签名 20 年沪深底盘，历史共同池使用静态 2025–2026 名称/ST，缺字段回退至 2024 年，历史入池含已披露的前视限制。"
             f"IS 五折冻结 `{selected['verdict']}`，主口径账户为 `{primary}`。锁后揭示期仅单通一次。"
             f"60bp 的 CAGR / Sharpe / MaxDD 为 {brief(oos60[primary])}，现役双核同源严格开盘代理为 {brief(oos60[BASE])}。"
             f"固定 50/50 合体使用 `{diag}` 与现役双核，OOS 60bp 为 {brief(oos60[BLEND])}。", "",
             "## 60bp 固定试验结果", "",
             f"IS 同折对照 Sharpe 为 {dec(is60[BASE]['sharpe'],6)}、MaxDD 为 {pct(is60[BASE]['maxdd'])}。"
             f"门限要求 Sharpe 严格高于同折对照、MaxDD 至少为 {pct(selected['drawdown_threshold'])}。"
             "合格网格按 Sharpe、Calmar、已闭合单笔 P5 依序择优。合体一开始各占初始现金一半，两个账户持续独立结算，收益和成交额汇总后计指标。", "",
             "| 账户 | IS CAGR / Sharpe / MaxDD | IS 门禁 | OOS CAGR / Sharpe / MaxDD | OOS Calmar | 年化双边换手 | 平均仓位 | 单笔 P5 | 日收益相关性 |",
             "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for arm in (BASE, *trials):
        a, b = is60[arm], oos60[arm]
        gate = "通过" if arm in selected["passing_arms"] else "未通过" if arm not in (BASE, BLEND) else "—"
        label = f"{arm}（锁定）" if arm == primary else arm
        lines.append(f"| {label} | {brief(a)} | {gate} | {brief(b)} | {dec(b['calmar'])} | "
                     f"{dec(b['annualized_two_way_turnover'])} | {pct(b['avg_invested_fraction'])} | {pct(b['p5'])} | "
                     f"{dec(b.get('correlation_vs_dualcore'))} |")
    lines += ["", "## 40bp 揭示期对照", "",
              "| 账户 | CAGR / Sharpe / MaxDD | 年化双边换手 | 平均仓位 | 单笔 P5 |",
              "|---|---:|---:|---:|---:|"]
    for arm in (BASE, *trials):
        b = oos40[arm]
        lines.append(f"| {arm} | {brief(b)} | {dec(b['annualized_two_way_turnover'])} | "
                     f"{pct(b['avg_invested_fraction'])} | {pct(b['p5'])} |")
    wb, base = oos60[diag], oos60[BASE]
    lines += ["", "## 决策与账户口径", "",
              f"合体白盒腿由 IS 锁定，原因代码为 `{selected['blend_reason']}`。该腿在 OOS 60bp 的平均仓位为 "
              f"{pct(wb['avg_invested_fraction'])}、年化双边换手为 {dec(wb['annualized_two_way_turnover'])}，"
              f"现役双核分别为 {pct(base['avg_invested_fraction'])} 和 {dec(base['annualized_two_way_turnover'])}。", "",
              "- 直接应用 R06 的五个折内拟合公式生成相应折外排名，已揭示期应用同一份 R06 全 IS 权重。R07 两阶段 FIT 均为 0。",
              "- 风险门控使用 D 日收盘状态，约束下一次可执行开盘的证券总仓位。较低上限可提前削减原定到期持仓。"
              "阻塞卖单保留标记头寸，未能满足的上限单列为开盘残余。",
              "- BUF20 仅在原计划到期前的 D 收盘判断完整价量候选排名，使用历史原价涨跌停和停牌标记。"
              "符合条件的仓位最多顺延一个周期，风险上限提前削减单列统计。",
              "- 合体的 P5 来自两条腿已闭合交易，仓位和换手根据合并资产与资金流水计算。实际交易仍采用严格开盘代理。",
              f"- IS 2022+ 行和混合 Parquet Footer 实际读入为 0 B。冻结锁 SHA-256 为 `{digest(LOCK)}`。",
              "- OOS 原启动在清单角色校验处报错，发生在行情和账户评估入口前。保留原尝试标记，在独审签核后仅修正元数据校验视图继续。"
              "行情评估沿用原始七角色清单、确认态字段及冻结锁，只执行一次。",
              "- `RESEARCH_ONLY=true`，生产、BUY 门与订单状态均为 false，8873/18874 访问数和 B2 重跑数均为 0。",
              "- CSV 提供全部固定网格、合体和现役对照的分期指标与年度收益，逐日风险残余和独审材料留本机。", ""]
    result = DELIVERY / REPORT
    with result.open("x", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
    print(result)


if __name__ == "__main__":
    write_report()
