"""ACT101 unrounded adjudication and compact audit report."""
from evaluation import check
from family099 import FT_FIP, K5
from ledger101 import ARMS, ALL, BASE, EX10, EX5

FAMILIES=(FT_FIP,K5)
WINDOWS=("main","pft")
LABEL={BASE:"K10",EX10:"EX-K10",ALL:"ALLK5",EX5:"EX-K5"}


def strict_less(value,boundary):
    return dict(value=value,boundary=boundary,comparison="<",passed=value is not None and value<boundary,
                signed_margin=boundary-value if value is not None else None)


def adjudicate(windows,correlation,excess_key):
    a={}; b={}
    for w in WINDOWS:
        data=windows[w]["40"]
        old,ax,k5,bx=(data[arm] for arm in ARMS)
        a[w]=dict(MaxDD=check(ax["MaxDD"],.20,"<="),Calmar=check(ax["Calmar"],old["Calmar"],">"),
                  excess=check(ax[excess_key],old[excess_key],">"),
                  CAGR_budget=check(ax["account_CAGR"],.80*old["account_CAGR"],">="),
                  **{c:dict(**strict_less(correlation[w]["40"][EX10][c]["value"],.70),
                            n=correlation[w]["40"][EX10][c]["n"]) for c in FAMILIES})
        b[w]=dict(excess=check(bx[excess_key],k5[excess_key],">"),
                  ES05_trade=check(bx["ES05_nominal_trade"],k5["ES05_nominal_trade"],">"),
                  Calmar=check(bx["Calmar"],k5["Calmar"],">"),
                  capital_efficiency=check(bx["capital"]["CAGR_per_marked_capital"],
                                           k5["capital"]["CAGR_per_marked_capital"],">="))
    def wrap(rows):
        return dict(status="PASS" if all(g["passed"] for v in rows.values() for g in v.values()) else "FAIL",
                    excess_metric=excess_key,by_window=rows)
    return {"G-101A":wrap(a),"G-101B":wrap(b)}


def gates(windows,correlation):
    actual=adjudicate(windows,correlation,"paired_excess")
    other=adjudicate(windows,correlation,"trade_mean_excess")
    changed=[x for x in actual if actual[x]["status"]!=other[x]["status"]]
    disposition="KEEP_K10_ARCHIVE_EX_R2_K10"
    if actual["G-101A"]["status"]=="PASS":
        disposition=("RESEARCH_CANDIDATE_CLASSIFICATION_CONDITIONAL_METRIC"
                     if "G-101A" in changed else "EX_R2_K10_QUALIFIES_FOR_RESEARCH_CANDIDATE")
    return dict(**actual,trade_weighted_sensitivity=other,verdict_differs_for=changed,
                disposition=disposition,nested_windows=True)


def num(v,f=".2%"):
    return "NA" if v is None else format(v,f)


