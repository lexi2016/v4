"""Run ACT-113 with the signed daily reader and fail-closed execution guards."""
import argparse
from datetime import datetime
from itertools import product
import json
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np

from research.qgqm_act105.local_daily import packed_day_index, raw_day_records, rehab_prefix
from research.qgqm_act105.source import FIRST, INPUTS, LAST, require
from research.qgqm_act107a.engine import DERANGEMENTS, SEED
from research.qgqm_act107a.evaluate import RESAMPLES
from research.qgqm_act110b.evaluation import rng
from research.qgqm_act110b.runner import (
    AUTHORITY, CALENDAR, CONFIG, FROZEN_LOCAL, GOVERNANCE, POOL, READ_DIRS, REHAB_ROOT,
    DailyAssetFence, approved_assets, calendar, digest, quote, read_signed, roster, sandbox_denied, source_pins, write,
)
from research.qgqm_act111.engine import plan_triggers, prepare, read_with_opening_view
from research.qgqm_act111.runner import fixture_clock

from .engine import (
    ARCHETYPES, EVENTS, HORIZONS, STRATA, balanced_placebo, build_pullbacks, check_cooldowns,
    classify, pullback_candidates, result_view, verdict,
)

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
DELIVERABLES = ROOT / "deliverables"
PROFILE = ROOT / "temp_cache/approved.sb"
SOP = CONTROLLER / "SOP.json"
METHODS = CONTROLLER / "writer_frozen_methods.json"
SOP_ID = "1fndj8AHIaEFass9mfTBBJ4o9EN-q3fhhPvFk0BFHceI"
SOP_REVISION = (
    "AHj4eMTjspBDn1UVZxXXzXAaJYNSvDs_UsYQQ-JJy2wt-JTJ77qMbZfZYtR9odd9o_J5b6ecQZs8A0VkiKLOMPjzSZN6AIEU9ltRFdCoH0E"
)
ANCHOR = (Path.home() / "Desktop/待删除文件夹/ACT112_QGQM_D2A_TIMING_MATCH_20261202/deliverables"
          / "ACT112_QGQM_D2A_TIMING_MATCH_SUMMARY_20261202.json")
ANCHOR_SHA = "200b3175573bedda6337cdc677bfdb6ed1cfbb747a90935ab559ada56d8dc5ce"
ANCHOR_BYTES = 38762
EVIDENCE = {name: CONTROLLER / f"writer_{name}.json" for name in ("fixtures", "daily_authority", "anchor", "artifacts")}
OUTPUTS = {kind: DELIVERABLES / f"ACT113_QGQM_SMALLCAP_ARCHETYPE_{kind.upper()}_20261202.{extension}"
           for kind, extension in (("summary", "json"), ("report", "md"))}
