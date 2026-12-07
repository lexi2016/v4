"""Fail-closed ACT-134B staged offline research entrypoint."""
from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
from itertools import product
import json
import os
import pickle
import sys

import numpy as np

from inputs import (CONTROLLER, CUTOFF, DISPATCH_SHA, END, HOLDOUT_START, OUTPUT, PURGE,
                    STAGE0_SHA, WORK, canonical, digest, read_json, save_json, sources)
from metrics import measures
from policy import ARMS, B1, CONVENTIONS, DEV_START, DUAL, ROUTES, TC, TRI, prepare
from reporting import (ARTIFACTS, CORRELATION, CURVES, FREEZE, RECEIPT, REPORT, SAFETY, SCORES,
                       SUMMARY, absolute_go, relative_winner, stage1_table_paths, tables,
                       write_combined, write_frame, write_scores)
from settlement import COSTS

PREREG = CONTROLLER / "PREDECLARED_INTERPRETATION.json"
PREREG_SHA = "d3036ec2db802dc22f9050aef330de55326424e715a8227a8ed0b166b94edcdd"
RELEASE = CONTROLLER / "STAGE2_RELEASE.json"
STARTED = WORK / "STAGE2_START.json"
RESULT = WORK / "STAGE2_RESULT.json"
CODE = ("act134b.py", "inputs.py", "edge_reference.py", "features.py", "settlement.py",
        "routes.py", "metrics.py", "policy.py", "reporting.py", "profile.py",
        "preflight.sb", "run_isolated.sh", "selftest.py")


def utc():
    return datetime.now(timezone.utc).isoformat()


def dict_sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def code_hashes():
    return {name: digest(WORK / name) for name in CODE}


def file_record(path):
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def preregistered():
    if digest(PREREG) != PREREG_SHA:
        raise RuntimeError("Predeclared interpretation was changed")
    doc = read_json(PREREG)
    if doc["dispatch_sha256"] != DISPATCH_SHA or doc["stage0_sha256"] != STAGE0_SHA:
        raise RuntimeError("Predeclared interpretation points to a different task")
    return {"path": str(PREREG), "sha256": PREREG_SHA, "interpretation": doc}


def guarded_network():
    accesses = Counter()

    def guard(event, _args):
        if event.startswith("socket."):
            accesses[event] += 1
            raise PermissionError("ACT-134B socket access denied")
    sys.addaudithook(guard)
    return accesses


def summarize_index(ctx):
    frame = ctx.index
    return {
        "days": len(frame),
        "first": str(frame.index[0].date()), "last": str(frame.index[-1].date()),
        "gaps": int(frame.pool_ew_return.isna().sum()),
        "s_t_first_full_lookback": str(frame.s_t.first_valid_index().date()),
        "s_t_days_lt_1": int(frame.s_t.lt(1).sum()),
        "minimum_valid_names_per_day": int(frame.pool_ew_valid_names.min()),
        "index_last_level": float(frame.pool_ew_index.iloc[-1]),
        "s_t_min": float(frame.s_t.min()),
    }


