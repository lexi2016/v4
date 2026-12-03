"""Reporting-only ACT106 closeout from two SHA-pinned local A artifacts."""
from hashlib import sha256
from pathlib import Path
from stat import S_ISREG
import gzip
import json

STEM = "ACT106_FULL_A_BJ_ST_HKC_HIST_UNIVERSE_AUDIT_20261203"
OUT = Path(__file__).resolve().parents[3] / "output"
PINS = {
    ".json.gz": "b0a88c1f016d125c4fe69fab73508c13a3aecf5e5c9a1a9f67bbbabd8d1993f3",
    ".md": "3e27ac40747bc917660724f18af492d6a5342d02b3f64a237615fdc3bc57db2f",
}
HK_ROOT = ("/Users/lexi/Desktop/学习/03_因子与数据底座/数据/hk_connect_research_panels/"
           "versions/20260912/20260912_operator_d1_overnight")
HK_STATUS = "HK_PARTIAL_SOURCE_PRESENT_NOT_ADMITTED"
HK_METADATA = {
    "owner_manifest": HK_ROOT + "/manifest.json",
    "owner_manifest_sha256": "6e4eaddb7de0622e0849fab90aea236473c30440dbb7706eae984afc12d6f338",
    "owner_container": HK_ROOT + "/daily_bars.parquet",
    "owner_container_rows_all_years": 1014835,
    "owner_container_date_span": ["2018-01-02", "2026-09-11"],
    "owner_container_codes_current_roster_backfilled": 691,
    "owner_code_count_is_target_period_coverage": False,
    "footer_row_groups": 1,
    "footer_has_column_or_offset_page_indexes": False,
    "footer_fields": ["code", "date", "open", "high", "low", "close", "trade", "amount"],
    "quote_derived_calendar": True,
    "historical_connect_PIT": "CANNOT_CONFIRM",
    "excluded_D300_owner_summary": {"date_span": ["2025-04-09", "2026-07-02"],
                                   "reason": "OUTSIDE_HISTORICAL_WINDOW"},
}
INCIDENT = {
    "operation": "Default pyarrow.parquet.ParquetFile(path) preflight by coordinator and Writer.",
    "synthetic_probe_initial_bytes": 65536,
    "target_footer_bytes_from_exact_eight_byte_trailer": 4154,
    "target_trailer_bytes": 8,
    "potential_pre_footer_bytes_per_access_inferred": 61374,
    "interpretation": "Possible compressed mixed price payload read by default footer buffering.",
    "exact_post_cutoff_price_physical_rows_read": "CANNOT_CONFIRM",
    "hk_market_rows_materialized": 0,
    "hk_market_rows_used": 0,
    "post_cutoff_rows_used_for_analytics": 0,
    "today_material_reads": 0,
    "further_market_or_container_access": "STOPPED",
}


def require(condition, error):
    if not condition:
        raise ValueError(error)


def checksum(body):
    return sha256(body).hexdigest()


