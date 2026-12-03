"""Eight-kilobyte handoff with a compact, explicit metric crosswalk."""
from accounts109r import FAMILIES

BOARD_LABEL={"MAIN":"主板","GEM":"创业板","STAR":"科创板","BJ":"北交所","A_BOARD_UNRESOLVED":"待核"}


def pct(v):
    return "NA" if v is None else f"{100*v:+.2f}%"


def p(v):
    return "NA" if v is None else f"{100*v:+.2f}"


def num(v):
    return "NA" if v is None else f"{v:.2f}"


def short(a):
    return a[:8]+"…"+a[-8:]


def render(z):
    w=z["windows"]
    g=z["gates"]
    lines=["# ACT-109R 四族扩池体检、M4-05 与 M1-01",
           "",
           "全 A 5,256 只、5,132,938 股日、164,254,016 B，截止 2023-12-29。主板／创业板／科创板／北交所／待核为 3,129／1,321／566／239／1。不剔 ST，逐日 PIT 未证。2024+ 与 12/03 行情均 0 B，V1 三哈希一致。",
           "",
           "## 40bp 四族板块（按 D）",
           "",
           "|窗|族|板|n|均值/中位|胜率|ES05|超额/t|正年/有值年|",
           "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for name,label in (("discovery","发现"),("validation","验证")):
        a=w[name]["40"]["families"]
        for f in FAMILIES:
            group=a[f]
            for board,label_b in (("ALL","全A"),*BOARD_LABEL.items()):
                q=group["overall"] if board=="ALL" else group["boards"][board]
                if board=="A_BOARD_UNRESOLVED" and q["n"]==0:
                    continue
                pa=q["paired_excess"]
                wr="NA" if q["win_rate"] is None else f"{100*q['win_rate']:.1f}%"
                lines.append(f"|{label}|{f}|{label_b}|{q['n']}|{p(q['mean'])}/{p(q['median'])}|{wr}|{p(q['ES05'])}|{p(pa['mean'])}/{num(pa['t'])}|{q['positive_years']}/{q['observed_years']}|")
    lines+=["",
            "收益列单位为 %。ES05 取最差向上取整 5% 逐笔。超额先同 D 对全 A 等权，再对 D 等权。发现 2019–2021，验证 2022–2023，原槽位连续，统计分窗严截尾。待核无成熟成交的格子省略。0bp、五个年度、日分母、成交流水详见 GZ。",
            "",
            "## 验证窗 40bp 扩池前后",
            "",
            "|族|超额 5256/同环境4451/独立4451/旧签名|ES05 5256/同环境4451|扩池差 超额/ES05|科创/北交逐笔超额与 n|",
            "|---|---:|---:|---:|---:|"]
    va=w["validation"]["40"]["families"]
    for f in FAMILIES:
        q=va[f]; old=q["old_signed"]; x=q["overall"]; y=q["harmonized_4451"]; a=q["standalone_4451"]
        c,b=(q["boards"][k] for k in ("STAR","BJ"))
        def excess(q):
            return q["paired_excess"]["mean"]
        def delta(v,b):
            return None if v is None or b is None else v-b
        lines.append(f"|{f}|{p(excess(x))}/{p(excess(y))}/{p(excess(a))}/{p(excess(old))}|{p(x['ES05'])}/{p(y['ES05'])}|{p(delta(excess(x),excess(y)))}/{p(delta(x['ES05'],y['ES05']))}|{p(c['trade_mean_excess'])}({c['n']})/{p(b['trade_mean_excess'])}({b['n']})|")
    lines+=["",
            "两板只描述实际成交方向及样本，无法证明边际因果贡献。同环境旧池固定全 A 温度、热度与基准再重放槽位，独立旧池重算这些量，旧签名保留原暖机和限价口径，GZ另列其日均 ES05。CORE 原 STAR 门保留，独立信号走各自原门。750 日股价与周线暖机不足保留未知。",
            "",
            "## M4-05 流动性分桶",
            "",
            "|窗|族|CLEAN/TAIL n|覆盖%|同日超额差/t|ES05差pp|TAIL未知|门|",
            "|---|---|---:|---:|---:|---:|---:|---|"]
    for name,label in (("discovery","发现"),("validation","验证")):
        for f in FAMILIES:
            q=w[name]["40"]["liquidity"][f]; x=q["paired_delta"]
            c=q["CLEAN_coverage"]
            lines.append(f"|{label}|{f}|{q['groups']['CLEAN']['n']}/{q['groups']['TAIL']['n']}|{num(None if c is None else c*100)}|{p(x['mean'])}/{num(x['t'])}|{p(q['ES05_diff'])}|{q['TAIL_unknown_n']}|{g['G1_by_family'][f] if name=='validation' else '观察'}|")
    lines+=["",
            "以 D 收盘可知的连续 20 日金额中位和一价跌停代理分桶，缺证归 TAIL。差为 CLEAN 减 TAIL，同日两桶均有才配对。ES05 差比较两桶逐笔尾部。",
            "",
            "## M1-01 同入场配对退出",
            "",
            "|窗|族|退出|同笔n/触发/延|差pp/t/BH q|P05差pp|MFE捕获 原→新%|裁决|",
            "|---|---|---|---:|---:|---:|---:|---|"]
    for name,label in (("discovery","发现"),("validation","验证")):
        for f,s in w[name]["40"]["exits"].items():
            for e,q in s.items():
                d=q["delta"]; m=q["common_opportunity_MFE_capture"]; fl=q["funnel"]
                lines.append(f"|{label}|{f}|{e}|{d['n']}/{fl.get('triggered',0)}/{fl.get('open_deferral_count',0)}|{p(d['mean'])}/{num(d['t'])}/{num(q.get('BH_q_pooled10'))}|{p(q['P05_diff'])}|{p(m['baseline']['mean'])}→{p(m['alternative']['mean'])}|{g['G2_by_family_exit'][f+'/'+e] if name=='validation' else '观察'}|")
    lines+=["",
            "E1/E2 不改入场，同笔双成熟比较，收盘信号、下一可卖开盘退出，原基准不可卖则顺延收盘。MFE 同用原持仓机会窗，开盘退出自身路径只知开盘。全日成交和价格上限为代理，复权基于生效日，原可知时点与旧数据修订未证。BH 主族验证窗 10 项，六退出族敏感性另列。",
            f"工程门 {g['G0']}，M405 {g['G1']}，退出 {g['G2']}。RESEARCH_ONLY=true，S_FIT=B_FIT=0，PRODUCTION_ALLOWED=false，buy_gate_updated=false，orders_sent=false。",
            "",
            "V1 三 SHA-256（合同／原脚本／清单） "+ " / ".join(short(z["v1"]["before"][k]) for k in ("contract","recorder","manifest"))+"。",
            ""]
    return "\n".join(lines)
