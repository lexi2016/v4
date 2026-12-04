"""Compact, auditable ACT117 machine and human delivery."""
import gzip
import json

import authority117 as src
import eval117 as ev


def percent(x):
    return "NA" if x is None else f"{100*x:+.4f}%"


def q(x):
    return "NA" if x is None else f"{x:.6g}"


def markdown(z):
    results=z["verdict"]
    a=z["data_authority"]
    header=["# 【战法分类 V6.1｜ACT-117】2015–2025 三档环境长周期首探","",
      f"G0 {z['G0']}。正式区间 {z['calendar'][0]} 至 {z['calendar'][-1]}，{len(z['calendar']):,} 个交易日。"
      f"热身始于 {a['warm_start']}，全 A 冻结 {a['roster']:,} 只，其中北交 {a['BJ']} 只。",
      "", "## 各桶独立裁决","",
      "| 信号桶 | 前两名通过者 | 池/H | 40bp 全期 | 756 日加权 | 2023–25 | 同日全 A 超额 | Holm-p | 与 B2 重合 | 状态 |",
      "|---|---|---|---:|---:|---:|---:|---:|---:|---|"]
    for b in ev.BUCKETS:
        chosen=results["bucket_top2"][b]
        if not chosen:
            header.append(f"| {b} | 无通过者 | — | — | — | — | — | — | — | — |")
        for x in chosen:
            header.append(f"| {b} | {x['arm']} | {x['pool']}/H{x['H']} | {percent(x['whole'])} | "
               f"{percent(x['weighted'])} | {percent(x['near'])} | {percent(x['excess'])} | {q(x['Holm_p'])} | "
               f"{percent(x['overlap'])} | {x['G1']} |")
    prune="、".join(results["PRUNE_ELIMINATE"]) or "无"
    header += ["",f"淘汰名单为 {prune}。M6_SHORT_CGO 标记 {results['M6']}。B2 属于比较基线。","",
      "## 40bp 候选门逐格审计","",
      "| 桶 | 策略 | 池/H | 成熟笔数 | 全期 | 756 日加权 | 近端 | 同日全 A 超额 | Holm-p | 60bp | 重合率 | 状态 |",
      "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    stress={(r["bucket"],r["arm"],r["pool"],r["H"]):r["trade_net_mean"] for r in z["cells"]["AMOUNT_150M"]["60"]}
    for r in z["cells"]["AMOUNT_150M"]["40"]:
        if not r["G1_eligible"]:
            continue
        k=tuple(r[x] for x in ("bucket","arm","pool","H"))
        header.append(f"| {k[0]} | {k[1]} | {k[2]}/H{k[3]} | {r['n']} | {percent(r['trade_net_mean'])} | "
          f"{percent(r['weighted_daily_net_mean_756'])} | {percent(r['era']['2023_2025']['net_mean'])} | "
          f"{percent(r['D_excess_mean'])} | {q(r['Holm_p'])} | {percent(stress[k])} | "
          f"{percent(r['orthogonality']['candidate_share'])} | {r['G1_status']} |")
    header += ["","## 观测与复核边界",""]
    for b,r in z["regimes"].items():
        sig="，".join(f"{arm} {n}" for arm,n in r["signal_dates"].items())
        header.append(f"- {b} 覆盖 {r['exchange_days']} 个交易日、{r['episodes']} 个连续环境段。有信号的日期数分别为 {sig}。")
    u=z["unmatured"]
    header += ["",
      f"- 40bp 主池 ALL 按环境、策略、持有期计，已买入未成熟 {u['main_all_arm_bucket_H_total']} 笔次"
      f"（目标超出截止 {u['main_all_target_beyond']}，到期仍未结 {u['main_all_due_unsettled']}）。"
      f"成熟延迟 {u['main_all_mature_delayed']} 笔次。JSON 含各格实际持有期分布及最近日期交易状态。",
      f"- JSON 附逐证券三分期有效行情覆盖与连续缺口。观察范围内原因未明的原生缺行 "
      f"{z.get('history_coverage',{}).get('counts',{}).get('UNKNOWN_MISSING_NATIVE_OBSERVATION',0):,} 标的日，与已观测无量、坏价及其他无效行分列。"
      f"首末原生记录用于定位覆盖，上市与退市日期须另有证据。",
      "- 历史开盘仅为 DAILY_OPEN_PROXY。信号日锁定，不递补，入场日计持有第 1 天。"
      "停牌及卖出边界延期，尾端持仓保持未成熟状态。历史 ST 仅能确认 SNAPSHOT_ONLY_NOT_DAILY_PIT。",
      "- 5 日连续完整日历区块，共 5,000 次，再依信号日归桶。每桶同池 18 槽 Holm/BH，缺样仍保留槽。"
      "三分期、0/60bp、无金额门槛、B2 高开上限、同域对照和日度相关均随数据包保留。",
      f"- 原生价格接纳 {sum(v for k,v in a['native_physical'].items() if k.endswith('_numeric_bytes')):,} B。"
      f"正式前另有实际权限探针 {z['canary']['CAS_date_word_bytes']} B，仅限日期头。"
      f"GBBQ 截止后 {a['GBBQ']['counts']['post_cutoff_date_only_records']:,} 条仅作加密日期判定，截止后数值为 0 B。",
      "- 无复权缓存、2026 行情、拟合、调参、订单或研究面板写入。V1 三哈希一致。",""]
    return "\n".join(header).encode()


def pack(z):
    stable=json.loads(src.encode(z))
    payload=src.encode(stable)
    raw=gzip.compress(payload,compresslevel=8,mtime=0)
    page=markdown(stable)
    assert 0<len(raw)<=9_000_000 and gzip.decompress(raw)==payload
    return raw,page
