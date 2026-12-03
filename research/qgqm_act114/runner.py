"""Run ACT-114 with one signed HFQ projection and a frozen evaluation protocol."""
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

from research.qgqm_act105.source import FIRST, INPUTS, LAST, require
from research.qgqm_act107a.engine import DERANGEMENTS, SEED
from research.qgqm_act107a.evaluate import RESAMPLES
from research.qgqm_act110b.evaluation import rng
from research.qgqm_act110b.runner import (
    AUTHORITY, CALENDAR, CONFIG, FROZEN_LOCAL, GOVERNANCE, POOL, READ_DIRS, REHAB_ROOT,
    DailyAssetFence, approved_assets, calendar, digest, quote, read_signed, roster, source_pins, write,
)
from research.qgqm_act111.engine import read_with_opening_view, prepare
from research.qgqm_act111.runner import fixture_clock
from research.qgqm_act113.runner import fixtures as inherited_fixtures

from .engine import (
    D2A, EVENTS, LAYOUT, STRATA, TRAITS, Observations, allocations, combination, decisions, plan,
    project, stage1, stage2, within_events,
)

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
DELIVERABLES = ROOT / "deliverables"
PROFILE = ROOT / "temp_cache/approved.sb"
SOP = CONTROLLER / "SOP.json"
METHODS = CONTROLLER / "writer_frozen_methods.json"
SOP_ID = "1T6TNYzhWT6p6Ks_2duL8-FN2JuGFhgfJJ7J1vi-2DZs"
SOP_REVISION = "AHj4eMRu7u_53r_-k_z_c8IE0VmPepF8a6Iki--XVNBKGDxBzoWF-Rit1hFgRZHdH0bp5ORoORaaAqKBWZYXD5WbhRTG_3mnmDUOqufhmrA"
ANCHOR = (Path.home() / "Desktop/待删除文件夹/ACT113_QGQM_SMALLCAP_ARCHETYPE_20261202/deliverables"
          / "ACT113_QGQM_SMALLCAP_ARCHETYPE_SUMMARY_20261202.json")
ANCHOR_SHA = "04dba319f414a25a35349be8c9402e120eba23f740c05aace96064cd0695295d"
ANCHOR_BYTES = 177086
EVIDENCE = {n: CONTROLLER / f"writer_{n}.json" for n in ("fixtures", "daily_authority", "anchor", "artifacts")}
OUTPUTS = {kind: DELIVERABLES / f"ACT114_QGQM_D3_D8_TELESCOPE_{kind.upper()}_20261202.{ext}"
           for kind, ext in (("summary", "json"), ("report", "md"))}
