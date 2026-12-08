"""Render the V2 report using the locked IS selector and the fixed OOS outputs."""

from custody_v2 import IS, LOCK, OOS, ROOT, digest, load
from package_v2 import COEFS, LEDGER, REPORT, TABLES, phase_table, rows


BASE = "V4_DUALCORE"
WB = ("WB_PRICE_ONLY_H5", "WB_WITH_D_IND_H5", "WB_PRICE_ONLY_H10", "WB_WITH_D_IND_H10")
SURGERY = ("S1_R3_HALF", "S1_R3_OFF", "S2_R1_TILT", "S3_COMBINED")


def pct(value):
    return f"{float(value):.2%}" if value not in (None, "") else "—"


def dec(value, digits=3):
    return f"{float(value):.{digits}f}" if value not in (None, "") else "—"


def short(value):
    return f"{float(value):.7g}" if value not in (None, "") else "—"


def signed(value):
    return f"{float(value):+.5%}" if value not in (None, "") else "—"


def yes(value):
    return {"true": "是", "false": "否"}.get(str(value).casefold(), "—")


def compact(card):
    return f"{pct(card['cagr'])} / {dec(card['sharpe'])} / {pct(card['maxdd'])}"


def select(data, split, arm, n=60):
    options = [row for row in data if row["split"] == split and row["arm"] == arm and int(row["cost_bp"]) == n]
    if len(options) != 1:
        raise ValueError(f"Expected one scorecard for {split}, {arm}, {n}: {len(options)}")
    return options[0]


def card_string(data, split, arm, n=60):
    return compact(select(data, split, arm, n))


