"""Bounded delivery artifacts and human-readable verdicts."""
import gzip
import json

from report113 import encode

METRICS = ("n", "trade_net_mean", "win_rate", "D_excess_mean", "p", "BH_q", "BY_q")


def receipt_rows(z):
    return [{k:r[k] for k in ("arm","pool","H",*METRICS)} |
            {"R3_R5":{k:r["R3_R5"][k] for k in METRICS}, "G1":r["G1"],"G2":r["G2"]}
            for r in z["cells"]["40"] if r["pool"]=="TOP5" and r["H"]==5]


def rate(x):
    return "NA" if x is None else f"{x*100:+.4f}%"


def decimal(x):
    return "NA" if x is None else f"{x:.6g}"


def markdown(z):
    rows = receipt_rows(z)
    gates = z["gates"]
    anchor = z["ACT113_BASE_parity"]
    line = ["# 【战法分类 V6.0｜ACT-114】B2 提纯与 R3–R5 互补",
            "", "全 A 5,256 只，2019–2023 历史开发窗，六路 × ALL/TOP3/TOP5 × H2/3/5，每费率 54 格。",
            "", f"G0 {gates['G0']}，G1 {gates['G1']}（{len(z['G1_pass'])} 格），"
            f"G2 {gates['G2']}（{len(z['G2_pass'])} 格），G3 诊断完整。", "",
            "## 40bp · TOP5 · H5", "",
            "| 路线 | 窗口 | 成熟数 | 单笔均值 | 胜率 | 同日超额 | 单侧 p | BH q |",
            "|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        for label, data in (("全窗",r),("R3–R5",r["R3_R5"])):
            line.append(f"| {r['arm']} | {label} | {data['n']} | {rate(data['trade_net_mean'])} | "
                        f"{rate(data['win_rate'])} | {rate(data['D_excess_mean'])} | "
                        f"{decimal(data['p'])} | {decimal(data['BH_q'])} |")
    line.extend(["", "## 预注册裁决", ""])
    for gate in ("G1", "G2"):
        passed = z[gate+"_pass"]
        line.append(f"- {gate} 通过组合为 " +
                    ("、".join(f"{a}/{p}/H{h}" for a,p,h in passed) if passed else "无") + "。")
    line += ["", "| 策略 | 池 | H | 门 | 未达条款 |",
             "|---|---|---:|---|---|"]
    for r in z["cells"]["40"]:
        for gate, keys in (("G1",("absolute_checks","relative_checks")),("G2",("hot_checks",))):
            d = r[gate]
            if d["eligible"]:
                reason = "、".join(k for layer in keys for k,v in d[layer].items() if not v) or "通过"
                line.append(f"| {r['arm']} | {r['pool']} | {r['H']} | {gate} | {reason} |")
    line.extend(["", "## 复现与数据边界", "",
        f"- ACT-113 原始 B2 候选排序哈希、Top5 逐日名单、目标窗逐笔成熟状态、全 A 基准路径及两费率 18 个共同比较格一致。"
        f"TOP5/H5 的历史锚为 {anchor['n']:,} 笔，40bp 单笔均值 {rate(anchor['mean'])}。前轮 q={decimal(anchor['ACT113_BH_q'])} 沿用其 32 槽，ACT-114 采用各自全窗和偏热 18 槽。",
        "- G1 使用双臂同日都有成熟交易的日均收益差，另记只有一臂成熟的日期与 ES05 差。G2 重叠采用同日两臂均有精选股时交集除以池规模较小者，"
        "另记每日样本与无底座日期。5 日连续日期块重采样 5,000 次。",
        "- G3 包含分年、板块、温度 R1–R5、两段温度及全量重叠诊断。降温诊断保留，G2 裁决使用偏热信号日。",
        f"- 北交 {z['board_counts']['BJ']} 只；2024+ OHLCV 与 GBBQ 数值、当日行情、禁止复权缓存 0 B。"
        f"跨截止 .day 日期词 {z['date_word_read']['post_cutoff_date_word_bytes']:,} B，"
        f"GBBQ 截止后密文日期头 {z['native_GBBQ']['post_cutoff_encrypted_header_bytes']:,} B。",
        "- V1 三哈希一致。拟合、下单、生产、合成行情和同日买卖均为零。ST 历史口径为 SNAPSHOT_ONLY_NOT_DAILY_PIT。", ""])
    return "\n".join(line).encode()


def pack(z):
    blob = gzip.compress(encode(z), compresslevel=8, mtime=0)
    md = markdown(z)
    assert len(blob) <= 9_000_000 and 0 < len(md) <= 9_000_000
    assert json.loads(gzip.decompress(blob))["gates"] == z["gates"]
    return blob, md
