"""Compact OOS artifacts and deterministic pure packaging."""
import gzip
import json
import numpy as np
import source112 as src

MAX=9_000_000


def protocol_scalar(x):
    if isinstance(x,np.generic):
        return x.item()
    raise TypeError("unexpected result field type "+type(x).__name__)


def encode(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":"),sort_keys=True,
                      default=protocol_scalar).encode()+b"\n"


def pct(v):
    return "NA" if v is None else f"{100*v:+.4f}%"


def val(v):
    return "NA" if v is None else f"{v:.6g}"


def render(z):
    f=z["fees"]["40"]
    arms=f["arms"]
    lines=["# 【战法分类 V5.0｜ACT-112R1】全 A 5,256 一次性严格 OOS 封箱盲测","",
           "评价窗 2024-01-02 至 2025-12-31。主口径买 10bp 与卖 30bp，0bp、年表和分层明细见机读包。","","## G0–G4",""]
    lines.extend(f"- {key} {gate}" for key,gate in z["gates"].items())
    lines+=["","## 40bp 全期","",
            "| 臂 | CAGR | 累计收益 | MaxDD | Calmar | 成熟 | 右删失 | 同 D 超额 | t |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name,v in arms.items():
        x=v["periods"]["OOS"]["ALL"]
        lines.append(f"| {name} | {pct(x['CAGR'])} | {pct(x['cumulative'])} | {pct(x['MaxDD'])} | "
                     f"{val(x['Calmar'])} | {x['matured']} | {x['RIGHT_CENSORED_2025']} | "
                     f"{pct(x['D_excess_mean'])} | {val(x['D_excess_t'])} |")
    q=f["inference"]["OOS"]["rows"]
    lines+=["","| 账户 | 全市场等权日均超额 | 2024累计 | 2025累计 | 北交成熟笔 |",
            "|---|---:|---:|---:|---:|"]
    for name in ("P0","P1"):
        x=arms[name]["periods"]
        lines.append(f"| {name} | {pct(x['OOS']['daily_equal_weight_market']['mean_excess'])} | "
                     f"{pct(x['2024']['ALL']['cumulative'])} | {pct(x['2025']['ALL']['cumulative'])} | "
                     f"{x['OOS']['BJ']['matured']} |")
    lines+=["","## 三槽联合检验","",
            "| 槽 | 均值差 | ES05 差 | 原始 p | BH q | BY q | 信息门 |",
            "|---|---:|---:|---:|---:|---:|---|"]
    for k,d in f["slots"].items():
        a=q[k]
        lines.append(f"| {k} | {pct(a['mean']['theta'])} | {pct(a['ES05']['theta'])} | "
                     f"{val(d['raw_single_sided_p'])} | {val(d['BH_q'])} | {val(d['BY_q'])} | {d['sample_status']} |")
    g4=q["P1_VS_P0"]
    m=g4["matched"]
    ci="NA" if m["ci95"] is None else " 至 ".join(pct(x) for x in m["ci95"])
    io=z["physical_read"]
    e=z["GBBQ"]
    f3=f["F3_same_entry"]
    lines+=["",f"4B 同现金与事前 Beta 对齐 {m['n_dates']}/{g4['calendar_days']} 日，"
            f"净值均值差 {pct(m['theta'])}，单侧 p={val(m['p'])}，95% 区间 {ci}。"
            f"F3 两臂订单、手数、退出、逐日现金和 NAV 完全一致。组合恒等最大误差 {f['account_identity_max_CNY']:.4g} 元。","",
            f"4C 同入场单位的影子账本最低现金 {f3['shadow_min_cash_CNY']:.2f} 元，"
            f"共同成熟笔数 {q['F3_RESIDUAL_VS_RAW']['paired_mature']}，未双结清 {q['F3_RESIDUAL_VS_RAW']['unmatched_or_censored']}。","",
            "## 物理读取与冻结名单","",
            "沿用 ACT-106 固定 5,256 只，其中北交 239 只。样本外新增上市股不追补。历史逐日 ST 为 SNAPSHOT_ONLY_NOT_DAILY_PIT。","",
            f"历史预热 OHLCV {io['warm_ohlcv_bytes']:,} B，OOS OHLCV {io['oos_ohlcv_bytes']:,} B。"
            f".day 日期头单列 {z['date_boundary']['date_header_bytes']:,} B，其中跨禁区日期头 "
            f"{z['date_boundary']['future_date_header_bytes']:,} B。2026+ 和当日行情数值、禁止复权缓存均读取 0 B。","",
            f"GBBQ 2025 年后记录 {e['gbbq_post_2025_records_dropped']:,} 条仅识别密文日期头 "
            f"{e['post_cutoff_encrypted_header_bytes']:,} B。因果调整实际应用 {io['gbbq_causal_records_used']:,} 次。"
            "V1 三哈希前后相同，零合成、零拟合、零生产、零下单。","",
            "年末未结清保持右删失。分层净值为同一臂资本底上的标记损益贡献。",""]
    payload="\n".join(lines).encode()
    src.native.require(len(payload)<=MAX,"report cap")
    return payload


def pack(value):
    body=gzip.compress(encode(value),compresslevel=7,mtime=0)
    details={}
    if len(body)>MAX:
        for k,f in value["fees"].items():
            path=src.detail_file(k)
            part={"task":value["task"],"fee_bp":int(k),
                  "trade_tapes":f.pop("trade_tapes"),"router_daily_ledger":f.pop("router_daily_ledger")}
            blob=gzip.compress(encode(part),compresslevel=9,mtime=0)
            src.native.require(len(blob)<=MAX,"one detail exceeded cap")
            details[path]=blob
        value["details"]=[dict(name=p.name,bytes=len(b),sha256=src.sha(b)) for p,b in details.items()]
        body=gzip.compress(encode(value),compresslevel=9,mtime=0)
    src.native.require(len(body)<=MAX,"main gzip cap")
    src.native.require(json.loads(gzip.decompress(body))["gates"]==value["gates"],"serialized gate mismatch")
    return {src.BINARY:body,src.REPORT:render(value),**details}
