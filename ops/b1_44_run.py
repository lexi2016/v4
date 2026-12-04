"""B1-44 offline entry points: isolate the December 3 scan from historical evaluation."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import sys
import tempfile
import time

for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                 "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[variable] = "1"
os.environ["ARROW_NUM_THREADS"] = "1"

import numpy as np

import b1_44_eval as ev


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence"
RUN = EVIDENCE / "eval"
OUTPUT = ROOT / "output"
SCOPE = EVIDENCE / "B1_44_SCOPE.json"
DIAG = RUN / "B1_44_DIAGNOSTIC_GATE_FREEZE.json"
LIVE = RUN / "B1_44_1203_SCAN_CHECKPOINT.json"
HISTORY = RUN / "B1_44_HISTORY_CHECKPOINT.json"
WEIGHTS = RUN / "weights"
FAILED_FITS = RUN / "failed_fit_weights_manifest.json"
FAILED_FITS_SHA = "ce1d1e1fc593c02b8cb5f737e3be4620f06959c5d3ff908bf4a69a1104d52318"
WORKERS = 18
LOCKS = {"HISTORICAL_FAST_SCREEN": True, "RESEARCH_ONLY": True,
         "TRAINING_MODE": "STRICT_WALK_FORWARD_OOS_ONLY", "NO_OOS_TUNING": True,
         "NO_PARAMETER_GRID_SEARCH": True, "pit_certified": False,
         "historical_sector_PIT": "CANNOT_CONFIRM", "historical_ST": "STATIC_PROXY",
         "historical_delisted": "CANNOT_CONFIRM", "production_allowed": False,
         "buy_gate_updated": False, "orders_sent": False, "TDX_WORK": "FORBIDDEN"}
DIAGNOSTIC_WINDOWS = {
    "DIAG_2020_2022": (20200102, 20221231),
    **{str(year): (year * 10000 + 101, year * 10000 + 1231) for year in (2020, 2021, 2022)},
}
POST_FREEZE_WINDOWS = {
    "FULL": (20200102, 20261201),
    "YEARS_2020_2025": (20200102, 20251231),
    "OOS_2023_2026": (20230103, 20261201),
    **{str(year): (year * 10000 + 101, min(20261201, year * 10000 + 1231)) for year in ev.YEARS},
}


def json_default(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Unsupported {type(value).__name__}")


def json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False, default=json_default) + "\n").encode()


def immutable(path, obj):
    raw = json_bytes(obj)
    if path.is_file():
        if path.read_bytes() != raw:
            raise RuntimeError(f"B144_EXISTING_FREEZE_CONFLICT:{path.name}")
        return sha256(raw).hexdigest()
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".b144-", suffix=".tmp") as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)
    return sha256(raw).hexdigest()


def phase(name, **extra):
    print(json.dumps({"phase": name, "pid": os.getpid(), **extra}, ensure_ascii=False), flush=True)


def usage(start, cpu_start, children_start):
    now = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"pid": os.getpid(), "pgid": os.getpgrp(), "logical_cores": os.cpu_count(),
            "wall_seconds": time.monotonic() - start, "parent_cpu_seconds": time.process_time() - cpu_start,
            "child_cpu_seconds": (now.ru_utime + now.ru_stime
                                  - children_start.ru_utime - children_start.ru_stime),
            "parent_peak_rss_bytes_macos": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "child_peak_rss_bytes_macos": now.ru_maxrss, "device": "CPU",
            "python_executable": sys.executable, "worker_capacity": WORKERS}


def started():
    return time.monotonic(), time.process_time(), resource.getrusage(resource.RUSAGE_CHILDREN)


def digest_file(path):
    return sha256(path.read_bytes()).hexdigest()


def runtime_lock(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex"):
        raise PermissionError("B144_OFFLINE_NETWORK_PROHIBITED")


def scope_sha():
    if os.cpu_count() != WORKERS:
        raise RuntimeError("B144_REQUIRES_18_LOGICAL_CORES")
    return digest_file(SCOPE)


def source_headers(data):
    new = data["b144"]
    return {k: data[k] for k in ("provenance", "native_receipt", "source_provenance", "owner_provenance",
                                  "panel_provenance", "worker_telemetry", "lineage", "b139_provenance")
            if k in data} | {k: new[k] for k in ("source_receipt", "provenance", "telemetry", "owner_receipt",
                                                 "coverage", "feature_boundary", "fill_override_receipt")
                             if k in new}


def _day_scope_check(data):
    dates = np.asarray(data["calendar"])
    if dates.shape != (1675,) or dates[0] != 20200102 or dates[-1] != 20261201 or np.any(np.diff(dates) <= 0):
        raise RuntimeError("B144_CANNOT_CONFIRM_HISTORICAL_SESSION_SCOPE")


def calibrated_execution(world, features, new, replay42):
    """Use the forward-causal date-aware overrides only for new research paths."""
    overrides = new.get("fill_overrides")
    if not overrides:
        return world, features, {"status": "SIGNED_B142_MASKS", "overridden_keys": 0}
    c, d = np.asarray(overrides["code_idx"]), np.asarray(overrides["day_idx"])
    if not len(c):
        return world, features, {"status": "SIGNED_B142_MASKS", "overridden_keys": 0}
    keys = c.astype(np.int64) * len(world.calendar) + d
    if (len(c) != len(d) or len(keys) != len(np.unique(keys))
            or np.any((c < 0) | (c >= len(world.codes)))
            or np.any((d < 0) | (d >= len(world.calendar)))):
        raise RuntimeError("B144_LIMIT_OVERRIDE_SCOPE")
    out = features.copy()
    for name in ("strict_open_buyable", "strict_open_sellable", "strict_close_sellable",
                 "one_word_up", "one_word_down", "limit_band_known"):
        vals = np.asarray(overrides[name], dtype=bool)
        if len(vals) != len(c):
            raise RuntimeError("B144_LIMIT_OVERRIDE_COLUMN_SCOPE")
        out[name] = features[name].copy()
        out[name][c, d] = vals
    if (np.any(out["one_word_up"] & out["strict_open_buyable"])
            or np.any(out["one_word_down"] & out["strict_open_sellable"])
            or np.any(out["one_word_down"] & out["strict_close_sellable"])):
        raise RuntimeError("B144_CORRECTED_EXECUTION_LIMIT_CONFLICT")
    world = ev.replace(world, buyable=out["strict_open_buyable"], sell_open=out["strict_open_sellable"],
                       next_close=replay42.frozen._next_true(out["strict_close_sellable"]))
    return world, out, {"status": "SIGNED_B142_PLUS_DATE_CORRECTIONS", "overridden_keys": len(c),
                        "overridden_oos_keys": int(np.sum(world.calendar[d] >= 20230101))}


def failure_manifest(scope):
    manifest = json.loads(ev.pinned(FAILED_FITS, FAILED_FITS_SHA))
    if (manifest["task"] != "B1-44" or manifest["failed_phase"] != "REPLAY_BARRIER_TMPDIR"
            or manifest["source_attempt_fit_calls"] != 12 or manifest["frozen_scope"]["sha256"] != scope):
        raise RuntimeError("B144_RECOVERY_MANIFEST_SCOPE_OR_FAILURE_CHANGED")
    prior_log = EVIDENCE / "history_fit_then_replay_failed.log"
    source = Path(__file__).with_name("b1_44_source.py")
    refs = ((prior_log, manifest["history_log"]), (DIAG, manifest["diagnostic_gate"]),
            (SCOPE, manifest["frozen_scope"]), (source, manifest["frozen_training_sources"][source.name]))
    for path, record in refs:
        if path.name != record["file"] or path.stat().st_size != record["bytes"]:
            raise RuntimeError(f"B144_RECOVERY_REFERENCE_IDENTITY_CHANGED:{path.name}")
        ev.pinned(path, record["sha256"])
    rows = manifest["weights"]
    expected = {(name, year) for name in (ev.C2, ev.C3, ev.C4) for year in ev.YEARS}
    if len(rows) != 12 or {(r["account"], r["year"]) for r in rows} != expected:
        raise RuntimeError("B144_RECOVERY_WEIGHT_FOLD_SET_CHANGED")
    originals = [p.name for p in WEIGHTS.iterdir() if p.is_file()]
    if set(originals) != {r["file"] for r in rows}:
        raise RuntimeError("B144_RECOVERY_ARCHIVED_FILE_SET_CHANGED")
    for row in rows:
        name = f'{row["account"]}_{row["year"]}_HGB_WITH_AMT.pkl'
        path = WEIGHTS / name
        if (row["file"] != name or path.is_symlink() or path.stat().st_size != row["bytes"]
                or row["train_rows"] <= 0 or row["test_rows"] <= 0):
            raise RuntimeError(f"B144_RECOVERY_EXPECTED_WEIGHT_FILE_CHANGED:{name}")
        ev.pinned(path, row["sha256"])
    log = prior_log.read_text()
    journal = [json.loads(line) for line in log.splitlines() if line.startswith('{"phase": "FOLD_TRAINED"')]
    expected_journal = {(r["account"], r["year"], r["train_rows"], r["test_rows"]) for r in rows}
    actual_journal = {(r["account"], r["year"], r["train_rows"], r["test_rows"]) for r in journal}
    if (len(journal) != len(rows) or actual_journal != expected_journal
            or "No usable temporary directory found" not in log):
        raise RuntimeError("B144_RECOVERY_ORIGINAL_FIT_LOG_DOES_NOT_RECONCILE")
    timing = {key: float(line.split()[1]) for line in log.splitlines()
              if (key := line.split(" ", 1)[0]) in {"real", "user", "sys"}}
    if timing.keys() != {"real", "user", "sys"}:
        raise RuntimeError("B144_RECOVERY_PRIOR_ATTEMPT_TIME_RECEIPT_MISSING")
    return {**manifest, "original_attempt_wall_seconds": timing["real"],
            "original_attempt_cpu_seconds": timing["user"] + timing["sys"],
            "original_attempt_timing_scope": "Historical Reader, 12 fits, and failed replay initialization",
            "manifest_sha256": FAILED_FITS_SHA}


def history_once(scope, recovery=None):
    import b1_44_source as source

    initial = started()
    rank39, replay39, train40, replay40, replay42 = ev.legacy()
    ref40, ref42 = ev.references()
    data = source.load_history()
    _day_scope_check(data)
    source_usage = usage(*initial)
    receipts = source_headers(data)
    world, stage, base, strict, old_world = ev.strict_context(data, replay39, replay42)
    new = ev.checked_new(data)
    if tuple(new["rank_numeric_names"]) != rank39.RANK_NUMERIC:
        raise RuntimeError("B144_NEW_FEATURE_NAMES_NOT_14_SIGNED_CONTINUOUS_COLUMNS")
    changed_world, changed, limit_provenance = calibrated_execution(world, strict, new, replay42)
    calendar = world.calendar
    next_true = replay42.frozen._next_true

    # Input rows may share a pinned historical pass. Three-year admission itself
    # receives no OHLCV, realized exit, or feature from a later calendar year.
    cutoff_idx = int(np.searchsorted(calendar, 20221231, side="right")) - 1
    pre = new["signal_idx"] <= cutoff_idx
    pre_new = {k: new[k][pre] for k in ("signal_idx", "code_idx", "new_mask")}
    diag_paths = ev.build_paths(changed_world, changed, data["stage_a"]["main_pool"], cutoff_idx, next_true)
    diagnostic, _ = ev.screen_rows(calendar[:cutoff_idx + 1], stage.regime[:cutoff_idx + 1],
                                   pre_new, diag_paths, DIAGNOSTIC_WINDOWS)
    del diag_paths
    admitted = ev.qualification(diagnostic)
    diary = {"code_scope_sha256": scope, "window": [20200102, int(calendar[cutoff_idx])],
             "no_post_cutoff_labels": True, "gate": admitted, "diagnostic_rows": diagnostic,
             "methods": {"signal_return_base": "same-day true fill, identical liquidity, equal-weight peers",
                         "independence": "greedy stock/rule/horizon, next signal after actual prior exit",
                         "fold_oos_peek": False}}
    prior_sha = immutable(DIAG, diary)
    if recovery is not None and prior_sha != recovery["diagnostic_gate"]["sha256"]:
        raise RuntimeError("B144_RECOVERY_DIAGNOSTIC_GATE_MISMATCH")
    phase("DIAGNOSTIC_SURVIVORS_FROZEN", sha256=prior_sha,
          survivors=admitted["DIAG_SURVIVED_NEW"], weak=admitted["DIAG_SURVIVED_WEAK"],
          latest_input=int(calendar[cutoff_idx]))

    signed_scores, weight_receipts = ev.signed_scores(data, base, rank39, train40, ref40, ref42)
    phase("SIGNED_S5_PREDICTIONS_MATCH", folds=len(weight_receipts))
    paths = ev.build_paths(changed_world, changed, data["stage_a"]["main_pool"], len(calendar) - 1, next_true)
    later, daily = ev.screen_rows(calendar, stage.regime, new, paths, POST_FREEZE_WINDOWS)
    screening_bh = {
        tag: ev.moving_block_test(np.column_stack([series[n] for n in ev.TACTICS]), tuple(ev.TACTICS))
        | {"contrast": "40bp T+30 mean equal-weight signal-day net excess versus same-day liquidity cohort",
           "window": tag}
        for tag, series in daily.items()
    }
    label_paths = paths.pop(30)
    del paths
    new_set, weak_set = (ev.group_mask(admitted[k]) for k in ("DIAG_SURVIVED_NEW", "DIAG_SURVIVED_WEAK"))
    c0 = replay39._model_book(world, base, signed_scores)
    cases = {ev.C1: (new_set, False, False), ev.C2: (new_set, False, False),
             ev.C3: (weak_set, True, True), ev.C4: (new_set, True, False)}
    pure = ev.joined_book(data, base, world, stage, new, *cases[ev.C1][:1],
                          with_old=False, weak_only=False, engine=replay39.engine, frozen=rank39)
    case_cache = {ev.C1: pure, ev.C2: pure}
    for name in (ev.C3, ev.C4):
        bits, include_old, weak_only = cases[name]
        case_cache[name] = ev.joined_book(data, base, world, stage, new, bits, with_old=include_old,
                                         weak_only=weak_only, engine=replay39.engine, frozen=rank39)
    additions = {name: value[-1] for name, value in case_cache.items()}
    no_new_hybrid = {name for name in (ev.C3, ev.C4) if additions[name] == 0}
    books = {ev.C0: c0, ev.C1: replay39._model_book(world, pure[0])}
    old_masks = (c0.selected_tactic, np.zeros(len(c0.selected_tactic), np.uint8))
    masks = {}
    models = {name: case_cache[name][:3] for name in (ev.C2, ev.C3, ev.C4) if name not in no_new_hybrid}
    label_pack = label_paths.label_pack()
    all_scores, fit_summary = ev.train_arms(models, calendar, rank39, train40, label_pack, WEIGHTS, WORKERS,
                                          recovery=recovery["weights"] if recovery else None)
    del label_pack, label_paths
    for name in (ev.C2, ev.C3, ev.C4):
        if name in no_new_hybrid:
            books[name], masks[name] = c0, old_masks
        else:
            books[name] = replay39._model_book(world, case_cache[name][0], all_scores[name])
            masks[name] = case_cache[name][3]
    contexts = {"strict_c0": (world, strict), "new_research_strict": (changed_world, changed)}
    values, replay_summary = ev.replay_all(world, old_world, stage, books, masks, strict,
                                          replay39, replay40, replay42, WORKERS, contexts=contexts)
    parity = ev.verify_c0(values, ref40, ref42, replay40)
    decision = ev.selection(values, additions)
    account_bh = ev.account_stat(values)
    account_results = {
        name: {str(fee): {k: values[name, fee][k] for k in ("metrics", "execution", "attribution")}
               for fee in ev.FEES} for name in ev.ACCOUNTS}
    start_oos = int(np.searchsorted(calendar, 20230101))
    pair_input = {"dates": calendar[start_oos:], "returns": {n: values[n, 40]["returns"] for n in ev.ACCOUNTS},
                  "nav": {n: values[n, 40]["nav"] for n in ev.ACCOUNTS}}
    coverage = {"calendar_count": len(calendar), "calendar_start": int(calendar[0]), "calendar_end": int(calendar[-1]),
                "stock_count": len(world.codes), "session_keys_sha256_le_i64": sha256(calendar.astype("<i8").tobytes()).hexdigest(),
                "compiled_novel_signal_keys": len(new["signal_idx"]), "primary_replay": [20230103, 20261201]}
    report = {"scope_sha256": scope, "locks": LOCKS, "historical_pid": os.getpid(),
              "history_coverage": coverage, "historical_source": receipts, "limit_provenance": limit_provenance,
              "diagnostic_gate_freeze_sha256": prior_sha, "diagnostic_gate": admitted,
              "screening_rows": [*diagnostic, *later], "screening_bh_fdr": screening_bh,
              "candidate_additions_analysis": additions,
              "FIT": fit_summary["fit_calls"], "current_fit_calls": fit_summary["fit_calls_current_process"],
              "rank_fit": fit_summary, "recovery_provenance": recovery,
              "s5_weights": weight_receipts, "c0_exact_parity": parity,
              "reused_c0_score_and_admission_no_new_members": sorted(no_new_hybrid),
              "accounts": account_results, "selection": decision, "account_bh_fdr": account_bh,
              "paired_40bp_diagnostics": pair_input,
              "compute": {"source": source_usage, "history": usage(*initial), "fit": fit_summary["actual_worker_pids"],
                          "replay": replay_summary}}
    phase("HISTORY_COMPLETE", sha256=immutable(HISTORY, report), fit_calls=fit_summary["fit_calls"],
          current_fit_calls=fit_summary["fit_calls_current_process"],
          champion=decision["research_pk_winner"], c0="MATCH")


def live_once(scope):
    import b1_44_source as source

    initial = started()
    result = source.scan_1203()
    picks, coverage = result["picks"], result["coverage"]
    if not isinstance(picks, list) or not isinstance(coverage, dict):
        raise RuntimeError("B144_LIVE_SCAN_RESULT_SCHEMA")
    if result.get("date", coverage.get("date", 20261203)) not in (20261203, "20261203", "2026-12-03"):
        raise RuntimeError("B144_LIVE_SCAN_HAS_WRONG_DATE")
    result |= {"scope_sha256": scope, "date": 20261203, "live_pid": os.getpid(), "compute": usage(*initial),
               "locks": LOCKS, "no_historical_training_uses_this_result": True}
    phase("LIVE_1203_COMPLETE", sha256=immutable(LIVE, result), hit_rows=len(picks))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("preflight", "history", "live", "package"):
        mode.add_argument(f"--{name}-only", action="store_true")
    mode.add_argument("--history-resume", action="store_true")
    args = parser.parse_args()
    sys.addaudithook(runtime_lock)
    pinned_scope = scope_sha()
    RUN.mkdir(exist_ok=True)
    if args.preflight_only:
        ev.legacy()
        ev.references()
        phase("PREFLIGHT_PASS", scope_sha256=pinned_scope, logical_cores=WORKERS)
    elif args.history_only:
        if FAILED_FITS.exists():
            raise RuntimeError("B144_FIT_ALREADY_DONE_USE_HISTORY_RESUME")
        WEIGHTS.mkdir(exist_ok=True)
        history_once(pinned_scope)
    elif args.history_resume:
        history_once(pinned_scope, recovery=failure_manifest(pinned_scope))
    elif args.live_only:
        live_once(pinned_scope)
    else:
        import b1_44_report as report
        history, live = [json.loads(p.read_bytes()) for p in (HISTORY, LIVE)]
        if (history["scope_sha256"] != pinned_scope or live["scope_sha256"] != pinned_scope
                or history["historical_pid"] == live["live_pid"]
                or digest_file(DIAG) != history["diagnostic_gate_freeze_sha256"]):
            raise RuntimeError("B144_HISTORY_AND_LIVE_CHECKPOINT_SCOPE_OR_ISOLATION_ERROR")
        phase("FOUR_REPORTS_READY", artifacts=report.build(history, live, OUTPUT))


if __name__ == "__main__":
    main()
