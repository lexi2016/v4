"""Launch the exact isolated native window from its verified LaunchAgent."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from select import select
from time import monotonic, sleep
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RELEASE = ROOT / "content_projection/formal_admission_manifest.json"
SOURCE = ROOT / "act027_20261129/rollout/staged/runtime_source"
NATIVE_LABEL = "com.lexi.v4core.r21-d30-native-dispatch"
ZONE = ZoneInfo("Asia/Shanghai")
WINDOWS = ((7, 0), (9, 25), (9, 35), (9, 40), (9, 45), (10, 30), (13, 15), (15, 0),
           (15, 40), (15, 55), (16, 10), (17, 20), (17, 30), (18, 0), (19, 0), (21, 15))


def candidate_runtime(manifest):
    candidate_source = HERE / "runtime_source"
    candidate = manifest["d30_native_execution"]
    files = {}
    for path in candidate_source.rglob("*"):
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("NATIVE_D30_SOURCE_ESCAPES")
        if path.is_file():
            files[path.relative_to(candidate_source).as_posix()] = sha256(path.read_bytes()).hexdigest()
    if (len(files) != candidate["file_count"] or files["v4_core/runner/cli.py"] != candidate["runner_sha256"]
            or sha256((json.dumps(files, indent=2, sort_keys=True) + "\n").encode()).hexdigest() != candidate["tree_sha256"]
            or sha256(Path(__file__).read_bytes()).hexdigest() != candidate["entry_sha256"]):
        raise ValueError("NATIVE_D30_RELEASE_SOURCE_MISMATCH")
    return candidate_source


def main():
    now = datetime.now(ZONE)
    if os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != NATIVE_LABEL or not any(
        timedelta(0) <= now - now.replace(hour=hour, minute=minute, second=0, microsecond=0) <= timedelta(seconds=120)
        for hour, minute in WINDOWS
    ):
        print(json.dumps({"status": "NOT_RUN", "reason": "OUTSIDE_NATURAL_GATE", "observed_at": now.isoformat()}))
        return 0
    raw = RELEASE.read_bytes()
    manifest = json.loads(raw)
    if (sha256(raw).hexdigest() != os.environ["V4_RELEASE_MANIFEST_SHA256"]
            or manifest["candidate_commit_sha"] != os.environ["V4_CANDIDATE_COMMIT_SHA"]
            or manifest["track"] != "r21_isolated_readonly_18874"
            or manifest["native_scope"] != {"label": NATIVE_LABEL, "date": now.date().isoformat()}
            or Path(os.environ["V4_CORE_HOME"]).resolve(strict=True) != ROOT / "home"
            or os.environ["V4_API_PORT"] != "18874" or os.environ["V4_API_HOST"] != "127.0.0.1"
            or Path.cwd().resolve(strict=True) != SOURCE):
        raise ValueError("NATIVE_D30_SCOPE_OR_VERSION_MISMATCH")
    sys.path.insert(0, str(ROOT))
    from run_readonly_trial import verify_source
    verify_source()
    os.chdir(candidate_runtime(manifest))
    os.environ["V4_NATURAL_SCHEDULER_LABEL"] = NATIVE_LABEL
    return launch_window(now)


def launch_window(observed_at):
    # The verified launchd invocation releases its calendar label after the
    # worker creates an independent session. The worker keeps the inherited
    # service identity and still has to pass the CLI's native provenance gate.
    ready_read, ready_write = os.pipe()
    worker = os.fork()
    if worker:
        os.close(ready_write)
        try:
            ready, _, _ = select([ready_read], [], [], 2)
            if not ready or os.read(ready_read, 1) != b"1":
                raise RuntimeError("NATIVE_WINDOW_WORKER_SESSION_UNVERIFIED")
        finally:
            os.close(ready_read)
        print(json.dumps({"status": "NATIVE_WINDOW_WORKER_ADMITTED",
                          "observed_at": observed_at.isoformat(), "worker_pid": worker}), flush=True)
        return 0

    os.close(ready_read)
    try:
        os.setsid()
        os.write(ready_write, b"1")
    finally:
        os.close(ready_write)
    deadline = monotonic() + 2
    while os.getppid() != 1 and monotonic() < deadline:
        sleep(0.02)
    if os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != NATIVE_LABEL:
        raise RuntimeError("NATIVE_WINDOW_WORKER_PROVENANCE_UNVERIFIED")
    os.execv(sys.executable, [sys.executable, "-EBs", "-m", "v4_core", "run-slot", "--scheduled"])
    raise AssertionError("UNREACHABLE")


if __name__ == "__main__":
    raise SystemExit(main())