METHOD = {
    "observations": "Positive trusted signed HFQ close and immediate exchange-session prior close, positive "
                    "signed trade volume. No carry through missing sessions. Flat trusted days count in total support "
                    "only. Freeze d−271..d−20 inclusive and require >=168 valid days and >=40 each up/down before taking "
                    "natural logs of the corresponding average V and absolute return ratios.",
    "projection": "Same ACT111 lag20 amount/lag60 amplitude and board-date regime risk_groups algorithm, "
                  "including its fallback, applied to common D3/D8 raw and PRET-qualified support, >=21 per group. "
                  "PRET = C[d−20]/C[d−272]-1, signed exact endpoints. Forecast baseline is the LOO raw group mean. "
                  "Regress each raw-minus-LOO value on group PRET with intercept; zero-variance covariate uses "
                  "centering, disclosed. Residual group correlation checked <1e−10.",
    "correlation": "Exact independent ACT111 D2A_ORTHO versus both new DNAs: daily Spearman matrix on "
                   "joint finite support, equal weight across days; report dates/counts and matrix, no causal guarantee.",
    "stage1": "15 calendar quarters 2020Q2..2023Q4, following ACT111's preceding-quarter end. "
              "Target raw same asymmetry logs with >=10 up and >=10 down. P minus mean of 199 cohort no-fixed-point "
              "X IC, unadjusted rank IC + time interval and positive quarter counts. B=recipient LOO raw, "
              "P=B+weight*own orthogonal identity; X=B+weight*donor identity, donor sampled on pre-target G. "
              "w first quarter .10, later ACT111 equal-prior-quarter Cov(x,y−B)/Var(x), clip [.02,.50]; "
              "use only prior evaluated and mature target quarters, preserve baseline and report raw B/P/X MSE, "
              "B−P and X−P with 1,999 quarter/stock intervals.",
    "events": "Exact ACT113 E_SURGE and independent E_PULLBACK policy clocks/plan ledgers, inherited causal opening "
              "and proxy-limit gate from ACT111. Same-stock inclusive 10-session cooldown in each plan; publish "
              "cross-policy overlap separately. Missing-open known-rule plans treated as inherited zero proxy, "
              "actual halt/fill not established. Unknown opening rules excluded. Right-censor expiry independently "
              "and exclude the entire matched policy/stratum/horizon date when a filled exit is unknown. "
              "Charge .004 only on proxy fills.",
    "strata": "FULL with all new eligible allowed stocks. Amount Low and Amount Low × Amplitude High from the "
              "exact ACT111/112 pre-fallback within-regime qualified reference; names lacking its tier enter FULL only.",
    "stage2": "Before outcomes, take exact same risk-group event recipients in each day/stratum, exclude singleton "
              "subgroups symmetrically, and draw 199 full uniform no-fixed-point identity derangements with PCG64(107). "
              "Both DNA scores carried jointly within a donor, same X mappings across horizons, same recipient "
              "counts/nominal tail weights for P and X. Descending quintiles and code-order ties per ACT111. "
              "Require >=5 matched recipients. Horizon contrasts day-equal. Annual signs in entry year. "
              "Separate 1,999 three-calendar-month moving-block and whole-stock fixed-rank intervals; individual "
              "multiple endpoints exploratory, overlapping alternate policies disclosed.",
    "combo": "Only after a trait clears both gates, separately examine each qualifying trait. "
             "On same-day common full-profile support, equal z scores of exact D2A and the winner. For matched "
             "FULL/Low E_SURGE T5, participant intersection of old and new groups; swap the paired profile jointly, "
             "keeping the same recipient, date and donor permutations for D2A vs 50/50 composite. Increment is "
             "composite P−X minus D2A P−X, with paired time and stock CIs.",
    "gates": "Per DNA stage1 requires >=12/15 positive own IC plus time lower >0 for IC, B−P and X−P. "
             "Stage2 primary FULL T5 of a single event requires both time and stock lower >0 for P−X and >=3/4 "
             "positive annual estimates. Both required for SUPPORT_SECOND_DNA, else KILL_NO_OUTCOME per SOP. "
             "No equivalence, proprietary identity, trade, or forward claims.",
}


def profile_text():
    source_pins()
    ids, _ = roster()
    archive, _, _ = approved_assets(frozenset(ids))
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    dependencies = [SOURCE / f"research/qgqm_act{name}" for name in ("105", "107a", "110b", "111", "112", "113")]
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


def fixture_traits():
    tables = np.ones((290, 21), dtype=float)
    day = 273
    ids = np.array([f"{i:06d}.SZ" for i in range(21)])
    history = np.arange(1, 291)[:, None]
    tilt = np.linspace(.001, .01, len(ids))[None, :]
    ret = np.where(history % 3 == 0, 0, np.where(history % 3 == 1, .01 + tilt, -.013 + tilt / 3))
    close = 100 * np.cumprod(1 + ret, axis=0)
    volume = tables * 100 + history * tilt
    trusted = tables.astype(bool)
    from types import SimpleNamespace
    tape = SimpleNamespace(ids=tuple(ids), dates=("2022-01-01",) * len(close), close=close)
    market = SimpleNamespace(ids=ids, trusted=trusted, amp=volume, amount=volume,
                             regime_masks=(np.ones(21, bool), np.zeros(21, bool), np.zeros(21, bool)))
    before = Observations.build(close, volume, trusted)
    result = project(tape, market, before, day)
    raw, (valid, up, down) = before.values(day - 271, day - 19, 168, 40)
    check_ret = close[day - 271:day - 19, 0] / close[day - 272:day - 20, 0] - 1
    check_vol = volume[day - 271:day - 19, 0]
    check = np.log([check_vol[check_ret > 0].mean() / check_vol[check_ret < 0].mean(),
                    check_ret[check_ret > 0].mean() / -check_ret[check_ret < 0].mean()])
    require(np.allclose(raw[:, 0], check) and valid[0] == 252 and up[0] == down[0] == 84, "T1 formula/support")
    require(result.eligible.all() and result.max_corr < 1e-10 and np.all(np.std(result.scores, axis=1) > 0),
            "T1 did not test both nonconstant orthogonal DNA signals")
    close[day - 19:], volume[day - 19:] = 9876., 5432.
    after = project(tape, market, Observations.build(close, volume, trusted), day)
    require(np.array_equal(result.scores, after.scores), "T1 shock after window end changed scores")
    invalid, _ = before.values(2, 40, 168, 40)
    require(np.isnan(invalid).all(), "T1 invalid 168/40 thresholds")
    return {"max_corr": result.max_corr, "fixture_qualified_members": int(result.eligible.sum()),
            "direct_formula_comparison": True, "post_d20_shock_invariant": True}


