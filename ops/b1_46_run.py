"""Run the frozen B1-46 experiment under the owned task's offline sandbox."""

import argparse
from errno import EACCES, EPERM
from hashlib import sha256
import os
from pathlib import Path
import resource
import socket
import sys
import time

for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                 "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "ARROW_NUM_THREADS"):
    os.environ[variable] = "1"

from b1_45_run import _event, _read, _usage, _write

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "worktree"
EVIDENCE = ROOT / "evidence"
OUTPUT = ROOT / "output"
WEIGHTS = EVIDENCE / "weights"
COMPUTED = EVIDENCE / "B1_46_COMPUTED.json"
SIGNATURE = EVIDENCE / "B1_46_COMPUTED_SHA256.json"
PACKAGE = EVIDENCE / "B1_46_PREUPLOAD_MANIFEST.json"
CODE_MANIFEST = EVIDENCE / "SOURCE_SHA256.json"
SCOPE_SHA = "b11b9fff4213471a4a0fd4a3c1817bec8c23c0875610094e74b047ca09e826c7"
DSR_SHA = "51cea06b259c87da63477dc9275589b17ebeb112c50709dd2af1511003762a20"
WORKERS = 18
INHERITED_CODE = {
    "ops/b1_44_eval.py": "59237550db0c351122193ed6cb716f4aa47a9f6b212c0df66eb3e60106eff068",
    "ops/b1_44_run.py": "9ae7cf27b1a3c148b4244b6b3073d8a2f61a88c08eca2dd8b38a06985901ed18",
    "ops/b1_45_eval.py": "4d7db48b1be4c86e65b71be0eb4253d28ae24a5bfc9408e7427f7389a7cf28d8",
    "ops/b1_45_run.py": "dd10ea0dbced3e21c3aad38e1052a740f262967d949c0162a0aa86fb09ce71e0",
}


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _deny_network(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyname_ex", "socket.sendto"):
        raise PermissionError("B146_OFFLINE_NETWORK_FORBIDDEN")


def _verify_lock(scope):
    r = scope["runtime"]
    if (os.cpu_count() != WORKERS or r["logical_cores"] != WORKERS or sys.executable != r["python"]
            or Path(os.environ.get("TMPDIR", "/")).resolve() != (ROOT / "tmp").resolve()
            or not sys.dont_write_bytecode or Path(scope["allowed_write_root"]).resolve() != ROOT
            or Path(r["sandbox"]).resolve() != (EVIDENCE / "offline.sb").resolve()
            or _digest(EVIDENCE / "offline.sb") != r["offline_sb_sha256"]):
        raise RuntimeError("B146_RUNTIME_HARD_LOCK_MISMATCH")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            error = probe.connect_ex(("127.0.0.1", 9))
    except OSError as exc:
        error = exc.errno
    if error not in (EPERM, EACCES):
        raise RuntimeError(f"B146_PHYSICAL_NETWORK_DENIAL_NOT_ATTESTED:{error}")
    sys.addaudithook(_deny_network)
    return {"network_os_deny_errno": error, "audit_hook": "active", "python": sys.executable,
            "logical_cores": os.cpu_count(), "workers_requested": WORKERS, "tmpdir": str(ROOT / "tmp"),
            "no_bytecode": sys.dont_write_bytecode, "sandbox_sha256": r["offline_sb_sha256"]}


def _source_shas(scope, *, required):
    legacy = scope["baseline"]
    source = REPO / legacy["b145_reader"]
    if _digest(source) != legacy["b145_source_sha256"]:
        raise RuntimeError("B146_SIGNED_B145_READER_CHANGED")
    for relative, digest in INHERITED_CODE.items():
        if _digest(REPO / relative) != digest:
            raise RuntimeError(f"B146_INHERITED_SUPPLY_CHAIN_MISMATCH:{relative}")
    if not CODE_MANIFEST.is_file() and not required:
        return {}
    declared = _read(CODE_MANIFEST)
    if not isinstance(declared, dict) or set(declared) != set(scope["allowed_source_files"]):
        raise RuntimeError("B146_SOURCE_MANIFEST_SCOPE")
    for rel, digest in declared.items():
        path = (REPO / rel).resolve()
        if (not path.is_relative_to(REPO) or not isinstance(digest, str) or len(digest) != 64
                or _digest(path) != digest):
            raise RuntimeError(f"B146_PINNED_WRITER_FILE_CHANGED:{rel}")
    return declared


def _fit_guard(history):
    fit = history["fit"]
    records = fit["fits"]
    years = (2023, 2024, 2025, 2026)
    expected = {(a, y, regime) for a, regimes in (("E1", ("ALL",)), ("E2", ("ALL",)), ("E3", ("BEAR", "NON_BEAR")))
                for y in years for regime in regimes}
    observed = {(r["account"], r["year"], r["regime"]) for r in records}
    if (observed != expected or len(records) != 16 or fit["fit_calls"] != 16
            or fit["fit_calls_current_process"] + fit["fit_calls_recovered"] != 16
            or any(r["fit_calls"] != 1 for r in records)):
        raise RuntimeError("B146_FIT_COUNT_OR_ACCOUNT_AXIS")


def _compute(scope, history_source, source_shas, runtime, dependencies, *, recover):
    from b1_45_source import load_source
    from b1_46_eval import analyze

    if COMPUTED.exists() or SIGNATURE.exists():
        raise RuntimeError("B146_ALREADY_CHECKPOINTED_USE_PACKAGE")
    started = _clock()
    data = load_source()
    source = data["b145"]
    _event("B146_HISTORICAL_SOURCE_READY", sessions=len(data["calendar"]))
    verdict = analyze(data, WEIGHTS, history_source, scope, recover=recover, dependencies=dependencies)
    _fit_guard(verdict)
    verdict.update(run_scope=scope, scope_sha256=SCOPE_SHA, source_shas=source_shas, dsr_history_sha256=DSR_SHA,
                   source_provenance=source["provenance"], peer_provenance=source["peer_receipt"],
                   isolation=scope["locks"], runtime={**runtime, **_usage(*started)})
    digest = _write(COMPUTED, verdict)
    _write(SIGNATURE, {"checkpoint": COMPUTED.name, "sha256": digest, "bytes": COMPUTED.stat().st_size})
    _event("B146_COMPUTED_PENDING_REVIEW", sha256=digest, fit_calls=verdict["fit"]["fit_calls"],
           fit_calls_current_process=verdict["fit"]["fit_calls_current_process"],
           leader=verdict["promotion"]["leader_by_40bp_calmar"], winner=verdict["promotion"]["winner"],
           wall_seconds=verdict["runtime"]["wall_seconds"])


def _clock():
    return time.monotonic(), time.process_time(), resource.getrusage(resource.RUSAGE_CHILDREN)


def _package(source_shas):
    from b1_46_report import build

    sig = _read(SIGNATURE)
    if sig["checkpoint"] != COMPUTED.name or COMPUTED.stat().st_size != sig["bytes"]:
        raise RuntimeError("B146_CHECKPOINT_BYTES_CHANGED")
    result = _read(COMPUTED, sig["sha256"])
    if result["source_shas"] != source_shas or result["scope_sha256"] != SCOPE_SHA:
        raise RuntimeError("B146_CHECKPOINT_SOURCE_OR_SCOPE_CHANGED")
    _fit_guard(result)
    originals = build(result, OUTPUT)
    digest = _write(PACKAGE, {"originals": originals, "checkpoint": sig, "count": len(originals),
                              "all_locally_verified": True})
    _event("B146_PACKAGE_READY_FOR_INDEPENDENT_REVIEW", count=len(originals), manifest_sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "compute", "package"))
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    if args.recover and args.action != "compute":
        parser.error("--recover only applies to compute")
    scope = _read(EVIDENCE / "SCOPE.json", SCOPE_SHA)
    history = _read(EVIDENCE / "DSR_HISTORY.json", DSR_SHA)
    runtime = _verify_lock(scope)
    source_shas = _source_shas(scope, required=args.action != "preflight")
    _event("B146_PHYSICAL_OFFLINE_LOCK_VERIFIED", **runtime, sources_verified=len(source_shas))
    if args.action == "package":
        _package(source_shas)
        return
    from b1_46_eval import verify_dependency_abi

    dependencies = verify_dependency_abi()
    _event("B146_SIGNED_EVALUATION_DEPENDENCIES_MATCH", d3_signed_weights=len(dependencies[3]))
    if args.action == "compute":
        _compute(scope, history, source_shas, runtime, dependencies, recover=args.recover)


if __name__ == "__main__":
    main()
