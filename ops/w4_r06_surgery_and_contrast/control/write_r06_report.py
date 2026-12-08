"""Generate the R06 report from the sealed phase outputs."""

import csv
from pathlib import Path

from package_r06 import REPORT, TABLES, resolve_table
from phase_inputs import LOCK, ROOT, digest, load


ARMS = ("V4_DUALCORE", "S1_R3_HALF", "S1_R3_OFF", "S2_R1_TILT", "S3_COMBINED")


def read(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def number(value, digits=3):
    return f"{float(value):.{digits}f}" if value not in (None, "") else "—"


def percent(value):
    return f"{float(value):.2%}" if value not in (None, "") else "—"


def value(value):
    return f"{float(value):.7g}" if value not in (None, "") else "—"


def best_key(row):
    return tuple(float(row[key]) if row.get(key) not in (None, "") else float("-inf")
                 for key in ("calmar", "sharpe", "maxdd"))


def brief(row):
    return f"{percent(row['cagr'])} / {number(row['sharpe'])} / {percent(row['maxdd'])}"


def format_bool(raw):
    return {"true": "是", "false": "否"}.get(str(raw).casefold(), "—")


def make():
    lock = load(LOCK)
    if lock.get("IS_2022_plus_read_bytes") != 0:
        raise ValueError("IS zero-byte claim missing")
    is_scores, oos_scores = ([row for row in read(resolve_table(stage, TABLES[0])) if int(row["cost_bp"]) == 60]
                            for stage in ("is", "oos"))
    is_by_arm = {row["arm"]: row for row in is_scores}
    oos_by_arm = {row["arm"]: row for row in oos_scores}
    if set(is_by_arm) != set(ARMS) or set(oos_by_arm) != set(ARMS):
        raise ValueError("Account output scope mismatch")
    best = max(ARMS[1:], key=lambda name: best_key(oos_by_arm[name]))
    s1 = lock["IS_rules"]["s1_winner"]
    if s1 != max(("S1_R3_HALF", "S1_R3_OFF"), key=lambda name: best_key(is_by_arm[name])):
        raise ValueError("IS best-S1 scorecard and frozen lock differ")
    lines = ["# V4 W4 R06 手术与 Top200 成败对比", "",
             "本轮属于 `OWNER_AUTHORIZED_PROXY_RESEARCH`，`pit_certified=false`。共用 20 年沪深签名底板与共同池，"
             "历史入池继承 2025–2026 年留存的静态名称/ST，缺失回退至 2024 年，存在前视偏差。"
             f"唯一 OOS 60bp 的最佳手术为 {best}（{brief(oos_by_arm[best])}），现役双核同源代理对照为 {brief(oos_by_arm['V4_DUALCORE'])}。"
             f"S1 半仓 {brief(oos_by_arm['S1_R3_HALF'])}，S1 停开 {brief(oos_by_arm['S1_R3_OFF'])}，"
             f"S2 {brief(oos_by_arm['S2_R1_TILT'])}，S3 {brief(oos_by_arm['S3_COMBINED'])}。"
             "三项数值依次为 CAGR、Sharpe、MaxDD。下列两张表列出 H5、H10 各自的 IS 前十特征、阈值及单通 OOS 稳定性。", ""]
    leaders = {phase: read(ROOT / phase / "TOP200_CONTRAST_TOP10.csv") for phase in ("is", "oos")}
    for h in ("H5", "H10"):
        a, b = ([x for x in leaders[phase] if x["horizon"] == h] for phase in ("is", "oos"))
        if len(a) != 10 or len(b) != 10 or [x["feature_key"] for x in a] != [x["feature_key"] for x in b]:
            raise ValueError(f"Frozen Top10 ranking did not preserve IS exact order: {h}")
        lines += [f"## {h} 成败区分 Top 10", "",
                  "先按 IS 的 AUC 距 0.5 的绝对距离排序，再比较 KS。切点按 IS 的 Youden J 最大值确定，OOS 沿用该方向和切点。", "",
                  "| IS 位次 | 特征 | 冻结胜向 | 分割区间 | IS KS | OOS KS | IS AUC（冻结方向） | OOS AUC（冻结方向） | AUC 符号稳定 | 冻结切点方向稳定 |",
                  "|---:|---|---|---|---:|---:|---:|---:|---|---|"]
        for i, o in zip(a, b, strict=True):
            if (i["operator"], i["is_cutoff"]) != (o["operator"], o["is_cutoff"]):
                raise ValueError("Cutoff changed in OOS")
            auc = float(i["auc_high"])
            oriented_auc = auc if i["direction"] == "HIGH" else 1. - auc
            op = {">=": "≥", "<=": "≤"}.get(i["operator"], i["operator"])
            lines.append(f"| {i['is_rank']} | {i['feature_key']} | {op} {value(i['is_cutoff'])} | "
                         f"{value(i['is_interval_low'])} 至 {value(i['is_interval_high'])} | {number(i['ks'])} | "
                         f"{number(o['ks'])} | {number(oriented_auc)} | {number(o['auc_is_direction'])} | "
                         f"{format_bool(o['auc_sign_stable'])} | {format_bool(o['is_cutoff_direction_stable'])} |")
        lines.append("")
    lines += ["## 60bp 账户验证", "",
              f"S1 按 IS Calmar、Sharpe、MaxDD 依序择优，完全相同时优先半仓。S3 冻结搭配 {s1}。"
              "OOS 最佳手术按同一排序只做事后报告，所有规则均为基于前期发现的事后探索。", "",
              "| 账户 | IS CAGR / Sharpe / MaxDD | OOS CAGR / Sharpe / MaxDD | OOS Calmar | OOS 年化双边换手 | OOS 单笔 P5 |",
              "|---|---:|---:|---:|---:|---:|"]
    for arm in ARMS:
        row = oos_by_arm[arm]
        lines.append(f"| {arm} | {brief(is_by_arm[arm])} | {brief(row)} | {number(row['calmar'])} | "
                     f"{number(row['annualized_two_way_turnover'])} | {percent(row['p5'])} |")
    lines += ["", "R3 使用原始路由态。在 3,407 个 IS 信号日中，768 日为原始 R3，其中 111 日的 B1 确认态允许新仓，94 日实际有冻结候选。"
              "S1 只缩减这些原本可开的 B1 新仓预算，旧仓自然到期。S2 仅调整 R1 的原定票权重，0.5 倍排雷优先于 1.5 倍奖励，"
              "并将梯度归一到原预算、单票不超过 2 倍。60bp 为双边总成本，逐年收益和 OOS 40bp 对照见 CSV。", "",
              "## Top200 样本覆盖及行业共振", "",
              "Top200 先按 D+1 开盘买入、D+2 收盘退出的严格可交易代理入榜。H5/H10 从 D+1 开盘计至 D+6/D+11 收盘，分别按成熟收益分组。"
              "真大肉为净收益 ≥+10%，一日游为 ≤−5%，中间为平庸，缺失收益从各自分母剔除。", "",
              "| 分期 | 期限 | Top200 行 | 结果可观察 | 真大肉 | 一日游 | 平庸 |",
              "|---|---|---:|---:|---:|---:|---:|"]
    contrasts = {phase: read(resolve_table(phase, TABLES[2])) for phase in ("is", "oos")}
    for phase in ("is", "oos"):
        totals = [x for x in contrasts[phase] if x["row_type"] == "COHORT_TOTAL"]
        if len(totals) != 2:
            raise ValueError(f"Missing labeled horizon: {phase}")
        for x in totals:
            lines.append(f"| {x['split']} | {x['horizon']} | {x['all_top200_rows']} | {x['all_outcome_valid_n']} | "
                         f"{x['all_win_big_n']} | {x['all_fail_trap_n']} | {x['all_neutral_n']} |")
    lines += ["", "37 类静态行业图谱仅作 `STATIC_INDUSTRY_EXPLORATORY_ONLY`。同行上榜计数依赖事后 Top200 结果，"
              "包含该股自身。共振 ≥5 只、孤狼 1–2 只，历史规模与流动性用 AMT20 五分位及 ASYM_ILLIQ 表征。", "",
              "| 分期 | 期限 | 共振与孤狼同时可观察天数 | 同日等权真大肉率差 | 同日等权净收益差 |",
              "|---|---|---:|---:|---:|"]
    for phase in ("is", "oos"):
        pairs = [x for x in read(resolve_table(phase, TABLES[3])) if x.get("matched_days")]
        if len(pairs) != 2:
            raise ValueError(f"Missing matched-day industry contrast: {phase}")
        for x in pairs:
            lines.append(f"| {x['split']} | {x['horizon']} | {x['matched_days']} | "
                         f"{percent(x['delta_win_big_rate'])} | {percent(x['delta_mean_net_return'])} |")
    lines += ["",
              "## 真大肉与一日游五维画像对照", "",
              "每格为 Q25 / 中位数 / Q75，分类指示变量取 0 或 1。样本均以事后 D+2 榜单为条件，区分统计用于复盘。", "",
              "| 期限 | 维度与代表特征 | IS 真大肉 | IS 一日游 | OOS 真大肉 | OOS 一日游 |",
              "|---|---|---:|---:|---:|---:|"]
    portrait = (
        ("大盘 R1", "MARKET_REGIME", "R1"), ("规模 AMT20 分位", "AMT20_PCT", ""),
        ("行业共振 ≥5", "TOP200_INDUSTRY_COUNT_BUCKET", "RESONANCE_GE_5"),
        ("结构位置 POS250", "POS250", ""), ("异动 VR20", "VR20", ""),
    )
    for horizon in ("H5", "H10"):
        for label, feature, category in portrait:
            selected = [next(row for row in contrasts[phase] if row["horizon"] == horizon and
                             row["feature"] == feature and (row.get("category") or "") == category)
                        for phase in ("is", "oos")]
            cells = [" / ".join(value(row.get(f"{group}_{field}")) for field in ("q25", "median", "q75"))
                     for row in selected for group in ("win", "fail")]
            lines.append(f"| {horizon} | {label} | " + " | ".join(cells) + " |")
    lines += ["",
              "## 验收与边界", "",
              "- IS 为 2008–2021，额外历史日只用于预热。2022+ 行和混合 Parquet Footer 读取均为 0 B。",
              "- 上轮轻包只核整包签名，IS 阶段封住本轮 OOS 行情、Footer、结果和排名输入。",
              "- OOS 为 2022-01-04 至 2026-12-04 的 `REVEALED_DEV_OOT_2022_2026`，锁盘后评价一次。所有 OOS 原始 AUC、KS 为描述统计。"
              "方向和阈值应用冻结 IS 结果，行业列始终限探索。",
              "- 现役比较复用 W2 候选和路由的统一严格代理，实际成交与历史 PIT 未经认证。",
              "- `FIT=0`，B2 与 A/B/C 重跑均为 0，8873/18874 访问为 0。`RESEARCH_ONLY=true`，生产、BUY 门和订单状态均为 false。",
              f"- 冻结锁 SHA-256 为 `{digest(LOCK)}`。", ""]
    output = ROOT / "delivery" / REPORT
    with output.open("x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(output)


if __name__ == "__main__":
    make()