def fixture_rank():
    recipients, groups = within_events(np.arange(8), np.array([0, 0, 0, 1, 1, 1, 1, 2]), 3)
    scores = np.array((np.arange(7), np.arange(7)[::-1]))
    left, right = (allocations(scores, recipients, groups, rng()) for _ in range(2))
    require(recipients.tolist() == list(range(7)) and len(left) == 2, "T2 matched singleton policy")
    for (p, fake), (p2, fake2) in zip(left, right, strict=True):
        require(all(np.array_equal(x, y) for x, y in zip((*p, *fake), (*p2, *fake2), strict=True))
                and all(bucket.shape[0] == DERANGEMENTS and len(own) == bucket.shape[1]
                        for own, bucket in zip(p, fake, strict=True)), "T2 match/seed parity")
    return {"seed_replayed": SEED, "replicate_count": DERANGEMENTS, "symmetric_singleton": 1}


def percent(value):
    return f"{value:+.4%}" if value is not None else "缺证"


def number(value):
    return f"{value:.6g}" if value is not None else "缺证"


def range_text(ci, formatter):
    return "[" + ", ".join(map(formatter, ci)) + "]" if ci is not None else "缺证"


def effect(row, formatter=percent):
    return (f"{formatter(row['estimate'])} {range_text(row['ci95'], formatter)}"
            f" / {range_text(row.get('stock_cluster_ci95'), formatter)}")


def report(payload):
    identity, outcomes, verdict = (payload[k] for k in ("stage1", "stage2", "decisions"))
    lines = ["# ACT-114｜D3 与 D8 望远镜盲测", "",
             "研究范围为 3,875 只验签允许池和 2020–2023 年入场，使用签名后复权日线。",
             "",
             "## 跨季度身份持续性", "",
             "|DNA|IC / 2 季度 95% CI|正向季|IC 超额 X|EB B−P / 时间、按股区间|EB X−P / 时间、按股区间|",
             "|---|---|---:|---|---|---|"]
    for key in TRAITS:
        row = identity[key]
        ic = row["ic"]
        lines.append(f"|{key}|{number(ic['estimate'])} {range_text(ic['ci95'], number)}|"
                     f"{row['positive_quarters']}/15|{number(row['ic_excess_x']['estimate'])} "
                     f"{range_text(row['ic_excess_x']['ci95'], number)}|"
                     f"{effect(row['eb_effects']['B_minus_P'], number)}|{effect(row['eb_effects']['X_minus_P'], number)}|")
    corr = payload["correlation"]
    lines += ["", f"日等权横截面 Spearman，三轴共同支持 {corr['scored_days']} 日／{corr['stock_dates']:,} 股票日。",
              "", f"|DNA|{TRAITS[0]}|{TRAITS[1]}|{D2A}|", "|---|---:|---:|---:|"]
    for i, key in enumerate((*TRAITS, D2A)):
        matrix = corr["mean_matrix"]
        row = matrix[i] if matrix is not None else [None] * 3
        lines.append(f"|{key}|" + "|".join(map(number, row)) + "|")
    lines += ["", "## 事件结果｜40bp", "",
              "P−X 表格给出点估计、时间块区间／按股区间及正向年数。T+5 全池为主。",
              "", "|DNA|事件|分层/期限|Q5−Q1|P−X|正向年|评分日|",
              "|---|---|---|---:|---|---:|---:|"]
    for key, event, (scope, h) in product(TRAITS, EVENTS, LAYOUT):
        row = outcomes[key][event][scope][f"T{h}"]
        contrasts = row["contrasts"]
        lines.append(f"|{key.split('_')[0]}|{event}|{scope}/T+{h}|{percent(contrasts['Q5_minus_Q1']['estimate'])}|"
                     f"{effect(contrasts['P_minus_X'])}|{row['positive_years']}/4|{row['coverage']['days_scored']}|")
    lines += ["", "## 小盘 T+5 绝对结果", "",
              "行内为 Q5／全匹配样本／Q1，收益按日等权，胜率及 ES05 为逐笔。",
              "", "|DNA|事件|分层|净均值|胜率|ES05|", "|---|---|---|---|---|---|"]
    for key, event, scope in product(TRAITS, EVENTS, STRATA[1:]):
        a = outcomes[key][event][scope]["T5"]["absolute_40bp"]
        rendered = ["/".join(percent(a[leg][field]) for leg in ("Q5", "ALL", "Q1"))
                    for field in ("mean_daily", "win_rate", "ES05_per_trade")]
        lines.append(f"|{key.split('_')[0]}|{event}|{scope}|" + "|".join(rendered) + "|")
    lines += ["", "## 裁决与边界", ""]
    for key in TRAITS:
        row = verdict[key]
        lines.append(f"- {key} → {row['verdict']}，阶段一 {'通过' if row['stage1_pass'] else '未通过'}，"
                     f"阶段二达标事件 {', '.join(row['stage2_pass_events']) or '无'}。")
    combo = payload["combination"]
    if combo["status"] == "NOT_RUN":
        lines.append("- 未有 DNA 同时通过两关，复合分检验依合同门禁未运行。")
    else:
        for key, scopes in combo["E_SURGE_T5"].items():
            for scope, cell in scopes.items():
                lines.append(f"- {key} 与 D2A 等权复合在 {scope} 的配对增量 P−X "
                             f"{percent(cell['delta_P_minus_X'])} {range_text(cell['ci95'], percent)} / "
                             f"{range_text(cell['stock_ci95'], percent)}。")
    provenance = payload["provenance"]
    open_audit = provenance["event_plan_audit"]
    lines += ["", "低成交额与高振幅使用 ACT-111/112 同制度滞后分档。绝对现金流使用开盘和固定期限收盘代理。",
              "缺开盘按继承的零收益代理，实际停牌及成交状态缺证。各事件内 10 日无重叠，"
              f"另有 {provenance['holding_window_audit']['independent_policy_cross_overlap_pairs']:,} 对跨政策窗口重叠。",
              f"计划级缺开盘为 {open_audit['E_SURGE']['unfilled_missing_open']:,}／"
              f"{open_audit['E_PULLBACK']['unfilled_missing_open']:,}，未知退出按日同步剔除。"
              "分层、逐年、分母和随机对照细节见摘要。",
              "结果限于历史样本的研究用途。横截面相关矩阵描述共变，多个端点未作多重检验校正。",
              "", "FIT=0/291，2024+ 解码 0 B，分钟读取 0，PFT V4 接触 0。", ""]
    return "\n".join(lines)