def write_report():
    lock = load(LOCK)
    ledger = load(IS / LEDGER)
    stage_is = load(IS / "STAGE_RECEIPT.json")
    stage_oos = load(OOS / "STAGE_RECEIPT.json")
    rules = lock["IS_rules"]
    wb, surgery = rules["whitebox_selected"], rules["surgery_selected"]
    found_fit = [trial for trial in ledger["trials"] if trial["executed"] and trial["converged"]]
    if len(found_fit) != lock["FIT"] or len(found_fit) != ledger["FIT"] or stage_oos["FIT"] != 0:
        raise ValueError("Inconsistent actual FIT evidence")
    _, is_data = rows(phase_table(IS, TABLES[0]))
    _, oos_data = rows(phase_table(OOS, TABLES[0]))
    reveal = "REVEALED_DEV_OOT_2022_2026"
    cv = "IS_CV_OOF"
    full_is = "IS_2008_2021"
    base_oos = select(oos_data, reveal, BASE)
    survivor = f"{wb}（{card_string(oos_data, reveal, wb)}）" if wb != BASE else "保留 V4_DUALCORE，白盒候选未过 IS 门槛"
    chosen = f"{surgery}（{card_string(oos_data, reveal, surgery)}）" if surgery != BASE else "保留 V4_DUALCORE，手术候选未过 IS 门槛"
    cv_leader = max((select(is_data, cv, model) for model in WB),
                    key=lambda row: tuple(float(row[k]) if row[k] else float("-inf") for k in ("sharpe", "calmar", "p5")))
    diagnostic = ""
    if wb == BASE:
        diagnostic = (f"IS 折外 Sharpe 最高的诊断模型 {cv_leader['arm']} 在揭示期为 "
                      f"{card_string(oos_data, reveal, cv_leader['arm'])}。")
    text = ["# V4 W4 R06 V2 白盒训练、手术与 Top200 画像", "",
            "本轮为 `OWNER_AUTHORIZED_PROXY_RESEARCH`，`pit_certified=false`。签名共同池继承 2025–2026 年的静态名称/ST，"
            "缺字段回退至 2024 年，历史入池存在前视限制。研究属于 `POST_REVEAL_EXPLORATION`。"
            f"实际 Huber+L2 FIT {ledger['FIT']} 次。IS 选择器冻结白盒结果为 {survivor}，冻结手术结果为 {chosen}，"
            f"60bp 同源严格开盘代理现役重放为 {compact(base_oos)}。{diagnostic}"
            "数值依次为 CAGR、Sharpe、MaxDD。Top200 五维画像将 H5/H10 分开，OOS 沿用 IS 冻结边界。", "",
            "## 60bp 冻结白盒训练结果", "",
            "五折验证各自从空仓起步，比较使用同一批折与记账规则的重放基准。账户 Sharpe 高于基准且最大回撤差不超过 3 个百分点才有资格，"
            "择优按 Sharpe、Calmar、已闭合单笔 P5。全 IS 重拟合参数用于冻结公式复算和揭示期诊断，选择依据为折外账户表现。", "",
            "| 账户 | IS 五折折外 CAGR / Sharpe / MaxDD | 通过 IS 门 | OOS CAGR / Sharpe / MaxDD | OOS P5 | OOS 日收益相关性 |",
            "|---|---:|---|---:|---:|---:|"]
    for arm in (BASE, *WB):
        i, o = select(is_data, cv, arm), select(oos_data, reveal, arm)
        display = f"{arm}（冻结）" if arm == wb else arm
        text.append(f"| {display} | {compact(i)} | {yes(i.get('IS_gate_pass'))} | {compact(o)} | "
                    f"{pct(o['p5'])} | {dec(o.get('correlation_vs_dualcore'))} |")
    text += ["", "## 现役拆分与 S1/S2/S3 手术", "",
             f"S3 固定组合 {rules['s1_winner']} 与 S2。S1 仅在原始 R3 信号日缩减 B1 新开仓，原仓按正常规则到期。"
             "R3 留存预算按槽位标记，保持同腿现金来源。S2 的 SMALL 或 EXPANDED 只奖励一次，过度乖离再乘 0.5。"
             "归一化后逐轮封顶为 2 倍，触顶溢出、缺值和拒单预算留现金。", "",
             "| 账户 | IS 60bp CAGR / Sharpe / MaxDD | 通过 IS 门 | OOS 60bp CAGR / Sharpe / MaxDD | OOS Calmar | OOS P5 |",
             "|---|---:|---|---:|---:|---:|"]
    for arm in (BASE, "B1-60", "OLD28_R1", *SURGERY):
        i, o = select(is_data, full_is, arm), select(oos_data, reveal, arm)
        display = f"{arm}（冻结）" if arm == surgery else arm
        text.append(f"| {display} | {compact(i)} | {yes(i.get('IS_gate_pass'))} | {compact(o)} | "
                    f"{dec(o['calmar'])} | {pct(o['p5'])} |")
    tilt_is, tilt_oos = select(is_data, full_is, "S2_R1_TILT"), select(oos_data, reveal, "S2_R1_TILT")
    text += ["", f"S2 的执行权重上限复核为 IS {short(tilt_is['max_S2_max_final_weight_multiple'])} 倍、"
             f"OOS 60bp {short(tilt_oos['max_S2_max_final_weight_multiple'])} 倍。",
             "重放基准源自 W2 的冻结候选和路由，执行独立现金槽位严格开盘代理。该代理与 W2 原生净额账簿采用不同记账口径。"
             "实际成交尚无历史逐笔验签。逐年收益、换手、拒单、风险指标和 40bp 揭示期对照均见 CSV。", "",
             "## 训练目标与可解释权重", "",
             "两轨都以 D 日收盘价量输入为基础。行业轨额外加入以静态行业映射分组的 5/20 日同行等权收益截面分位、当日涨超 3% 占比，"
             "统一标 `STATIC_INDUSTRY_EXPLORATORY_ONLY`。目标为严格 D+1 开盘至 D+1+H 计划开盘的 60bp 净收益，减去当日可成熟共同池等权净收益。"
             "两轨使用同一价量完备样本。标准化参数取训练折，缺失行业值取该折训练均值，在标准化后贡献为零。"
             "样本数和收敛状态留在试验账。", "",
             "打分为截距加各标准化特征的线性加权。系数 t 用五折系数离散度做描述性比较，训练折重叠限制显著性解读。", "",
             "| 模型 | 特征 | 标准化系数 | 五折同号次数 | 描述性 t |", "|---|---|---:|---:|---:|"]
    _, coeffs = rows(IS / COEFS)
    for arm in WB:
        subset = [row for row in coeffs if row["arm"] == arm]
        if not subset:
            raise ValueError(f"No weights for {arm}")
        for c in sorted(subset, key=lambda v: (-abs(float(v["standardized_coefficient"])), v["feature"]))[:3]:
            text.append(f"| {arm} | {c['feature']} | {signed(c['standardized_coefficient'])} | "
                        f"{c['fold_sign_agreement_n']}/5 | {dec(c['fold_t_descriptive'])} |")
    text += ["", "## Top200 五维成败画像", "",
             "先用 D+1 开盘至 D+2 收盘的严格可买 Top200 固定样本。H5、H10 各自从 D+1 开盘计至 D+6、D+11 收盘，"
             "真大肉 ≥+10%、亏损 ≤−5%、其余成熟样本为平庸，并单列缺值或未成熟。区分度条件于事后入榜。"
             "入选特征至少满足两类样本要求，按连续时间块复核，区分统计同时报告按日期聚类稳健标准误。"
             "未来 Top200 行业共振仅在探索表展示，并列 WIN/(WIN+FAIL) 与全成熟分母占比。", "",
             "| 期限 | IS 位次 | 特征 | 冻结切点 | IS KS | OOS 冻结方向 AUC | OOS 分割方向稳定 |",
             "|---|---:|---|---|---:|---:|---|"]
    i_top = rows(IS / "TOP200_CONTRAST_TOP10.csv")[1]
    o_top = rows(OOS / "TOP200_CONTRAST_TOP10.csv")[1]
    i_ids = [(x["horizon"], x["feature_key"], x["is_rank"]) for x in i_top]
    o_ids = [(x["horizon"], x["feature_key"], x["is_rank"]) for x in o_top]
    if i_ids != o_ids:
        raise ValueError("OOS contrast reselected an IS feature or threshold")
    for i, o in zip(i_top, o_top, strict=True):
        low_support = min(int(o.get("win_feature_n") or 0), int(o.get("fail_feature_n") or 0)) < 30
        if (o.get("operator"), o.get("is_cutoff")) != (i["operator"], i["is_cutoff"]) and not (
                    low_support and not o.get("operator") and not o.get("is_cutoff")):
            raise ValueError("OOS contrast changed the frozen IS threshold")
        if int(i["is_rank"]) <= 3:
            compare = {"<=": "≤", ">=": "≥"}.get(i["operator"], i["operator"])
            text.append(f"| {i['horizon']} | {i['is_rank']} | {i['feature_key']} | {compare} {short(i['is_cutoff'])} | "
                        f"{dec(i['ks'])} | {dec(o.get('auc_is_direction'))} | {yes(o.get('is_cutoff_direction_stable'))} |")
    text += ["", "## 验收与适用边界", "",
             f"- IS 样本为 {stage_is['first_signal_date']} 至 {stage_is['last_signal_date']}，IS 期间 2022+ 行和混合 Parquet Footer 读入均为 0 B。",
             f"- 诊断窗为 {stage_oos['first_signal_date']} 至 {stage_oos['last_signal_date']}，锁盘后单通一次，OOS FIT=0，`unseen_test_claim=false`。",
             f"- `TRIAL_LEDGER.json` 含 {len(ledger['trials'])} 笔真实模型求解与 {ledger['account_assessment_count']} 笔 IS 账户评估。"
             "拟合条目含折范围、成熟标签、数据哈希、求解时间和状态。",
             "- B2、方案 A/B/C 的重跑数均为 0。8873/18874 访问数为 0。研究、生产开关、BUY 门与订单状态依冻结锁记载。",
             f"- 冻结锁文件 SHA-256 为 `{digest(LOCK)}`。", ""]
    report = ROOT / "delivery" / REPORT
    with report.open("x", encoding="utf-8") as output:
        output.write("\n".join(text))
    print(report)


if __name__ == "__main__":
    write_report()
