"""Pure reporting over the independently generated A and HK evidence files."""
import gzip

from scope107 import A_RESULT, OUT, PASS_SIGNAL, RUN, ST, native, pinned_json
from study107 import F5, HORIZONS, TEMP

HK_RESULT = OUT / "ACT107_HK_G0_EVIDENCE.json"
FINAL_GZ = OUT / (RUN.name + ".json.gz")
FINAL_MD = OUT / (RUN.name + ".md")
BOARDS = dict(MAIN="主板", GEM="创业板", STAR="科创板", BJ="北交所",
              A_BOARD_UNRESOLVED="待核", EXTREME_COLD="极寒", LOW_GOLDEN="低温黄金")


def fmt(x, multiplier=1., decimals=2):
    return "—" if x is None else f"{x * multiplier:.{decimals}f}"


def full_cell(r):
    s = r["stock_days"]
    a, c = r["vs_all_A"], r["vs_C0"]
    obs = "/".join(fmt(s[k], 100.) for k in ("mean", "median", "win_rate", "ES05"))
    ag = f"{fmt(a['mean'], 100.)}/{fmt(a['day_cluster_t'])}/{a['matched_days']}"
    cg = "—" if c is None else f"{fmt(c['mean'], 100.)}/{fmt(c['day_cluster_t'])}/{c['matched_days']}"
    return f"{s['n']}; {obs}; {ag}; {cg}"


def short_cell(r):
    c = r["vs_C0"]
    return f"{r['stock_days']['n']}/{fmt(c['mean'], 100.)}/{fmt(c['day_cluster_t'])}"


def markdown(a, hk):
    p = a["physical_read"]
    windows = a["windows"]
    c = hk["known_8873_historical_key_coverage"]
    probe = hk["physical_probe"]
    text = [
        "# ACT-107｜全 A 熊市 W < Y 反抽 F5 / 港股通 G0",
        "",
        "- A 股 G0 **PASS**。5,256 只（主板 3,129／创业 1,321／科创 566／北交 239／待核 1），"
        f"{p['rows']:,} 股日，{p['bytes']:,} B；2024+ 行情 0 B，2026-12-03 当天行情 0 B，ACT-086 V1 三 SHA 前后一致。",
        f"- 港股通 G0 **{hk['verdict']}**（`{hk['status']}`）。8873 去重覆盖 {c['symbols']} 只、"
        f"{c['unique_stock_days']:,} 股日、{c['sessions']:,} 个会话。B/C 各唯一行组跨过截止；无日期页索引；"
        f"仅读元数据 {probe['metadata_bytes_read_from_price_containers']:,} B、价格数据块 0 B。复权、币种/FX、逐日资格 PIT "
        "均 CANNOT_CONFIRM，港股策略统计 NOT_RUN。A 股独立裁决。",
        f"- A 股 ST 保留全样本，`{ST}`；逐日 ST 与真实涨停、停牌、上市退市资格仍不可确认。"
        "信号用 TDX 原始量额和有效日 GBBQ 因子口径；只有截至各 D 的调整，首次可知时间/后续修订 PIT 不可确认。",
        "- T+H 指 D+H 市场日收盘，D+1 开盘，双窗分别截尾。40bp 买 10／卖 30bp。"
        "全 A 等权按实际可入场且端点成熟的标的；C0 是同温且三个原型均可确认未触发的空头池余样本。",
        "- G1 使用实际冻结 F1–F4 的 D 和 D-4…D 同代码日期键。"
        "ACT-103/102 对齐 F1/2，ACT-102 与 ACT-099/101 固定摘要对齐 F3，ACT-099 四套记录完整覆盖 F4 33 键。",
        "",
        "## 双窗汇总（40bp）",
        "",
        "单元格依次为 n；均值/中位/胜率/ES05（%）；对全 A 超额/日聚类 t/配对日数；"
        "对 C0 超额/日聚类 t/配对日数。完整 0bp、分层及样本配对见 GZ。",
        "",
        "| 窗口 | 样本 | T+3 | T+5 | T+10 |",
        "|---|---|---|---|---|",
    ]
    for key, window in windows.items():
        label = "2019–21" if key == "discovery" else "2022–23"
        for cohort in ("C0", *F5):
            cells = [full_cell(window["metrics_by_horizon"][str(h)]["by_fee"]["40"]["ALL"][cohort])
                     for h in HORIZONS]
            text.append(f"| {label} | {cohort} | " + " | ".join(cells) + " |")
    text += ["", "## 板块与温区（40bp）", "",
             "单元格为成熟 n/对同层 C0 超额百分点/t。各格按 B1·B2·B3 排列，完整三期限、板块×温区及对全 A 配对见 GZ。",
             "", "| 窗口 | 板块或温区 | T+3 | T+5 |", "|---|---|---|---|"]
    for key, window in windows.items():
        for k in (*native.BOARDS, *TEMP):
            cells = []
            for h in (3, 5):
                profiles = window["metrics_by_horizon"][str(h)]["by_fee"]["40"][k]
                cells.append(" · ".join(short_cell(profiles[f]) for f in F5))
            label = "发现" if key == "discovery" else "验证"
            text.append(f"| {label} | {BOARDS[k]} | " + " | ".join(cells) + " |")
    text += ["", "## G0–G3 裁决", "",
             "| 原型 | G0 | G1 / D 命中 / 5 日命中 / 分母 | T+3 G2/G3 | T+5 G2/G3 | 裁决 |",
             "|---|---|---|---|---|---|"]
    for f in F5:
        x = a["G"][f]
        g1 = x["G1"]
        g = x["validation_40bp"]
        pair = [g[str(h)]["G2"] + "/" + g[str(h)]["G3"] for h in (3, 5)]
        text.append(f"| {f} | {x['G0']} | {g1['status']} / {g1['same_D_hits']} / {g1['trailing_5_hits']} / "
                    f"{g1['denominator']} | {pair[0]} | {pair[1]} | {x['verdict']} |")
    text += ["", "G2、G3 必须在验证窗同一 40bp 持有期过门；失败归墓碑。样本与端点缺失、重叠、"
             "配对日分母及空组均在 GZ 保留。空值用 —，统计仅供研究。S_FIT=0、B_FIT=0、"
             "PRODUCTION_ALLOWED=false、buy_gate_updated=false、orders_sent=false。", ""]
    return "\n".join(text).encode()


