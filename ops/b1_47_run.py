"""Run B1-47 history and inference in separate date-scoped offline invocations."""

import argparse
from base64 import b64decode, b64encode
from errno import EACCES, EPERM
from hashlib import sha256
import os
from pathlib import Path
import resource
import socket
import sys
import time
import zlib


for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "ARROW_NUM_THREADS"):
    os.environ[var] = "1"

from b1_45_run import _event, _read, _usage, _write

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "worktree"
EVIDENCE = ROOT / "evidence"
OUTPUT = ROOT / "output"
WEIGHTS = EVIDENCE / "weights"
HISTORY = EVIDENCE / "B1_47_HISTORY.json"
HISTORY_SIG = EVIDENCE / "B1_47_HISTORY_SHA256.json"
LIVE = EVIDENCE / "B1_47_LIVE_PARTIAL.json"
LIVE_SIG = EVIDENCE / "B1_47_LIVE_PARTIAL_SHA256.json"
PACKAGE = EVIDENCE / "B1_47_PREUPLOAD_MANIFEST.json"
SCOPE = EVIDENCE / "SCOPE.json"
SCOPE_SIG = EVIDENCE / "SCOPE_SHA256.json"
SOURCE_SHA = EVIDENCE / "SOURCE_SHA256.json"
WORKERS = 18
PYTHON = ("/Users/lexi/Library/Application Support/com.lexi.v4.local/runtime/"
          "venvs/v3.5-mac/bin/python")
MODULES = ("source", "models", "eval", "run", "report")
HORIZONS = (2, 3, 5)
YEARS = (2023, 2024, 2025, 2026)
REGIMES = ("BEAR", "NON_BEAR")
HEADS = ("REG_RANK", "CLF_WIN")
FIT_COUNT = 48
STATIC_NAME_VINTAGE = 20260812
REJECTED = EVIDENCE / "rejected_static_proxy_initial"
ORIGINAL_HISTORY_SHA = "acc2bf268bbd2f49a831bb136dee72db84d61ad9613cd81ff23704dd63222f73"


def _sha(path):
    return sha256(path.read_bytes()).hexdigest()


def _source_shas(scope, needed):
    if not SOURCE_SHA.is_file() and not needed:
        return {}
    declared = _read(SOURCE_SHA)
    required = {f"ops/b1_47_{module}.py" for module in MODULES}
    if not isinstance(declared, dict) or not required <= set(declared) <= set(scope["allowed_code"]):
        raise RuntimeError("B147_SOURCE_MANIFEST_OUT_OF_SCOPE")
    for rel, digest in declared.items():
        path = (REPO / rel).resolve()
        if not path.is_relative_to(REPO) or _sha(path) != digest:
            raise RuntimeError(f"B147_SOURCE_MANIFEST_SHA_MISMATCH:{rel}")
    return declared


def _deny_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyname_ex", "socket.sendto"}:
        raise PermissionError("B147_OFFLINE_NETWORK_FORBIDDEN")


def _verify_runtime(mode):
    seal = _read(SCOPE_SIG)
    expected = os.environ.get("B147_SCOPE_SHA256")
    if expected != seal["scope_sha256"]:
        raise RuntimeError("B147_SCOPE_SHA_NOT_FROZEN")
    scope = _read(SCOPE, expected)
    profile = EVIDENCE / f"offline_{mode}.sb"
    sandbox_sha = _sha(profile)
    if (sandbox_sha != seal[f"sandbox_{mode}_sha256"]
            or Path(scope["allowed_root"]).resolve() != ROOT
            or not sys.dont_write_bytecode
            or Path(os.environ.get("TMPDIR", "/")).resolve() != (ROOT / "tmp").resolve()
            or sys.executable != PYTHON or os.cpu_count() != WORKERS):
        raise RuntimeError("B147_RUNTIME_OR_SCOPE_NOT_FROZEN")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            denied = probe.connect_ex(("127.0.0.1", 9))
        except OSError as exc:
            denied = exc.errno
    if denied not in (EPERM, EACCES):
        raise RuntimeError(f"B147_NETWORK_OS_NOT_DENIED:{denied}")
    sys.addaudithook(_deny_network)
    return scope, {"logical_cores": os.cpu_count(), "requested_workers": WORKERS, "python": sys.executable,
                   "scope_sha256": expected, "sandbox_mode": mode, "sandbox_sha256": sandbox_sha,
                   "network_os_deny_errno": denied, "python_network_audit_active": True}


