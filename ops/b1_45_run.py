"""Task-local offline compute and deterministic packaging for B1-45."""
import argparse
from errno import EACCES, EPERM
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import socket
import sys
import time

for variable in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                 "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS", "ARROW_NUM_THREADS"):
    os.environ[variable] = "1"

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT / "worktree"
EVIDENCE = ROOT / "evidence"
OUTPUT = ROOT / "output"
WEIGHTS = EVIDENCE / "weights"
COMPUTED = EVIDENCE / "B1_45_COMPUTED.json"
SIGNATURE = EVIDENCE / "B1_45_COMPUTED_SHA256.json"
PACKAGE = EVIDENCE / "B1_45_PREUPLOAD_MANIFEST.json"
CODE_MANIFEST = EVIDENCE / "SOURCE_SHA256.json"
SCOPE_SHA = "190e082d6f441c164725e49bea034c81812ab4e2266f24daa26de6a0fd0a3f3e"
DSR_SHA = "48021fbafb964c867507b488abe7be059aca24c93577090c7f3e9cca9eea0a41"
WORKERS = 18


def _read(path, expected=None):
    raw = path.read_bytes()
    if expected is not None and sha256(raw).hexdigest() != expected:
        raise RuntimeError(f"B145_RUNTIME_INPUT_SHA_MISMATCH:{path.name}")
    return json.loads(raw)


def _json_default(value):
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "tolist") and hasattr(value, "dtype"):
        return value.tolist()
    raise TypeError(f"B145_RUNTIME_NON_JSON_TYPE:{type(value).__name__}")


def _raw(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=True,
                       default=_json_default) + "\n").encode()


def _write(path, value):
    content = _raw(value)
    signature = sha256(content).hexdigest()
    if path.is_file():
        if path.read_bytes() != content:
            raise RuntimeError(f"B145_RUNTIME_IMMUTABLE_CHECKPOINT_CONFLICT:{path.name}")
        return signature
    pending = path.with_suffix(".writing")
    try:
        with pending.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(pending, path)
    finally:
        if pending.exists():
            pending.unlink()
    return signature


def _event(phase, **values):
    print(json.dumps({"phase": phase, "pid": os.getpid(), **values}, ensure_ascii=False), flush=True)


def _deny_network(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyname_ex", "socket.sendto"):
        raise PermissionError("B145_OFFLINE_NETWORK_FORBIDDEN")


def _verify_lock(scope):
    if (os.cpu_count() != WORKERS or sys.executable != scope["runtime"]["python"]
            or Path(os.environ.get("TMPDIR", "/")).resolve() != (ROOT / "tmp").resolve()
            or not sys.dont_write_bytecode or Path(scope["allowed_write_root"]).resolve() != ROOT):
        raise RuntimeError("B145_RUNTIME_RESOURCE_OR_PATH_LOCK")
    # Loopback authorization must be denied by the actual inherited OS policy.
    result = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as test:
            result = test.connect_ex(("127.0.0.1", 9))
    except OSError as error:
        result = error.errno
    if result not in (EPERM, EACCES):
        raise RuntimeError(f"B145_ACTUAL_NETWORK_ISOLATION_NOT_ATTESTED:{result}")
    sys.addaudithook(_deny_network)
    return {"network_os_deny_errno": result, "audit_hook": "active",
            "tmpdir": str(ROOT / "tmp"), "logical_cores": os.cpu_count(), "workers_requested": WORKERS,
            "python": sys.executable, "no_bytecode": sys.dont_write_bytecode}


def _source_shas(scope, required):
    if not CODE_MANIFEST.is_file() and not required:
        return {}
    expected = _read(CODE_MANIFEST)
    if not isinstance(expected, dict) or set(expected) != set(scope["allowed_source_files"]):
        raise RuntimeError("B145_SOURCE_HASH_MANIFEST_SCOPE")
    for rel, digest in expected.items():
        path = (REPO / rel).resolve()
        if (not path.is_relative_to(REPO) or not isinstance(digest, str) or len(digest) != 64
                or sha256(path.read_bytes()).hexdigest() != digest):
            raise RuntimeError(f"B145_SIGNED_SOURCE_CHANGED:{rel}")
    return expected


def _usage(start, cpu_start, child_before):
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"wall_seconds": time.monotonic() - start, "parent_cpu_seconds": time.process_time() - cpu_start,
            "child_cpu_seconds": child.ru_utime + child.ru_stime - child_before.ru_utime - child_before.ru_stime,
            "parent_peak_rss_bytes_macos": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "child_peak_rss_bytes_macos": child.ru_maxrss, "pid": os.getpid(), "pgid": os.getpgrp()}


