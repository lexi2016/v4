"""B1-48 history, isolated no-fit inference and local original packaging."""

import argparse
from base64 import b64encode
from errno import EACCES, EPERM
from hashlib import sha256
import os
from pathlib import Path
import resource
import socket
import sys
import time
import zlib


for _key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
             "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "ARROW_NUM_THREADS"):
    os.environ[_key] = "1"

from b1_45_run import _event, _read, _usage, _write

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "worktree"
EVIDENCE = ROOT / "evidence"
WEIGHTS = EVIDENCE / "weights"
OUTPUT = ROOT / "output"
HISTORY = EVIDENCE / "B1_48_HISTORY.json"
HISTORY_SIG = EVIDENCE / "B1_48_HISTORY_SHA256.json"
LIVE = EVIDENCE / "B1_48_LIVE_PARTIAL.json"
LIVE_SIG = EVIDENCE / "B1_48_LIVE_PARTIAL_SHA256.json"
PACKAGE = EVIDENCE / "B1_48_PREUPLOAD_MANIFEST.json"
SCOPE = EVIDENCE / "SCOPE.json"
SCOPE_SIG = EVIDENCE / "SCOPE_SHA256.json"
SOURCE_SHA = EVIDENCE / "SOURCE_SHA256.json"
BASE_SHA = {"ops/b1_47_eval.py": "899ee5b920ffdde3298369961b54f77c548012f3cf813d46e3100e21d5dd7897",
            "ops/b1_45_run.py": "dd10ea0dbced3e21c3aad38e1052a740f262967d949c0162a0aa86fb09ce71e0"}
PYTHON = ("/Users/lexi/Library/Application Support/com.lexi.v4.local/runtime/"
          "venvs/v3.5-mac/bin/python")
MODULES = ("source", "models", "eval", "run", "report")
POOLS = ("light", "wide")
YEARS = (2023, 2024, 2025, 2026)
REGIMES = ("BEAR", "NON_BEAR")
WORKERS = 18
FIT_COUNT = 16


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _source_shas(scope, needed):
    if not SOURCE_SHA.is_file() and not needed:
        return {}
    src = _read(SOURCE_SHA)
    required = {f"ops/b1_48_{m}.py" for m in MODULES}
    if not isinstance(src, dict) or not required <= set(src) <= set(scope["allowed_code"]):
        raise RuntimeError("B148_SOURCE_MANIFEST_OUT_OF_SCOPE")
    for rel, digest in {**BASE_SHA, **src}.items():
        path = (REPO / rel).resolve()
        if not path.is_relative_to(REPO) or _digest(path) != digest:
            raise RuntimeError(f"B148_SOURCE_MANIFEST_SHA_MISMATCH:{rel}")
    return src


def _deny_network(event, _):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyname_ex", "socket.sendto"}:
        raise PermissionError("B148_OFFLINE_NETWORK_FORBIDDEN")


def _verify_runtime(mode):
    seal = _read(SCOPE_SIG)
    expected = os.environ.get("B148_SCOPE_SHA256")
    if expected != seal["scope_sha256"]:
        raise RuntimeError("B148_SCOPE_SHA_NOT_FROZEN")
    scope = _read(SCOPE, expected)
    if (not sys.dont_write_bytecode or sys.executable != PYTHON or os.cpu_count() != WORKERS
            or Path(scope["allowed_root"]).resolve() != ROOT
            or Path(os.environ.get("TMPDIR", "/")).resolve() != ROOT / "tmp"):
        raise RuntimeError("B148_RUNTIME_SCOPE_MISMATCH")
    profile = EVIDENCE / f"offline_{mode}.sb"
    profile_sha = _digest(profile)
    if profile_sha != seal[f"sandbox_{mode}_sha256"]:
        raise RuntimeError("B148_SANDBOX_SHA")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            denied = probe.connect_ex(("127.0.0.1", 9))
        except OSError as exc:
            denied = exc.errno
    if denied not in (EPERM, EACCES):
        raise RuntimeError(f"B148_NETWORK_OS_NOT_DENIED:{denied}")
    sys.addaudithook(_deny_network)
    return scope, {"logical_cores": os.cpu_count(), "requested_workers": WORKERS, "python": sys.executable,
                   "scope_sha256": expected, "sandbox_mode": mode, "sandbox_sha256": profile_sha,
                   "network_os_deny_errno": denied, "python_network_audit_active": True}


def _clock():
    return time.monotonic(), time.process_time(), resource.getrusage(resource.RUSAGE_CHILDREN)