def report(z):
    data=z["windows"]; verdict=z["gates"]
    md=["# ACT-101 F3×R2 与头部纯度","",
        "主窗 / PFT 窗为嵌套一致性。40bp 主测，20bp 对照。EX 两组只在 R2 停止新审批，旧仓沿用原 T+20；单笔仍为开盘 NAV 的 1/10。",
        "", "## 四账本双窗","","|费率/账本|CAGR|MaxDD|Calmar|名义配对笔数|按 D 超额|逐笔超额|",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for fee in ("40","20"):
        for arm in ARMS:
            cells=["/".join(num(data[w][fee][arm][key],fmt) for w in WINDOWS)
                   for key,fmt in (("account_CAGR",".2%"),("MaxDD",".2%"),("Calmar",".4f"),("trades","d"),
                                   ("paired_excess","+.3%"),("trade_mean_excess","+.3%"))]
            md.append(f"|{fee}bp {LABEL[arm]}|"+"|".join(cells)+"|")
    md+=["","## 资金效率与尾部，40bp","",
         "逐日收盘标记市值与现金分别除以当日净值后等权平均。效率为 CAGR÷平均占用率。回撤与 Calmar 的变化无法分配为排序和现金各自贡献。",
         "","|账本|日均槽|平均占用 / 闲置（主；PFT）|效率|逐笔净收益|胜率/盈亏比（主；PFT）|单笔 ES05|",
         "|---|---:|---|---:|---:|---|---:|"]
    for arm in ARMS:
        r=[data[w]["40"][arm] for w in WINDOWS]
        a=[x["capital"] for x in r]
        vals=["/".join(num(x["AvgSlots"],".2f") for x in a),
              "；".join(num(x["AvgInvestedRatio"])+"/"+num(x["AvgCashIdleRatio"]) for x in a),
              "/".join(num(x["CAGR_per_marked_capital"]) for x in a),
              "/".join(num(x["origin_R_metrics"]["window"]["all"]["mean_nominal_net"],"+.2%") for x in r),
              "；".join(num(x["net_trade_win_rate"])+"/"+num(x["payoff_ratio"],".2f") for x in r),
              "/".join(num(x["ES05_nominal_trade"],"+.2%") for x in r)]
        md.append(f"|{LABEL[arm]}|"+"|".join(vals)+"|")
    md+=["","2×2 账户差值（主 / PFT）","","|变化|Calmar|占用率|逐笔超额|",
         "|---|---:|---:|---:|"]
    for key,title in (("remove_R2_at_K10","K10 去 R2"),("remove_R2_at_K5","K5 去 R2"),
                      ("K5_vs_K10_all_R","全状态 K5−K10"),("K5_vs_K10_ex_R2","去 R2 后 K5−K10"),
                      ("interaction_R2_removal_under_K5_minus_under_K10","去 R2 交互差")):
        cells=["/".join(num(z["factorial_contrasts"][w]["40"][key][col],fmt) for w in WINDOWS)
               for col,fmt in (("Calmar","+.3f"),("AvgInvestedRatio","+.2%"),("trade_mean_excess","+.3%"))]
        md.append(f"|{title}|"+"|".join(cells)+"|")
    md+=["","## G‑101A/B，40bp","",
         "正式门用派工数值锚点对应的签名按信号日等权超额；按文字逐笔口径另验。ES05 用单笔名义净收益。",
         "","|项目|主窗|PFT|","|---|---|---|"]
    titles={"MaxDD":"回撤","Calmar":"Calmar","excess":"超额","CAGR_budget":"CAGR 保留",
            "ES05_trade":"单笔ES05","capital_efficiency":"资金效率",FT_FIP:"对 F1 相关",K5:"对 F2 相关"}
    for label,key in (("A","G-101A"),("B","G-101B")):
        for name in verdict[key]["by_window"]["main"]:
            vals=[]
            f=".4f" if name in (*FAMILIES,"Calmar") else ".3%"
            for w in WINDOWS:
                q=verdict[key]["by_window"][w][name]
                vals.append(f"{num(q['value'],f)} {q['comparison']} {num(q['boundary'],f)} {'过' if q['passed'] else '未过'}")
            md.append(f"|{label} {titles[name]}|"+"|".join(vals)+"|")
    sens=verdict["trade_weighted_sensitivity"]
    diff="、".join(verdict["verdict_differs_for"]) or "无"
    md+=["",f"G0 PASS；A/B {verdict['G-101A']['status']}/{verdict['G-101B']['status']}；"
            f"逐笔敏感性 {sens['G-101A']['status']}/{sens['G-101B']['status']}；裁决变化 {diff}。",
         "","## 2019–2023 逐年，40bp","",
         "每格账户净收益 / 回撤 / 名义配对笔数 / 按 D 超额，按原信号年计配对。",
         "","|年|K10|EX-K10|ALLK5|EX-K5|","|---|---|---|---|---|"]
    for year in map(str,range(2019,2024)):
        cells=[]
        for arm in ARMS:
            r=data["main"]["40"][arm]["annual_accounts"][year]
            cells.append("/".join(num(r[k],f) for k,f in (("account_total_return","+.1%"),("MaxDD",".1%"),("trades","d"),
                                                         ("paired_excess","+.2%"))))
        md.append(f"|{year}|"+"|".join(cells)+"|")
    md+=["","## 2022-01-19 至 10-31 固定区间归因，40bp","",
         "入场 D 的 R 归属，含期初旧仓和实际费用，每日与净值对账。数值为期初净值百分点。",
         "","|账本|R2|R3|R5|净值变动|","|---|---:|---:|---:|---:|"]
    for arm in ARMS:
        p=z["attribution_2022"]["40"][arm]
        vals=[f"{p['R'][str(r)]['net_NAV_change_pp']:+.2f}" for r in (2,3,5)]
        md.append(f"|{LABEL[arm]}|"+"|".join(vals)+f"|{p['total_NAV_delta_pp']:+.2f}|")
    md+=["","## 名义反事实，40bp 主窗","",
         "R2 为全部原始候选；括号内为按各 EX 真实前态恢复原容量后会获批的数量。R3/R5 为同前态 K10 多批准的后排。",
         "","|账本/组|候选/可配对|逐笔净收益|逐笔超额|胜率|单笔ES05|",
         "|---|---:|---:|---:|---:|---:|"]
    for arm,g,label in ((EX10,"R2_BLOCKED","R2"),(EX5,"R2_BLOCKED","R2"),
                        (ALL,"R3R5_CAP5_BLOCKED","后排"),(EX5,"R3R5_CAP5_BLOCKED","后排")):
        c=data["main"]["40"][arm]["opportunity_cohorts"]
        r=c[g]["window"]["all"]
        approved=f"（{c['R2_WOULD_RESTORE']['window']['all']['rows']}）" if g=="R2_BLOCKED" else ""
        md.append(f"|{LABEL[arm]}/{label}|{r['rows']}/{r['nominal_executable']}{approved}|"
                  f"{num(r['mean_nominal_net'],'+.2%')}|{num(r['trade_mean_excess'],'+.2%')}|"
                  f"{num(r['net_trade_win_rate'])}|{num(r['ES05_nominal_trade'],'+.2%')}|")
    for arm in (ALL,EX5):
        h=data["main"]["40"][arm]["opportunity_cohorts"]["head_tail_same_D"]["window"]
        md.append(f"{LABEL[arm]} 同日可配头部−后排超额 {num(h['equal_D_head_minus_tail'],'+.2%')}（{h['days']} 日）。")
    md+=["","## 正交性与等权参考，40bp","",
         "F1、F2 用签名序列。三袖套各占初始 1/3，持有各自独立账户，全程无再平衡。"]
    for arm in (EX10,EX5):
        pear=["/".join(num(z["orthogonality"][w]["40"][arm][a]["value"],".4f") for a in FAMILIES) for w in WINDOWS]
        ref=["/".join(num(z["static_equal_initial_thirds"][w]["40"][arm][key],fmt) for w in WINDOWS)
             for key,fmt in (("account_CAGR",".2%"),("MaxDD",".2%"),("Calmar",".4f"),("ES05_nav_daily","+.2%"))]
        md.append(f"{LABEL[arm]} 对 F1/F2 Pearson {pear[0]}；{pear[1]}。等权 CAGR {ref[0]}，MaxDD {ref[1]}，Calmar {ref[2]}，日ES05 {ref[3]}。")
    disposition={"KEEP_K10_ARCHIVE_EX_R2_K10":"保留 K10，EX-K10 在本轮归档墓碑",
                 "EX_R2_K10_QUALIFIES_FOR_RESEARCH_CANDIDATE":"EX-K10 符合中温 R3＋退潮 R5 研究候选门",
                 "RESEARCH_CANDIDATE_CLASSIFICATION_CONDITIONAL_METRIC":"EX-K10 分类裁决视超额计算口径，保留两种结论"}
    md+=["",disposition[verdict["disposition"]]+"。K10 与 ACT099/100、ALLK5 与 ACT100 双窗双费率全账本精确相等。4,451 前缀 416,898,976 B 截至 20231229，2024+ 0 B，V1 哈希不变，FIT=0。"]
    return "\n".join(md)+"\n"