def _weight_keys(history):
    fit = history["fit"]
    records = fit["fits"]
    keys = {(r["account"], r["year"], r["regime"]) for r in records}
    if (len(keys) != 20 or len(records) != 20 or fit["fit_calls"] != 20
            or fit["fit_calls_current_process"] + fit["fit_calls_recovered"] != 20
            or any(r["fit_calls"] != 1 for r in records)):
        raise RuntimeError("B145_FIT_COUNT_OR_IDENTITY_CONTRACT")
    return keys


def _compute(scope, source_shas, runtime, *, recover):
    from b1_45_eval import analyze, verify_dependency_abi
    from b1_45_source import load_source

    if COMPUTED.exists() or SIGNATURE.exists():
        raise RuntimeError("B145_COMPUTE_ALREADY_CHECKPOINTED_USE_PACKAGE")
    start, cpu = time.monotonic(), time.process_time()
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    dsr_history = _read(EVIDENCE / "DSR_HISTORY.json", DSR_SHA)
    dependencies = verify_dependency_abi()
    _event("SIGNED_EVALUATION_DEPENDENCIES_MATCH", next_true_module=dependencies[0][-1].frozen.__name__)
    data = load_source()
    source = data["b145"]
    _event("HISTORICAL_SOURCE_READY", sessions=len(data["calendar"]))
    history = analyze(data, WEIGHTS, dsr_history, recover=recover, dependency_bundle=dependencies)
    _weight_keys(history)
    history.update(
        run_scope=scope, scope_sha256=SCOPE_SHA, source_shas=source_shas, dsr_history_sha256=DSR_SHA,
        source_provenance=source["provenance"], peer_provenance=source["peer_receipt"],
        runtime={**runtime, **_usage(start, cpu, children)},
        isolation=scope["locks"],
    )
    signature = _write(COMPUTED, history)
    _write(SIGNATURE, {"checkpoint": COMPUTED.name, "sha256": signature, "bytes": COMPUTED.stat().st_size})
    _event("COMPUTED_PENDING_REVIEW", sha256=signature, fit_calls=history["fit"]["fit_calls"],
           fit_calls_current_process=history["fit"]["fit_calls_current_process"],
           leader=history["promotion"]["leader_by_40bp_calmar"], winner=history["promotion"]["winner"],
           wall_seconds=history["runtime"]["wall_seconds"])


def _package(source_shas):
    from b1_45_report import build

    sig = _read(SIGNATURE)
    if COMPUTED.stat().st_size != sig["bytes"]:
        raise RuntimeError("B145_COMPLETED_CHECKPOINT_BYTES_CHANGED")
    history = _read(COMPUTED, sig["sha256"])
    if history["source_shas"] != source_shas or history["scope_sha256"] != SCOPE_SHA:
        raise RuntimeError("B145_COMPLETED_CHECKPOINT_CODE_CHANGED")
    _weight_keys(history)
    files = build(history, OUTPUT)
    receipt = {"originals": files, "checkpoint": sig, "count": len(files), "all_locally_verified": True}
    digest = _write(PACKAGE, receipt)
    _event("PACKAGE_READY_FOR_INDEPENDENT_REVIEW", count=len(files), manifest_sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "compute", "package"))
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    if args.recover and args.action != "compute":
        parser.error("--recover only applies to compute")
    scope = _read(EVIDENCE / "SCOPE.json", SCOPE_SHA)
    _read(EVIDENCE / "DSR_HISTORY.json", DSR_SHA)
    runtime = _verify_lock(scope)
    source_shas = _source_shas(scope, args.action != "preflight")
    _event("PHYSICAL_OFFLINE_LOCK_VERIFIED", **runtime, sources_verified=len(source_shas))
    if args.action == "preflight":
        from b1_45_eval import verify_dependency_abi

        dependencies = verify_dependency_abi()
        _event("SIGNED_EVALUATION_DEPENDENCIES_MATCH", next_true_module=dependencies[0][-1].frozen.__name__)
    elif args.action == "compute":
        _compute(scope, source_shas, runtime, recover=args.recover)
    elif args.action == "package":
        _package(source_shas)


if __name__ == "__main__":
    main()