METHOD = {
    "source": "Signed exact 3,875-member daily-only history, inclusive 2018-06-01..2023-12-29. "
              "Use ACT-111 immutable independently authenticated opening-only view and its pure opening proxy.",
    "surge": "ACT-111 prepare and exact shared historical E_GAP/E_SURGE clock; compare the complete signed ACT-112 "
             "opening plan ledger before computing ACT-113 outcomes. No E_GAP return comparison.",
    "pullback": "On each raw ACT-111 surge origin E, take first trusted confirmation t in E+2..E+5. "
                "Require volume_t<=0.70*volume_E, close_t<prior exchange-session trusted close, close_t>low_E. "
                "Assign t+1 pending entry, collapse duplicate confirmations to one stock-date, and apply its own "
                "stock cooldown d+1..d+10 inclusive after launch whether proxy fills or not. Even if its first "
                "confirmation is blocked, do not search a second confirmation. Count absent next sessions separately. "
                "The two alternate policies have isolated books. Audit cross-policy overlapping windows.",
    "profiles": "D2A_ORTHO exactly as ACT-111 and unshrunk D1 u_bar-minus-LOO mean from ACT-107A. "
                "Both use historical d-271..d-20 and their original price/volume regimes/cohort fallback through d-1. "
                "Daily medians across full jointly valid forecast universe before event membership and returns, "
                "shared across both policies and all strata. Exact median ties use >= for the high side.",
    "strata": "Original ACT-112 pre-fallback within-regime lagged amount and amplitude terciles, using the "
              "ACT-111 eligible regime before filtering for D1, entry and outcomes. Amount is a size/liquidity proxy.",
    "outcomes": "Each policy/stratum is formed pre-open from legal forecast/event support, with known opening rules "
                "including inherited zero-no-fill for missing O or opening-limit proxy. Absence does not verify an "
                "official halt. A filled entry with unknown exit removes the whole policy/stratum/horizon date "
                "jointly for absolute and all P/X comparisons. T+5 and T+10 independent maturity, final date "
                "2023-12-29 and .004 cost only on a filled proxy. Each absolute archetype mean uses available dates "
                "with equal per-name capital; aggregate equal by date. Win/median/trade ES count proxy zeros.",
    "placebo": "Before reading forward outcomes, form exchangeable recipient subsets separately for each "
               "(day, policy, stratum), within the intersection of immutable ACT-111 and ACT-107A risk groups. "
               "Exclude singleton peer subsets from P/X together, keep in absolute. Use 199 uniform full "
               "no-fixed-point donor permutations, PCG64(107), carrying both scores jointly (equivalently the "
               "archetype labels under fixed daily medians). Hence exact per-archetype count and unit nominal "
               "weights for all draws; preserve direction, ties, composition and matched date support. "
               "Randomized allocations shared across both horizons.",
    "contrasts": "Fixed comparison BEST is equal-per-name pooled A1∪A2 minus A3. Report A1−A3, A2−A3, "
                 "A1−A2, A4−A3 and pooled (A1∪A2)−(A3∪A4), on dates when both legs exist. "
                 "Strategy-by-archetype interaction is PB minus SURGE for each archetype with both strategies "
                 "present on the same date; compare own and respective same-cohort shuffled differences.",
    "inference": "Paired difference P minus mean of 199 X policies; equal weight across jointly scored sessions. "
                 "1,999 3-calendar-month moving-block replicates and whole-stock reweighting of fixed-rank "
                 "paired contributions, separate uncertainty views. Six active months minimum for a time CI. "
                 "Annual figures use entry year. Intervals across slices/endpoints have no multiplicity adjustment.",
    "decision": "Primary all gates use LOW_AMOUNT T5 of the same event/contrast, time and stock lower bounds >0 "
                "and >=3/4 positive annual point estimates. D1 YES needs that rule within HIGH_SUPPORT or "
                "OVERNIGHT_FADER; NO means not confirmed. D2A-only requires the directional pooled D2A "
                "contrast and both upper bounds <=0 for each frozen directional within-D2A D1 contrast in both "
                "events. Otherwise CONFIRMED_2X2_ARCHETYPE if the fixed BEST contrast passes. REJECTED if both "
                "BEST directions excluded (both upper bounds <=0 in both events) without pooled D2A confirmation; "
                "else INCONCLUSIVE. Nothing claims equivalence, causal identity, forward generalization or trading.",
}


def profile_text():
    source_pins()
    ids, _ = roster()
    archive, _, _ = approved_assets(frozenset(ids))
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    dependencies = [SOURCE / f"research/qgqm_act{name}" for name in ("105", "107a", "110b", "111", "112")]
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


