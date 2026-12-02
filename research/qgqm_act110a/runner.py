"""Run the ACT-110A-R1 microscope on the signed local ten-stock HFQ projection."""
import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np

from research.qgqm_act105.engine import TRADE, Tape
from research.qgqm_act105.local_daily import ARCHIVE_SHA, packed_day_index, raw_day_records, read_local_tape, rehab_prefix
from research.qgqm_act105.runner import ZERO
from research.qgqm_act105.source import FIRST, INPUTS, LAST
from research.qgqm_act107a.runner import AUTHORITY, CONFIG, FROZEN_LOCAL, REHAB_ROOT
from research.qgqm_act108.runner import CALENDAR, calendar, digest, quote, require, sandbox_denied, write

from . import traits as t

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
CACHE = ROOT / "temp_cache"
DELIVERABLES = ROOT / "deliverables"
SOP = CONTROLLER / "SOP.json"
PROFILE = CACHE / "approved.sb"
SOP_ID = "11DP-GQCRP5BNOTRKLhbDXAbxYbaAC7As-hDfATGuOD0"
SOP_REVISION = "AHj4eMSbdiUElkO6Ele9Me7sMgRKh7Z8awPfEqRVxxysiaYsEDE6q4CbOjGEVZZjzy7y-8-9sy1UHekL-accEQnTddrYHrJXeWJvNTIPftM"
SAMPLE_ROLE = "EXPOSED_MICROSCOPE_DIAGNOSTIC_ONLY"
PREFIX = "ACT110A_R1_KB10_YAOGU_DNA_"
OUTPUTS = {
    "summary": DELIVERABLES / (PREFIX + "SUMMARY_20261202.json"),
    "report": DELIVERABLES / (PREFIX + "REPORT_20261202.md"),
}
EVIDENCE = tuple(CONTROLLER / f"writer_{kind}.json" for kind in ("fixtures", "daily_authority", "artifacts"))
GOVERNANCE = {**ZERO, "S_FIT": 0, "B_FIT": 0, "2024+_decoded": "0B", "minute_read": 0,
              "ACT086_V1_accessed": False, "ACT086_V1_unchanged": True, "ventoy_mounted": False}


def source_pins():
    for path, expected in FROZEN_LOCAL.items():
        require(digest(path) == expected, f"frozen local metadata SHA mismatch {path.name}")
    return {p.name: sha for p, sha in FROZEN_LOCAL.items()}


def selected_assets():
    authority = json.loads(AUTHORITY.read_bytes())
    package = authority["approved_package"]
    archive = Path(package["path"])
    require(archive.resolve() == archive and package["sha256"] == ARCHIVE_SHA, "archive binding drift")
    config = json.loads(CONFIG.read_bytes())
    checkpoint = json.loads((REHAB_ROOT / "checkpoint.json").read_bytes())["symbols"]
    native = tuple(Path(source["path"]) for record in config["stocks"] if record["code"] in t.STOCKS
                   for source in record["sources"] if source["name"] == "native")
    factors = tuple(Path(checkpoint[code]["response"]["path"]) for code in t.STOCKS
                    if checkpoint.get(code, {}).get("status") in {"OK", "EMPTY"})
    for paths, parent in ((native, CONFIG.parent / "raw"), (factors, REHAB_ROOT / "responses")):
        require(all(path.parent == parent and path.resolve() == path for path in paths), "signed asset path drift")
    return archive, native, factors


def sandbox_profile():
    source_pins()
    archive, native, factors = selected_assets()
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    read_dirs = (MODULE, *(SOURCE / f"research/{package}" for package in
                          ("qgqm_act105", "qgqm_act107a", "qgqm_act108")), runtime, DELIVERABLES)
    read_files = (SOURCE, SOURCE / "research", SOP, CALENDAR, PROFILE, archive, *FROZEN_LOCAL,
                  *native, *factors, *EVIDENCE)
    allow_refs = " ".join(f"(literal {quote(p)})" for p in read_files)
    allow_dirs = " ".join(f"(subpath {quote(p)})" for p in read_dirs)
    evidence = " ".join(f"(literal {quote(p)})" for p in EVIDENCE)
    return "\n".join((
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp"))',
        f"(allow file-read-data {allow_dirs} {allow_refs})",
        f"(allow file-write* (subpath {quote(DELIVERABLES)}) {evidence})",
    ))