def _checkpoint(path, signature_path, value):
    digest = _write(path, value)
    sig = {"name": path.name, "sha256": digest, "bytes": path.stat().st_size}
    _write(signature_path, sig)
    return sig


def _read_checkpoint(path, signature_path, runtime, sources):
    sig = _read(signature_path)
    if sig["name"] != path.name or sig["bytes"] != path.stat().st_size:
        raise RuntimeError("B148_CHECKPOINT_ORIGINAL_BYTES_CHANGED")
    value = _read(path, sig["sha256"])
    if value["source_sha256"] != sources or value["scope_sha256"] != runtime["scope_sha256"]:
        raise RuntimeError("B148_CHECKPOINT_SCOPE_OR_CODE_CHANGED")
    return value, sig


def _fit_guard(fits):
    from b1_48_source import FEATURES

    expected = {(p, y, r) for p in POOLS for y in YEARS for r in REGIMES}
    identities = {(d["pool"], d["year"], d["regime"]) for d in (x["intent"] for x in fits)}
    if len(fits) != FIT_COUNT or identities != expected or len(FEATURES) != 16:
        raise RuntimeError("B148_EXPECTED_EXACT_16_FIT_IDENTITIES")
    for row in fits:
        intent = row["intent"]
        if (row["fit_calls"] != 1 or not isinstance(row["fit_in_current_invocation"], bool)
                or row["n_iter"] != 150 or intent["horizon"] != 5
                or tuple(intent["features"]) != tuple(FEATURES) or intent["macro_columns"] != 0
                or intent["fold_first_session_idx"] - intent["latest_allowed_train_exit_idx"] != 11
                or intent["latest_actual_train_exit_idx"] > intent["latest_allowed_train_exit_idx"]
                or set(row["gain_by_feature"]) != set(FEATURES)
                or row["weights_bytes"] <= 0 or len(row["weights_sha256"]) != 64):
            raise RuntimeError("B148_REPEATED_FIT_OR_FEATURE_CONTRACT_MISMATCH")


def _compress(matrix):
    matrix = matrix.astype("<f8", copy=False)
    return {"order": "C", "dtype": "<f8", "shape": list(matrix.shape), "encoding": "base64(zlib(raw))",
            "encoded": b64encode(zlib.compress(matrix.tobytes(), 6)).decode("ascii")}


def _write_history(scope, runtime, sources, recover):
    from b1_48_eval import sample_rows, summarize
    from b1_48_models import train
    from b1_48_source import load_history

    if HISTORY.exists() or HISTORY_SIG.exists():
        raise RuntimeError("B148_HISTORY_ALREADY_CHECKPOINTED_USE_LIVE")
    started = _clock()
    history = load_history(workers=WORKERS)
    declared = scope["history"]
    if set(history) != set(POOLS):
        raise RuntimeError("B148_HISTORY_POOL_SCOPE")
    for pool in POOLS:
        data = history[pool]
        calendar = data["calendar"]
        if (len(calendar) != declared["session_count"] or int(calendar[0]) != declared["first"]
                or int(calendar[-1]) != declared["last"] or data["x"].shape[1] != 16):
            raise RuntimeError(f"B148_SIGNED_HISTORY_SOURCE_AXIS:{pool}")
    candidates = {pool: len(history[pool]["signal"]) for pool in POOLS}
    _event("B148_HISTORICAL_SOURCE_READY", sessions=declared["session_count"], candidate_rows=candidates)
    predictions, fits = train(history, WEIGHTS, recover=recover, workers=WORKERS)
    _fit_guard(fits)
    new_fits = sum(r["fit_in_current_invocation"] for r in fits)
    _event("B148_16_MODEL_IDENTITIES_READY", fit_identities=len(fits), new_fits=new_fits)
    result = summarize(history, predictions, fits, workers=WORKERS, progress=_event)
    chosen = result["design_selection"]["arm_index"]
    month = sample_rows(history["light"], predictions["light"], chosen, last=declared["last"])
    result["daily_streams"] = {family: {key: _compress(matrix) for key, matrix in group.items()}
                               for family, group in result["daily_streams"].items()}
    result.update(status="B148_HISTORY_CHECKPOINTED", source_sha256=sources, scope_sha256=runtime["scope_sha256"],
                  scope=scope, fit={"calls": FIT_COUNT, "fits": fits, "current_invocation": new_fits,
                                    "recovered": FIT_COUNT - new_fits},
                  history_source={p: history[p].get("provenance", {}) for p in POOLS},
                  history_month_reference=month, runtime={**runtime, **_usage(*started)})
    sig = _checkpoint(HISTORY, HISTORY_SIG, result)
    arm = result["design_selection"]["arm"]
    _event("B148_HISTORY_CHECKPOINTED", **sig, chosen_arm=arm, new_fits=new_fits)


