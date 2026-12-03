"""Execute the frozen ACT-111 research test in the scoped macOS sandbox."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np

from research.qgqm_act105.engine import TRADE, Tape
from research.qgqm_act105.local_daily import packed_day_index, raw_day_records, rehab_prefix
from research.qgqm_act105.source import FIRST, INPUTS, LAST, require
from research.qgqm_act107a.engine import DERANGEMENTS, SEED, long_profile, market_regimes
from research.qgqm_act107a.evaluate import RESAMPLES
from research.qgqm_act110b.engine import EVENTS, deranged
from research.qgqm_act110b.evaluation import STRATA, rng
from research.qgqm_act110b.runner import (
    AUTHORITY, CALENDAR, CONFIG, FROZEN_LOCAL, GOVERNANCE, POOL, READ_DIRS, REHAB_ROOT,
    DailyAssetFence, approved_assets, calendar, digest, quote, roster, sandbox_denied, source_pins, write,
)

from .engine import FEATURES, entry_masks, orthogonal, plan_triggers, prepare, read_with_opening_view, regime_masks, regimes_at
from .evaluation import HORIZONS, decision, empirical_forecasts, evaluate_identity, event_windows, moments, pooled_eb

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
DELIVERABLES = ROOT / "deliverables"
PROFILE = ROOT / "temp_cache/approved.sb"
SOP = CONTROLLER / "SOP.json"
METHODS = CONTROLLER / "writer_frozen_methods.json"
SOP_ID = "1duSvl9zvLXPShjsrAhp2Ed6qSOarlkv-w1yS4LgjPU4"
SOP_REVISION = "AHj4eMSWdFeIXm2p1D0mcyMBBbASZKib9FUuH1QZG5PMQrUSAl7FCYMMJRFlDtyfKV2BVJd94jAou5YRSKSNqU6mQfnc_4PyFYRlU7DjC1w"
METHOD_SHA = "945846f60031b2294bc83f1330a002cc205c7e7f29891235b86e5f00ac667b8a"
EVIDENCE = tuple(CONTROLLER / f"writer_{kind}.json" for kind in ("fixtures", "daily_authority", "artifacts"))
OUTPUTS = {kind: DELIVERABLES / f"ACT111_QGQM_D2A_CONFOUNDER_PROOF_{kind.upper()}_20261202.{suffix}"
           for kind, suffix in (("summary", "json"), ("report", "md"))}


def profile_text():
    source_pins()
    ids, _ = roster()
    archive, _, _ = approved_assets(frozenset(ids))
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    dependencies = [SOURCE / f"research/qgqm_act{name}" for name in ("105", "107a", "110b")]
    dirs = (MODULE, *dependencies, runtime, DELIVERABLES, PROFILE.parent, *READ_DIRS)
    files = (SOURCE, SOURCE / "research", SOP, METHODS, POOL, CALENDAR, archive, *FROZEN_LOCAL, *EVIDENCE)
    allow_dirs = " ".join(f"(subpath {quote(p)})" for p in dirs)
    allow_files = " ".join(f"(literal {quote(p)})" for p in dict.fromkeys(files))
    writes = " ".join(f"(literal {quote(p)})" for p in EVIDENCE)
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp"))',
        f"(allow file-read-data {allow_dirs} {allow_files})",
        f"(allow file-write* (subpath {quote(DELIVERABLES)}) {writes})",
    ))


def fixture_clock():
    dates = tuple(["2019-12-30", "2019-12-31", "2020-01-02", "2020-01-03"])
    ids = ("000001.SZ", "300001.SZ", "688001.SH")
    tape = Tape.empty(dates, ids, (None,) * len(ids))
    tape.opening[:] = 100
    tape.close[:] = 100
    tape.high[:] = 140
    tape.low[:] = 90
    tape.state[:] = TRADE
    independent_open = tape.opening.copy()
    independent_open[2] = [101.5, 109.5, 119.5]
    before = prepare(tape, independent_open)
    tape.close[2], tape.high[2], tape.low[2], tape.volume[2] = np.nan, np.nan, -999, np.nan
    after = prepare(tape, independent_open)
    for flag in ("filled", "at_limit", "missing_open"):
        require(np.array_equal(getattr(before, flag)[:3], getattr(after, flag)[:3]), "T2 entry sees candle outcome")
    require(all(np.array_equal(before.plans[key][:3], after.plans[key][:3]) for key in EVENTS)
            and before.filled[2].tolist() == [True, False, False]
            and before.at_limit[2].tolist() == [False, True, True], "T2 strict gap/limit opening cardinality")
    group = regime_masks(ids)
    for day in ("2020-08-21", "2020-08-24"):
        require(np.array_equal(regimes_at(group, day), market_regimes(ids, day)), "T2 regime drift versus ACT110B")
    gap = np.zeros((23, 1), dtype=bool)
    surge = np.zeros_like(gap)
    gap[[0, 5, 11, 22]] = True
    surge[[0, 10, 12, 22]] = True
    plans = plan_triggers(gap, surge, 0)
    require(np.flatnonzero(plans["E_GAP"]).tolist() == [0, 11, 22]
            and np.flatnonzero(plans["E_SURGE"]).tolist() == [0, 22], "T2 stock-wide cooldown or dual-label assignment")
    filled, missing, _ = entry_masks(np.array([np.nan]), np.array([100.]), np.array([.095]))
    require(missing[0] and not filled[0], "T2 preidentified missing open handling")


def fixtures(pool, pins, fence):
    values = np.full((300, 3), np.nan)
    values[1:169, 0] = .1
    for block in range(11):
        values[1 + block * 21:16 + block * 21, 1] = .2
    values[1:148, 2] = .3
    values[253:] = 999
    raw, _, support = long_profile(values, 272)
    require(np.isclose(raw[0], .1) and np.isnan(raw[1:]).all() and support.tolist() == [168, 165, 147],
            "T1 [d-271,d-20], 15/8/168 frozen D2A support")
    x = np.linspace(-.4, 2, 21)
    component = .015 * np.sin(np.arange(len(x)))
    signal, correlation, nonconstant = orthogonal(3 + 0.123 * x + component, x)
    expected = np.column_stack((np.ones(len(x)), x))
    brute = 3 + 0.123 * x + component
    brute -= expected @ np.linalg.lstsq(expected, brute, rcond=None)[0]
    require(nonconstant and correlation < 1e-10 and abs(signal.mean()) < 1e-12
            and np.allclose(signal, brute, atol=1e-12), "T1 exact OLS intercept and slope residual")
    fixture_clock()
    identity = np.arange(21)
    permits = deranged(len(identity), rng())
    require(permits.shape == (199, len(identity)) and (permits != identity).all()
            and (np.sort(permits, axis=1) == identity).all()
            and np.array_equal(permits, deranged(len(identity), rng())), "T2 exact replayable derangements")
    baseline = np.linspace(.25, .75, len(x))
    fixed, mode = pooled_eb([])
    early = [moments(x, .3 * x)]
    weight, _ = pooled_eb(early)
    later = early + [moments(x, -34 * x)]
    require(mode == "FIRST_QUARTER_FROZEN" and fixed == .10 and np.isclose(weight, .3)
            and pooled_eb(later)[0] == .02 and pooled_eb(early)[0] == weight,
            "T2 future EB evidence cannot change earlier weights or clip")
    _, predicted = empirical_forecasts(baseline, x, x[permits], weight)
    require(np.allclose(predicted - weight * x[permits], baseline)
            and not np.allclose(predicted - weight * x[permits], baseline[permits]), "T2 recipient LOO prior moved")
    keys = packed_day_index((FIRST, LAST))
    counts = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
              "rehab_later_rows_skipped_before_value_decode": 0}
    present = next(iter(keys)) + bytes(28)
    future = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    rows = raw_day_records(present + future, keys, counts)
    future_factors = b'{"code":"SZ.002242","events":[{"ex_div_date":"2024-01-02"}]}'
    factor = rehab_prefix(future_factors, "002242.SZ", 1, counts)
    probes = {
        "network_denied": sandbox_denied("network-outbound"),
        "worktree_nonmarket_read_denied": sandbox_denied("file-read-data", SOURCE / "AGENTS.md"),
        "outside_run_read_denied": sandbox_denied("file-read-data", ROOT.parent / "outside_ACT111"),
        "volumes_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "daily_authority_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "source_module_write_denied": sandbox_denied("file-write-data", MODULE),
        "off_pool_open_denied_before_syscall": fence.test(),
    }
    require(set(rows) == {0} and not factor and all(value == 1 for value in counts.values()) and all(probes.values())
            and pool["count"] == 3875 and pool["KB10_intersection"] == 0 and pool["custodian_all_intersections_zero"],
            "T3 signed roster or numeric cutoff fence")
    return {"T1": "PASS", "T2": "PASS", "T3": "PASS", "pins": pins, "pool": pool, "sandbox_probes": probes,
            "synthetic_cutoff_counts": counts, "method_sha256": METHOD_SHA}


def fmt(value, mode="ordinary"):
    if value is None:
        return "—"
    if mode == "percent":
        return f"{value:+.4%}"
    if mode == "loss":
        return f"{value:+.8g}"
    return f"{value:+.5f}"


def contrast_text(metric, mode="ordinary"):
    ci = metric["ci95"]
    band = "[—]" if ci is None else f"[{fmt(ci[0], mode)}, {fmt(ci[1], mode)}]"
    return f"{fmt(metric['estimate'], mode)} {band}"


def report(payload):
    identity = payload["test_1"]
    windows = payload["test_2"]
    years = payload["test_3"]
    final = payload["decision"]
    source = payload["provenance"]["local_daily"]
    lines = [
        "# ACT-111 D2A 因果入场与去动量验真",
        "",
        f"裁决 **{final['verdict']}**。仅供研究。正式窗口 2020-01-02 至 2023-12-29。",
        "",
        "## 跨季度身份",
        "",
        "|信号|Spearman IC 与95%区间|正季|IC 超额 X|EB B−P|EB X−P|EB 裁决|",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for key in FEATURES[:2]:
        row = identity[key]
        eb = row["eb"]
        lines.append(f"|{key}|{contrast_text(row['ic'])}|{row['ic']['positive_quarters']}/15|"
                     f"{contrast_text(row['ic']['excess_over_X'])}|"
                     f"{contrast_text(eb['contrasts']['Delta_L1'], 'loss')}|"
                     f"{contrast_text(eb['contrasts']['Delta_L_XP'], 'loss')}|{eb['verdict']}|")
    lines += ["", "## 开盘代理与无重叠结果", "",
              "以下每格为 **P−X，40bp 后收益差**。括号内为三月块 95% 区间。",
              "",
              "|事件/期/范围|D2A_RAW|D2A_ORTHO|PRET_252|OVERNIGHT_DNA|",
              "|---|---:|---:|---:|---:|"]
    for event in EVENTS:
        for h in HORIZONS:
            for scope in STRATA:
                by_feature = windows["events"][event][f"T{h}"][scope]
                values = [contrast_text(by_feature[key]["contrasts"]["P_minus_X"], "percent") for key in FEATURES]
                lines.append(f"|{event} T{h} {'全池' if scope == 'FULL' else '小盘高弹性'}|" + "|".join(values) + "|")
    lines += ["", "## 小盘高弹性 ORTHO 分年 T+10", "",
              "|事件|2020|2021|2022|2023|正向年|", "|---|---:|---:|---:|---:|---:|"]
    for event in EVENTS:
        row = years[event]
        values = [fmt(row["years"][str(year)]["P_minus_X"], "percent") for year in range(2020, 2024)]
        lines.append(f"|{event}|" + "|".join(values) + f"|{row['positive_years']}/4|")
    coverage = source["coverage"]
    open_only = source["open_only_projection"]
    gates = final["T10_by_event"]
    lines += ["", f"ORTHO 身份门 {'通过' if final['identity_gate'] else '未过'}。"
              f"T+10 ORTHO 对照门 E_SURGE {'通过' if gates['E_SURGE']['ortho_supported'] else '未过'}，"
              f"E_GAP {'通过' if gates['E_GAP']['ortho_supported'] else '未过'}。",
              "",
              "小盘高弹性须同时满足风险组回退前同交易制度组内滞后 20 个交易所会话平均成交额处于低档或中档三分位、滞后 60 个交易所会话平均振幅处于最高三分位（成交额作为规模和流动性代理）。",
              "同股事件合并冷却，触发后的 10 个交易所会话禁止再触发，同日双标签共用一笔研究观察。"
              "开盘代理用开盘价、前收和板块/日期阈值，缺开与涨停代理保留 0，未知到期收盘保留缺证。"
              "真实与 199 次错配用共同计划和同组捐赠者。按日、逐笔风险及逐股区间见 JSON。",
              "",
              f"3,875 只验签，{coverage['symbols_hfq_eligible']:,} 只有可信后复权因子历史，"
              f"{coverage['valid_hfq_daily_rows']:,} 条可信价量行，{open_only['open_available_without_trusted_full_candle']} 条额外可信开盘。"
              "缺开不证明停牌，板块代理不确认 ST 或特殊涨跌停状态。固定风险组与历史矩方法未用未来行情。"
              "多结果无多重检验校正，顺序数据依赖由月/季度块及逐股区间呈现。"
              "同组历史线性去动量仅度量剥离后的差异，裁决无法单独识别因果机制。",
              "",
              "FIT=0/291，2024+ 解码 0 B，PFT 零接触，分钟读取 0，无订单。", ""]
    return "\n".join(lines)


def run():
    start = monotonic()
    contract = json.loads(SOP.read_bytes())
    require((contract["documentId"], contract["revisionId"]) == (SOP_ID, SOP_REVISION), "ACT-111 contract revision drift")
    require(digest(METHODS) == METHOD_SHA, "ACT-111 pre-decode method freeze drift")
    methods = json.loads(METHODS.read_bytes())
    ids, pool = roster()
    pins = source_pins()
    fence = DailyAssetFence(ids)
    qa = fixtures(pool, pins, fence)
    write(EVIDENCE[0], qa)
    print("FIXTURES=3/3 PASS", flush=True)
    days = calendar()
    daily = {}
    tape, openings = read_with_opening_view(days, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), daily,
                                          lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    bound = daily["market_source_boundary"]
    require(tape.ids == ids and tape.dates == days and daily["archive_primary_members"] == 3875
            and (bound["first"], bound["last"], bound["later_decoded_bytes"]) == (FIRST, LAST, 0),
            "ACT-111 daily scope drift")
    daily["daily_asset_fence"] = fence.identity()
    require(fence.denied == len(READ_DIRS) and fence.opened <= fence.allowed, "ACT-111 asset fence breach")
    write(EVIDENCE[1], daily)
    market = prepare(tape, openings)
    progress = lambda message: print(message, flush=True)
    test_1 = evaluate_identity(tape, market, progress)
    test_2, test_3 = event_windows(tape, market, progress)
    require(PROFILE.is_file(), "missing run sandbox profile")
    require(test_2["maximum_orthogonality_abs_corr"] < 1e-10, "real-data orthogonality drift")
    inventory = {PROFILE.name: {"bytes": PROFILE.stat().st_size, "sha256": digest(PROFILE)}}
    summary = {"task": "ACT-111", "status": "SUCCESS", "fixtures": qa, "governance": GOVERNANCE,
               "sop": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)},
               "method": methods, "method_sha256": METHOD_SHA, "seed": SEED, "permutations": DERANGEMENTS,
               "bootstrap_replicates": RESAMPLES, "test_1": test_1, "test_2": test_2, "test_3": test_3,
               "decision": decision(test_1, test_2, test_3),
               "provenance": {"pool": pool, "source_pins": pins, "calendar_sha256": INPUTS["master.json"][2],
                              "local_daily": daily},
               "local_cleanup": {"status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
                                 "disposable_dir": "temp_cache", "disposable_names": sorted(inventory),
                                 "pre_upload_inventory": inventory},
               "wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
               "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}
    write(OUTPUTS["summary"], summary)
    with OUTPUTS["report"].open("x", encoding="utf-8") as stream:
        stream.write(report(summary))
    reloaded = json.loads(OUTPUTS["summary"].read_bytes())
    require(decision(reloaded["test_1"], reloaded["test_2"], reloaded["test_3"]) == summary["decision"]
            and report(reloaded) == OUTPUTS["report"].read_text(encoding="utf-8"), "saved decision or report mismatch")
    receipt = {file.name: {"bytes": file.stat().st_size, "sha256": digest(file)} for file in OUTPUTS.values()}
    write(EVIDENCE[2], receipt)
    print(json.dumps({"verdict": summary["decision"]["verdict"], "seconds": summary["wall_seconds"],
                      "peak_rss_bytes": summary["peak_rss_bytes"], "artifacts": receipt}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT111_QGQM_D2A_CONFOUNDER_PROOF_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "ACT-111 source or bytecode write scope")
    if args.profile:
        print(profile_text())
    else:
        run()


if __name__ == "__main__":
    main()