def _clock():
    return time.monotonic(), time.process_time(), resource.getrusage(resource.RUSAGE_CHILDREN)


def _checkpoint(path, signature_path, value):
    sha = _write(path, value)
    signature = {"name": path.name, "sha256": sha, "bytes": path.stat().st_size}
    _write(signature_path, signature)
    return signature


def _read_checkpoint(path, signature_path, runtime, sources):
    sig = _read(signature_path)
    if sig["name"] != path.name or sig["bytes"] != path.stat().st_size:
        raise RuntimeError("B147_CHECKPOINT_ORIGINAL_BYTES_CHANGED")
    payload = _read(path, sig["sha256"])
    if payload["source_sha256"] != sources or payload["scope_sha256"] != runtime["scope_sha256"]:
        raise RuntimeError("B147_CHECKPOINT_SCOPE_OR_SOURCE_CHANGED")
    return payload, sig


def _fit_guard(fit):
    expected = {(h, y, r, model) for h in HORIZONS for y in YEARS for r in REGIMES for model in HEADS}
    actual = {(int(row["horizon"]), int(row["year"]), row["regime"], row["head"])
              for row in (receipt["intent"] for receipt in fit)}
    if actual != expected or len(fit) != FIT_COUNT:
        raise RuntimeError("B147_EXPECTED_EXACT_48_FIT_IDENTITIES")
    if not all(isinstance(row["fit_in_current_invocation"], bool)
               and row["fit_calls"] == 1 and row["n_iter"] == 150 and len(row["weights_sha256"]) == 64
               and row["weights_bytes"] > 0 for row in fit):
        raise RuntimeError("B147_DUPLICATED_OR_INCOMPLETE_MODEL_FIT")


def _read_initial_history():
    path = REJECTED / HISTORY.name
    seal = _read(REJECTED / HISTORY_SIG.name)
    if seal["name"] != path.name or seal["sha256"] != ORIGINAL_HISTORY_SHA or seal["bytes"] != path.stat().st_size:
        raise RuntimeError("B147_REPAIR_INITIAL_ORIGINAL_SIGNATURE")
    original = _read(path, ORIGINAL_HISTORY_SHA)
    if original["fit"]["calls"] != FIT_COUNT or original["fit"]["current_invocation"] != FIT_COUNT:
        raise RuntimeError("B147_REPAIR_INITIAL_FIT_LEDGER")
    _fit_guard(original["fit"]["fits"])
    return original, seal


def _frozen_weight_equal(old_fits, recovered):
    def by_model(fits):
        return {r["weights_file"]: (r["intent"], r["weights_sha256"], r["weights_bytes"],
                                    r["test_prediction_sha256"]) for r in fits}

    if any(r["fit_in_current_invocation"] for r in recovered) or by_model(old_fits) != by_model(recovered):
        raise RuntimeError("B147_REPAIR_WEIGHT_IDENTITY_OR_NEW_FIT")
    if any(r["intent"]["latest_allowed_exit"] >= STATIC_NAME_VINTAGE for r in recovered):
        raise RuntimeError("B147_REPAIR_FROZEN_FIT_MATURITY_OVERLAP")


