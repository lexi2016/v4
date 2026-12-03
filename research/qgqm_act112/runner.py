"""Execute the frozen ACT-112 comparisons in a bounded macOS sandbox."""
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
from research.qgqm_act107a.engine import DERANGEMENTS, SEED
from research.qgqm_act107a.evaluate import RESAMPLES
from research.qgqm_act110b.engine import FIRST_EVAL
from research.qgqm_act110b.runner import (
    AUTHORITY, CALENDAR, CONFIG, FROZEN_LOCAL, GOVERNANCE, POOL, READ_DIRS, REHAB_ROOT,
    DailyAssetFence, approved_assets, calendar, digest, quote, roster, sandbox_denied, source_pins, write,
)
from research.qgqm_act111.engine import prepare, read_with_opening_view
from research.qgqm_act111.evaluation import event_windows
from research.qgqm_act111.runner import fixture_clock

from .engine import (
    ARMS, HORIZONS, LEVELS, allocation, complete_cell, decide, heatmap, outcome_cell, replay_cohorts, timing, years,
)

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
DELIVERABLES = ROOT / "deliverables"
PROFILE = ROOT / "temp_cache/approved.sb"
SOP = CONTROLLER / "SOP.json"
METHODS = CONTROLLER / "writer_frozen_methods.json"
ANCHOR = Path.home() / ("Desktop/待删除文件夹/ACT111_QGQM_D2A_CONFOUNDER_PROOF_20261202/deliverables/"
                       "ACT111_QGQM_D2A_CONFOUNDER_PROOF_SUMMARY_20261202.json")
ANCHOR_BYTES = 88882
ANCHOR_SHA = "152d4af312cf39cb89106db1b34b650cba4b229336e2da3c38c5c8e87db343ce"
ANCHOR_ESTIMATE = 0.004485622938471182
ANCHOR_COUNTS = (863, 58186)
SOP_ID = "1tGOTlrsuVW-4c8A5pw25ZWdxEROLo4605bs-YMlNMcQ"
SOP_REVISION = "AHj4eMRV_BELAvCbRY6FvgWAA8bu7soMP8x7Cv-9HrU4owWr8iOcKJQeBbasbJ7YAYUpOKrtA9Q6-9msMfRU4zyYUwTI2LRhVzXUYmtvzao"
EVIDENCE = {name: CONTROLLER / f"writer_{name}.json" for name in ("fixtures", "daily_authority", "anchor", "artifacts")}
OUTPUTS = {kind: DELIVERABLES / f"ACT112_QGQM_D2A_TIMING_MATCH_{kind.upper()}_20261202.{extension}"
           for kind, extension in (("summary", "json"), ("report", "md"))}
