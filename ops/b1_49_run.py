"""Signed B1-49 history, separately isolated shadow days and four originals."""

from __future__ import annotations

import argparse
from errno import EACCES, EPERM
from hashlib import file_digest
import os
from pathlib import Path
import resource
import socket
import sys
import time

for _thread in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "ARROW_NUM_THREADS"):
    os.environ[_thread] = "1"

from b1_45_run import _event, _read, _usage, _write


ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "worktree"
EVIDENCE = ROOT / "evidence"
OUTPUT = ROOT / "output"
HISTORY = EVIDENCE / "B1_49_HISTORY.json"
HISTORY_SIG = EVIDENCE / "B1_49_HISTORY_SHA256.json"
LIVE = EVIDENCE / "B1_49_LIVE_PARTIAL.json"
LIVE_SIG = EVIDENCE / "B1_49_LIVE_PARTIAL_SHA256.json"
PACKAGE = EVIDENCE / "B1_49_PREUPLOAD_MANIFEST.json"
SCOPE = EVIDENCE / "SCOPE.json"
SCOPE_SIG = EVIDENCE / "SCOPE_SHA256.json"
PYTHON = "/Users/lexi/Library/Application Support/com.lexi.v4.local/runtime/venvs/v3.5-mac/bin/python"
WORKERS = 18
PROFILE_SHA = {"history": "fad5c54e6e4ab61e31cb924bcc19636435eab2b4b857ad7782a7a7630378cc26",
               "live": "4ed055153cb8db98a08eb7815668f9d8d1687febf52437cc663b3864ee1508bf"}
BASE_SHA = {"ops/b1_48_eval.py": "a735b2b241935133671c4ed8b5dad6342eccea98ba4000339868c262302f71fc",
            "ops/b1_48_source.py": "2c32b2fb3bc6e38e6204bc46ef5b6dcac61db2d6a778dd42e241d45e97e77dec",
            "ops/b1_48_models.py": "a8cf6a4f56da6c27a62fab3dcb0b9d1054f6e14a016a54445e9a40995c150f09"}