def _verify_static_prefix(original, corrected, prior, rescored):
    import numpy as np

    if not np.array_equal(original["calendar"], corrected["calendar"]) or not np.array_equal(
        original["codes"], corrected["codes"]
    ):
        raise RuntimeError("B147_REPAIR_CALENDAR_OR_SYMBOL_AXIS_DRIFT")
    boundary = int(np.searchsorted(original["calendar"], STATIC_NAME_VINTAGE, side="right"))
    old_end = int(np.searchsorted(original["signal"], boundary))
    new_end = int(np.searchsorted(corrected["signal"], boundary))
    if (old_end != new_end or not np.array_equal(original["signal"][:old_end], corrected["signal"][:new_end])
            or not np.array_equal(original["code"][:old_end], corrected["code"][:new_end])):
        raise RuntimeError("B147_REPAIR_PAST_SIGNAL_MEMBERSHIP_DRIFT")
    for horizon in HORIZONS:
        for column in ("reg", "p_win", "reg_rank", "win_rank", "hybrid", "stress_probability_cut"):
            if not np.array_equal(prior[horizon][column][:old_end], rescored[horizon][column][:new_end],
                                  equal_nan=True):
                raise RuntimeError(f"B147_REPAIR_PAST_PREDICTION_DRIFT:{horizon}:{column}")
    return old_end


def _verify_static_replay(initial, corrected):
    import numpy as np

    if initial["design_selection"] != corrected["design_selection"]:
        raise RuntimeError("B147_REPAIR_CHANGES_FROZEN_PRE2026_DESIGN_SELECTION")
    axis = initial["return_axis"]
    new_axis = corrected["return_axis"]
    signed = initial["daily_return_40bp"]
    if axis["date"] != new_axis["date"] or axis["arm"] != new_axis["arm"] or (
        signed["encoding"], signed["dtype"], signed["order"]) != ("base64(zlib(raw))", "<f8", "C"):
        raise RuntimeError("B147_REPAIR_DAILY_NAV_AXES_DRIFT")
    raw = zlib.decompress(b64decode(signed["encoded"], validate=True))
    signed_daily = np.frombuffer(raw, dtype="<f8").reshape(signed["shape"])
    current = corrected["daily_return_40bp"]
    if signed_daily.shape != current.shape or signed_daily.shape[1] != 72:
        raise RuntimeError("B147_REPAIR_DAILY_NAV_SHAPE")
    cutoff = int(np.searchsorted(axis["date"], STATIC_NAME_VINTAGE, side="right"))
    if not cutoff or axis["date"][cutoff - 1] != STATIC_NAME_VINTAGE or not np.array_equal(
        signed_daily[:cutoff], current[:cutoff]
    ):
        raise RuntimeError("B147_REPAIR_PREENTRY_PORTFOLIO_RETURN_DRIFT")
    return {"unchanged_40bp_arm_count": 72, "unchanged_daily_sessions": cutoff,
            "unchanged_daily_through": STATIC_NAME_VINTAGE, "chosen_design_exact_match": True}