METHOD = {
    "source": "Frozen ACT-111 audited open-only view of the same signed daily tape, inclusive 2018-06-01..2023-12-29. "
              "Evaluation starts 2020-01-02. ACT-111 shared ten-session E_SURGE/E_GAP stock cooldown is unchanged.",
    "rank": "Frozen ACT-111 ORTHO/PRET, LOO groups and four-signal joint donor support. The full union of E_GAP/E_SURGE "
            "planned, known opening-proxy recipients drives the same 199 no-fixed-point PCG64(107) draws. "
            "Each documented cell reranks its own recipients and the shared donor projections; lexical ties.",
    "anchor": "Synthetic replay against ACT-111 runs before signed numeric decode. The actual full T5 P-minus-X, "
              "Q5-minus-Q1, X, trial percentiles, counts and time/stock intervals must match the pinned ACT-111 summary "
              "before any new hypothesis is evaluated. Point/day arithmetic exact, stock interval BLAS tolerance 5e-15.",
    "horizons": "Same planned ranks and donor draws across horizons. Each maturity date has independent outcome support. "
                "Need >=5 names/day. Known open-proxy no-fill is zero. A filled unknown exit removes its whole day "
                "symmetrically within that cell. Annual P-minus-X uses equal days, ranked daily.",
    "heatmap": "Before ACT-111 peer fallback or event filtering, rank qualified symbols within each ACT-111 regime by "
               "lag20 amount and lag60 amplitude, then cross the two terciles. Need >=5 names per cell/date, "
               "with the same independent maturity rule. Color follows the time CI sign and max point is descriptive.",
    "timing_causal_cohort": "Preserve the open-time E_SURGE planned common cohort. Fix literal score >= daily median "
                            "timing before closing data, even for odd days and exact ties. Any unknown close proxy or "
                            "filled exit affecting either leg removes that whole date symmetrically from scoring. "
                            "Days without both nonempty timing sleeves or fewer than five names cannot score.",
    "timing_close_proxy": "At close only, require a trusted candle, positive trusted previous close and known regime. "
                          "A close at/above strict 9.5%/19.5% proxy equality, directional up one-price close, or "
                          "explicit halt means known no-fill zero. Missing full candle without halt remains unknown. "
                          "Both filled arms use the exact same d+5 close and each pays 40bp. This is a close proxy "
                          "without auction fill, queue, historical ST or special-limit confirmation.",
    "timing_mix": "Literal median style assigns each name one time. Every placebo uses matched daily physical counts "
                  "by ranks of swapped identities. Each sleeve receives exactly half of the daily nominal capital "
                  "in STYLE and all 199 X arms, including days with odd event counts and score ties. "
                  "Within each sleeve equal per-name capital. ALL_OPEN and ALL_CLOSE equal weight names; "
                  "proxy no-fill reserves its original weight. Daily results are equal weight across dates.",
    "timing_interaction": "Primary terminal-return difference (r_close-r_open)_Q1 minus the same Q5 mean, with "
                          "common exit and known no-fills scored zero; each tail is equal weight names. "
                          "The separately reported negative intraday proxy uses only both-leg-fillable names "
                          "within the already fixed tails and requires both tails on the same day.",
    "timing_trade_descriptions": "Tail and per-name trade-distribution summaries are descriptive unweighted samples. "
                                 "MISMATCH_X_199 per-name distribution summarizes each recipient's expected "
                                 "unweighted return over 199 draws; its daily mean uses frozen sleeve capital.",
    "inference": "1,999 shared circular-free overlapping 3-calendar-month block resamples and fixed-rank whole-stock "
                 "cluster reweighting of paired daily coefficients. Seed 107. Need six active months for a time CI. "
                 "Separate comparisons, slices and horizon endpoints are descriptive without multiplicity control.",
    "decision": "Require >=3 positive 2020–23 T5 years and strictly positive lower bounds on both contrasts by time "
                "and stock for CONFIRMED_STYLE_MATCHED_TIMING. With >=3 years and an Interaction CI spanning zero "
                "use T5_SELECTION_ONLY. REJECTED requires fewer than three positive years and both Interaction "
                "upper bounds negative. Otherwise INCONCLUSIVE.",
}


def profile_text():
    source_pins()
    ids, _ = roster()
    archive, _, _ = approved_assets(frozenset(ids))
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    dependencies = [SOURCE / f"research/qgqm_act{name}" for name in ("105", "107a", "110b", "111")]
    dirs = (MODULE, *dependencies, runtime, DELIVERABLES, PROFILE.parent, *READ_DIRS)
    files = (SOURCE, SOURCE / "research", SOP, METHODS, ANCHOR, POOL, CALENDAR, archive,
             *FROZEN_LOCAL, *EVIDENCE.values())
    allow_dirs = " ".join(f"(subpath {quote(path)})" for path in dirs)
    allow_files = " ".join(f"(literal {quote(path)})" for path in dict.fromkeys(files))
    writes = " ".join(f"(literal {quote(path)})" for path in EVIDENCE.values())
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp"))',
        f"(allow file-read-data {allow_dirs} {allow_files})",
        f"(allow file-write* (subpath {quote(DELIVERABLES)}) {writes})",
    ))