def _file_sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _network_audit(event, _args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyname_ex", "socket.sendto"}:
        raise PermissionError("B149_OFFLINE_NETWORK_FORBIDDEN")


def _runtime(mode):
    expected = os.environ.get("B149_SCOPE_SHA256")
    if expected != _read(SCOPE_SIG)["scope_sha256"]:
        raise RuntimeError("B149_SCOPE_SHA_NOT_FROZEN")
    scope = _read(SCOPE, expected)
    if (not sys.dont_write_bytecode or sys.executable != PYTHON or os.cpu_count() != WORKERS
            or Path(scope["allowed_root"]).resolve() != ROOT
            or Path(os.environ.get("TMPDIR", "/")).resolve() != ROOT / "tmp"
            or scope["model"]["actual_FIT"] != 0 or "TDX_WORK=FORBIDDEN" not in scope["hard_locks"]):
        raise RuntimeError("B149_RUNTIME_SCOPE_MISMATCH")
    profile = EVIDENCE / f"offline_{mode}.sb"
    profile_sha = _file_sha(profile)
    if profile_sha != PROFILE_SHA[mode]:
        raise RuntimeError("B149_SANDBOX_SHA")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            denied = probe.connect_ex(("127.0.0.1", 9))
        except OSError as exc:
            denied = exc.errno
    if denied not in (EPERM, EACCES):
        raise RuntimeError(f"B149_NETWORK_OS_NOT_DENIED:{denied}")
    sys.addaudithook(_network_audit)
    networks = {"network_os_deny_errno": denied, "python_network_audit_active": True}
    receipt = {"logical_cores": os.cpu_count(), "requested_workers": WORKERS, "python": sys.executable,
               "scope_sha256": expected, "sandbox_mode": mode, "sandbox_sha256": profile_sha, **networks}
    return scope, receipt


def _source_shas(scope):
    writers = ("b149_inputs", "b149_eval")
    allowed = {path for writer in writers for path in scope["ownership"][writer]}
    source = _read(EVIDENCE / "SOURCE_SHA256.json")
    if set(source) != allowed:
        raise RuntimeError("B149_SOURCE_ALLOWLIST_MISMATCH")
    for relative, expected in {**BASE_SHA, **source}.items():
        path = (REPO / relative).resolve()
        if not path.is_relative_to(REPO) or _file_sha(path) != expected:
            raise RuntimeError(f"B149_SOURCE_MANIFEST_SHA_MISMATCH:{relative}")
    return source


def _clock():
    return time.monotonic(), time.process_time(), resource.getrusage(resource.RUSAGE_CHILDREN)


def _checkpoint(path, signature, value):
    digest = _write(path, value)
    sealed = {"name": path.name, "sha256": digest, "bytes": path.stat().st_size}
    _write(signature, sealed)
    return sealed


def _read_checkpoint(path, signature, runtime, source):
    sealed = _read(signature)
    if sealed["name"] != path.name or sealed["bytes"] != path.stat().st_size:
        raise RuntimeError("B149_CHECKPOINT_BYTES_CHANGED")
    value = _read(path, sealed["sha256"])
    if value["source_sha256"] != source or value["scope_sha256"] != runtime["scope_sha256"]:
        raise RuntimeError("B149_CHECKPOINT_SCOPE_OR_CODE_CHANGED")
    return value, sealed


def _inputs(mode, scope):
    from b1_49_inputs import load_inputs

    payload = load_inputs(mode, workers=WORKERS)
    receipt = payload["receipt"]
    if receipt["fit_calls"] != 0 or receipt["model_inventory_verified"] != 16:
        raise RuntimeError("B149_FORBIDDEN_FIT_OR_INCOMPLETE_WEIGHTS")
    calendar = payload["data"]["calendar"]
    expected = scope["history"] if mode == "history" else scope["live"]
    if mode == "history":
        if (len(calendar) != expected["calendar_days"] or calendar[0] != expected["first"]
                or calendar[-1] != expected["last"] or payload["baseline_live"] is not None):
            raise RuntimeError("B149_HISTORY_SOURCE_DATE_ESCAPE")
    else:
        facts = payload["data"]["live_provenance"]["dated_sources"]
        if calendar[-1] != expected["through"] or set(map(int, facts)) != set(expected["increment_dates"]):
            raise RuntimeError("B149_LIVE_INCREMENTS_MISSING")
        latest = facts.get(expected["through"], facts.get(str(expected["through"])))
        d4 = expected["d4"]
        if (latest["receipt_sha256"] != d4["receipt_sha256"] or latest["status"] != expected["status"]
                or latest["SH_SZ_accepted"] != d4["approved"] or latest["SH_SZ_reconciled"] != d4["cohort_size"]):
            raise RuntimeError("B149_D4_SIGNED_SCOPE_MISMATCH")
    _event("B149_INPUT_READY", mode=mode, candidate_rows=len(payload["data"]["signal"]),
           calendar_days=len(calendar), actual_FIT=0)
    return payload


def _history(scope, runtime, source):
    from b1_49_eval import frozen_sample_overlap, shadow, summarize

    if HISTORY.exists() or HISTORY_SIG.exists():
        raise RuntimeError("B149_HISTORY_ALREADY_CHECKPOINTED")
    start = _clock()
    projected = _inputs("history", scope)
    data, prediction, extra = (projected[k] for k in ("data", "predictions", "extra"))
    verdict = summarize(data, prediction, extra, projected["baseline_history"], workers=WORKERS, progress=_event)
    arm = verdict["ablation"]["shadow_arm"]
    checkpoint_shadow = shadow(data, prediction, extra, arm, scope["history"]["last"])
    verdict.update(status="B149_HISTORY_CHECKPOINTED", scope=scope, source_sha256=source,
                   scope_sha256=runtime["scope_sha256"], input_receipt=projected["receipt"],
                   actual_FIT=0, history_shadow_reference=checkpoint_shadow,
                   frozen_b148_shadow_overlap=frozen_sample_overlap(data, prediction, projected["baseline_history"]),
                   runtime={**runtime, **_usage(*start)})
    sig = _checkpoint(HISTORY, HISTORY_SIG, verdict)
    _event("B149_HISTORY_CHECKPOINTED", **sig, shadow_arm=arm, winner=verdict["ablation"]["winner"], actual_FIT=0)


def _live(scope, runtime, source):
    from b1_49_eval import frozen_sample_overlap, shadow, shadow_overlap

    if LIVE.exists() or LIVE_SIG.exists():
        raise RuntimeError("B149_LIVE_ALREADY_CHECKPOINTED")
    start = _clock()
    history, history_seal = _read_checkpoint(HISTORY, HISTORY_SIG, runtime, source)
    projected = _inputs("live", scope)
    data, prediction, extra = (projected[k] for k in ("data", "predictions", "extra"))
    result = shadow(data, prediction, extra, history["ablation"]["shadow_arm"], scope["live"]["through"])
    endpoint = [r for r in result["rows"] if r["date"] == scope["live"]["through"] and r["rank"] is not None]
    if any(r["maturity_status"] != "PENDING_MATURITY" or r["shadow_status"] != "PARTIAL" for r in endpoint):
        raise RuntimeError("B149_UNMATURED_D4_OUTCOME")
    old = frozen_sample_overlap(data, prediction, projected["baseline_history"], projected["baseline_live"])
    current = shadow_overlap(history["history_shadow_reference"], result)
    evidence = {"status": "B149_LIVE_PARTIAL_CHECKPOINTED", "month_shadow": result, "actual_FIT": 0,
                "history_receipt": history_seal, "scope_sha256": runtime["scope_sha256"], "source_sha256": source,
                "live_source": data["live_provenance"], "input_receipt": projected["receipt"],
                "shadow_overlap": current, "frozen_b148_shadow_overlap": old,
                "runtime": {**runtime, **_usage(*start)}}
    sig = _checkpoint(LIVE, LIVE_SIG, evidence)
    _event("B149_LIVE_PARTIAL_CHECKPOINTED", **sig, latest_date=result["last"], latest_candidates=len(endpoint),
           rows=len(result["rows"]), exact_overlap=current["rows"], actual_FIT=0)


def _package(_scope, runtime, source):
    from b1_49_report import build

    if PACKAGE.exists():
        raise RuntimeError("B149_ALREADY_PACKAGED")
    history, history_seal = _read_checkpoint(HISTORY, HISTORY_SIG, runtime, source)
    live, live_seal = _read_checkpoint(LIVE, LIVE_SIG, runtime, source)
    if live["history_receipt"] != history_seal or history["actual_FIT"] or live["actual_FIT"]:
        raise RuntimeError("B149_LIVE_WRONG_HISTORY_OR_REFIT")
    history.pop("history_shadow_reference")
    verdict = {**history, "status": "B149_COMPUTED_PENDING_INDEPENDENT_ACCEPTANCE",
               "month_shadow": live["month_shadow"], "live_source": live["live_source"],
               "live_input_receipt": live["input_receipt"], "shadow_overlap": live["shadow_overlap"],
               "frozen_b148_live_overlap": live["frozen_b148_shadow_overlap"],
               "runtime": {"history": history["runtime"], "live": live["runtime"], "package": runtime}}
    originals = build(verdict, OUTPUT)
    digest = _write(PACKAGE, {"originals": originals, "checkpoints": [history_seal, live_seal],
                              "count": len(originals), "all_locally_verified": True})
    _event("B149_PACKAGE_READY", count=len(originals), manifest_sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("history", "live", "package"))
    args = parser.parse_args()
    mode = "history" if args.action == "history" else "live"
    scope, runtime = _runtime(mode)
    sources = _source_shas(scope)
    _event("B149_OFFLINE_PROFILE_VERIFIED", action=args.action, sources_verified=len(sources), **runtime)
    actions = {"history": _history, "live": _live, "package": _package}
    actions[args.action](scope, runtime, sources)


if __name__ == "__main__":
    main()