def _match_month_reference(reference, current, historical_cutoff):
    key = lambda row: (row["date"], row["rank"])
    ref = {key(row): row for row in reference}
    live = {key(row): row for row in current if row["date"] <= historical_cutoff}
    if ref.keys() != live.keys() or len(ref) != len(reference):
        raise RuntimeError("B148_MONTH_REFERENCE_AXIS_DRIFT")
    score_delta = 0.
    for k, h in ref.items():
        q = live[k]
        if any(h[n] != q[n] for n in ("symbol", "regime_engine", "whitebox_bits", "stress_half_new")):
            raise RuntimeError(f"B148_MONTH_CHOICES_DRIFT:{k}")
        for field in ("score", "fip_60"):
            left, right = h[field], q[field]
            if left is None or right is None:
                if left != right:
                    raise RuntimeError(f"B148_MONTH_SCORE_MISSING_DRIFT:{k}:{field}")
            else:
                score_delta = max(score_delta, abs(left - right))
        if h["maturity_status"] == "MATURED" and (
                q["maturity_status"] != "MATURED" or q["actual_exit_date"] != h["actual_exit_date"]
                or abs(h["d1_open_to_exit_net_ret_40bp"] - q["d1_open_to_exit_net_ret_40bp"]) > 2e-6):
            raise RuntimeError(f"B148_MONTH_MATURE_OUTCOME_DRIFT:{k}")
    if score_delta > 2e-6:
        raise RuntimeError(f"B148_MONTH_NUMERIC_DRIFT:{score_delta}")
    return {"prior_verified_radar_rows_matched": len(ref), "worst_prior_numeric_delta": score_delta}


def _weight_inventory():
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in WEIGHTS.iterdir() if p.is_file())


def _write_live(scope, runtime, sources):
    from b1_48_eval import sample_rows
    from b1_48_models import score_live
    from b1_48_source import load_live
    from sklearn.ensemble import HistGradientBoostingRegressor

    def forbidden(*_args, **_kwargs):
        raise RuntimeError("B148_LIVE_FIT_FORBIDDEN")

    HistGradientBoostingRegressor.fit = forbidden
    if LIVE.exists() or LIVE_SIG.exists():
        raise RuntimeError("B148_LIVE_ALREADY_CHECKPOINTED_USE_PACKAGE")
    started = _clock()
    past, history_seal = _read_checkpoint(HISTORY, HISTORY_SIG, runtime, sources)
    _fit_guard(past["fit"]["fits"])
    frozen = _weight_inventory()
    pools = load_live(workers=WORKERS)
    end = scope["live"]["through"]
    appended = set(scope["live"]["increment_dates"])
    for pool in POOLS:
        data = pools[pool]
        dates = data["calendar"]
        evidence = data["live_provenance"]
        if (dates[-1] != end or not appended.issubset(set(dates))
                or set(map(int, evidence["dated_sources"])) != appended
                or evidence["status"] != "PARTIAL" or evidence["sample_FIT"] != 0):
            raise RuntimeError(f"B148_LIVE_LITERAL_DATE_SCOPE:{pool}")
    pred = score_live(pools, WEIGHTS, past["fit"]["fits"])
    chosen = past["design_selection"]["arm_index"]
    first = scope["live"]["from"]
    rows = sample_rows(pools["light"], pred["light"], chosen, first, end)
    backtest_end = scope["history"]["last"]
    match = _match_month_reference(past["history_month_reference"], rows, backtest_end)
    if _weight_inventory() != frozen:
        raise RuntimeError("B148_LIVE_TOUCHED_FROZEN_MODEL_FILES")
    expected = [int(day) for day in pools["light"]["calendar"] if first <= day <= end]
    counts = {str(day): sum(row["date"] == day for row in rows) for day in expected}
    if counts[str(end)] != 5:
        raise RuntimeError(f"B148_LITERAL_DEC03_TOP5_NOT_OBSERVED:{counts[str(end)]}")
    result = {
        "status": "B148_LIVE_PARTIAL_CHECKPOINTED", "source_sha256": sources, "scope_sha256": runtime["scope_sha256"],
        "history_receipt": history_seal, "month_sample": {"arm": past["design_selection"]["arm"], "horizon": 5,
        "pool": "light", "fit_calls": 0, "rows": rows, "rows_by_date": counts, "expected_sessions": expected,
        "date_boundary": "12/02 and 12/03 PARTIAL", "source": pools["light"]["live_provenance"], **match},
        "runtime": {**runtime, **_usage(*started)},
    }
    sig = _checkpoint(LIVE, LIVE_SIG, result)
    _event("B148_LIVE_PARTIAL_CHECKPOINTED", **sig, sample_rows=len(rows), dec03_rows=counts[str(end)], fit_calls=0)


