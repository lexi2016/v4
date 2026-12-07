"""Frozen ACT-134 ablations and scope-aware economic evidence."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from features import load_market, make_features, tactical
from inputs import CUTOFF, HOLDOUT_START, WORK, digest
from metrics import correlation, daily_sharpe, measures
from routes import hysteresis, portfolio_plan, route_view, score_view, single, tactical_plan
from settlement import COSTS, Execution, settle, settle_standalone

TRACKS = ("B1", "PFT", "TC", "V4")
MISSING_SCORE = "MISSING_EXTERNAL_SCORE_FILE"
NO_REGIME = "CANNOT_CONFIRM_CAUSAL_R1_R7"
INCOMPLETE = "CANNOT_CONFIRM_REQUIRED_EVIDENCE"
KILL_DEV = "KILL_STAGE1_GATE"
PASS_DEV = "PASS_STAGE1_GATE"


@dataclass
class Context:
    market: object
    regimes: np.ndarray
    confirmed: np.ndarray
    has_regimes: bool
    scale: np.ndarray | None
    execution: Execution
    score: dict
    feature_counts: dict
    stage: int
    evidence: dict

    def run(self, name, plan, cost, *, integrated=False):
        start = 0 if self.stage == 1 else self.market.sessions.get_loc(pd.Timestamp(HOLDOUT_START))
        if integrated:
            return settle(self.market, self.execution, plan, self.regimes, name, cost,
                          start=start, integrated=True)
        return settle_standalone(self.market, self.execution, plan, self.regimes, name, cost,
                                 start=start, number_of_sleeves=plan.funding_horizon)


def prepare(pins, stage, needed=None, *, alternative_requested=False):
    evidence = {}
    market = load_market(pins, stage, evidence)
    features = make_features(market)
    valid = np.isfinite(features).sum(axis=(0, 1))
    from features import FEATURES
    feature_counts = dict(zip(FEATURES, valid.tolist(), strict=True))
    regimes = route_view("regime", pins["regime"], market, stage, evidence)
    has_regimes = regimes is not None
    if regimes is None:
        regimes = np.zeros(len(market.sessions), dtype=np.int8)
    scale = route_view("index", pins["index"], market, stage, evidence)
    score = {}
    if needed is None or any(name in needed for name in ("B1", "V4")):
        score["b1_base"] = score_view("b1", pins["b1"], market, stage, evidence, features)
        score["b1_edge"] = score_view("b1", pins["b1"], market, stage, evidence, features, gate="edge")
    if has_regimes and (needed is None or any(name in needed for name in ("PFT", "V4"))):
        score["pft_base"] = score_view("old28", pins["old28"], market, stage, evidence, features)
        score["pft_gate"] = score_view("old28", pins["old28"], market, stage, evidence, features, gate="fip")
    if has_regimes and (needed is None or any(name in needed for name in ("TC", "V4"))):
        score["tc_core"], feature_counts["3A_coverage"] = tactical(market, features, regimes)
        if alternative_requested:
            score["tc_alt"], feature_counts["3B_coverage"] = tactical(market, features, regimes, dtow=True)
    if needed is None or "TC" in needed:
        score["v15"] = score_view("v15", pins["v15"], market, stage, evidence, features)
    return Context(market, regimes, hysteresis(regimes), has_regimes, scale,
                   Execution(market), score, feature_counts, stage, evidence), features


def match_score_dates(ctx, books):
    if not books or any(book is None for book in books):
        return None
    matched = set.intersection(*(set(book) for book in books))
    return set(day for day in matched if day < ctx.market.signal_stop)


def economy(result, *, regime=None, tried=None):
    if result is None:
        return {}
    return measures(result, signal_regime=regime, tried=tried)


def at(result, field):
    return result.get(field)


def compare(first, second, field):
    a, b = at(first, field), at(second, field)
    return a - b if a is not None and b is not None else None


def is_observed(*details):
    return all(data and data.get("path_status") == "COMPLETE" and data.get("completed_trades", 0) > 0
               for data in details)


def has_at_least(value, threshold):
    return value is not None and value >= threshold


def has_above(value, threshold):
    return value is not None and value > threshold


def has_less(value, threshold):
    return value is not None and value < threshold


def trial(ctx, runs, name, plan, costs=(60,), *, integrated=False):
    current = {}
    for cost in costs:
        result = ctx.run(name, plan, cost, integrated=integrated)
        runs[name, cost] = result
        current[cost] = result
    return current


def criterion(value, rule, threshold, confirmable=True):
    predicate = {"ge": has_at_least, "gt": has_above, "lt": has_less}[rule]
    status = ("CANNOT_CONFIRM" if not confirmable or value is None
              else "PASS" if predicate(value, threshold) else "FAIL")
    return {"status": status, "value": value, "operator": rule, "threshold": threshold}


def combine(criteria):
    states = {item["status"] for item in criteria.values()}
    return KILL_DEV if "FAIL" in states else INCOMPLETE if "CANNOT_CONFIRM" in states else PASS_DEV


def b1_ablation(ctx, runs, choices, report, winners):
    base = ctx.score.get("b1_base")
    edge = ctx.score.get("b1_edge")
    if base is None:
        report["B1"] = {"status": MISSING_SCORE}
        return
    plan = lambda book, h, renew=False, scale=None: single("B1", book, h, renew=renew, scale=scale)
    baseline = trial(ctx, runs, "B1-59_H5", plan(base, 5), (0, 60))
    h10plain = trial(ctx, runs, "B1_H10_NO_NTB", plan(base, 10), (0, 60))
    h5 = trial(ctx, runs, "B1_H5_NTB", plan(base, 5, True), (0, 60))
    h10 = trial(ctx, runs, "B1_H10_NTB", plan(base, 10, True), (0, 60))
    h5_stats, h10_stats = economy(h5[60]), economy(h10[60])
    delta = compare(h5_stats, h10_stats, "sharpe")
    ntb_horizon = 5 if has_above(delta, 0) else 10
    picked = h5 if ntb_horizon == 5 else h10
    no_ntb = baseline if ntb_horizon == 5 else h10plain
    ntb_improvement = compare(economy(picked[60]), economy(no_ntb[60]), "annualized")
    annual_base, annual_ntb = economy(no_ntb[0]).get("annualized"), economy(picked[0]).get("annualized")
    degradation = 1 - annual_ntb / annual_base if annual_base and annual_base > 0 and annual_ntb is not None else None
    renew = (is_observed(h5_stats, h10_stats, economy(no_ntb[60]))
             and has_at_least(ntb_improvement, .015) and degradation is not None and degradation <= .30)
    horizon = ntb_horizon if renew else 10
    unscaled = trial(ctx, runs, "B1_EDGE", plan(edge, horizon, renew))[60]
    scale = ctx.scale
    vol_improvement = vol_delta_sharpe = None
    use_vol = False
    if scale is not None:
        scaled = trial(ctx, runs, "B1_EDGE_VOL", plan(edge, horizon, renew, scale))[60]
        a, b = economy(scaled), economy(unscaled)
        vol_improvement, vol_delta_sharpe = compare(a, b, "max_dd"), compare(a, b, "sharpe")
        use_vol = (is_observed(a, b) and has_at_least(vol_improvement, .05)
                   and has_at_least(vol_delta_sharpe, 0))
    choices["b1"] = {"horizon": horizon, "renew": renew, "vol": use_vol}
    best = trial(ctx, runs, "B1-60", plan(edge, horizon, renew, scale if use_vol else None), COSTS)
    winners["B1"] = best
    m, ref = economy(best[60]), economy(baseline[60])
    turn, turn_ref = m.get("annual_turnover"), ref.get("annual_turnover")
    drop = 1 - turn / turn_ref if turn_ref and turn is not None else None
    evidence = is_observed(m, ref)
    criteria = {"annualized": criterion(m.get("annualized"), "ge", .08, is_observed(m)),
                "max_dd": criterion(m.get("max_dd"), "gt", -.30, is_observed(m)),
                "turnover_drop_vs_baseline": criterion(drop, "ge", .35, evidence)}
    report["B1"] = {"status": combine(criteria), "criteria": criteria, "annual_turnover_drop": drop,
                    "ntb_net_annual_improvement": ntb_improvement, "ntb_gross_degradation": degradation,
                    "vol_drawdown_improvement": vol_improvement, "vol_sharpe_change": vol_delta_sharpe,
                    "baseline": ref, "final": m}


def pft_ablation(ctx, runs, pins, choices, report, winners):
    if pins["old28"]["status"] != "ADMITTED":
        report["PFT"] = {"status": MISSING_SCORE}
        return
    if not ctx.has_regimes:
        report["PFT"] = {"status": NO_REGIME}
        return
    raw = ctx.score["pft_base"]
    gate = ctx.score["pft_gate"]
    state = ctx.confirmed
    base = single("PFT", raw, 5, state=state, weights={1: 1})
    r1 = single("PFT", gate, 5, state=state, weights={1: 1})
    r2 = single("PFT", gate, 5, state=state, weights={1: 1, 2: .5})
    base_run = trial(ctx, runs, "OLD28_R1_ONLY_UNSCREENED", base)[60]
    r1_run = trial(ctx, runs, "PFT_R1_ONLY_GATED", r1)[60]
    r2_run = trial(ctx, runs, "PFT_R1_R2_GATED", r2)[60]
    a, b = economy(r2_run), economy(r1_run)
    lift, dd_delta = compare(a, b, "sharpe"), compare(a, b, "max_dd")
    keep = is_observed(a, b) and has_at_least(lift, .08) and has_at_least(dd_delta, -.03)
    choices["pft"] = {"route": "R1_R2_HYST" if keep else "R1_ONLY"}
    best = trial(ctx, runs, "PFT-FINAL", r2 if keep else r1, COSTS)
    winners["PFT"] = best
    m, ref = economy(best[60], regime={1}), economy(base_run, regime={1})
    gain = compare(m, ref, "p5")
    complete_regime = report.get("regime_complete", False)
    criteria = {"r1_proxy_trade_expectancy": criterion(m.get("expectancy"), "ge", .014, complete_regime),
                "r1_proxy_trade_p5_lift": criterion(gain, "ge", .01, complete_regime)}
    report["PFT"] = {"status": combine(criteria), "criteria": criteria, "r2_sharpe_lift": lift,
                     "r2_max_dd_change": dd_delta, "r1_p5_improvement": gain, "baseline_r1": ref, "final_r1": m}


def tc_ablation(ctx, runs, choices, report, winners, features):
    if not ctx.has_regimes:
        report["TC"] = {"status": NO_REGIME, "3A_feature_calculation": "COMPLETE_NO_ROUTE",
                        "3B_status": "NOT_TRIGGERED_NO_ATTESTED_R3"}
        return
    core = ctx.score["tc_core"]
    tc_plan = lambda alt, branch: tactical_plan(core, alt, ctx.regimes, {"r3": branch})
    route = {"disable": "DISABLED", "keep": "CORE_3A"}
    core_run = trial(ctx, runs, "TC_3A", tc_plan(None, route["keep"]))[60]
    r3 = economy(core_run, regime={3})
    r3_e = r3.get("expectancy")
    branch = route["keep"]
    alternative_evidence = {"status": "NOT_TRIGGERED_R3_3A_PASSED"}
    if r3_e is None or r3_e <= .0025:
        branch = route["disable"]
        if r3_e is None:
            alternative_evidence = {"status": "R3_3A_UNKNOWN_TRIGGER"}
        else:
            alt, coverage = tactical(ctx.market, features, ctx.regimes, dtow=True)
            ctx.score["tc_alt"] = alt
            ctx.feature_counts["3B_coverage"] = coverage
            tests = {}
            accepted = {}
            for h in (5, 10):
                label = f"DTOW_H{h}"
                proposal = tc_plan(alt, label)
                def isolated_r3(day):
                    return proposal(day) if ctx.regimes[day] == 3 else ()
                isolated_r3.funding_horizon = h
                result = trial(ctx, runs, f"TC_3B_{label}", isolated_r3)[60]
                stats = economy(result, regime={3})
                corr = correlation(result, winners.get("B1", {}).get(60))
                value = stats.get("expectancy")
                good = (is_observed(stats) and has_above(value, 0) and corr["status"] == "COMPLETE"
                        and corr["value"] <= .30)
                if good:
                    accepted[label] = stats
                status = ("SURVIVED_3B" if good else "TOMBSTONE"
                          if value is not None and value <= 0 or has_above(corr["value"], .30)
                          else INCOMPLETE)
                tests[label] = {"status": status, "r3": stats, "b1_corr": corr}
            if accepted:
                branch = max(accepted, key=lambda label: (accepted[label]["expectancy"], label == "DTOW_H10"))
            alternative_evidence = {"status": "TESTED", "arms": tests}
    choices["tc"] = {"r3": branch, "r4": "CORE_3A"}
    plan = tc_plan(ctx.score.get("tc_alt"), branch)
    best = trial(ctx, runs, "TC_V2.0_R3R4", plan, COSTS)
    winners["TC"] = best
    m = economy(best[60], regime={3, 4})
    b1 = correlation(best[60], winners.get("B1", {}).get(60))
    pft = correlation(best[60], winners.get("PFT", {}).get(60))
    complete_regime = report.get("regime_complete", False)
    criteria = {"r3r4_proxy_trade_expectancy": criterion(m.get("expectancy"), "gt", .0025, complete_regime),
                "b1_daily_correlation": criterion(b1["value"], "lt", .30, b1["status"] == "COMPLETE"),
                "pft_daily_correlation": criterion(pft["value"], "lt", .30, pft["status"] == "COMPLETE")}
    report["TC"] = {"status": combine(criteria), "criteria": criteria,
                    "3A_R3": r3, "3B": alternative_evidence,
                    "final_r3r4": m, "correlation_b1": b1, "correlation_pft": pft}


def v4_ablation(ctx, runs, choices, report, winners):
    if ctx.scale is None:
        report["V4"] = {"status": "MISSING_FULL_COVERAGE_BROAD_INDEX"}
        return
    if not all(name in winners for name in ("B1", "PFT", "TC")) or not ctx.has_regimes:
        report["V4"] = {"status": INCOMPLETE}
        return
    scores = ctx.score
    args = (ctx.confirmed, ctx.regimes, ctx.scale, scores["b1_edge"], scores["pft_gate"],
            scores["tc_core"], scores.get("tc_alt"), choices)
    base = trial(ctx, runs, "V4_R1_VOL", portfolio_plan(*args, False), integrated=True)[60]
    exempt = trial(ctx, runs, "V4_R1_VOL_EXEMPT", portfolio_plan(*args, True), integrated=True)[60]
    a, b = economy(exempt), economy(base)
    exempt_selected = is_observed(a, b) and has_above(compare(a, b, "sharpe"), 0)
    choices["v4"] = {"r1_exempt_vol": exempt_selected}
    best = trial(ctx, runs, "V4_10SLOT", portfolio_plan(*args, exempt_selected), COSTS, integrated=True)
    winners["V4"] = best
    comparison = []
    for (name, cost), result in runs.items():
        if cost == 60 and name not in ("V4_10SLOT", "B1-60", "PFT-FINAL", "TC_V2.0_R3R4"):
            value = daily_sharpe(result.curve.observed_daily_return.to_numpy())
            if value is not None:
                comparison.append(value)
    m = economy(best[60], tried=comparison)
    lifts = {name: compare(m, economy(winners[name][60]), "sharpe") for name in ("B1", "PFT", "TC")}
    evidence = (is_observed(m, *(economy(winners[name][60]) for name in ("B1", "PFT", "TC")))
                and all(report[name]["status"] == PASS_DEV for name in ("B1", "PFT", "TC"))
                and len(comparison) >= 2 and m.get("dsr") is not None)
    criteria = {f"sharpe_lift_vs_{name}": criterion(lift, "ge", .15, evidence)
                for name, lift in lifts.items()}
    criteria["dsr"] = criterion(m.get("dsr"), "gt", .95, evidence)
    report["V4"] = {"status": combine(criteria), "criteria": criteria, "final": m, "sharpe_lifts": lifts,
                    "r1_exemption_sharpe_lift": compare(a, b, "sharpe"), "dsr_trial_count": len(comparison)}


def ablate(ctx, pins, features):
    runs, choices, winners = {}, {}, {}
    decisions = {"regime_complete": ctx.has_regimes
                 and not (ctx.regimes[:ctx.market.signal_stop] == 0).any()}
    b1_ablation(ctx, runs, choices, decisions, winners)
    pft_ablation(ctx, runs, pins, choices, decisions, winners)
    tc_ablation(ctx, runs, choices, decisions, winners, features)
    v4_ablation(ctx, runs, choices, decisions, winners)
    if ctx.score.get("v15") is not None:
        trial(ctx, runs, "TC_V1.5_BENCHMARK_H10", single("V15", ctx.score["v15"], 10), COSTS)
    return runs, choices, decisions, winners