def fixture_report():
    null_effect = {"estimate": None, "ci95": None, "stock_cluster_ci95": None}
    leg = {"mean_daily": None, "win_rate": None, "ES05_per_trade": None}
    identity = {key: {"ic": null_effect, "positive_quarters": 0, "ic_excess_x": null_effect,
                      "eb_effects": {"B_minus_P": null_effect, "X_minus_P": null_effect}} for key in TRAITS}
    row = {"contrasts": {"P_minus_X": null_effect, "Q5_minus_Q1": null_effect}, "positive_years": 0,
           "coverage": {"days_scored": 0}, "absolute_40bp": dict.fromkeys(("Q5", "ALL", "Q1"), leg)}
    outcomes = {key: {event: {scope: {f"T{h}": row for s, h in LAYOUT if s == scope}
                              for scope in STRATA} for event in EVENTS} for key in TRAITS}
    mock = {"stage1": identity, "stage2": outcomes, "decisions": decisions(identity, outcomes),
            "correlation": {"scored_days": 0, "stock_dates": 0, "mean_matrix": None},
            "combination": {"status": "NOT_RUN"}, "provenance": {"event_plan_audit": {
                event: {"unfilled_missing_open": 0} for event in EVENTS},
                "holding_window_audit": {"independent_policy_cross_overlap_pairs": 0}}}
    require("KILL_NO_OUTCOME" in report(json.loads(json.dumps(mock))) and "40bp" in report(mock),
            "T2 render/preflight")
    mock["combination"] = {"status": "COMPLETE", "E_SURGE_T5": {
        TRAITS[0]: {"FULL": {"delta_P_minus_X": .001, "ci95": [.0001, .002], "stock_ci95": [.0002, .002]}}}}
    require("+0.1000%" in report(mock), "T2 composite report branch")