def stage1(accesses):
    if any(path.exists() for path in (FREEZE, STARTED, *stage1_table_paths())):
        raise RuntimeError("Development output already exists, would overwrite frozen research")
    prereg = preregistered()
    code = code_hashes()
    pins = sources(1)
    ctx = prepare(pins, 1)
    proof = ctx.evidence
    future = sum(row["post_2021_rows_read"] for row in proof.values())
    purge_dates = [v.date().isoformat() for v in ctx.market.sessions[ctx.market.signal_stop:]]
    if future != 0 or len(purge_dates) != PURGE or sum(accesses.values()):
        raise RuntimeError("Physical development cutoff or research-only guard failed")

    baseline, guarded = [ctx.run(B1, 60, b1_guard=state) for state in (False, True)]
    off, on = [measures(result) for result in (baseline, guarded)]
    a, b = [(x.get("sharpe"), x.get("max_dd")) for x in (off, on)]
    b1_guard = (None not in (*a,*b)
                and b[0] >= a[0] and b[1] >= a[1] and (b[0] > a[0] or b[1] > a[1]))
    r1_guarded, r1_exempt = [ctx.run(TRI, 60, r1_exempt=state) for state in (False, True)]
    use_guardcase, exempt_case = [measures(result) for result in (r1_guarded, r1_exempt)]
    r1_exemption = (use_guardcase["sharpe"] is not None and exempt_case["sharpe"] is not None
                    and exempt_case["sharpe"] > use_guardcase["sharpe"])
    choices = {"b1_standalone_s_t": bool(b1_guard), "v4_r1_exemption": bool(r1_exemption)}
    compare = {
        "b1_standalone_s_t": {"control_off": off, "candidate_on": on, "selected_on": bool(b1_guard)},
        "v4_r1_exemption_tricore": {"guarded": use_guardcase, "exempt": exempt_case,
                                   "selected_exempt": bool(r1_exemption)},
    }
    print("PASS_STAGE1_TWO_BINARY_TRIALS", flush=True)

    runs = {(B1, 60): guarded if b1_guard else baseline,
            (TRI, 60): r1_exempt if r1_exemption else r1_guarded}
    for arm, cost in product(ARMS, COSTS):
        if (arm,cost) not in runs:
            runs[arm,cost] = ctx.run(arm, cost, b1_guard=b1_guard, r1_exempt=r1_exemption)
    long_tc = {cost: ctx.run(TC, cost, full_dev_tc=True) for cost in COSTS}
    dev_summary, dev_curve, dev_corr, overall = tables(ctx, runs, "STAGE1_JOINT_2008_2021", long_tc)
    for path, frame in zip(stage1_table_paths(), (dev_summary, dev_curve, dev_corr), strict=True):
        write_frame(path, frame)

    if code_hashes() != code or sum(accesses.values()):
        raise RuntimeError("Runner changed during development processing")
    fixed = {
        "task": "ACT-134B", "source_commit": "4d23f0240ce3e383e01889e3114571447fd7c3eb",
        "dispatch_sha256": DISPATCH_SHA, "stage0_input_receipt_sha256": STAGE0_SHA,
        "stage0_mandatory_pins": {key: pins[key] for key in ("base","pool","v15")},
        "exact_regime_pin": pins["regime"]["stage2_csv"], "development_regime_pin": pins["regime"],
        "annual_score_pins": {key: pins[key] for key in ("b1","old28")},
        "prior_warmup_pin": pins["warm"], "predeclared": prereg, "runner_sha256": code,
        "conventions": CONVENTIONS, "route_slots_by_confirmed_regime":
            {key: {str(state): values for state, values in matrix.items()} for key,matrix in ROUTES.items()},
        "route_taxonomy": {"available": ["R1","R2","R3","R4","R5"],
                           "R6": "NO_SOURCE_IN_FROZEN_5_REGIME_TABLE",
                           "R7": "NO_SOURCE_IN_FROZEN_5_REGIME_TABLE"},
        "cost_bps": list(COSTS), "arms": list(ARMS), "selected_switches": choices,
        "stage1_joint": [DEV_START, CUTOFF.isoformat()],
        "stage2_window": [HOLDOUT_START.isoformat(), END.isoformat()],
        "stage2_admission": "AUTHORIZED_OBSERVED_ONLY_NO_CORRELATION_OR_ECONOMIC_BLOCK",
    }
    freeze = {
        "task": "ACT-134B", "created_utc": utc(), "status": "FROZEN_WAITING_CONTROLLER_RELEASE",
        "frozen_dictionary": fixed, "frozen_dict_sha256_before_stage2": dict_sha(fixed),
        "stage1_development": {"binary_ablation": compare, "all_arms_metrics": overall,
                               "pool_ew_index": summarize_index(ctx), "feature_counts": ctx.feature_counts,
                               "physical_projection": proof,
                               "table_hashes": {p.name: file_record(p) for p in stage1_table_paths()}},
        "post_2021_rows_read_in_stage1": future, "purge_gap_trading_days": len(purge_dates),
        "purge_gap_dates": purge_dates,
        "stage1_last_eligible_signal": ctx.market.sessions[ctx.market.signal_stop-1].date().isoformat(),
        "stage2_blind_run_count": 0, "socket_attempts": sum(accesses.values()), **SAFETY,
    }
    save_json(FREEZE, freeze)
    print("PASS_STAGE1_FROZEN", dict_sha(fixed), digest(FREEZE), choices, flush=True)


def authenticate_blind_release():
    if STARTED.exists() or RESULT.exists():
        raise RuntimeError("Unique ACT-134B blind run already consumed")
    release = read_json(RELEASE)
    freeze = read_json(FREEZE)
    fixed = freeze["frozen_dictionary"]
    frozen_hash = dict_sha(fixed)
    if (release.get("status") != "RELEASED" or
            release.get("frozen_dict_sha256_before_stage2") != frozen_hash or
            frozen_hash != freeze["frozen_dict_sha256_before_stage2"] or
            release.get("frozen_spec_file_sha256") != digest(FREEZE)):
        raise RuntimeError("ACT-134B Stage2 controller release does not match the frozen dictionary")
    if (freeze["post_2021_rows_read_in_stage1"], freeze["purge_gap_trading_days"],
            freeze["stage2_blind_run_count"], freeze["socket_attempts"]) != (0,10,0,0):
        raise RuntimeError("ACT-134B Stage 1 proof is invalid")
    if code_hashes() != fixed["runner_sha256"] or preregistered() != fixed["predeclared"]:
        raise RuntimeError("Runner or predeclaration drift after freeze")
    if any(file_record(p) != freeze["stage1_development"]["table_hashes"][p.name]
           for p in stage1_table_paths()):
        raise RuntimeError("Stage 1 table changed after freeze")
    unused = (SCORES,SUMMARY,CURVES,CORRELATION,REPORT,RECEIPT)
    if any(p.exists() or p.with_suffix(p.suffix+".tmp").exists() for p in unused):
        raise RuntimeError("Blind output already exists before launch")
    return freeze, fixed, frozen_hash


