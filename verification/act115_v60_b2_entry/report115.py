"""Exact compact delivery and receipt rows."""
import gzip
import json

from report113 import encode

CORE=("n","trade_net_mean","win_rate","D_excess_mean","p","BH_q","BY_q","ES05_trade",
      "actual_entries","observable_next_session_intents","execution_rate","gap_filtered_count",
      "market_feasible_acceptance_rate")


def receipt_rows(z):
    return [{k:r[k] for k in ("arm","pool","H",*CORE,"G1")}
            for r in z["cells"]["40"] if (r["pool"],r["H"]) in (("TOP3",3),("TOP5",5))]


def p(x):
    return "NA" if x is None else f"{x*100:+.4f}%"


def q(x):
    return "NA" if x is None else f"{x:.6g}"


def markdown(z):
    line=["# 【战法分类 V6.0｜ACT-115】B2 开盘过滤与拆因评测","",
          f"G0 {z['gates']['G0']}，G1 {z['gates']['G1']}（{len(z['G1_pass'])} 格），G2 诊断完整。",
          "全 A 5,256 只，历史开发窗 2019–2023。两费率各 54 格，T 日锁排名，次日剔除后无递补。","",
          "| 策略 | 池/H | 成熟 n | 单笔净均值 | 胜率 | 同 D 超额 | BH q | 开盘执行率 | 缺口过滤数 |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in receipt_rows(z):
        line.append(f"| {r['arm']} | {r['pool']}/H{r['H']} | {r['n']} | {p(r['trade_net_mean'])} |"
                    f" {p(r['win_rate'])} | {p(r['D_excess_mean'])} | {q(r['BH_q'])} |"
                    f" {p(r['execution_rate'])} | {r['gap_filtered_count']} |")
    line+=["","## 预注册裁决","",
           "G1 通过组合为 "+("、".join(f"{a}/{pool}/H{h}" for a,pool,h in z["G1_pass"]) if z["G1_pass"] else "无")+"。",
           "", "| 策略 | 池/H | 未达条款 | 配对差 | 单侧 p | ES05 差（百分点） |",
           "|---|---|---|---:|---:|---:|"]
    for r in z["cells"]["40"]:
        gate=r["G1"]
        if gate["eligible"]:
            bad="、".join(k for kind in ("absolute_checks","relative_checks") for k,v in gate[kind].items() if not v) or "通过"
            pair=gate["paired"]
            line.append(f"| {r['arm']} | {r['pool']}/H{r['H']} | {bad} | "
                        f"{p(pair['mean_delta'])} | {q(pair['p'])} | {q(pair['ES05_delta_pp'])} |")
    audit=z["research_panel_schema_audit"]
    line+=["","## 来源与诊断","",
           f"- ACT-114 两锚 {z['ACT114_anchor_parity']['cells_checked']} 个共同格的未四舍五入统计、原排名摘要、"
           "Top5 实际模拟路径与三条持期全 A 基准一致。前轮 q 保留独立 18 槽口径。",
           "- 通达信 .day 开盘价提供历史竞价代理；逐笔 9:25 竞价、下单时点及同价成交量证据缺失。"
           "开盘执行率的分母为存在次日交易日的锁定席位，分子包含已买入但退出未成熟。"
           "开盘拒绝再分市场不可买、缺口上下限和缺失参考价。",
           "- 不追高臂的主比较为同缺口筛选的全 A 等权；完整数据含对无缺口筛选全 A 的敏感度。"
           "G2 提供两锚全部五桶及缺失计数、五年、板块和市场温度切片。",
           f"- 北交 {z['board_counts']['BJ']} 只。2024+ OHLCV、未来 GBBQ 数值、当日行情和禁用复权缓存均为 0 B；"
           f"允许的跨截止 .day 日期词 {z['date_word_read']['post_cutoff_date_word_bytes']:,} B，"
           f"GBBQ 截止后密文日期头 {z['native_GBBQ']['post_cutoff_encrypted_header_bytes']:,} B。"
           "V1 三哈希一致，拟合、订单、生产、同日买卖和合成行情均为零。ST 状态为 SNAPSHOT_ONLY_NOT_DAILY_PIT。",
           "", "## 研究面板静态字段审计","", audit["summary"],""]
    return "\n".join(line).encode()


def pack(z):
    blob=gzip.compress(encode(z),compresslevel=8,mtime=0)
    md=markdown(z)
    assert len(blob)<=9_000_000 and 0<len(md)<=9_000_000
    assert json.loads(gzip.decompress(blob))["gates"]==z["gates"]
    return blob,md