def integrate(a_sha, hk_sha):
    native.require(a_sha and hk_sha and len(a_sha) == len(hk_sha) == 64, "explicit evidence SHA required")
    a = pinned_json(A_RESULT, a_sha)
    hk = pinned_json(HK_RESULT, hk_sha)
    reads = a["physical_read"]
    keys = hk["known_8873_historical_key_coverage"]
    probe = hk["physical_probe"]
    native.require(a["task"] == "ACT-107" and a["pass_signal_required"] == PASS_SIGNAL
                   and a["A_G0"] == "PASS" and a["guards"] == native.GUARDS
                   and reads["files"] == 5256 and reads["rows"] == 5132938 and reads["bytes"] == 164254016
                   and reads["latest_date"] == native.END
                   and not any(reads[k] for k in ("prohibited_2024_plus_bytes", "market_data_20261203_bytes_read",
                                                   "HK_market_source_reads", "native_write_count"))
                   and a["protected_v1"]["before"] == a["protected_v1"]["after"], "A integration evidence mismatch")
    native.require((keys["symbols"], keys["unique_stock_days"], keys["sessions"]) == (517, 548982, 1230)
                   and hk["verdict"] == "BLOCKED" and hk["status"] == "HK_G0_BLOCKED_PHYSICAL_ISOLATION"
                   and probe["price_data_chunk_bytes_read"] == 0
                   and hk["HK_strategy_statistics"] == "NOT_RUN" and hk["A_gate_effect"] == "NONE",
                   "independent HK G0 evidence mismatch")
    a["completion"] = "WRITER_EVIDENCE_READY"
    a["HK_G0_VERDICT"] = hk["verdict"]
    a["HK_G0"] = hk
    a["evidence_sha256"] = dict(A=a_sha, independent_HK=hk_sha)
    md = markdown(a, hk)
    gz = gzip.compress(native.json_bytes(a), compresslevel=6, mtime=0)
    native.require(0 < len(gz) <= 9_000_000 and 0 < len(md) <= 8_000, f"size limit: GZ {len(gz)}, MD {len(md)}")
    native.require(not (FINAL_GZ.exists() or FINAL_MD.exists()), "final artifact already exists")
    native.emit(FINAL_GZ, gz)
    native.emit(FINAL_MD, md)
    for path, body in ((FINAL_GZ, gz), (FINAL_MD, md)):
        print(path.name, len(body), native.digest(body), flush=True)