def fixture_pullback():
    trigger = np.zeros((30, 2), dtype=bool)
    trigger[[4, 5, 14, 16, 18], 0] = True
    trigger[4, 1] = True
    close = np.full(trigger.shape, 10.)
    low = np.full_like(close, 8.)
    volume = np.full_like(close, 100.)
    trusted = np.ones_like(trigger)
    close[[8, 18, 20], 0], volume[[8, 18, 20], 0] = 9, [70, 70, 40]
    close[9, 1], volume[9, 1] = 9, 70
    raw, confirms, lags = pullback_candidates(trigger, close, low, volume, trusted)
    require(lags[[4, 5, 14, 16, 18], 0].tolist() == [4, 3, 4, 2, 2] and lags[4, 1] == 5
            and np.flatnonzero(confirms[:, 0]).tolist() == [8, 18, 20]
            and np.flatnonzero(raw[:, 0]).tolist() == [9, 19, 21] and np.flatnonzero(raw[:, 1]).tolist() == [10],
            "T1 first qualifying confirmation, inclusive lags or collision fixture")
    accepted = plan_triggers(np.zeros_like(raw), raw, 0)["E_SURGE"]
    require(np.flatnonzero(accepted[:, 0]).tolist() == [9, 21], "T1 inclusive d+10 non-overlap")
    check_cooldowns({"E_SURGE": np.zeros_like(raw), "E_PULLBACK": accepted})
    moved = close.copy()
    moved[9, 0], moved[9, 1] = 77., 8.
    perturbed, _, _ = pullback_candidates(trigger, moved, low, volume, trusted)
    require(perturbed[:10, 0].tolist() == raw[:10, 0].tolist() and not perturbed[10, 1],
            "T1 entry-day independence or strict origin-low test")
    fixture_clock()
    return {"first_confirmations": 3, "same_stock_origin_collision": 2, "accepted": [9, 21]}


def fixture_archetypes():
    # Exact ties are classified high. Each 4-person group supplies all four classes.
    ortho = np.tile([1., 1., -1., -1.], 2)
    wick = np.tile([-1., 0., 1., -1.], 2)
    own = np.r_[classify(ortho, wick, (0, 0)), 0]
    members = np.arange(9)
    groups = np.repeat([0, 1, 2], [4, 4, 1])
    keep, weights, counts, group_count = balanced_placebo(members, groups, own, rng())
    other = balanced_placebo(members, groups, own, rng())
    require(own[:4].tolist() == [0, 1, 2, 3] and keep.tolist() == list(range(8))
            and counts.tolist() == [2, 2, 2, 2] and group_count == 2
            and np.array_equal(weights, other[1]) and np.array_equal(weights.sum(axis=2)[0], np.ones(4))
            and np.allclose(weights.sum(axis=2)[1], np.ones(4), atol=1e-14, rtol=0),
            "T2 archetype weights, ties, singleton or placebo reproducibility")
    require(classify(np.array([0.]), np.array([0.]), (0, 0)).tolist() == [1], "T2 double median tie")
    return {"same_group_cohorts": group_count, "replayed_no_fixed_point_draws": group_count * DERANGEMENTS}


def fixtures(pool, pins, fence):
    t1, t2 = fixture_pullback(), fixture_archetypes()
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
        "outside_run_read_denied": sandbox_denied("file-read-data", ROOT.parent / "outside_ACT113"),
        "volumes_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "daily_authority_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "source_module_write_denied": sandbox_denied("file-write-data", MODULE),
        "off_pool_open_denied_before_syscall": fence.test(),
    }
    require(set(rows) == {0} and not rehab and all(value == 1 for value in counts.values()) and all(probes.values())
            and pool["count"] == 3875 and pool["KB10_intersection"] == 0 and pool["custodian_all_intersections_zero"],
            "T3 signed roster, forbidden paths or numeric cutoff fence")
    return {"T1": "PASS", "T2": "PASS", "T3": "PASS", "clock": t1, "placebo": t2,
            "sandbox_probes": probes, "synthetic_cutoff_counts": counts, "pool": pool, "pins": pins}


def pct(value):
    return "—" if value is None else f"{100*value:+.4f}%"


def effect_text(result):
    if not result["days"]:
        return "—"
    metric = result["P_minus_X"]
    bands = [metric[key] for key in ("ci95", "stock_cluster_ci95")]
    bounds = ["[" + ", ".join(pct(point) for point in band) + "]" if band is not None else "—" for band in bands]
    return f"{pct(metric['estimate'])}；{'／'.join(bounds)}；{metric['positive_years']}/4 年；{result['days']} 日"