def normalized(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode() + b"\n"


def replace_once(text, old, new):
    require(text.count(old) == 1, f"unexpected A candidate report content: {old[:60]}")
    return text.replace(old, new, 1)


def build_gz(data):
    require(data["completion"] == "WRITER_EVIDENCE_READY" and data["v1"]["before"] == data["v1"]["after"]
            and data["physical_read"]["post_cutoff_price_rows_read"] == 0, "A candidate receipt changed")
    a_digest = checksum(normalized(data["ecology"]["A"]))
    data.update(completion="BLOCKED_G0", independent_review="PENDING",
                reason="HK preflight physical isolation could not be attested.")
    data["closeout"] = dict(preserved_A_artifact_sha256=PINS, preserved_ecology_A_sha256=a_digest,
                            market_or_container_io=False, numeric_recalculation=False,
                            implementation_sha256=checksum(Path(__file__).read_bytes()))
    data["physical_read"] = {"A_bounded_run": data["physical_read"], "HK_preflight_incident": INCIDENT}
    hk = data["inventory"]["HK_CONNECT"]
    require(hk["symbols"] is None and hk["stock_days"] is None, "unexpected admitted HK counts")
    hk.update(status="PARTIAL", admission=HK_STATUS, metadata=HK_METADATA)
    data["ecology"]["HK_CONNECT"].update(status=HK_STATUS, top50=None, by_window_and_temperature=None)
    candidate = data.pop("act107_allowlist")
    candidate.update(status="CANDIDATE_ONLY_NOT_APPROVED", activated=False, approved=False,
                     hk_admission="BLOCKED", technically_reproducible_A_uses=candidate.pop("allow"))
    data["act107_source_candidate"] = candidate
    require(checksum(normalized(data["ecology"]["A"])) == a_digest, "A ecology was altered")
    return gzip.compress(normalized(data), compresslevel=6, mtime=0)


def build_md(body):
    md = body.decode()
    intro = "观察窗为 2019-01-02 至 2023-12-29。"
    md = replace_once(md, intro, "**总裁决 BLOCKED_G0。** A 股有界计算保留为候选证据。港股通未准入。\n\n" + intro)
    md = replace_once(md, "| 港股通 | MISSING |", "| 港股通 | PARTIAL（仅源存在） |")
    md = replace_once(md, "### 缺口与 ACT-107 白名单", "### 缺口、HK 物理读取事件与 ACT-107 候选")
    md = replace_once(md,
        "- 港股通缺乏同时满足日期截断及可追溯身份的本地底座。OHLCV、成分、因子、停牌及 HKD/CNY 未认证。"
        "Top50、黄白线、温度留空。",
        "- 港股通状态为 HK_PARTIAL_SOURCE_PRESENT_NOT_ADMITTED。本地 owner manifest 记录跨年容器涵盖 "
        "2018-01-02 至 2026-09-11、1,014,835 行，以 691 个当前成分回填。全容器行数和代码数不是 2019–2023 覆盖。"
        "唯一日线行组跨过截点，8 字段且无页列索引或偏移索引。日历由报价推得，历史港股通资格未知。"
        "D300 摘要窗口 2025-04-09 至 2026-07-02，已排除。历史区间标的与股日数未知，"
        "OHLCV 覆盖、因子、停牌、汇率、Top50、黄白线和温度留空。源路径及 manifest SHA 见 GZ。\n"
        "- 协调者和 Writer 的 HK 预检使用了 PyArrow 默认 Footer 读取。独立合成探针复现 65,536 B 初次读取，"
        "该容器 Footer 为 4,154 B，尾标 8 B，据此每次可能额外取得 61,374 B 的混年压缩行情载荷。"
        "HK 行情行没有物化或参与计算。无法出具全任务 2024+ 物理行情读取为零的声明，故停止市场及容器 I/O。"
        "分析使用 2024+ 行情 0 行，12/03 当天材料读取 0。")
    md = replace_once(md, "2024+ 数值使用 0 行，ACT-086 V1 三哈希前后一致。",
                      "A 股有界读取和计算均未越界，ACT-086 V1 三哈希前后一致。")
    md = replace_once(md,
        "- GZ 内逐源保存路径、半开行/字节界、文件身份及区间 SHA-256。ACT-107 可复用 A 股有界原始观察及技术生态；"
        "完整时点全 A、交易资格、可知时点复权和港股通仍未准入。",
        "- GZ 逐源保留路径、半开行/字节界、文件身份和区间 SHA-256，供 ACT-107 独立复核 A 股有界来源候选。"
        "候选未启用、未批准。完整时点全 A、交易资格、可知时点复权及任何港股通准入继续阻断。")
    return md.encode()


def main():
    a_paths = [OUT / ("A_CANDIDATE_PRESERVED_" + STEM + ext) for ext in PINS]
    finals = [OUT / (STEM + ext) for ext in PINS]
    bodies = []
    for path, expected in zip(a_paths, PINS.values(), strict=True):
        require(S_ISREG(path.lstat().st_mode), f"A candidate is not a regular file: {path.name}")
        body = path.read_bytes()
        require(checksum(body) == expected, f"A candidate bytes changed: {path.name}")
        bodies.append(body)
    revised = (build_gz(json.loads(gzip.decompress(bodies[0]))), build_md(bodies[1]))
    require(len(revised[0]) <= 9_000_000 and len(revised[1]) <= 8_000, "closeout delivery caps exceeded")
    if all(path.exists() for path in finals):
        require(all(path.read_bytes() == body for path, body in zip(finals, revised, strict=True)),
                "final closeout differs from deterministic expected bytes")
    else:
        require(not any(path.exists() for path in finals), "partial final output already exists")
        for path, body in zip(finals, revised, strict=True):
            with path.open("xb") as stream:
                stream.write(body)
    for path, body in zip(finals, revised, strict=True):
        print(path.name, len(body), checksum(body))
    print("BLOCKED_G0_REPORTING_CHECK_PASS")


if __name__ == "__main__":
    main()