def anchor_cell(payload):
    return payload["test_2"]["events"]["E_SURGE"]["T5"]["FULL"]["D2A_ORTHO"]


def read_anchor():
    raw = ANCHOR.read_bytes()
    require((len(raw), sha256(raw).hexdigest()) == (ANCHOR_BYTES, ANCHOR_SHA), "ACT-111 summary pin mismatch")
    stored = anchor_cell(json.loads(raw))
    counts = stored["coverage"]["days_scored"], stored["coverage"]["scored_stock_dates"]
    require(counts == ANCHOR_COUNTS and stored["contrasts"]["P_minus_X"]["estimate"] == ANCHOR_ESTIMATE,
            "ACT-111 reviewed oracle mismatch")
    return stored


def assert_t5_parity(wanted, actual):
    require(wanted["coverage"] == actual["coverage"], "T1 T5 coverage replay drift")
    for name in ("absolute_40bp", "X_Q5_minus_Q1", "X_replicate_quantiles", "contrasts"):
        if name == "contrasts":
            continue
        require(json.loads(json.dumps(actual[name])) == wanted[name], f"T1 T5 {name} replay drift")
    for effect, want in wanted["contrasts"].items():
        found = actual["contrasts"][effect]
        for key in ("estimate", "ci95", "stock_fixed_rank_estimate"):
            require(json.loads(json.dumps(found[key])) == want[key], f"T1 exact replay {effect} {key} drift")
        fixed_ci = found["stock_cluster_ci95"]
        require(fixed_ci is None if want["stock_cluster_ci95"] is None else
                fixed_ci is not None and np.allclose(fixed_ci, want["stock_cluster_ci95"], atol=5e-15, rtol=0),
                f"T1 stock bootstrap {effect} drift")


def synthetic_tape():
    dates = np.arange("2018-10-01", "2020-03-06", dtype="datetime64[D]")
    calendar_days = tuple(dates[np.is_busday(dates)].astype(str))
    ids = tuple(f"{i + 1:06d}.SZ" for i in range(33))
    tape = Tape.empty(calendar_days, ids, (None,) * len(ids))
    d, stock = np.arange(len(calendar_days))[:, None], np.arange(len(ids))
    tape.opening[:] = 90 * np.exp((.0006 + .000012 * stock) * d + .006 * np.sin(d / 5 + stock))
    tape.close[:] = tape.opening * (1 + .00035 * np.sin(d / 11 + stock) + .00008 * stock)
    tape.high[:] = np.maximum(tape.close, tape.opening) * (1.012 + .0002 * stock)
    tape.low[:] = np.minimum(tape.close, tape.opening) * .988
    tape.volume[:] = 30000 + 30 * stock
    tape.amount[:] = tape.volume * tape.close
    tape.state[:] = TRADE
    return tape


def fixture_replay():
    tape = synthetic_tape()
    market = prepare(tape, tape.opening.copy())
    for plans in market.plans.values():
        plans[:] = False
    d = tape.dates.index(FIRST_EVAL)
    market.plans["E_GAP"][d, :25] = True  # E_GAP alone must consume anchor RNG draws.
    market.plans["E_SURGE"][d + 1, 1:30] = True
    market.plans["E_SURGE"][d + 4, :27] = True
    inherited, _ = event_windows(tape, market, lambda _: None)
    cohorts, _ = replay_cohorts(tape, market, lambda _: None)
    replayed = complete_cell(tape, outcome_cell(tape, market, cohorts, 5))
    expected = inherited["events"]["E_SURGE"]["T5"]["FULL"]["D2A_ORTHO"]
    require(replayed["coverage"]["days_scored"] == 2 and replayed["coverage"]["scored_stock_dates"] == 56,
            "T1 fixture did not exercise nonempty paired returns")
    assert_t5_parity(json.loads(json.dumps(expected)), replayed)
    tested_timing = timing(tape, market, cohorts)
    require(tested_timing["coverage"]["scored_days"] == 2 and tested_timing["nominal_share"] == [0.5, 0.5],
            "T2 paired timing fixture did not score both odd dates")
    return 56