def report(payload):
    events, cross, decision = (payload[key] for key in ("event_cells", "interaction", "decision"))
    audit = payload["provenance"]
    primary = {e: events[e]["LOW_AMOUNT"]["T5"] for e in EVENTS}
    label = {"E_SURGE": "启动追买", "E_PULLBACK": "缩量回踩"}
    findings = [
        "# ACT-113｜小盘四象限原型验真",
        "",
        f"**裁决 {decision['verdict']}**。D1 独立增量 {decision['D1_incremental_in_D2A']}。"
        "本检验按冻结方向、两种区间及同一比较的分年一致性判定，适用于本轮回顾性研究。",
        "",
        "小盘主账取同交易制度内滞后20日成交额最低三分位，妖股子格再取滞后60日振幅最高三分位。"
        "成交额是规模和流动性代理。A1 为强承接低上影，A2 为强承接高上影，A3 为弱承接高上影，A4 为弱承接低上影。",
        "",
        "## 小盘主账｜40bp 日均净收益",
        "",
        "|买法|期限|A1|A2|A3|A4|",
        "|---|---|---:|---:|---:|---:|",
    ]
    for event, horizon in product(EVENTS, HORIZONS):
        cell = events[event]["LOW_AMOUNT"][f"T{horizon}"]["absolute"]
        means = [pct(cell[a]["mean_daily"]) for a in ARCHETYPES]
        findings.append("|" + "|".join([label[event], f"T+{horizon}", *means]) + "|")
    findings += ["", "## 小盘 T+5 预先指定的错配超额",
                 "",
                 "各格依次给出 P−X、时间块与按股 95% 区间、正向年数、配对日期数。",
                 "",
                 "|对比|启动追买|缩量回踩|", "|---|---|---|"]
    rows = {"BEST_VS_DUMPER": "A1/A2 按股合池 − A3", "D1_HIGH_SUPPORT": "强承接内 A1 − A2",
            "D1_OVERNIGHT_FADER": "弱承接内 A4 − A3", "D2A_HIGH_VS_LOW": "强承接合池 − 弱承接合池"}
    for key, description in rows.items():
        findings.append("|" + "|".join([description] + [effect_text(primary[e]["contrasts"][key]) for e in EVENTS]) + "|")
    findings += ["", "## 买法与原型交互｜小盘 T+5", "",
                 "|原型|同日缩量回踩 − 启动追买，P−X|", "|---|---|"]
    for i, name in enumerate(ARCHETYPES):
        findings.append(f"|A{i + 1}|{effect_text(cross['LOW_AMOUNT']['T5'][name])}|")
    plan = audit["event_plan_audit"]
    a, b = (plan[event] for event in EVENTS)
    supportive = ", ".join(label[e] for e in decision["best_vs_dumper_confirmed_events"]) or "无"
    findings += ["", f"排雷主对比达门槛的事件 {supportive}。分母及全部分年、胜率、中位数和日度／逐笔 ES05 见 JSON。",
                 f"两类计划分别为 {a['planned']:,}／{b['planned']:,} 股票日。其原始计划缺开盘代理为 "
                 f"{a['unfilled_missing_open']:,}／{b['unfilled_missing_open']:,}，开盘涨停代理为 "
                 f"{a['unfilled_open_limit_proxy']:,}／{b['unfilled_open_limit_proxy']:,}，规则未知为 "
                 f"{a['opening_rule_unknown']:,}／{b['opening_rule_unknown']:,}。",
                 "",
                 "追买复用 ACT-111/112 的事件时钟，回踩使用独立的 10 日冷却。"
                 f"各方案内窗口均无重叠，方案间同股重叠窗口对为 {audit['holding_window_audit']['independent_policy_cross_overlap_pairs']:,}。"
                 "缺开盘使用既定零回报代理，实际停牌及成交仍缺证。已入场但退出价格缺证时，同日同口径的真实与错配一起剔除。",
                 "错配在同日、同买法和分层的双风险组交集内交换联合身份。单例仅保留于绝对收益。"
                 "每次错配保持象限人数和名义权重；按股与时间块分别估计不确定性。多重端点未作校正。"
                 "D1 若标 NO，表示未确认预定方向上的增量。本结果不支持身份归因或生产与交易推进。",
                 "", "FIT=0/291，2024+ 解码 0 B，分钟读取 0，PFT V4 接触 0。", ""]
    return "\n".join(findings)


