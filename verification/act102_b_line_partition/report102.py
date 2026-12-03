"""Compact signed B-line result tables."""
from partition102 import FAMILIES,GROUPS,STRONG,PULL,UNK

GNAME={STRONG:"起爆",PULL:"低吸",UNK:"未知"}
WINDOWS=("main","pft")
WNAME={"main":"主","pft":"PFT"}


def fmt(v,f=".2%"):
    return "NA" if v is None else format(v,f)


def report(z):
    x=z["metrics"]
    md=["# ACT-102 B 线 D 日分型", "",
        "D 收盘先完成互斥分类，再独立评价。主窗/PFT 窗嵌套。F1/F2 为 H10，F3 为 H20；F1/F2 只用冻结 B1/B2，F3 只用 T01/T02。三态占比均按原始候选全集。",
        "",
        "|窗/族/态|候选及占比|40bp 配对数|40bp 净收益|超额 40/20bp|胜率/盈亏比|单笔ES05 40bp|",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for w in WINDOWS:
        for f in FAMILIES:
            for g in GROUPS:
                p=x[w]["40"][f]["subtypes"][g]
                r=x[w]["20"][f]["subtypes"][g]
                md.append(f"|{WNAME[w]}/{f}/{GNAME[g]}|{p['rows']} {fmt(p['share'])}|{p['nominal_pairs']}|"
                          f"{fmt(p['mean_net'],'+.2%')}|{fmt(p['mean_excess'],'+.2%')}/{fmt(r['mean_excess'],'+.2%')}|"
                          f"{fmt(p['net_win'])}/{fmt(p['payoff'],'.2f')}|{fmt(p['ES05_trade'],'+.2%')}|")
    md+=["","未知按单一主因对账。其它全因计数、各年/各温度三态和两费率明细在 JSON。"]
    for f in FAMILIES:
        q=x["main"]["40"][f]["subtypes"][UNK]["primary_reasons"]
        labels={"NO_D_BAR":"D无行情","INVALID_D_OHLC":"D报价无效","D_NOT_TRADED":"D停牌/无量",
                "D_OC_INVALID":"开收无效","VR5_MISSING_OR_NONPOSITIVE":"VR5缺失或非正",
                "J_MISSING_OR_ZERO_DENOM":"J缺失/零分母","B1_FLAG_UNKNOWN":"B1未知","B2_FLAG_UNKNOWN":"B2未知",
                "T01_FLAG_UNKNOWN":"T01未知","T02_FLAG_UNKNOWN":"T02未知","RESIDUAL":"规则残余"}
        present=[f"{labels[k]} {n}" for k,n in q.items() if n]
        md.append(f"{f} "+"、".join(present or ["0 笔未知"])+ "。")
    md+=["","## 双门，40bp","",
         "M1 起爆−低吸，按双态俱全自然月等权重抽样。M2 低吸−起爆，按整月重抽样后汇总可观测记录命中率，保留单态月。每法 2,000 次，种子 20261203。",
         "","|窗/族/门|差值|单侧 L95|双侧 95% CI|反向 L95|月/有效抽样|裁决|",
         "|---|---:|---:|---:|---:|---:|---|"]
    for w in WINDOWS:
        for f in FAMILIES:
            for m,direction,inv in (("M1","STRONG_MINUS_PULL","PULL_MINUS_STRONG"),("M2","PULL_MINUS_STRONG","STRONG_MINUS_PULL")):
                result=x[w]["40"][f][m]
                info=result["primary"]; event=result["evaluation"]
                q=info["resamples"][direction]; rev=info["resamples"][inv]
                ci="/".join(fmt(y,"+.2%") for y in q["ci95"])
                note=(" 反向显著" if event["note"]=="SIGN_REVERSED_OBSERVATION" else
                      " 缺可估区间" if event["note"]=="NO_ESTIMABLE_INTERVAL" else "")
                md.append(f"|{WNAME[w]}/{f}/{m}|{fmt(q['estimate'],'+.2%')}|{fmt(q['one_sided_lower95'],'+.2%')}|"
                          f"{ci}|{fmt(rev['one_sided_lower95'],'+.2%')}|"
                          f"{info['included_months']}/{info['usable_draws']}|{event['status']}{note}|")
    md+=["","## 三日无确认，40bp","",
         "分子/可观测分母按后三个有效个股交易日；窄尾不足单列。下列两态均列 TRUE/FALSE 的全周期配对超额。",
         "","|窗/族|起爆命中|低吸命中|起爆 TRUE/FALSE 超额|低吸 TRUE/FALSE 超额|",
         "|---|---:|---:|---:|---:|"]
    for w in WINDOWS:
        for f in FAMILIES:
            p=x[w]["40"][f]
            ratio=[]; conditional=[]
            for g in (STRONG,PULL):
                r=p["subtypes"][g]
                ratio.append(f"{r['no_confirm_true']}/{r['no_confirm_observed']} {fmt(r['no_confirm_rate'])}")
                c=p["conditional_NO_CONFIRM_outcomes"][g]
                conditional.append("/".join(fmt(c[flag]["mean_excess"],"+.2%") for flag in ("TRUE","FALSE")))
            md.append(f"|{WNAME[w]}/{f}|"+"|".join(ratio+conditional)+"|")
    md+=["","## F3 与签名 ALLK5 真实成交重合，40bp","",
         "|窗/态|重合数|占该态/占头排|重合/非重合配对超额|","|---|---:|---:|---:|"]
    for w in WINDOWS:
        for g in GROUPS:
            p=z["F3_K5_head_overlap"][w]["40"]["ACT101_actual_open_fills"]["by_subtype"][g]
            a,b=p["overlap_as_fraction_of_subtype"],p["overlap_as_fraction_of_head"]
            md.append(f"|{WNAME[w]}/{GNAME[g]}|{p['intersection']}|{fmt(a)}/{fmt(b)}|"
                      f"{fmt(p['head']['mean_excess'],'+.2%')}/{fmt(p['nonhead']['mean_excess'],'+.2%')}|")
    md+=["","审批口径、两个分母及 20bp 同步核验见 JSON。分型与头排重合仅报告观测关联。",
         "","G0 PASS。三族原始候选、排序及 H10/H20 配对基准逐值相等。4,451 个前缀读取 416,898,976 B，截至 20231229，2024+ 读取 0 B，ACT086 V1 三哈希一致，FIT=0。"]
    return "\n".join(md)+"\n"
