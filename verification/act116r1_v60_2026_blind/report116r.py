"""Compact ACT116-R1 reports and machine receipt rows."""
import gzip
import json

from report113 import encode

METRICS=("n","trade_net_mean","win_rate","D_excess_mean","BH_q","BY_q","execution_rate",
         "A2_no_buy_count","entry_count","entered_unmatured_total")


def rows(z):
    return [{k:r[k] for k in ("arm","pool","H","mode",*METRICS)} |
            {"D_excess_unfiltered":r.get("unfiltered_C0_sensitivity",{}).get("D_excess_mean",r["D_excess_mean"])}
            for r in z["cells"]["40"] if (r["pool"],r["H"]) in (("TOP3",3),("TOP5",5))]


def p(x):
    return "NA" if x is None else f"{x*100:+.4f}%"


def q(x):
    return "NA" if x is None else f"{x:.6g}"


def markdown(z):
    g=z["G1"]
    a=z["coverage"]
    exception=z.get("G0_coverage_audit",{}).get("G4_stock_date_decisions",{}).get("301139.SZ",{})
    tail301139="，".join(f"{d} {status}" for d,status in sorted(exception.items())) or "无已审计候选日"
    head=["# 【战法分类 V6.0｜ACT-116-R2】2026 盲测","",
        f"G0 {z['G0']}，裁决 **{g['verdict']}**。限价单口径 G1 通过 {len(g['cap_passes'])} 格，研究口径通过 {len(g['research_passes'])} 格。",
        "",f"全 A {a['roster']:,} 只，北交 {a['BJ']} 只，正式窗 {len(z['date_index'])} 个交易日。"
        "6 路 × 3 池 × 3 持有窗，各费率 54 格。最近五日只提供两路限价单 TOP5 留痕。","",
        "| 路 | 池/H | 成熟 n | 单笔净均值 | 胜率 | 主超额 | 无过滤超额 | BH q | 执行率 | 未成熟已买入 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c in rows(z):
        head.append(f"| {c['arm']} | {c['pool']}/H{c['H']} | {c['n']} | {p(c['trade_net_mean'])} | {p(c['win_rate'])} | "
            f"{p(c['D_excess_mean'])} | {p(c['D_excess_unfiltered'])} | {q(c['BH_q'])} | "
            f"{p(c['execution_rate'])} | {c['entered_unmatured_total']} |")
    head+=["","## 预注册裁决","",
        "| 路 | 池/H | 未达条款 | 双臂同日差分 | 高开毒性 | 高开负超额 p |",
        "|---|---|---|---:|---:|---:|"]
    for r in z["cells"]["40"]:
        test=r["G1"]
        if not test["eligible"]:
            continue
        bad="、".join(x for x,v in test["checks"].items() if not v) or "通过"
        f=test["high_gap_fallback"]
        head.append(f"| {r['arm']} | {r['pool']}/H{r['H']} | {bad} | {p(test['comparison']['mean_delta'])} | "
                    f"{p(f['GapToxicity'])} | {q(f['p'])} |")
    head+=["","## 方案 A 覆盖与执行边界","",
        *([f"- R2 实际只读日期头 {z['canary']['date_capability']['date_word_bytes']} B，经济字段预读 0 B。"
           f"冻结方案 A 的 G4DAY/GBBQ 来源接纳与 R1 审计一致。"] if "R1_source_admission_parity" in z else []),
        f"- 12/03 不可变 CAS {a['CAS_DEC3']:,} 只、较早不可变 CAS {a['CAS_EARLIER']} 只。"
        f"官方 G4DAY 确认实际行情 {a['A1_valid_bars']} 个标的日，另有 {a['A1_known_zero_volume']} 个零量标的日。"
        f"A2 未解缺口 {a['A2_symbol_dates']:,} 个标的日，逐项记录并禁止该日买入。",
        f"- 301139.SZ 预期末日 2026-10-27。各候选日为 {tail301139}。"
        f"板块跌停敏感度另表列出。成熟交易冲减卖出收入，未成熟独列风险冲击幅度及持有缺口天数。",
        f"- 40bp ALL 跨臂及持有窗共 {z['unmatured']['ALL_40bp_across_arm_and_H']} 笔次已入场未成熟，"
        f"目标超截止 {z['unmatured']['ALL_40bp_target_beyond']}，已到卖出目标仍未结 {z['unmatured']['ALL_40bp_due_unsettled']}。"
        f"另按所有池格相加的未成熟已买入 {z['unmatured']['overlapping_40bp_cell_sum']} 笔次，"
        f"同一仓次可在不同臂、池、窗重复计数。已到目标日仍未能卖出与目标日在截止之后分别列数。",
        "- 限价口径使用盘前成交上限与历史开盘代理，适用 T+1 生效除权参考。逐笔竞价时间、队列和同价成交能力缺乏原生 .day 证明。"
        "双边开盘截断属于研究口径。信号日锁定，次日拒绝后无递补。",
        "- 数值文件截断到 12/03。GBBQ 按生效日定时读取，密码日期头与数值分开计量。禁用复权缓存、截止后数值、"
        "同日买卖、合成行情、调参、拟合、订单、生产及面板写入均为零，V1 三哈希一致。",
        "- 全量数据含分月、分季度、板块、5 档温度与 3 档大盘环境，两路未过滤高开五桶和 B4 的双开盘过滤诊断。"
        "5 日日期块 B=5,000，同池每费率 18 槽 BH/BY。ST 历史状态为 SNAPSHOT_ONLY_NOT_DAILY_PIT。",""]
    return "\n".join(head).encode()


def pack(z):
    z=json.loads(encode(z))
    payload=encode(z)
    raw=gzip.compress(payload,compresslevel=8,mtime=0)
    md=markdown(z)
    assert 0<len(raw)<=9_000_000 and 0<len(md)<=9_000_000
    assert gzip.decompress(raw)==payload
    return raw,md