def run():
    start = monotonic()
    contract = json.loads(SOP.read_bytes())
    require((contract["documentId"], contract["revisionId"]) == (SOP_ID, SOP_REVISION), "ACT-113 contract revision drift")
    require(json.loads(METHODS.read_bytes()) == METHOD, "ACT-113 pre-decode method freeze drift")
    inherited = read_signed(ANCHOR, ANCHOR_BYTES, ANCHOR_SHA)["provenance"]["opening_plan_audit"]
    ids, pool = roster()
    pins = source_pins()
    fence = DailyAssetFence(ids)
    qa = fixtures(pool, pins, fence)
    write(EVIDENCE["fixtures"], qa)
    print("T1_T3=3/3 PASS BEFORE_NUMERIC_DECODE", flush=True)
    days = calendar()
    daily = {}
    tape, opening = read_with_opening_view(days, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), daily,
                                           lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    boundary = daily["market_source_boundary"]
    require(tape.ids == ids and tape.dates == days and daily["archive_primary_members"] == 3875
            and (boundary["first"], boundary["last"], boundary["later_decoded_bytes"]) == (FIRST, LAST, 0),
            "ACT-113 daily scope drift")
    daily["daily_asset_fence"] = fence.identity()
    require(fence.denied == len(READ_DIRS) and fence.opened <= fence.allowed, "ACT-113 asset fence breach")
    write(EVIDENCE["daily_authority"], daily)
    market = prepare(tape, opening)
    require(market.event_audit == inherited, "ACT-111/112 inherited opening-plan ledger changed")
    inherited_identity = {"act112_summary_sha256": ANCHOR_SHA, "state": "EXACT_LEDGER", "opening_plan_audit": inherited}
    write(EVIDENCE["anchor"], inherited_identity)
    print("ACT111_112_E_SURGE_ANCHOR=EXACT", flush=True)
    pullback, pullback_audit = build_pullbacks(tape, market)
    plans = {"E_SURGE": market.plans["E_SURGE"], "E_PULLBACK": pullback}
    overlap = check_cooldowns(plans)
    cells, interaction, nomination = result_view(tape, market, plans, lambda message: print(message, flush=True))
    require(nomination["peer_cohort_date_policy_stratum_draws"] > 0
            and all(len(cells[event]) == 3 for event in EVENTS), "ACT-113 outcome coverage missing")
    inventory = {PROFILE.name: {"bytes": PROFILE.stat().st_size, "sha256": digest(PROFILE)}}
    payload = {
        "task": "ACT-113", "status": "SUCCESS", "fixtures": qa, "governance": GOVERNANCE,
        "sop": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)},
        "method": METHOD, "method_sha256": digest(METHODS), "seed": SEED,
        "permutations": DERANGEMENTS, "bootstrap_replicates": RESAMPLES,
        "event_cells": cells, "interaction": interaction, "decision": verdict(cells),
        "provenance": {"pool": pool, "source_pins": pins, "calendar_sha256": INPUTS["master.json"][2], "local_daily": daily,
                       "act112_anchor": inherited_identity, "event_plan_audit": {"E_SURGE": inherited["E_SURGE"],
                                                                                "E_PULLBACK": pullback_audit},
                       "nominal_weight_audit": nomination, "holding_window_audit": overlap},
        "local_cleanup": {"status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
                          "disposable_dir": "temp_cache", "disposable_names": sorted(inventory),
                          "pre_upload_inventory": inventory},
        "wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
        "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    write(OUTPUTS["summary"], payload)
    with OUTPUTS["report"].open("x", encoding="utf-8") as stream:
        stream.write(report(payload))
    saved = json.loads(OUTPUTS["summary"].read_bytes())
    require(verdict(saved["event_cells"]) == payload["decision"]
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
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT113_QGQM_SMALLCAP_ARCHETYPE_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "ACT-113 source or bytecode write scope")
    if args.profile:
        print(profile_text())
    elif args.freeze:
        write(METHODS, METHOD)
    else:
        run()


if __name__ == "__main__":
    main()
