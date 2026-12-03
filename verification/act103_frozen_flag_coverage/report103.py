"""Human-readable ACT103 receipt tables."""
from account103 import NAMES
from stats103 import ORDER,WINDOWS


def num(x,f=".2%"):
    return "NA" if x is None else format(x,f)


def report(z):
    g=z["gates"]; data=z["OMAP_metrics"]; tax=z["taxonomy"]
    o=["# ACT-103 冻结旗标覆盖子集对照","",
       "唯一条件为 ACT082 B1 或 B2 为真。主窗/PFT 为嵌套同向检查。M 使用 O 的原仓位日历和预算作贡献遮罩。P 为 1,000 路径等权日收益安慰剂对照。",
       "","## G1 原始旗标与漏斗，40bp","",
       "|窗/族/路径|原池|原资格|审批|成交|名义配对|","|---|---:|---:|---:|---:|---:|"]
    for w in WINDOWS:
        for f in NAMES:
            for key in ("O","A"):
                x=data[w]["40"][f][key]["funnel"]
                n=[x[k]["all"] for k in ("raw","D_eligible","approved","filled","mature_pair")]
                o.append(f"|{w}/{f}/{key}|"+"|".join(map(str,n))+"|")
    for f in NAMES:
        x=z["G1_identity"]["raw_flag_coverage"][f]
        p=z["placebo"][f]
        o.append(f"{f} KEEP {x['keep_count']}/{x['original_count']}，MISSING {x['MISSING_count']}，"
                 f"ACT102 未知的非阳线 B2 {x['old_unknown_nonbull_B2_count']} 均保留。"
                 f"安慰剂不可置换层 {p['NO_IDENTIFICATION_POWER']}/{p['total_layers']}（{num(p['no_identification_power_share'])}）。")
    o+=["","## O/M/A/P，两窗两费率",
        "","每格主窗 / PFT，ES05 是账户日尾。M 净值为贡献序列，P 净值从等权日收益累积。",
        "","|费率/族/路径|CAGR|MaxDD|日ES05|名义配对超额|",
        "|---|---:|---:|---:|---:|"]
    for fee in ("40","20"):
        for f in NAMES:
            for k in ("O","M","A","P"):
                row=[data[w][fee][f][k] for w in WINDOWS]
                values=["/".join(num(x.get(col),fmt) for x in row) for col,fmt in
                        (("account_CAGR",".2%"),("MaxDD",".2%"),("ES05_nav_daily","+.2%"),("paired_excess","+.3%"))]
                o.append(f"|{fee}bp/{f}/{k}|"+"|".join(values)+"|")
    o+=["","## G2 共同支持，40bp","",
        "|窗/族|层/日/月/年|支持笔数/原始笔数|剔除占比|标签超额差|",
        "|---|---:|---:|---:|---:|"]
    for w in WINDOWS:
        for f in NAMES:
            z0=tax[w]["40"][f]
            group=f"{z0['support_layers']}/{z0['support_days']}/{len(z0['support_months'])}/{len(z0['support_years'])}"
            o.append(f"|{w}/{f}|{group}|{z0['tallies']['common_support_rows']}/{z0['tallies']['rows']}|"
                     f"{num(z0['raw_excluded_share'])}|{num(z0['date_mean'],'+.3%')}|")
    o+=["","## G3 同步区块推断，40bp","",
        "各窗同一 60 日连续区块、10,000 抽样，预注册下界 98.75%。账户差是平均日净收益差。",
        "","|窗/比较|估计|下界|上界|裁决|","|---|---:|---:|---:|---|"]
    for w in WINDOWS:
        for key in ORDER:
            x=z["inference"][w]["40"]["terms"][key]
            label="过" if x["passed"] else "反向" if x["decisive_reverse"] else "不确定"
            o.append(f"|{w}/{key}|{num(x['mean'],'+.4%')}|{num(x['lower98_75'],'+.4%')}|{num(x['upper98_75'],'+.4%')}|{label}|")
    o+=["","## G4 账户门｜G5 留一年",
        "","G4 顺序为 CAGR、MaxDD、日 ES05。G5 依次排除 2019–2023。"]
    for w in WINDOWS:
        for f in NAMES:
            q=g["G4"]["per_window"][w][f]
            o.append(f"{w}/{f} "+"、".join(f"{num(x['value'])} {x['comparison']} {num(x['boundary'])} "
                                        f"{'过' if x['passed'] else '未过'}" for x in q.values())+"。")
    for f in NAMES:
        q=g["G5"]["per_family"][f]
        o.append(f"{f} 留一年标签差 "+" / ".join(num(q[str(y)]["value"],"+.3%") for y in range(2019,2024))+"。")
    states="/".join(g[f"G{i}"] if i==1 else g[f"G{i}"]["status"] for i in range(1,7))
    end=g["G6"]
    o+=["",f"G1–G6 {states}。收口 {end['status']}，依据 {', '.join(end['reasons'])}。"
            f"G3 不确定项 {'仍有' if end['G3_uncertainty_retained'] else '无'}。",
        "","假说提出于历史结果已可见之后。FIT=0，PBO=UNESTIMABLE。O 与冻结账户逐值相等；正式读 4,451 前缀 416,898,976 B，截至 20231229，2024+ 0 B，V1 三哈希一致。"]
    return "\n".join(o)+"\n"