def synthetic_tape(days, single_code, closing, opening, high, low, volume):
    tape = Tape.empty(days, (single_code,), (None,))
    for field, values in ((tape.opening, opening), (tape.high, high), (tape.low, low),
                          (tape.close, closing), (tape.volume, volume)):
        field[:, 0] = values
    tape.state[:, 0] = TRADE
    return tape


def fixtures():
    packed = packed_day_index((FIRST, LAST))
    counts = dict(predecode_noncalendar_records_skipped=0, daily_numeric_records_decoded=0,
                  rehab_later_rows_skipped_before_value_decode=0)
    admissible = next(iter(packed)) + bytes(28)
    future = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    market = raw_day_records(admissible + future, packed, counts)
    later = b'{"code":"SZ.002242","events":[{"ex_div_date":"2024-01-02"}]}'
    factors = rehab_prefix(later, "002242.SZ", 1, counts)
    checks = {
        "network_denied": sandbox_denied("network-outbound"),
        "nonmarket_read_denied": sandbox_denied("file-read-data", SOURCE / "AGENTS.md"),
        "foreign_run_read_denied": sandbox_denied("file-read-data", ROOT.parent / "outside_ACT110A"),
        "volume_read_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "daily_authority_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "source_module_write_denied": sandbox_denied("file-write-data", MODULE),
        "scope_market_dirs_denied": all(sandbox_denied("file-read-data", path / "outside_members.day")
                                        for path in (CONFIG.parent / "raw", REHAB_ROOT / "responses")),
    }
    require(all(checks.values()), "sandbox permission fixture")
    require(set(market) == {0} and not factors and counts == {
        "predecode_noncalendar_records_skipped": 1, "daily_numeric_records_decoded": 1,
        "rehab_later_rows_skipped_before_value_decode": 1,
    }, "before-decode date fence fixture")

    days = [str(date(2019, 1, 2) + timedelta(days=i)) for i in range(31)]
    c = np.full(31, 100.)
    o, v = c.copy(), c.copy()
    c[[20, 21, 26]] = [104, 98, 105]
    o[[20, 21, 26]] = [102, 102, 102]
    v[[20, 26]] = [150, 200]
    prices = synthetic_tape(days, "002242.SZ", c, o, np.maximum(c, o), np.minimum(c, o), v)
    row = t.summarize(prices, 0)["periods"]["2019"]
    stats, events = row["traits"], row["events"]
    require(row["previous_close_unavailable"] == 1 and stats["u_mean"]["n"] == 3
            and stats["u_mean"]["value"] == 0, "flat candle or previous close scope fixture")
    require(events["n_surge"] == 2 and events["surge_T5_unavailable"] == events["surge_T10_incomplete"] == 1
            and stats["surge_next_open_mean"]["n"] == 2 and stats["surge_t5_positive_rate"]["value"] == 0
            and np.isclose(stats["surge_t5_mean"]["value"], 100 / 104 - 1)
            and np.isclose(stats["surge_t10_drawdown_median"]["value"], 98 / 104 - 1)
            and events["reclaim_downcross_candidates"] == 2 and events["reclaim_followup_incomplete"] == 1
            and stats["reclaim_ma20_5d_rate"]["n"] == 1 and stats["reclaim_ma20_5d_rate"]["value"] == 1,
            "lagged volume or forward maturity fixture")
    require(np.flatnonzero(t.dedup([True] * 11)).tolist() == [0, 5, 10], "five-day dedup endpoint fixture")
    require(t.at_least(101.5, 100., 1.015) and t.at_most(98.5, 100., .985), "inclusive gap threshold fixture")
    regime = synthetic_tape(["2020-08-20", "2020-08-21", "2020-08-24", "2020-08-25"], "300689.SZ",
                            [100] * 4, [100] * 4, [109, 107, 109, 112], [99] * 4, [1] * 4)
    r = t.summarize(regime, 0)["periods"]["2020"]
    require(r["events"]["n_attack"] == 2 and r["attack_regime_20pct_observations"] == 2,
            "inclusive regime date thresholds fixture")
    rho, _ = t.spearman([1, 1, 3], [2, 2, 4])
    require(rho == 1.0 and t.spearman([3, 3], [2, 4]) == (None, "CONSTANT_RANKS")
            and t.spearman([2], [4]) == (None, "INSUFFICIENT_PAIRS")
            and t.year_status("2020", t.LISTINGS["001219.SZ"], 0) == "NOT_LISTED"
            and t.year_status("2021", t.LISTINGS["001219.SZ"], 0) == "UNKNOWN", "annual stability fixture")
    return {
        "date_fence": {"status": "PASS", "rejected_future_payloads": 2, "counts": counts, "sandbox": checks},
        "metrics": {"status": "PASS", "fixtures": ["flat wick exclusion", "prior close", "20-day lag",
                     "5-day dedup", "T+5/T+10 maturity", "5-day MA20 reclaim", "gap/attack inclusive boundaries"]},
        "cross_year": {"status": "PASS", "fixtures": ["official listing boundaries", "midranks",
                                                     "constant ranks", "insufficient pairs"]},
    }