def _write_history(scope, runtime, sources, recover, repair_static_proxy):
    from b1_47_eval import fixed_sample_rows, summarize
    from b1_47_models import score_static_history, train
    from b1_47_source import apply_static_history, load_history

    if HISTORY.exists() or HISTORY_SIG.exists():
        raise RuntimeError("B147_HISTORY_ALREADY_CHECKPOINTED_USE_LIVE")
    if REJECTED.exists() and not repair_static_proxy:
        raise RuntimeError("B147_REJECTED_INITIAL_HISTORY_REQUIRES_STATIC_PROXY_REPAIR")
    started = _clock()
    initial = initial_seal = None
    if repair_static_proxy:
        initial, initial_seal = _read_initial_history()
        if initial["scope_sha256"] != runtime["scope_sha256"]:
            raise RuntimeError("B147_REPAIR_SCOPE_CHANGED_SINCE_ORIGINAL")
    history = load_history(retain_static_context=repair_static_proxy)
    calendar = history["calendar"]
    declared = scope["history"]
    if (len(calendar) != declared["session_count"] or int(calendar[0]) != declared["first"]
            or int(calendar[-1]) != declared["last"]):
        raise RuntimeError("B147_HISTORY_SOURCE_AXIS")
    _event("B147_HISTORICAL_SOURCE_READY", sessions=len(calendar), candidate_rows=len(history["signal"]))
    predictions, fits = train(history, WEIGHTS, recover=recover or repair_static_proxy)
    _fit_guard(fits)
    new_fits = sum(r["fit_in_current_invocation"] for r in fits)
    shared = history.get("fit_shared_bytes")
    _event("B147_48_MODEL_IDENTITIES_READY", fit_identities=len(fits), new_fits=new_fits)
    repair = None
    if repair_static_proxy:
        _frozen_weight_equal(initial["fit"]["fits"], fits)
        corrected = apply_static_history(history)
        corrected_predictions = score_static_history(history, corrected, predictions, WEIGHTS, fits)
        prefix = _verify_static_prefix(history, corrected, predictions, corrected_predictions)
        static_proof = corrected["provenance"]["static_name_veto"]
        if static_proof["vintage"] != STATIC_NAME_VINTAGE or static_proof["removed_rows"] <= 0:
            raise RuntimeError("B147_REPAIR_STATIC_VETO_PROOF_INVALID")
        repair = {"original_history": initial_seal, "static_name_vintage": STATIC_NAME_VINTAGE,
                  "veto_from": static_proof["oldest_affected_signal_date"], "actual_new_fits": new_fits,
                  "original_weight_matches": len(fits), "unchanged_historical_prefix_prediction_rows": prefix,
                  "original_candidate_rows": len(history["signal"]),
                  "corrected_candidate_rows": len(corrected["signal"]),
                  "veto": static_proof}
        history, predictions = corrected, corrected_predictions
        _event("B147_STATIC_REPAIR_FROZEN_PREDICTIONS_READY", prior_rows=repair["original_candidate_rows"],
               repaired_rows=repair["corrected_candidate_rows"], new_fits=new_fits)
    result = summarize(history, predictions, fits, progress=_event)
    if repair is not None:
        repair.update(_verify_static_replay(initial, result))
    chosen = result["design_selection"]["winner_horizon"]
    month = fixed_sample_rows(history, chosen, predictions[chosen], lambda _row: None)
    matrix = result.pop("daily_return_40bp").astype("<f8", copy=False)
    result["daily_return_40bp"] = {"order": "C", "dtype": "<f8", "shape": list(matrix.shape),
                                  "encoding": "base64(zlib(raw))",
                                  "encoded": b64encode(zlib.compress(matrix.tobytes(), 6)).decode("ascii")}
    result.update(status="B147_HISTORY_CHECKPOINTED", source_sha256=sources, scope_sha256=runtime["scope_sha256"],
                  scope=scope, fit={"calls": FIT_COUNT, "fits": fits, "current_invocation": new_fits,
                                    "recovered": FIT_COUNT - new_fits, "shared_feature_bytes": shared},
                  history_source=history.get("provenance", {}), history_month_reference=month,
                  static_proxy_correction=repair, runtime={**runtime, **_usage(*started)})
    sig = _checkpoint(HISTORY, HISTORY_SIG, result)
    _event("B147_HISTORY_CHECKPOINTED", **sig, chosen_horizon=chosen, new_fits=new_fits)

def _match_month_reference(reference, current):
    historical = {(r["date"], r["rank"]): r for r in current if r["date"] <= 20261201}
    ref = {(r["date"], r["rank"]): r for r in reference}
    if historical.keys() != ref.keys():
        raise RuntimeError("B147_HISTORY_AND_LIVE_SAMPLE_COVERAGE_DRIFT")
    max_delta = 0.
    for key, before in ref.items():
        after = historical[key]
        if before["symbol"] != after["symbol"]:
            raise RuntimeError(f"B147_HISTORY_AND_LIVE_SAMPLE_RANK_DRIFT:{key}")
        if before["maturity_status"] == "MATURED":
            if after["maturity_status"] != "MATURED" or not abs(
                before["d1_open_to_tH_net_ret_40bp"] - after["d1_open_to_tH_net_ret_40bp"]
            ) <= 2e-6:
                raise RuntimeError(f"B147_HISTORY_AND_LIVE_ALREADY_MATURE_VALUE_DRIFT:{key}")
        max_delta = max(max_delta, abs(before["pred_win_prob"] - after["pred_win_prob"]),
                        abs(before["hybrid_score"] - after["hybrid_score"]))
    if max_delta > 2e-6:
        raise RuntimeError(f"B147_HISTORY_AND_LIVE_SCORE_DRIFT:{max_delta}")
    return {"matching_historical_rank_rows": len(ref), "max_historical_score_delta": max_delta}


