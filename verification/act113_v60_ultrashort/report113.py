"""Compact exact report and stable compressed payload."""
import gzip
import json

import numpy as np
import source113 as src

CAP=9_000_000


def encode(v):
    def scalar(x):
        if isinstance(x,np.generic):
            return x.item()
        raise TypeError("unexpected payload type: "+repr(type(x)))
    return json.dumps(v,ensure_ascii=False,allow_nan=False,separators=(",",":"),sort_keys=True,
                      default=scalar).encode()+b"\n"


def pct(v):
    return "NA" if v is None else f"{v*100:+.4f}%"


def num(v):
    return "NA" if v is None else f"{v:.6g}"


def markdown(z):
    p=z["physical_read"]
    b=z["native_GBBQ"]
    d=z["date_word_read"]
    match=z["G1_qualifiers"]
    gs=z["gates"]
    lines=["# 【战法分类 V6.0｜ACT-113】2019–2023 全 A 5,256 超短纯选股","",
        "8 路选择器、ALL / TOP3 / TOP5 和 H=1/2/3/5，分别按 40bp 与 0bp 核验 96 格。"
        "H 表示从 T+1 开盘到 T+1+H 收盘的持有长度。Top 池在 T 收盘确定，开盘拒单不递补。","",
        f"G0 {gs['G0']}，G1 {gs['G1']}（{len(match)} 格），G2 {gs['G2']}。"
        "每日全 A 基准沿用同日、同费率、同持期与相同可成交条款。","",
        "| 池 | 策略 | H | 成熟 n | 单笔均值 | 胜率 | 同 D 超额 | BH q |",
        "|---|---|---:|---:|---:|---:|---:|---:|"]
    for pool,rows in z["ranked_40bp"].items():
        for a in rows:
            lines.append(f"| {pool} | {a['arm']} | {a['H']} | {a['n']} | {pct(a['trade_net_mean'])} |"
                         f" {pct(a['win_rate'])} | {pct(a['D_excess_mean'])} | {num(a['BH_q'])} |")
    lines+=["","排序按 40bp 单笔均值，其次同 D 超额、预注册策略顺序和 H。"]
    if match:
        lines+=["","G1 通过的组合如下。",""]
        for a in match:
            lines.append(f"- {a['pool']} {a['arm']} H={a['H']}，n={a['n']}，"
                         f"均值 {pct(a['trade_net_mean'])}，超额 {pct(a['D_excess_mean'])}，BH q={num(a['BH_q'])}。")
    lines+=["","## 物理读取与撮合","",
        f"- 冻结全 A 5,256 只含北交 239 只，正式交易日 {len(z['date_index'])}。2018 热身 {p['warmup_2018_bytes']:,} B，"
        f"2019–2023 已签名 OHLCV {p['signed_2019_2023_bytes']:,} B。2024+ OHLCV、当日行情数值和禁止复权缓存均 0 B。",
        f"- .day 日期词 {d['date_words_bytes']:,} B，跨截止日期词 {d['post_cutoff_date_word_bytes']:,} B。"
        f"GBBQ 截止后只解析密文日期头 {b['post_cutoff_encrypted_header_bytes']:,} B，未来数值读 0 B。"
        "V1 三哈希前后一致，同日买卖、合成行情、拟合、生产及真实下单均为零。",
        "- ST 逐日状态为 SNAPSHOT_ONLY_NOT_DAILY_PIT。涨跌停按当时板块常规限幅及除权参考价判断，"
        "无证的一字状态保守处理。年末未结清独立记右删失。",
        "- G2 为原池幸存样本切片，保留全 A 对照与 Top 池原顺序。JSON.GZ 含分年、板块、"
        "R1–R5、剔除 STAR 与两段温度明细、H=1 次日开盘与最高价辅助分位。",
        "- 5 日连续日期块、5,000 次重采样同池每费率 32 槽 BH/BY。历史摸底结果用于研究。",""]
    return "\n".join(lines).encode()


def pack(z):
    body=gzip.compress(encode(z),compresslevel=8,mtime=0)
    page=markdown(z)
    src.N.require(max(len(body),len(page))<=CAP,"exact double delivery exceeds cap")
    src.N.require(json.loads(gzip.decompress(body))["gates"]==z["gates"],"gzip round-trip")
    return body,page
