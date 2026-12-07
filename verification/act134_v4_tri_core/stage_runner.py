"""Bind releases and output evidence for the development and one-shot stages."""
import hashlib
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from deliverables import (FREEZE, SCORES, STAGE2_STARTED, freeze_spec, output_tables, receipt,
                          scorefile, source_hashes, utc, write_report)
from inputs import (CONTROLLER, DISPATCH_SHA, WORK, canonical, digest, read_json, save_json,
                    sources)
from metrics import correlation, measures
from research import (TRACKS, ablate, compare, has_above, has_at_least, has_less, is_observed,
                      prepare, trial)
from routes import portfolio_plan, single, tactical_plan
from settlement import COSTS

DEV_RELEASE = CONTROLLER / "STAGE1_RELEASE.json"
HOLDOUT_RELEASE = CONTROLLER / "STAGE2_RELEASE.json"


def seal(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def check_stage1_release():
    release = read_json(DEV_RELEASE)
    if (release.get("task") != "ACT-134" or release.get("stage") != 1
            or release.get("dispatch_sha256") != DISPATCH_SHA or release.get("authorized") is not True):
        raise RuntimeError("No authenticated controller Stage 1 release")
    for row in release["receipts"]:
        path = CONTROLLER / row["name"]
        if path.parent != CONTROLLER or digest(path) != row["sha256"]:
            raise RuntimeError(f"Controller evidence seal mismatch: {path}")


def stage1(network):
    check_stage1_release()
    if FREEZE.exists() or STAGE2_STARTED.exists():
        raise RuntimeError("ACT134 stage already frozen/started")
    pins = sources()
    ctx, features = prepare(pins, 1)
    print("Stage 1 loaded bounded quotes and features", ctx.market.signal_stop, flush=True)
    runs, choices, decisions, winners = ablate(ctx, pins, features)
    del features
    freeze = freeze_spec(ctx, pins, choices, decisions, runs)
    assert freeze["post_2021_rows_read_in_stage1"] == 0 and not network
    freeze["tactical_score_export"] = scorefile(ctx, choices)
    output_tables(runs, winners, 1, decisions)
    save_json(FREEZE, freeze)
    write_report(freeze)
    receipt(freeze)
    print("STAGE1_FROZEN", freeze["frozen_dict_sha256_before_stage2"],
          {name: decisions[name]["status"] for name in TRACKS}, flush=True)


def holdout_context():
    release = read_json(HOLDOUT_RELEASE)
    freeze = read_json(FREEZE)
    fixed = freeze["frozen_dictionary"]
    frozen_sha = freeze["frozen_dict_sha256_before_stage2"]
    if not fixed["admitted_tracks"]:
        raise RuntimeError("All ACT134 tracks gated out; blind run prohibited")
    if (release.get("task") != "ACT-134" or release.get("stage") != 2
            or release.get("authorized") is not True
            or release.get("frozen_dict_sha256") != frozen_sha
            or release.get("stage1_file_sha256") != digest(FREEZE)
            or release.get("admitted_tracks") != fixed["admitted_tracks"]
            or release.get("review_sha256") != digest(CONTROLLER / "ACT134_INDEPENDENT_REVIEW.md")
            or frozen_sha != seal(fixed) or fixed["sources"] != source_hashes()
            or fixed["inputs"] != sources()):
        raise RuntimeError("ACT134 one-shot authorization or immutable seal mismatch")
    marker = {"task": "ACT-134", "start_utc": utc(), "frozen_dict_sha256": frozen_sha,
              "admitted_tracks": fixed["admitted_tracks"], "release_sha256": digest(HOLDOUT_RELEASE)}
    with STAGE2_STARTED.open("xb") as out:
        out.write(canonical(marker))
        out.flush()
        import os
        os.fsync(out.fileno())
    return freeze, fixed


def unchanged_after_stage2(freeze, fixed, network):
    if (network or seal(fixed) != freeze["frozen_dict_sha256_before_stage2"]
            or fixed["sources"] != source_hashes() or fixed["inputs"] != sources()):
        raise RuntimeError("One-shot post-run integrity assertion failed")


def test_winners(ctx, eligible, locked):
    runs, winners = {}, {}
    score = ctx.score
    b1 = locked.get("b1")
    pft = locked.get("pft")
    if "B1" in eligible:
        chosen = single("B1", score["b1_edge"], b1["horizon"], renew=b1["renew"],
                        scale=ctx.scale if b1["vol"] else None)
        winners["B1"] = trial(ctx, runs, "B1-60", chosen, COSTS)
        trial(ctx, runs, "B1-59_H5", single("B1", score["b1_base"], 5))
    if "PFT" in eligible:
        weights = {1: 1, 2: .5} if pft["route"] == "R1_R2_HYST" else {1: 1}
        chosen = single("PFT", score["pft_gate"], 5, state=ctx.confirmed, weights=weights)
        winners["PFT"] = trial(ctx, runs, "PFT-FINAL", chosen, COSTS)
        if pft["route"] == "R1_R2_HYST":
            r1_ref = single("PFT", score["pft_gate"], 5, state=ctx.confirmed, weights={1: 1})
            trial(ctx, runs, "PFT_R2_FROZEN_R1_REFERENCE", r1_ref)
    if "TC" in eligible:
        chosen = tactical_plan(score["tc_core"], score.get("tc_alt"), ctx.regimes, locked["tc"])
        winners["TC"] = trial(ctx, runs, "TC_V2.0_R3R4", chosen, COSTS)
        if score.get("v15") is not None:
            trial(ctx, runs, "TC_V1.5_BENCHMARK_H10", single("V15", score["v15"], 10), COSTS)
    if "V4" in eligible:
        args = (ctx.confirmed, ctx.regimes, ctx.scale, score["b1_edge"], score["pft_gate"],
                score["tc_core"], score.get("tc_alt"), locked)
        chosen = portfolio_plan(*args, locked["v4"]["r1_exempt_vol"])
        winners["V4"] = trial(ctx, runs, "V4_10SLOT", chosen, COSTS, integrated=True)
    return runs, winners


def outcome(good, kill, evidence):
    return ("KILL" if kill and evidence else "GO" if good and evidence
            else "NO_GO" if evidence else "CANNOT_CONFIRM")


def classify_test(runs, winners, locked):
    out = {}
    b1 = winners.get("B1", {}).get(60)
    pft = winners.get("PFT", {}).get(60)
    if b1 is not None:
        ref = runs["B1-59_H5", 60]
        a, b = measures(b1), measures(ref)
        p5 = compare(a, b, "p5")
        good = (has_above(a.get("annualized"), .03) and has_at_least(a.get("sharpe"), .40)
                and has_above(a.get("max_dd"), -.30) and has_at_least(p5, .008))
        kill = (a["annualized"] is not None and a["annualized"] <= 0) or (
            a["max_dd"] is not None and a["max_dd"] <= -.35)
        out["B1"] = {"status": outcome(good, kill, is_observed(a, b)), "risk": a, "p5_improvement": p5}
    if pft is not None:
        a, r1 = measures(pft), measures(pft, signal_regime={1})
        good = (has_at_least(a.get("annualized"), .05) and has_above(a.get("max_dd"), -.22)
                and has_above(a.get("median_trade"), 0))
        kill = has_less(r1.get("expectancy"), .008)
        ref = runs.get(("PFT_R2_FROZEN_R1_REFERENCE", 60))
        other = measures(ref) if ref is not None else None
        r2_sharpe = compare(a, other, "sharpe") if other is not None else None
        kill |= has_less(r2_sharpe, 0)
        evidence = is_observed(a, r1) and (other is None or (is_observed(other) and r2_sharpe is not None))
        out["PFT"] = {"status": outcome(good, kill, evidence),
                      "risk": a, "r1": r1, "r2_sharpe_change": r2_sharpe}
    if "TC" in winners:
        tc = winners["TC"][60]
        a = measures(tc, signal_regime={3, 4})
        corr = correlation(tc, b1)
        good = has_above(a.get("annualized"), .04) and has_at_least(a.get("sharpe"), .50) and has_less(corr["value"], .30)
        kill = (a.get("expectancy") is not None and a["expectancy"] <= 0) or has_at_least(corr["value"], .35)
        out["TC"] = {"status": outcome(good, kill, is_observed(a) and corr["status"] == "COMPLETE"),
                     "risk": a, "correlation_b1": corr}
    if "V4" in winners:
        a, b = measures(winners["V4"][60]), measures(winners["V4"][40])
        cmp = [measures(item) for item in (b1, pft) if item is not None]
        lifts = [compare(a, item, "sharpe") for item in cmp]
        good = (has_at_least(a.get("annualized"), .08) and has_at_least(a.get("sharpe"), .75)
                and has_above(a.get("max_dd"), -.20) and has_above(b.get("win_rate"), .52)
                and has_above(a.get("median_trade"), 0))
        kill = any(item is not None and item <= 0 for item in lifts) or (
            a["max_dd"] is not None and a["max_dd"] <= -.25)
        out["V4"] = {"status": outcome(good, kill, len(cmp) == 2 and is_observed(a, b, *cmp)),
                     "risk": a, "win_rate_at_40bp": b.get("win_rate"), "sharpe_lifts": lifts}
    for name in TRACKS:
        if name not in out:
            out[name] = {"status": "NOT_RUN_STAGE1_GATE"}
    return out


def merge_scores():
    holdout = WORK / "ACT134_STAGE2_TACTICAL_SCORES.parquet"
    if not holdout.exists():
        return
    dev = pq.ParquetFile(SCORES, pre_buffer=False)
    test = pq.ParquetFile(holdout, pre_buffer=False)
    metadata = {**dev.schema_arrow.metadata, b"coverage": b"DEVELOPMENT_PLUS_ONE_SHOT_ADMITTED_DATES"}
    schema = dev.schema_arrow.with_metadata(metadata)
    target = SCORES.with_suffix(".tmp")
    with pq.ParquetWriter(target, schema, compression="zstd") as writer:
        for source in (dev, test):
            for batch in source.iter_batches():
                writer.write_table(pa.Table.from_batches([batch]).replace_schema_metadata(metadata))
    target.replace(SCORES)


def stage2(network):
    freeze, fixed = holdout_context()
    eligible, locked = fixed["admitted_tracks"], fixed["locked_choices"]
    alternative = locked.get("tc", {}).get("r3", "").startswith("DTOW")
    ctx, features = prepare(fixed["inputs"], 2, eligible, alternative_requested=alternative)
    del features
    runs, winners = test_winners(ctx, eligible, locked)
    decisions = classify_test(runs, winners, locked)
    unchanged_after_stage2(freeze, fixed, network)
    if "TC" in eligible and scorefile(ctx, locked):
        merge_scores()
    output_tables(runs, winners, 2, decisions, append=True)
    write_report(freeze, decisions)
    receipt(freeze, decisions)
    print("STAGE2_COMPLETED", {name: item["status"] for name, item in decisions.items()}, flush=True)
