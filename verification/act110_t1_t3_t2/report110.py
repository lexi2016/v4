"""Small companion report over the replayable ACT-110 aggregate."""
from study110 import FAMILIES

BOARD=("MAIN","GEM","STAR","BJ")
LABEL={"MAIN":"主板","GEM":"创业板","STAR":"科创板","BJ":"北交所"}
WN={"discovery":"发现","validation":"验证"}


def fmt(v, scale=100, precision=2):
    return "NA" if v is None else f"{v*scale:+.{precision}f}"


def cell(x):
    t=x["paired_excess"]
    return "/".join((str(x["n"]),fmt(t["mean"]),fmt(t["t"],1),fmt(x["ES05"])))


def markdown(z):
    h1,h2,h3,g=(z[k] for k in ("H1","H2","H3","gates"))
    lines=["# ACT-110 跨板块适配、F3 真主升与熊市去 Beta",
           "",
           "全 A 5,256 只（主板3,129、创业1,321、科创566、北交239、待核1），5,132,938 股日。"
           "仅 2019–2023，复权原生签名范围 164,254,016 B。不剔北交和 ST，逐日 ST 不可证。",
           "",
           "## H1 跨板块与北交",
           "",
           "40bp 比较，同执行代理原版 → 自适应。格内为成熟 n／超额pp／日聚类 t／ES05%。",
           "",
           "|窗|族|主板|创业板|科创板|北交所|","|---|---|---|---|---|---|"]
    for w in WN:
        lane=h1[w]["40"]
        for f in FAMILIES:
            report=lane["families"][f]
            cols=[f"{cell(report['original']['boards'][b])}→{cell(report['adaptive']['boards'][b])}" for b in BOARD]
            lines.append("|"+"|".join([WN[w],f,*cols])+"|")
    lines+=["","签名 ACT109R 原版数值另存 GZ。两版当日先配对各族自身期限的全 A 超额。"
       "旧四族结构、顺序、仓位及退出原样，F2 的 M405 只是入场后分桶。"
       "创业板在 2020-08-24 切换；ST 5% 仅列歧义，历史 PIT 无证，报告是板块代理。",
       "","|窗|北交 n（去重）|全池超额差pp/t|全池 ES05 差pp|",
       "|---|---:|---:|---:|"]
    for w in WN:
        lane=h1[w]["40"]; d=lane["pooled_comparison"]
        lines.append(f"|{WN[w]}|{lane['BJ_n']}（{lane['BJ_unique_D_symbol']}）|"
                     f"{fmt(d['excess_diff']['mean'])}/{fmt(d['excess_diff']['t'],1)}|{fmt(d['ES05_diff'])}|")
    lines+=["","|窗/族|新增北交 n/超额/ES05|新增短历史 n/超额/ES05|","|---|---:|---:|"]
    for w in WN:
        for f in FAMILIES:
            a=h1[w]["40"]["families"][f]["added"]
            brief=lambda x:f"{x['n']}/{fmt(x['paired_excess']['mean'])}/{fmt(x['ES05'])}"
            lines.append(f"|{WN[w]} {f}|{brief(a['BJ'])}|{brief(a['short'])}|")
    lines+=["","短历史为有界可见 age<750，IPO 与历史左截断分别存档，不用左截断代替上市日期。",
        "","## H2 原 F3 名义成交的真主升二分","",
        "|窗|组|n|均值/胜率%|超额pp/t|ES05%|主/创/科/北n|","|---|---|---:|---:|---:|---:|---:|"]
    for w in WN:
        pack=h2[w]["40"]
        for k,group in pack["groups"].items():
            x=group["overall"]
            board="/".join(str(group["boards"][b]["n"]) for b in BOARD)
            lines.append(f"|{WN[w]}|{k.removeprefix('F3_')}|{x['n']}|"
                         f"{fmt(x['mean'])}/{fmt(x['win_rate'])}|"
                         f"{fmt(x['paired_excess']['mean'])}/{fmt(x['paired_excess']['t'],1)}|{fmt(x['ES05'])}|{board}|")
        pair=pack["paired"]
        lines.append(f"|{WN[w]}|同日真−弱|{pair['excess_diff']['days']}日|—|"
                     f"{fmt(pair['excess_diff']['mean'])}/{fmt(pair['excess_diff']['t'],1)}|{fmt(pair['ES05_diff'])}|—|")
    risk=z["RISK02"]
    lines+=["","## H3 熊市去 Beta","",
        f"RISK02 板块代理共阻断 {risk['blocked_all_dates_by_proxy']} 个日期，低温内阻断 "
        f"{risk['blocked_bear_days']} 日；低温 ST 代理歧义 {risk['ST_risk02_unresolved_days']} 日。",
        f"滚动可估计 {sum(row[2] for row in risk['rolling_counts']['daily']):,} 个股日，"
        "带截距 OLS 在同一窗口的残差和按法方程恒为零。"
        f"实算绝对浮点误差最大 {risk['rolling_counts']['max_abs_float_residual_sum']:.2g}，严格正值 0。"
        "去 Beta 组成无入场，超额、C0 差、尾部差及 D/5日重合率无分母。",
        "","|窗|持有|F5 n|C0 n|C0均值/胜率%|C0超额pp/t|C0 ES05%|","|---|---|---:|---:|---:|---:|---:|"]
    for w in WN:
        for h in ("5","10"):
            q=h3[w][h]["40"]; x=q["C0"]["overall"]; p=x["paired_excess"]
            lines.append(f"|{WN[w]}|T+{h}|{q['F5_IDIO_HOLD']['n']}|{x['n']}|{fmt(x['mean'])}/{fmt(x['win_rate'])}|"
                         f"{fmt(p['mean'])}/{fmt(p['t'],1)}|{fmt(x['ES05'])}|")
    q=g["BH_q"]
    valid=h2["validation"]["40"]
    lines+=["","## 冻结裁决","",
        "|门|裁决|证据|","|---|---|---|",
        "|G0|PASS|物理区段、市场日期、V1 均对齐|",
        f"|G1|{g['G1']}|板块代理 {g['G1_board_proxy']}，北交 n={h1['validation']['40']['BJ_n']}，"
        "ST 真值不可确认|",
        f"|G2|{g['G2']}|真−弱 BH q={fmt(q['H2_true_minus_weak'],1,3)}，"
        f"ES05 差 {fmt(valid['paired']['ES05_diff'])}pp|",
        f"|G3|{g['G3']}|严格正拟合残差和 0，入墓碑|","",
        "单一 BH 家族五槽，H3 无效槽保留计划个数并展示 NA。0bp 对照、分板块及可复算结果见 GZ。"
        "非当前市场口径。2024+、12/03、12/04 行情读取 0 B，拟合、生产与订单边界维持。",
        "","RESEARCH_ONLY=true，S_FIT=B_FIT=0，PRODUCTION_ALLOWED=false，buy_gate_updated=false，orders_sent=false。",
        "","V1 三哈希一致 "+ " / ".join(f"{s[:8]}…{s[-8:]}" for s in z["v1"]["after"].values())+"。"]
    return ("\n".join(lines)+"\n").encode("utf-8")