def fixture_balance():
    fixture_clock()
    trials = 0
    for values in ((0, 1, 2, 3, 4, 5), (0, 1, 2, 3, 4), (0, 1, 2, 2, 2, 3, 4)):
        own = np.asarray(values, dtype=float)
        members = np.arange(len(own))
        # Each rotation is a fixed-point-free same-group mapping; the actual RNG is
        # exercised against the inherited 199-draw evaluator in fixture_replay.
        wrong = np.stack([np.roll(own, 1 + i % (len(own) - 1)) for i in range(DERANGEMENTS)])
        result = allocation(own, wrong, members)
        assert result is not None
        style, replicas, (open_weight, close_weight), _ = result
        n_open = np.count_nonzero(own >= np.median(own))
        n_close = len(own) - n_open
        require(style.sum() == n_open and np.all(replicas.sum(axis=1) == n_open)
                and np.all((~replicas).sum(axis=1) == n_close)
                and np.isclose(open_weight * n_open, .5, atol=1e-15)
                and np.isclose(close_weight * n_close, .5, atol=1e-15), "T2 median and capital timing balance")
        if values == (0, 1, 2, 2, 2, 3, 4):
            require(n_open == 5 and n_close == 2, "T2 ties at median were silently reassigned")
        trials += DERANGEMENTS
    n = 5
    require(allocation(np.ones(n), np.ones((DERANGEMENTS, n)), np.arange(n)) is None,
            "T2 constant ranking must not pretend to have a close leg")
    return trials


def fixtures(pool, pins, fence):
    synthetic_rows = fixture_replay()
    checked_trials = fixture_balance()
    keys = packed_day_index((FIRST, LAST))
    counts = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
              "rehab_later_rows_skipped_before_value_decode": 0}
    legal = next(iter(keys)) + bytes(28)
    future = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    rows = raw_day_records(legal + future, keys, counts)
    factors = b'{"code":"SZ.002242","events":[{"ex_div_date":"2024-01-02"}]}'
    rehab = rehab_prefix(factors, "002242.SZ", 1, counts)
    probes = {
        "network_denied": sandbox_denied("network-outbound"),
        "worktree_nonmarket_read_denied": sandbox_denied("file-read-data", SOURCE / "AGENTS.md"),
        "outside_run_read_denied": sandbox_denied("file-read-data", ROOT.parent / "outside_ACT112"),
        "volumes_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "daily_authority_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "source_module_write_denied": sandbox_denied("file-write-data", MODULE),
        "off_pool_open_denied_before_syscall": fence.test(),
    }
    require(set(rows) == {0} and not rehab and all(value == 1 for value in counts.values()) and all(probes.values())
            and pool["count"] == 3875 and pool["KB10_intersection"] == 0 and pool["custodian_all_intersections_zero"],
            "T3 signed roster, forbidden paths or numeric cutoff fence")
    return {"T1": "SYNTHETIC_PASS_REAL_ANCHOR_PENDING", "T2": "PASS", "T3": "PASS",
            "synthetic_T1_stock_dates": synthetic_rows, "synthetic_T2_placebo_policy_checks": checked_trials,
            "sandbox_probes": probes, "synthetic_cutoff_counts": counts, "pool": pool, "pins": pins}


def percent(value):
    return "无可评分值" if value is None else f"{value:+.4%}"


def limits(ci):
    return "覆盖不足" if ci is None else f"[{ci[0]:+.4%}, {ci[1]:+.4%}]"


def effect(metric):
    return f"{percent(metric['estimate'])} {limits(metric['ci95'])}"