def start_marker(path, contents):
    with path.open("x", encoding="utf-8") as f:
        json.dump(contents, f, sort_keys=True, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def cases_checkpoint(runs):
    path = WORK / "STAGE2_CASE_RESULTS.pkl.gz"
    with path.open("xb") as target:
        with gzip.GzipFile(fileobj=target, mode="wb", compresslevel=3, mtime=0) as compressed:
            pickle.dump(runs, compressed, protocol=5)
        target.flush()
        os.fsync(target.fileno())
    return file_record(path)


def stage2(accesses):
    freeze, fixed, frozen_sha = authenticate_blind_release()
    pins = sources(2)  # file identities only, no quote or score payload reads
    captured_freeze = digest(FREEZE)
    marker = {"task": "ACT-134B", "utc": utc(), "status": "CONSUMED_NO_RETRY",
              "pid": os.getpid(), "frozen_dict_sha256_used_in_stage2": frozen_sha,
              "frozen_spec_file_sha256": captured_freeze, "stage2_blind_run_count": 1}
    start_marker(STARTED, marker)
    print("STAGE2_EXCLUSIVE_START", frozen_sha, flush=True)
    ctx = prepare(pins, 2)
    switches = fixed["selected_switches"]
    runs = {}
    for arm, cost in product(ARMS, COSTS):
        runs[arm,cost] = ctx.run(arm,cost, b1_guard=switches["b1_standalone_s_t"],
                                 r1_exempt=switches["v4_r1_exemption"])
        print(f"STAGE2_CASE_COMPLETE {arm} {cost} rows={len(runs[arm,cost].curve)}", flush=True)
    checkpoint = cases_checkpoint(runs)
    hold_summary, hold_curve, hold_corr, overall = tables(ctx, runs, "STAGE2_SINGLE_BLIND_2022_2026")
    tri_dual = relative_winner(overall)
    abs_go = {arm: absolute_go(overall, arm) for arm in (TRI,DUAL)}
    score_receipt = write_scores(ctx)
    write_combined((hold_summary, hold_curve, hold_corr))

    if digest(FREEZE) != captured_freeze or code_hashes() != fixed["runner_sha256"]:
        raise RuntimeError("Frozen data or code changed after blind run")
    if sum(accesses.values()):
        raise RuntimeError("Nonzero socket attempts during blind run")
    evidence = {
        "task": "ACT-134B", "utc": utc(), "status": "COMPUTE_COMPLETE_PENDING_INDEPENDENT_REVIEW",
        "start_marker_sha256": digest(STARTED), "frozen_spec_file_sha256": captured_freeze,
        "frozen_dict_sha256_before_stage2": freeze["frozen_dict_sha256_before_stage2"],
        "frozen_dict_sha256_used_in_stage2": frozen_sha,
        "stage2_blind_run_count": 1, "stage2_window": fixed["stage2_window"],
        "stage2_cases_completed": len(runs), "stage2_metrics": overall,
        "tc_relative_verdict": tri_dual, "absolute_integration_go": abs_go,
        "stage2_pool_ew_index": summarize_index(ctx), "stage2_score_export": score_receipt,
        "stage2_physical_projection": ctx.evidence,
        "stage2_case_checkpoint": checkpoint, "runner_sha256": code_hashes(),
        "post_2021_rows_read_in_stage1": freeze["post_2021_rows_read_in_stage1"],
        "purge_gap_trading_days": freeze["purge_gap_trading_days"],
        "stage0_input_receipt_sha256": STAGE0_SHA,
        "pool_ew_index_zero_gaps": not ctx.index.pool_ew_return.isna().any().item(),
        "socket_attempts": sum(accesses.values()),
        "files": {p.name: file_record(p) for p in ARTIFACTS},
        **SAFETY,
    }
    if any(x["bytes"] >= 30_000_000 for x in evidence["files"].values()):
        raise RuntimeError("Output exceeds the per-file 30 MB budget")
    save_json(RESULT,evidence)
    print("STAGE2_BLIND_COMPLETE", sorted(tri_dual.items()), {k:x["verdict"] for k,x in abs_go.items()}, flush=True)


def main():
    verb = sys.argv[1] if len(sys.argv) == 2 else ""
    if os.environ.get("ACT134B_SANDBOX_VERB") != verb:
        raise RuntimeError("Must use the offline sandbox launcher")
    guard = guarded_network()
    if verb == "selftest":
        from selftest import run
        run()
        if sum(guard.values()):
            raise RuntimeError("Nonzero socket access in self-test")
    elif verb == "stage1":
        stage1(guard)
    elif verb == "stage2":
        stage2(guard)
    else:
        raise RuntimeError("Unknown ACT-134B launcher verb")


if __name__ == "__main__":
    main()