def _package(runtime, sources):
    from b1_48_report import build

    if PACKAGE.exists():
        raise RuntimeError("B148_ALREADY_PACKAGED")
    historical, history_seal = _read_checkpoint(HISTORY, HISTORY_SIG, runtime, sources)
    live, live_seal = _read_checkpoint(LIVE, LIVE_SIG, runtime, sources)
    if live["history_receipt"] != history_seal or live["month_sample"]["fit_calls"]:
        raise RuntimeError("B148_LIVE_WRONG_HISTORY_OR_REFIT")
    historical.pop("history_month_reference")
    verdict = {**historical, "status": "B148_COMPUTED_PENDING_INDEPENDENT_ACCEPTANCE",
               "month_sample": live["month_sample"],
               "runtime": {"history": historical["runtime"], "live": live["runtime"], "package": runtime}}
    verdict["method_notes"] = {
        "design": "Fix the light-pool H5 40bp highest full-design Calmar through 2025-12-31. "
                  "Resolve ties by net CAGR then A id. Design calendars, cash flows, outcomes and benchmarks end there.",
        "horizon": "Two pools each fit the four-fold H5 dual-regime designs. H3 and H10 are exit sensitivities "
                   "with the identical H5 score and FIT=0.",
        "turnover": "Annualized mean of actual buy plus sell notionals on execution date over same-day end NAV, "
                    "times 252 real exchange sessions. The analogous fee ratio uses actual two-sided monetary fees.",
        "market_and_trades": "Daily portfolio metrics use matched dates. Outcomes and fills are grouped by signal date. "
                             "Radar coverage is 5 choices divided by observed qualifying days, including days with no picks.",
        "NTB": "An original planned D+H close is deferred one day only if the prior observed close rank is >= 0.70. "
               "The absolute intended cap is D+10. A triggered but blocked sale remains pending for a saleable open. "
               "Capacity is five lots per sleeve and pending lots retain a slot. Same-sleeve open sales may finance entries.",
        "stress": "Exactly B60<0.20, negative one-session B60 change, and negative signed observed all-A equal-weight "
                  "close return. Halve budget for up to Top2 new entries while publishing Top5 radar.",
        "sector": "The B1 signed 2026-12-01 static sector map supplies primary HOT_LAG strictly after its vintage. "
                  "The retrospective static NON_PIT sensitivity is separate from selection and all primary live rows.",
        "benchmarks": "Signal-day same-horizon all-A net matched cohort; retain the planned closing horizon "
                      "when one-price sell deferral delays realized exit. Early sales compare the signed D2-open cohort.",
        "sample": "Per-radar single-lot shadow outcome uses the selected arm's actual exit rules. A returned value "
                  "does not imply a funded portfolio trade. No D1 lookahead in selection.",
        "gain": "Native split gain shares averaged across relevant regime and fold models. "
                "Every fitted model has the exact same 16 individual-security features and zero macros.",
        "statistics": "Same-pool A0 is reference, with a paired 20-session circular null-centered 10,000-resample "
                      "bootstrap and BH across four candidates in each fee/pool/H/slice. DSR uses five fixed accounts.",
    }
    originals = build(verdict, OUTPUT)
    digest = _write(PACKAGE, {"originals": originals, "checkpoints": [history_seal, live_seal], "count": len(originals),
                              "all_locally_verified": True})
    _event("B148_PACKAGE_READY", count=len(originals), manifest_sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "history", "live", "package"))
    parser.add_argument("--mode", choices=("history", "live"), default=None)
    parser.add_argument("--recover", action="store_true")
    options = parser.parse_args()
    if options.recover and options.action != "history":
        parser.error("--recover only applies to history")
    if options.mode is not None and options.action != "preflight":
        parser.error("--mode only applies to preflight")
    mode = ((options.mode or "history") if options.action == "preflight"
            else "history" if options.action == "history" else "live")
    scope, runtime = _verify_runtime(mode)
    sources = _source_shas(scope, needed=options.action != "preflight")
    _event("B148_OFFLINE_PROFILE_VERIFIED", action=options.action, sources_verified=len(sources), **runtime)
    if options.action == "history":
        _write_history(scope, runtime, sources, options.recover)
    elif options.action == "live":
        _write_live(scope, runtime, sources)
    elif options.action == "package":
        _package(runtime, sources)


if __name__ == "__main__":
    main()