def _write_live(scope, runtime, sources):
    from b1_47_eval import fixed_sample_rows
    from b1_47_models import path_drivers, score_live
    from b1_47_source import STATIC_ST_LABEL, load_live
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

    def forbid_fit(*_args, **_kwargs):
        raise RuntimeError("B147_LIVE_FIT_FORBIDDEN")

    HistGradientBoostingClassifier.fit = forbid_fit
    HistGradientBoostingRegressor.fit = forbid_fit

    if LIVE.exists() or LIVE_SIG.exists():
        raise RuntimeError("B147_LIVE_ALREADY_CHECKPOINTED_USE_PACKAGE")
    started = _clock()
    historical, history_receipt = _read_checkpoint(HISTORY, HISTORY_SIG, runtime, sources)
    _fit_guard(historical["fit"]["fits"])
    chosen = historical["design_selection"]["winner_horizon"]
    live = load_live()
    axis = live["calendar"]
    first, last = scope["live"]["from"], scope["live"]["through"]
    live_proof = live["live_provenance"]
    appended = set(scope["live"]["increment_dates"])
    if (int(axis[-1]) != last or not appended.issubset(set(axis))
            or set(live_proof["dated_sources"]) != appended or live_proof["FIT"] != 0
            or live_proof["status"] != "PARTIAL"):
        raise RuntimeError("B147_LIVE_LITERAL_DATE_SCOPE")
    fit_before = sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns)
                        for p in WEIGHTS.iterdir() if p.is_file())
    predictions = score_live(live, chosen, WEIGHTS, expected_receipts=historical["fit"]["fits"])
    rows = fixed_sample_rows(live, chosen, predictions,
                             lambda row: path_drivers(live, predictions, row), first, last)
    if REJECTED.exists() and not historical["static_proxy_correction"]:
        raise RuntimeError("B147_LIVE_REFUSES_UNCORRECTED_STATIC_SCOPE")
    if historical["static_proxy_correction"]:
        veto = live_proof["static_name_veto"]
        historical_veto = historical["static_proxy_correction"]["veto"]
        if (veto["vintage"] != historical_veto["vintage"]
                or veto["name_master_sha256"] != historical_veto["name_master_sha256"]):
            raise RuntimeError("B147_LIVE_AND_HISTORY_STATIC_SCOPE_MISMATCH")
        for row in rows:
            origin = row["name_source"]
            contemporaneous = (origin == "STATIC_DISPLAY_20260812" and row["date"] > STATIC_NAME_VINTAGE) or (
                origin.endswith("_DATED_SELECTOR") and origin.startswith(str(row["date"])))
            if contemporaneous and STATIC_ST_LABEL.match(row["name"].strip()):
                raise RuntimeError(f"B147_KNOWN_STATIC_ST_IN_SAMPLE:{row['date']}:{row['symbol']}")
    match = _match_month_reference(historical["history_month_reference"], rows)
    fit_after = sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns)
                       for p in WEIGHTS.iterdir() if p.is_file())
    if fit_before != fit_after:
        raise RuntimeError("B147_LIVE_TOUCHED_FROZEN_MODEL_FILES")
    expected = [int(day) for day in axis if first <= day <= last]
    counts = {str(day): sum(row["date"] == day for row in rows) for day in expected}
    result = {"status": "B147_LIVE_PARTIAL_CHECKPOINTED", "source_sha256": sources,
              "scope_sha256": runtime["scope_sha256"], "history_receipt": history_receipt,
              "month_sample": {"horizon": chosen, "fit_calls": 0, "rows": rows, "rows_by_date": counts,
                               "expected_sessions": expected, "date_boundary": "12/02 and 12/03 PARTIAL",
                               "source": live_proof, "history_source": live.get("provenance", {}), **match},
              "runtime": {**runtime, **_usage(*started)}}
    sig = _checkpoint(LIVE, LIVE_SIG, result)
    _event("B147_LIVE_PARTIAL_CHECKPOINTED", **sig, sample_rows=len(rows),
           dec03_rows=counts.get(str(last), 0), fit_calls=0)