def report(payload):
    curve, grid, side = payload["part_A"]["horizons"], payload["part_A"]["heatmap"], payload["part_B"]
    lines = [
        "# ACT-112 D2A_ORTHO 期限定位与开盘／尾盘适配",
        "",
        f"裁决 **{payload['decision']['verdict']}**。固定允许池 3,875 只，评价使用 2020–2023 年已成熟日线。",
        "T1–T3 全部通过。ACT-111 T+5 全池锚点复现为 863 日、58,186 个股票日，P−X +0.4485623%。",
        "",
        "## A. E_SURGE 端点与分年",
        "",
        "|期限|评分日|Q5−Q1〔3 月块 CI〕|Q5−Q1 按股 CI|P−X〔3 月块 CI〕|P−X 按股 CI|2020|2021|2022|2023|正年|",
        "|---|---:|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for horizon in HORIZONS:
        row = curve[f"T{horizon}"]
        q, delta = (row["contrasts"][key] for key in ("Q5_minus_Q1", "P_minus_X"))
        annual = row["annual"]
        values = "|".join(percent(annual["years"][str(year)]["P_minus_X"]) for year in range(2020, 2024))
        lines.append(f"|T+{horizon}|{row['coverage']['days_scored']}|{effect(q)}|{limits(q['stock_cluster_ci95'])}|"
                     f"{effect(delta)}|{limits(delta['stock_cluster_ci95'])}|{values}|{annual['positive_years']}/4|")
    lines += [
        "",
        "T+5 热力图。行是制度组内滞后 20 日成交额三分位，列是滞后 60 日振幅三分位，使用风险组合并前分档。",
        "各格为 P−X、3 月块 95% CI、覆盖日。🟩 区间全正，🟥 区间全负，⬜ 区间跨零或缺失。",
        "",
        "|成交额＼振幅|Low|Mid|High|", "|---|---|---|---|",
    ]
    for amount in LEVELS:
        items = []
        for amp in LEVELS:
            cell = grid["cells"][f"Amount_{amount}__Amplitude_{amp}"]
            delta = cell["contrasts"]["P_minus_X"]
            ci = delta["ci95"]
            color = "🟩" if ci is not None and ci[0] > 0 else "🟥" if ci is not None and ci[1] < 0 else "⬜"
            items.append(f"{color} {effect(delta)} · {cell['coverage']['days_scored']} 日")
        lines.append(f"|{amount}|{'|'.join(items)}|")
    best_cell = grid["best_cell"]
    if best_cell is not None:
        best = grid["cells"][best_cell]["contrasts"]["P_minus_X"]
        lines += ["", f"点估计最高格 `{best_cell}` 为 {percent(best['estimate'])}，"
                  f"按股 95% CI {limits(best['stock_cluster_ci95'])}。"]
    coverage = side["coverage"]
    lines += [
        "",
        "## B. 同股票日及同一 T+5 退出",
        "",
        f"共同样本 {coverage['scored_days']} 日、{coverage.get('scored_stock_dates', 0):,} 个股票日。"
        f"奇数样本日 {coverage.get('odd_scored_days', 0)}，中位数同分日 "
        f"{coverage.get('tied_median_scored_days', 0)}。两边各占 50% 名义资金，保留中位数规则的整股指派，"
        "199 次错配逐日锁定相同的两边股票数。",
        "",
        "|策略|40bp 净收益日均|", "|---|---:|",
    ]
    for key in ARMS:
        lines.append(f"|{key}|{percent(side['arms'][key]['mean_daily'])}|")
    lines += ["", "|对照|日均效果|3 月块 95% CI|按股 95% CI|", "|---|---:|---|---|"]
    for key, label in (
        ("Delta_Match_vs_X", "适配 − 错配"),
        ("Interaction", "交互〔Q1 尾盘−开盘〕−〔Q5 尾盘−开盘〕"),
        ("Q1_Close_minus_Open", "Q1 尾盘 − 开盘"),
        ("Q5_Close_minus_Open", "Q5 尾盘 − 开盘"),
        ("Match_vs_Open", "适配 − 统一开盘"),
        ("Match_vs_Close", "适配 − 统一尾盘"),
    ):
        row = side["contrasts"][key]
        lines.append(f"|{label}|{percent(row['estimate'])}|{limits(row['ci95'])}|{limits(row['stock_cluster_ci95'])}|")
    proxy = side["negative_intraday_diagnostic"]["Interaction"]
    top_arm = max(ARMS, key=lambda key: side["arms"][key]["mean_daily"])
    versus_open = side["contrasts"]["Match_vs_Open"]
    q1_entry = side["contrasts"]["Q1_Close_minus_Open"]
    plans = payload["provenance"]["opening_plan_audit"]["E_SURGE"]
    lines += [
        "",
        f"四策略日均净收益最高的是 {top_arm}。适配减统一开盘为 {effect(versus_open)}，"
        f"按股 CI {limits(versus_open['stock_cluster_ci95'])}。"
        f"Q1 尾盘减开盘为 {effect(q1_entry)}，按股 CI {limits(q1_entry['stock_cluster_ci95'])}。"
        "裁决依据适配减错配和 Q1／Q5 交互的双重区间。",
        "",
        f"极值描述 Q5 开盘 {percent(side['extreme_descriptive']['Q5_OPEN']['mean_daily'])}，"
        f"Q1 尾盘 {percent(side['extreme_descriptive']['Q1_CLOSE']['mean_daily'])}。"
        f"负日内收益交互诊断 {effect(proxy)}，按股 CI {limits(proxy['stock_cluster_ci95'])}。"
        "该诊断使用两种代理都可成交的固定尾部，主交互采用共同退出价的实际代理收益之差。",
        "",
        f"E_SURGE 冷却后共有 {plans['planned']:,} 个计划，其中 {plans['unfilled_missing_open']} 个缺开盘报价，"
        f"{plans['unfilled_open_limit_proxy']} 个触发开盘涨幅代理上限，{plans['opening_rule_unknown']} 个开盘规则不明。"
        "缺开盘报价沿用 ACT-111 的零回报代理记账，实际停牌或成交状态缺证。以上是计划统计，各评分格的缺开盘报价数未单列。"
        "B 部分对已知代理未成交记零，尾盘代理或应成交退出不明时四臂同步排除该日。"
        "尾盘使用签名日线收盘价代理，缺少竞价、排队及历史特殊涨跌停状态。"
        "本轮为复用既有评价样本的研究，分层与多端点区间按各自口径报告。"
        "FIT=0/291，2024+ 解码 0B，分钟读入 0，PFT V4 接触 0。",
        "",
    ]
    return "\n".join(lines)


def run():
    start = monotonic()
    contract = json.loads(SOP.read_bytes())
    require((contract["documentId"], contract["revisionId"]) == (SOP_ID, SOP_REVISION), "ACT-112 contract revision drift")
    require(json.loads(METHODS.read_bytes()) == METHOD, "ACT-112 pre-decode method freeze drift")
    wanted = read_anchor()
    ids, pool = roster()
    pins = source_pins()
    fence = DailyAssetFence(ids)
    qa = fixtures(pool, pins, fence)
    write(EVIDENCE["fixtures"], qa)
    print("T1_SYNTHETIC=PASS T2=PASS T3=PASS", flush=True)
    days = calendar()
    daily = {}
    tape, opening = read_with_opening_view(days, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), daily,
                                           lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    bound = daily["market_source_boundary"]
    require(tape.ids == ids and tape.dates == days and daily["archive_primary_members"] == 3875
            and (bound["first"], bound["last"], bound["later_decoded_bytes"]) == (FIRST, LAST, 0),
            "ACT-112 daily scope drift")
    daily["daily_asset_fence"] = fence.identity()
    require(fence.denied == len(READ_DIRS) and fence.opened <= fence.allowed, "ACT-112 asset fence breach")
    write(EVIDENCE["daily_authority"], daily)
    market = prepare(tape, opening)
    cohorts, audit = replay_cohorts(tape, market, lambda message: print(message, flush=True))
    t5 = outcome_cell(tape, market, cohorts, 5)
    real_anchor = complete_cell(tape, t5)
    assert_t5_parity(wanted, real_anchor)
    qa["T1"] = "PASS"
    qa["real_T1"] = {"state": "PASS", "reviewed_act111_sha256": ANCHOR_SHA,
                     "estimate": real_anchor["contrasts"]["P_minus_X"]["estimate"],
                     "coverage": real_anchor["coverage"], "contrasts": real_anchor["contrasts"]}
    write(EVIDENCE["anchor"], qa["real_T1"])
    print("T1_T3=3/3 PASS ACT111_T5=EXACT", flush=True)

    curve = {"T5": real_anchor | {"annual": years(tape, t5)}}
    for horizon in (1, 3):
        cell = outcome_cell(tape, market, cohorts, horizon)
        curve[f"T{horizon}"] = complete_cell(tape, cell) | {"annual": years(tape, cell)}
    print("HORIZONS=COMPLETE", flush=True)
    grid = heatmap(tape, market, cohorts)
    print("HEATMAP=COMPLETE", flush=True)
    side = timing(tape, market, cohorts)
    require(side["coverage"]["scored_days"] > 0 and side["nominal_share"] == [0.5, 0.5]
            and side["coverage"]["scored_days_with_all_199_balance_checks"] == side["coverage"]["scored_days"],
            "T2 complete actual timing balance breach")
    print("TIMING=COMPLETE", flush=True)
    inventory = {PROFILE.name: {"bytes": PROFILE.stat().st_size, "sha256": digest(PROFILE)}}
    payload = {"task": "ACT-112", "status": "SUCCESS", "fixtures": qa, "governance": GOVERNANCE,
               "sop": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)},
               "method": METHOD, "method_sha256": digest(METHODS), "seed": SEED, "permutations": DERANGEMENTS,
               "bootstrap_replicates": RESAMPLES, "part_A": {"horizons": curve, "heatmap": grid},
               "part_B": side, "decision": decide(curve, side),
               "provenance": {"pool": pool, "source_pins": pins, "act111_sha256": ANCHOR_SHA,
                              "calendar_sha256": INPUTS["master.json"][2], "local_daily": daily,
                              "allocation_audit": audit, "opening_plan_audit": market.event_audit},
               "local_cleanup": {"status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
                                 "disposable_dir": "temp_cache", "disposable_names": sorted(inventory),
                                 "pre_upload_inventory": inventory},
               "wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
               "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}
    write(OUTPUTS["summary"], payload)
    with OUTPUTS["report"].open("x", encoding="utf-8") as stream:
        stream.write(report(payload))
    saved = json.loads(OUTPUTS["summary"].read_bytes())
    require(decide(saved["part_A"]["horizons"], saved["part_B"]) == payload["decision"]
            and report(saved) == OUTPUTS["report"].read_text(encoding="utf-8"), "saved decision or report mismatch")
    artifacts = {file.name: {"bytes": file.stat().st_size, "sha256": digest(file)} for file in OUTPUTS.values()}
    write(EVIDENCE["artifacts"], artifacts)
    print(json.dumps({"decision": payload["decision"], "seconds": payload["wall_seconds"],
                      "peak_rss_bytes": payload["peak_rss_bytes"], "artifacts": artifacts}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    method = parser.add_mutually_exclusive_group()
    method.add_argument("--profile", action="store_true")
    method.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT112_QGQM_D2A_TIMING_MATCH_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "ACT-112 source or bytecode write scope")
    if args.profile:
        print(profile_text())
    elif args.freeze:
        write(METHODS, METHOD)
    else:
        run()


if __name__ == "__main__":
    main()