def fpercent(value, places=1):
    return "—" if value is None else f"{value:.{places}%}"


def report(summary):
    results = summary["profiles"]
    stable = summary["stability"]
    lines = [
        "# 10 只妖股操盘性格体检表",
        "",
        "ACT-110A-R1 · EXPOSED_MICROSCOPE_DIAGNOSTIC_ONLY · 2019–2023 · FIT=0/291",
        "",
        "表中是已曝光案例的可信日线描述。价量形态只能支持对当日表现及后续价格的描述，"
        "操盘主体和意图缺乏日线证据。",
        "",
        "| 股票 | 可信日 | 上影均值 / 长上影 | 日内均值 / 高开低走 | 放量次数 / T+5均值 | 强攻次数 / 低上影 | 后10日回撤 / MA20收复 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for code, data in results.items():
        full = data["periods"]["FULL"]
        events = full["events"]

        def pair(first, second, a=1, b=1):
            measures = full["traits"]
            return f"{fpercent(measures[first]['value'], a)} / {fpercent(measures[second]['value'], b)}"

        measures = full["traits"]
        lines.append(f"| {code[:6]} {data['name']} | {full['observed_trusted_sessions']} | "
                     f"{pair('u_mean', 'long_upper_wick_rate')} | {pair('intraday_mean', 'gap_up_fade_rate', 2)} | "
                     f"{events['n_surge']} / {fpercent(measures['surge_t5_mean']['value'], 2)} | "
                     f"{events['n_attack']} / {fpercent(measures['attack_strong_close_rate']['value'])} | "
                     f"{pair('surge_t10_drawdown_median', 'reclaim_ma20_5d_rate')} |")
    lines += [
        "",
        "青岛食品 2021 年 10 月 21 日上市，2019 和 2020 年标为 NOT_LISTED。"
        f" [深交所上市公告]({summary['official_sources']['listing']})",
        "",
        "**跨年稳定性排名**。下表每格为 Spearman ρ / 有效股票数，平均值对可计算年度对等权。"
        "排名由同一批少量已曝光股票得到，供显微镜阶段定型。",
        "",
        "| 指标 | 19→20 | 20→21 | 21→22 | 22→23 | 平均ρ | 正向年数 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for key in (*stable["ranked"], *stable["unranked"]):
        metric = stable["metrics"][key]
        cells = [("—" if row["rho"] is None else f"{row['rho']:+.2f}") + f" / {row['both_eligible_n']}"
                 for row in (metric["pairs"][f"{y}→{int(y)+1}"] for y in t.YEARS[:-1])]
        mean = "—" if metric["mean_rho"] is None else f"{metric['mean_rho']:+.3f}"
        lines.append(f"| {metric['label']} | {' | '.join(cells)} | {mean} | "
                     f"{metric['positive_year_pairs']} / {metric['valid_year_pairs']} |")
    lines += [
        "",
        "2018 年仅预热均量和 MA20。事件按触发年入账，未来观察限于 2023 年 12 月 29 日及以前，"
        "收复率采用同次放量异动后前十个观察日内首个向下穿越 MA20 的事件，要求其后五个观察日完整。",
        "",
        "强攻阈值采用板块/日期代理。300689 和 300528 在 2020 年 8 月 24 日起用 20% 制度代理。"
        "历史 ST、首发特殊价格限制以及无可信日线期间的停牌状态缺证。"
        f" [深交所创业板交易制度说明]({summary['official_sources']['chinext']})",
        "",
        "完整年度值、缺证及右删失分母见同批 JSON。仅研究，2024+ 解码 0B，分钟线读取 0，"
        "PFT V4 接触 0，orders_sent=false。",
        "",
    ]
    return "\n".join(lines)


def run():
    start = monotonic()
    pins = source_pins()
    doc = json.loads(SOP.read_bytes())
    require((doc["documentId"], doc["revisionId"]) == (SOP_ID, SOP_REVISION)
            and all(code in doc["text"] for code in t.STOCKS), "wrong ACT-110A-R1 frozen contract")
    qa = fixtures()
    write(EVIDENCE[0], qa)
    print("FIXTURES=3/3 PASS", flush=True)
    dates = calendar()
    books = tuple(t.STOCKS)
    audit = {}
    tape = read_local_tape(dates, books, (None,) * 10, AUTHORITY, CONFIG, (REHAB_ROOT,), audit,
                           lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    require(len(books) == len(set(books)) == audit["archive_primary_members"] == 10
            and tape.ids == books and tape.dates == dates, "scope projection mismatch")
    bounds = audit["market_source_boundary"]
    require((bounds["first"], bounds["last"], bounds["later_decoded_bytes"]) == (FIRST, LAST, 0)
            and audit["coverage"]["symbols_hfq_eligible"] == 10, "daily authority scope or coverage")
    write(EVIDENCE[1], audit)
    profiles = {code: t.summarize(tape, column) for column, code in enumerate(books)}
    covered = sum(r["periods"]["FULL"]["status"] == "VALID" for r in profiles.values())
    require(covered == 10 and all(profiles["001219.SZ"]["periods"][year]["status"] == "NOT_LISTED"
                                 for year in ("2019", "2020")), "missing expected stock or IPO coverage")
    intervals = t.stability(profiles)
    require(len(intervals["top3"]) == 3, "insufficient stability support")
    require(PROFILE.is_file(), "approved sandbox profile missing")
    summary = {
        "task": "ACT-110A-R1", "status": "SUCCESS", "sample_role": SAMPLE_ROLE, "stocks_covered": covered,
        "stock_count_frozen": len(books), "calendar_span": [FIRST, LAST], "primary_span": [t.MAIN, LAST],
        "governance": GOVERNANCE, "conventions": t.CONVENTIONS, "profiles": profiles, "stability": intervals,
        "official_sources": doc["official_policy_and_listing_sources"], "fixtures": qa,
        "provenance": {"SOP": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)},
                       "source_pins": pins, "calendar": {"file_id": INPUTS["master.json"][0],
                                                       "sha256": INPUTS["master.json"][2], "sessions": len(dates)},
                       "daily_authority": audit,
                       "cutoff_evidence": "Archived opaque containers can hold other market records. Only the 10 requested daily members are opened and only admitted dates are decoded. HFQ factor headers are gated before factor value decode."},
        "limitations": ["Retrospective 10-stock exposed microscope, no OOS or return-validation claim",
                        "No official absence or halt reason for missing trusted exchange sessions",
                        "Board/date regime proxy lacks PIT ST and IPO exception labels"],
        "local_cleanup": {
            "status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
            "disposable_dir": "temp_cache", "disposable_names": [PROFILE.name],
            "pre_upload_inventory": {PROFILE.name: {"bytes": PROFILE.stat().st_size, "sha256": digest(PROFILE)}},
        },
        "wall_seconds": monotonic() - start,
        "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    write(OUTPUTS["summary"], summary)
    with OUTPUTS["report"].open("x", encoding="utf-8") as handle:
        handle.write(report(summary))
    reloaded = json.loads(OUTPUTS["summary"].read_bytes())
    require(reloaded == summary and set(OUTPUTS["report"].read_text(encoding="utf-8").splitlines()) >=
            {"# 10 只妖股操盘性格体检表"}, "artifact local readback")
    manifest = {p.name: {"bytes": p.stat().st_size, "sha256": digest(p)} for p in OUTPUTS.values()}
    write(EVIDENCE[2], manifest)
    print(json.dumps({"stocks_covered": covered, "top3": intervals["top3"], "runner_seconds": summary["wall_seconds"],
                      "tests": "3/3 PASS", "files": manifest}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT110A_R1_KB10_YAOGU_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "run root or bytecode write scope")
    if args.profile:
        print(sandbox_profile())
    else:
        run()


if __name__ == "__main__":
    main()
