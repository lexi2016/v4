"""Freeze, execute, and verify ACT106 from its isolated source worktree."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
import resource
import subprocess
import sys
import time

import numpy as np

from ecology import AMOUNT, BANDS, J, LANES, STATE, run_a
from sources import (BOARDS, END, GUARDS, HERE, NATIVE, OUT, PINS, RECORD_BYTES, RUN, START, STEM, STEP,
                     digest, emit, json_bytes, pinned, prepare, require, v1)


SCOPE = RUN / "ACT106_SCOPE_FREEZE.json"
FREEZE = OUT / "ACT106_SOURCE_AND_METHOD_LOCK.json"
OUTPUT = OUT / f"{STEM}.json.gz"
REPORT = OUT / f"{STEM}.md"
FILES = ("sources.py", "ecology.py", "run106.py", "METHOD_FREEZE.md")
HK_GAPS = ("historical HK Connect membership intervals/as-of versions", "cutoff-safe HK daily OHLCV",
           "historical suspensions", "point-in-time corporate actions/adjustment factors",
           "dated HKD/CNY conversion series and convention", "historical HK market/trading eligibility calendar")
A_GAPS = ("PIT listing/retirement completeness and eligibility", "historical ST flag",
          "authoritative suspension status", "PIT action knowledge-time/revision history",
          "authoritative historical daily price limits", "official trading calendar provenance")
LIMITS = {
    "MAIN": "通常 10%；主板风险警示通常 5%；首日/新股注册制前五个交易日及特殊情形有例外。",
    "GEM": "2020-08-24 改革前通常 10%，改革后通常 20%；新股/其他例外按当时规则。",
    "STAR": "通常 20%；上市后前五个交易日及特殊情形有例外。",
    "BJ": "通常 30%；上市首日及特殊情形有例外。",
    "HK_CONNECT": "无内地式固定日涨跌幅限制；适用港交所波动调节等机制。",
}
BASE = "3fd27fc2ed8c150593362cdb3cdd109f59c57feb"
BRANCH = "codex/act106-full-a-hkc-history-audit"


def now():
    return datetime.now(timezone.utc).isoformat()


def scope():
    contract = json.loads(SCOPE.read_bytes())
    require(contract["base"] == BASE and contract["branch"] == BRANCH
            and contract["pass_signal"] == "ACT106_REVIEW_PASS", "controller contract mismatch")
    pinned(OUT / "DISPATCH.txt", contract["dispatch"]["sha256"])
    return contract


def code():
    return {name: digest((HERE / name).read_bytes()) for name in FILES}


def run_provenance():
    git = lambda *args: subprocess.check_output(["git", "-C", str(HERE), *args], text=True).strip()
    require(git("branch", "--show-current") == BRANCH and git("rev-parse", "HEAD") == BASE,
            "unexpected research worktree baseline")
    return dict(base=BASE, branch=BRANCH, runtime=sys.executable, python=sys.version.split()[0],
                numpy=np.__version__, method_sha=code(), scope_sha=digest(SCOPE.read_bytes()))


def freeze(workers):
    contract = scope()
    v1_start = v1(contract)
    provenance = run_provenance()
    sources, dates, excluded = prepare(workers)
    payload = dict(task="ACT-106", created_utc=now(), guards=GUARDS, provenance=provenance,
                   v1_before=v1_start, native_root=str(NATIVE), artifact_root=str(STEP),
                   archive_artifact_sha256=PINS, calendar_a=dates, ranges_a=sources,
                   no_signed_legal_prefix=excluded, workers=workers, date_limits=[START, END],
                   hk_admission={"status": "MISSING", "inputs": [], "gaps": HK_GAPS})
    body = json_bytes(payload)
    emit(FREEZE, body)
    print("FREEZE", digest(body), "ranges", len(sources), "bytes", len(body), flush=True)


def rows_stats(records):
    known = [e for e in records if e["admitted_rows"]]
    rows = sum(e["admitted_rows"] for e in known)
    coverage = Counter()
    event_notes = Counter()
    for item in known:
        fields = item["counts"]
        coverage.update({key: value for key, value in fields.items() if isinstance(value, int)})
        event_notes.update(fields["effective_date_adjustment"])
    coverage_fields = {
        name: {"rows": coverage[name], "share": coverage[name] / rows if rows else None}
        for name in ("complete_ohlcv", "positive_volume", "positive_amount", "zero_volume_rows", "adjusted_ohlcv",
                     "raw_rank_eligible_rows", "adjusted_rank_eligible_rows")
    }
    return dict(status="PARTIAL" if known else "MISSING", symbols=len(known), stock_days=rows,
                first=min((e["first_admitted_date"] for e in known), default=None),
                last=max((e["last_signed_date"] for e in known), default=None),
                field_coverage=coverage_fields, suspension="UNKNOWN", historical_ST="UNKNOWN",
                delisting_and_membership="UNKNOWN", adjustment_source_event_count=coverage["source_effective_date_event_count"],
                technically_applied_actions=dict(event_notes), symbols_without_any_bound_action_record=sum(
                    e["counts"].get("source_effective_date_event_count", 0) == 0 for e in known),
                point_in_time_adjustment="UNKNOWN", amount_currency="CNY")


def report(data):
    def ratio(value):
        return "—" if value is None else f"{100 * value:.2f}%"

    body = [
        "# ACT-106 全 A／港股通历史底座与黄白线生态",
        "",
        "观察窗为 2019-01-02 至 2023-12-29。北交从 2021-11-15 起，科创从 2019-07-22 起。研究零拟合、零策略回测。",
        "",
        "| 板块 | 状态 | 标的 | 股日 | 日期 | OHLCV | 技术调整价 | 正成交额 | 停牌／历史ST |",
        "|---|---|---:|---:|---|---:|---:|---:|---|",
    ]
    labels = {"MAIN": "沪深主板", "GEM": "创业板 300/301", "STAR": "科创板 688/689",
              "BJ": "北交所", "A_BOARD_UNRESOLVED": "深市 30* 归属待核", "HK_CONNECT": "港股通"}
    for board in (*BOARDS, "HK_CONNECT"):
        x = data["inventory"][board]
        f = x.get("field_coverage") or {}
        show = lambda field: ratio(f.get(field, {}).get("share"))
        first, last = x.get("first"), x.get("last")
        span = f"{first}–{last}" if first is not None else "—"
        values = ["—" if x.get(field) is None else str(x[field]) for field in ("symbols", "stock_days")]
        body.append(f"| {labels[board]} | {x['status']} | {' | '.join(values)} | {span} | "
                    f"{show('complete_ohlcv')} | {show('adjusted_ohlcv')} | {show('positive_amount')} | UNKNOWN |")
    body += ["", "ST 没有参与过滤。历史 ST/非 ST、退市时点和完整性均未知，Top200 另列 ST 身份未知，"
             "不能把它计为独立板块或把未知填成零。北交 920 代码为本地回溯标识，历史代码映射和成分身份待核。"
             "科创含 689 CDR。A 股仅代表现存源可观测行，停牌缺行及样本留存偏差无法定量。", "",
             "涨跌幅制度基线：" + " ".join(LIMITS.values()), "",
             "### A 股黄白线与 MA60 温度", "",
             "主表采用生效日 GBBQ 前向技术调整。GZ 同载原价结果。生态按当日温度；Top200 以当日相邻交易日收盘涨幅排序，"
             "温度和 W/Y 对齐到上一市场交易日。按全样本及 W/Y 已知分别列分母。D−1 缺样保持 UNKNOWN。", "",
             "| 窗口 | 温度 | 生态天 | 股日（已知） | W≥Y / W<Y / 未知 | W<Y占全部/已知 | Top天 | Top股日（已知） | Top W<Y占全部/已知 |",
             "|---|---|---:|---:|---|---|---:|---:|---|"]
    temp_names = dict(zip(BANDS, ("极寒", "低温黄金", "中温", "高温", "UNKNOWN"), strict=True))
    summary = data["ecology"]["A"]["effective_date_adjusted"]["by_window_and_temperature"]
    for window, buckets in summary.items():
        for bucket, item in buckets.items():
            x, t = item["pooled"], item["top"]
            tx = t["state"]
            counts = "/".join(str(x["counts"][s]) for s in ("W_GE_Y", "W_LT_Y", "UNKNOWN"))
            body.append(f"| {window} | {temp_names[bucket]} | {item['sessions']} | "
                        f"{x['all_denominator']:,} ({x['known_denominator']:,}) | {counts} | "
                        f"{ratio(x['bear_over_all'])}/{ratio(x['bear_over_known'])} | {t['sessions']} | "
                        f"{tx['all_denominator']:,} ({tx['known_denominator']:,}) | "
                        f"{ratio(tx['bear_over_all'])}/{ratio(tx['bear_over_known'])} |")
    body += ["", "温度以当期有效 MA60 的股票中收盘高于 MA60 的比例计算，边界为 20%、34.91%、55.46%。"
             "20日成交额 × J 密度及每日细分见 GZ，含双维 UNKNOWN。"
             "起点以前的行情数值没有读取，因此早段指标含样本预热缺口。", "",
             "### 缺口与 ACT-107 白名单", "",
             "- A 股需补齐时点成分、退市/ST/停牌，复权事件只验证生效日，缺少当时可知时间与修订历史。"
             "观察交易日与北交开市后的日期交集一致，缺官方时点日历证明。",
             "- 港股通缺乏同时满足日期截断及可追溯身份的本地底座。OHLCV、成分、因子、停牌及 HKD/CNY 未认证。"
             "Top50、黄白线、温度留空。", ""]
    io = data["physical_read"]
    body += [f"- 固定代次签名索引含 {io['indexed_containers']:,} 个容器、{io['indexed_container_rows']:,} 条物理记录。"
             f"实际读取 {io['numeric_containers']:,} 个区间，{io['admitted_rows']:,} 条、{io['numeric_bytes']:,} B。"
             f"边界定位仅执行 {io['date_only_probes']:,} 次四字节日期键读取，取自签名合法前缀；"
             "2024+ 数值使用 0 行，ACT-086 V1 三哈希前后一致。",
             "- GZ 内逐源保存路径、半开行/字节界、文件身份及区间 SHA-256。ACT-107 可复用 A 股有界原始观察及技术生态；"
             "完整时点全 A、交易资格、可知时点复权和港股通仍未准入。"]
    return ("\n".join(body) + "\n").encode()


def execute(freeze_sha):
    tick = time.monotonic()
    lock = json.loads(pinned(FREEZE, freeze_sha))
    contract = scope()
    require(lock["provenance"] == run_provenance() and lock["guards"] == GUARDS
            and lock["archive_artifact_sha256"] == PINS and lock["native_root"] == str(NATIVE),
            "execution differs from frozen method/sources")
    require(v1(contract) == lock["v1_before"], "sealed V1 drift before numeric reads")
    records, a_ecology = run_a(lock["ranges_a"], lock["calendar_a"], lock["workers"])
    after = v1(contract)
    require(after == lock["v1_before"], "sealed V1 drift after numeric reads")
    numeric = [row for row in records if row["admitted_rows"]]
    ignored = lock["no_signed_legal_prefix"]
    numeric_rows = sum(row["admitted_rows"] for row in records)
    physical = dict(indexed_containers=len(records) + len(ignored), numeric_containers=len(numeric),
                    indexed_container_rows=sum(row["full_container_rows"] for row in records + ignored),
                    bounded_signed_prefix_rows=sum(row["end_row_exclusive"] for row in records),
                    pre_window_rows_excluded=sum(row["start_row_inclusive"] for row in records),
                    admitted_rows=numeric_rows, numeric_bytes=numeric_rows * RECORD_BYTES,
                    date_only_probes=sum(row["date_probes"] for row in records),
                    post_cutoff_date_only_probes=0, post_cutoff_price_rows_read=0,
                    post_cutoff_price_rows_used=0, today_material_reads=0)
    physical["beyond_signed_prefix_rows_never_read"] = (
        physical["indexed_container_rows"] - physical["bounded_signed_prefix_rows"])
    inventory = {board: rows_stats([r for r in records if r["board"] == board]) for board in BOARDS}
    inventory["HK_CONNECT"] = dict(status="MISSING", symbols=None, stock_days=None, first=None, last=None,
                                   field_coverage=None, gaps=HK_GAPS)
    for board, item in inventory.items():
        item["price_limit_basis"] = LIMITS.get(board, "UNKNOWN")
    data = dict(task="ACT-106", produced_utc=now(), guards=GUARDS, scope=lock["provenance"],
                completion="WRITER_EVIDENCE_READY", pass_signal_required=contract["pass_signal"],
                source_freeze_sha256=freeze_sha, resource_use=dict(elapsed_seconds=round(time.monotonic()-tick, 3),
                           parent_peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                           max_child_peak_rss_bytes=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                           configured_workers=lock["workers"]),
                v1=dict(before=lock["v1_before"], after=after), physical_read=physical, inventory=inventory,
                a_gaps=A_GAPS, a_st=dict(filter_applied=False, known_st=None, known_non_st=None,
                                       unclassified_obs=numeric_rows),
                calendar=dict(A=lock["calendar_a"], source="signed ACT078 observed SSE/SZSE; BJ parity post-open",
                              official_PIT="CANNOT_CONFIRM", HK_CONNECT=None),
                ecology=dict(A=a_ecology, HK_CONNECT=dict(status="MISSING", top50=None,
                                                          by_window_and_temperature=None, gaps=HK_GAPS),
                             axes=dict(w_y=STATE, j=J, amount_20_cny=AMOUNT,
                                       breadth_bands=BANDS, cut_thresholds=[.20, .3491, .5546])),
                act107_allowlist=dict(status="PARTIAL", price_native_root=str(NATIVE), proof_root=str(STEP),
                    evidence_sha256=PINS, record_bytes=RECORD_BYTES,
                    allow=["descriptive_A_raw_OHLCV_and_native_CNY_amount",
                           "descriptive_A_effective_date_GBBQ_diagnostic"],
                    blocked=["complete_A_PIT_universe", "complete_BJ_PIT_identifiers", "official_suspension_ST_delist",
                             "point_in_time_announcement_adjustment", "HK_CONNECT_any_derived_use"],
                    date_bounds_inclusive=[START, END], price_sources=numeric,
                    explicitly_unadmitted_no_signed_history=ignored,
                    explicitly_unadmitted_before_board_window=[r["code"] for r in records if not r["admitted_rows"]],
                    hkc_sources=[]))
    validate(data)
    raw = gzip.compress(json_bytes(data), compresslevel=6, mtime=0)
    md = report(data)
    require(len(raw) <= 9_000_000 and len(md) <= 8_000, f"deliverables exceed cap: {len(raw)}, {len(md)}")
    emit(OUTPUT, raw)
    emit(REPORT, md)
    for path, payload in ((OUTPUT, raw), (REPORT, md)):
        print(path.name, len(payload), digest(payload), flush=True)
    print("EXECUTED", physical, "elapsed", time.monotonic()-tick, flush=True)


def validate(data):
    io = data["physical_read"]
    require(io["admitted_rows"] == sum(data["inventory"][board]["stock_days"] for board in BOARDS)
            and io["admitted_rows"] + io["pre_window_rows_excluded"] == io["bounded_signed_prefix_rows"]
            and io["post_cutoff_price_rows_read"] == io["post_cutoff_price_rows_used"] == 0,
            "physical and inventory denominators differ")
    allow = data["act107_allowlist"]["price_sources"]
    require(sum(s["admitted_rows"] for s in allow) == io["admitted_rows"]
            and all(s["admitted_rows"] == s["end_row_exclusive"] - s["start_row_inclusive"] > 0
                    and START <= s["first_admitted_date"] <= s["last_signed_date"] <= END
                    and len(s["subrange_sha256"]) == 64 for s in allow), "whitelist bounds differ")
    days = data["calendar"]["A"]
    require(len(days) == 1214 and data["inventory"]["HK_CONNECT"]["symbols"] is None
            and data["ecology"]["HK_CONNECT"]["top50"] is None, "missing/calendar representation drift")
    for name in LANES:
        daily = data["ecology"]["A"][name]["by_session"]
        require([d["date"] for d in daily] == days
                and sum(d["ecosystem"]["all_denominator"] for d in daily) == io["admitted_rows"],
                f"lost daily denominators: {name}")
        for i, d in enumerate(daily):
            top = d["top"]
            require(top["previous_session"] == (days[i-1] if i else None)
                    and top["previous_temperature"] == (daily[i-1]["market_temperature"] if i else "UNKNOWN")
                    and top["selected"] == min(200, top["eligible"])
                    and top["selected"] == top["state"]["all_denominator"] == top["st_overlay"]["unknown"]
                    and top["selected"] == sum(item["count"] for item in top["boards"].values())
                    and sum(map(sum, d["bearish_liquidity_and_j"])) == d["ecosystem"]["counts"]["W_LT_Y"]
                    and d["breadth"]["known"] + d["breadth"]["missing"] == d["ecosystem"]["all_denominator"],
                    f"daily population or timing mismatch: {name} {days[i]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    prep = modes.add_parser("freeze")
    prep.add_argument("--workers", type=int, required=True)
    run = modes.add_parser("execute")
    run.add_argument("--freeze-sha256", required=True)
    modes.add_parser("verify")
    args = parser.parse_args()
    if args.command == "freeze":
        require(1 <= args.workers <= 14 and not FREEZE.exists(), "invalid workers or prior lock exists")
        freeze(args.workers)
    elif args.command == "execute":
        require(not OUTPUT.exists() and not REPORT.exists(), "output already exists")
        execute(args.freeze_sha256)
    else:
        blobs = [p.read_bytes() for p in (OUTPUT, REPORT)]
        data = json.loads(gzip.decompress(blobs[0]))
        require(len(blobs[0]) <= 9_000_000 and len(blobs[1]) <= 8_000
                and data["v1"]["before"] == data["v1"]["after"] == scope()["v1_sha256_before"],
                "delivery size or V1 anchor mismatch")
        validate(data)
        for path, blob in zip((OUTPUT, REPORT), blobs, strict=True):
            print(path.name, len(blob), digest(blob))
        print("ARTIFACT_INVARIANTS_PASS")


if __name__ == "__main__":
    main()