def _package(runtime, sources):
    from b1_47_eval import ANCHOR, BOOTSTRAP_BLOCK, BOOTSTRAP_TRIALS
    from b1_47_report import build

    if PACKAGE.exists():
        raise RuntimeError("B147_ALREADY_PACKAGED")
    history, history_receipt = _read_checkpoint(HISTORY, HISTORY_SIG, runtime, sources)
    live, live_receipt = _read_checkpoint(LIVE, LIVE_SIG, runtime, sources)
    if live["history_receipt"] != history_receipt or live["month_sample"]["fit_calls"] != 0:
        raise RuntimeError("B147_LIVE_WRONG_HISTORY_OR_REFIT")
    history.pop("history_month_reference")
    history["status"] = "B147_COMPUTED_PENDING_INDEPENDENT_ACCEPTANCE"
    history["month_sample"] = live["month_sample"]
    history["runtime"] = {"history": history["runtime"], "live": live["runtime"], "package": runtime}
    history["method_notes"] = {
        "selection": "Horizon selected only on design accounts truncated at the final 2025 session. "
                     "Time series, entry, actual exit, maturity and benchmark are capped there.",
        "nav_and_trade_slices": "Return, drawdown and Sharpe are on the chronological matched account-return "
                                "dates. Trades and size tiers are assigned by signal date; wins require an actual "
                                "filled and mature trade. Unknown B60 stays outside weak/ice slices.",
        "coverage": "Full activated target basket over all qualifying signal dates, including no-pick dates. "
                    "Any-pick coverage and actual-entry coverage are separate. No D+1 backfill.",
        "sizes": "Light and medium rows attribute picks, fills and mature outcomes within each running book.",
        "capital": "Exactly H independent stagger sleeves initially 1m/H each. Open exits fund same-morning "
                   "entries in that sleeve. Close exits cannot finance that morning. One locked sleeve never "
                   "borrows from another. Partial gate uses 50% available sleeve cash in at most two targets.",
        "gain": "Top five native split gains, per fit normalized then averaged over the slice-relevant folds "
                "and heads. Weak and ice use only BEAR model fits. Named months use the matching fold.",
        "benchmark": "Use same signal day's fixed horizon matched all-A net benchmark for fixed exits "
                     "and same signal day's early-open benchmark for early exits when verified available "
                     "by the replay cutoff. No inferred benchmark values.",
        "stats": {"anchor": ANCHOR.key, "fee_bp_roundtrip": 40, "block_matched_sessions": BOOTSTRAP_BLOCK,
                  "bootstrap_draws": BOOTSTRAP_TRIALS,
                  "bh": "One-sided, paired and centered. Separate family per reported 40bp slice.",
                  "dsr": "72 fixed 40bp alternatives including anchor. Dependence is not assumed away. "
                         "60bp row refers to 40bp statistics. Diagnostic only."},
    }
    originals = build(history, OUTPUT)
    digest = _write(PACKAGE, {"originals": originals, "checkpoints": [history_receipt, live_receipt],
                              "count": len(originals), "all_locally_verified": True})
    _event("B147_PACKAGE_READY", count=len(originals), manifest_sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "history", "live", "package"))
    parser.add_argument("--mode", choices=("history", "live"), default=None)
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--repair-static-proxy", action="store_true")
    options = parser.parse_args()
    if (options.recover or options.repair_static_proxy) and options.action != "history":
        parser.error("--recover and --repair-static-proxy only apply to history")
    if options.mode is not None and options.action != "preflight":
        parser.error("--mode only applies to preflight")
    mode = (options.mode or "history") if options.action == "preflight" else (
        "history" if options.action == "history" else "live")
    scope, runtime = _verify_runtime(mode)
    sources = _source_shas(scope, needed=options.action != "preflight")
    _event("B147_OFFLINE_PROFILE_VERIFIED", action=options.action, sources_verified=len(sources), **runtime)
    if options.action == "history":
        _write_history(scope, runtime, sources, options.recover, options.repair_static_proxy)
    elif options.action == "live":
        _write_live(scope, runtime, sources)
    elif options.action == "package":
        _package(runtime, sources)


if __name__ == "__main__":
    main()