def run():
    start = monotonic()
    contract = json.loads(SOP.read_bytes())
    require((contract["documentId"], contract["revisionId"]) == (SOP_ID, SOP_REVISION), "ACT114 contract revision drift")
    require(json.loads(METHODS.read_bytes()) == METHOD, "ACT114 pre-decode method freeze drift")
    inherited = read_signed(ANCHOR, ANCHOR_BYTES, ANCHOR_SHA)["provenance"]
    ids, pool = roster()
    pins = source_pins()
    fence = DailyAssetFence(ids)
    traits = fixture_traits()
    fixture_clock()
    match = fixture_rank()
    fixture_report()
    qa = inherited_fixtures(pool, pins, fence)
    qa.update(asymmetry=traits, act114_matched_rank=match, opening_clock="ACT111_SHOCK_PASS", renderer="BOTH_BRANCHES_PASS")
    write(EVIDENCE["fixtures"], qa)
    print("T1_T3=3/3 PASS BEFORE_NUMERIC_DECODE", flush=True)
    days = calendar()
    daily = {}
    tape, opening = read_with_opening_view(days, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), daily,
                                           lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    boundary = daily["market_source_boundary"]
    require(tape.ids == ids and tape.dates == days and daily["archive_primary_members"] == 3875
            and (boundary["first"], boundary["last"], boundary["later_decoded_bytes"]) == (FIRST, LAST, 0),
            "ACT114 daily scope drift")
    daily["daily_asset_fence"] = fence.identity()
    require(fence.denied == len(READ_DIRS) and fence.opened <= fence.allowed, "ACT114 asset fence breach")
    write(EVIDENCE["daily_authority"], daily)
    market = prepare(tape, opening)
    plans, audit, overlap = plan(tape, market)
    require(audit == inherited["event_plan_audit"] and overlap == inherited["holding_window_audit"],
            "ACT114 ACT113 exact event-plan anchor mismatch")
    anchor = {"act113_summary_sha256": ANCHOR_SHA, "state": "EXACT_EVENT_PLAN",
              "event_plan_audit": audit, "holding_window_audit": overlap}
    write(EVIDENCE["anchor"], anchor)
    print("ACT113_EVENT_PLAN=EXACT", flush=True)
    observations = Observations.build(tape.close, tape.volume, market.trusted)
    progress = lambda message: print(message, flush=True)
    identity = stage1(tape, market, observations, progress)
    outcomes, corr, support, singletons = stage2(tape, market, observations, plans, progress)
    result = decisions(identity, outcomes)
    combo = combination(tape, market, observations, plans,
                        tuple(key for key in TRAITS if result[key]["verdict"] == "SUPPORT_SECOND_DNA"))
    require(support["deranged_cohort_draws"] > 0 and corr["scored_days"] > 0, "ACT114 missing donor/correlation support")
    inventory = {PROFILE.name: {"bytes": PROFILE.stat().st_size, "sha256": digest(PROFILE)}}
    payload = {"task": "ACT-114", "status": "SUCCESS", "fixtures": qa, "governance": GOVERNANCE,
               "sop": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)}, "method": METHOD,
               "method_sha256": digest(METHODS), "seed": SEED, "permutations": DERANGEMENTS, "bootstrap_replicates": RESAMPLES,
               "stage1": identity, "stage2": outcomes, "correlation": corr, "decisions": result, "combination": combo,
               "provenance": {"pool": pool, "source_pins": pins, "calendar_sha256": INPUTS["master.json"][2], "local_daily": daily,
                              "act113_anchor": anchor["state"], "act113_sha256": ANCHOR_SHA,
                              "event_plan_audit": audit, "holding_window_audit": overlap, "stage2_support": support,
                              "singleton_dropped_stock_dates_pre_horizon": singletons},
               "local_cleanup": {"status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
                                 "disposable_dir": "temp_cache", "disposable_names": sorted(inventory),
                                 "pre_upload_inventory": inventory},
               "wall_seconds": monotonic() - start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
               "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}
    rendered = report(payload)
    write(OUTPUTS["summary"], payload)
    with OUTPUTS["report"].open("x", encoding="utf-8") as stream:
        stream.write(rendered)
    saved = json.loads(OUTPUTS["summary"].read_bytes())
    require(decisions(saved["stage1"], saved["stage2"]) == result
            and report(saved) == OUTPUTS["report"].read_text(encoding="utf-8"), "ACT114 saved decision/report parity")
    artifacts = {file.name: {"bytes": file.stat().st_size, "sha256": digest(file)} for file in OUTPUTS.values()}
    write(EVIDENCE["artifacts"], artifacts)
    print(json.dumps({"decisions": result, "seconds": payload["wall_seconds"],
                      "peak_rss_bytes": payload["peak_rss_bytes"], "artifacts": artifacts}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--profile", action="store_true")
    options.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT114_QGQM_D3_D8_TELESCOPE_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "ACT114 source or bytecode scope")
    if args.profile:
        print(profile_text())
    elif args.freeze:
        write(METHODS, METHOD)
    else:
        run()


if __name__ == "__main__":
    main()
