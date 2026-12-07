"""Supervise the pinned, read-only ZSXQ owner output transfer."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
LABEL = "com.lexi.v4.act032p.zsxq-owner-export-20261203"
RELEASE = Path.home() / "Library/Application Support/com.lexi.v4.local/candidates/v4-core-act032p-09cf224049bf-live-20261203"
ROOT, HOME = RELEASE / "runtime_source", RELEASE / "home"
MARKER = "v4_core/runner/zsxq_owner_export.py"
SAFE = {
    "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    "production_switch": "NO_GO", "natural_plan_execution_verified": False, "whole_tree_coverage": "UNKNOWN",
}
CALENDAR_MEMBER = "pins/calendar.json"
ONE_SHOT_DAY = "2026-12-07"
ONE_SHOT_ARGS = ("--owner-slot", "0900")
ONE_SHOT_TARGET = "research/1000"


def install_export_boundary(day):
    """Deny egress and child execution. Limit writes to the exact staged intake."""
    # The sealed NumPy initializer otherwise mutates this one process variable.
    os.environ["OPENBLAS_MAIN_FREE"] = "1"
    allowed_dirs = (
        HOME / "data/native_inputs" / day / "staged",
        HOME / "logs/writer_assertions",
    )
    allowed_folders = {HOME / "data/native_inputs", HOME / "data/native_inputs" / day, HOME / "logs"}
    denials = Counter()
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    called = False
    probe = object()

    def write_scope(value, *, directory=False):
        if isinstance(value, int):
            return True
        path = Path(os.fsdecode(value)).absolute()
        if path.resolve() != path:
            return False
        return (directory and path in allowed_folders) or any(path.is_relative_to(allowed) for allowed in allowed_dirs)

    def hook(event, args):
        nonlocal called
        if event == "v4.zsxq.owner.boundary_probe" and args == (probe,):
            called = True
        denied = (
            event.startswith(("socket.", "subprocess.", "ctypes.", "sqlite3.", "urllib."))
            or event in {"os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn",
                         "os.putenv", "os.unsetenv", "pty.spawn", "webbrowser.open", "os.symlink", "os.link"}
        )
        if event == "open" and args[2] & write_flags:
            denied = not write_scope(args[0])
        elif event in {"os.unlink", "os.remove", "os.rmdir", "os.chmod", "os.chown", "os.truncate"}:
            denied = not write_scope(args[0])
        elif event == "os.mkdir":
            denied = not write_scope(args[0], directory=True)
        elif event == "os.rename":
            denied = not write_scope(args[0]) or not write_scope(args[1])
        elif event == "import" and args[0].split(".", 1)[0] in {
                "futu", "keyring", "google_auth_oauthlib", "playwright", "selenium",
        }:
            denied = True
        if denied:
            denials[event] += 1
            raise PermissionError("ZSXQ_EXPORT_IO_DENIED")

    sys.addaudithook(hook)
    sys.audit("v4.zsxq.owner.boundary_probe", probe)
    if not called:
        raise PermissionError("ZSXQ_EXPORT_IO_GUARD_UNKNOWN")
    return lambda: {"boundary": "CPYTHON_PRE_SYSCALL_AUDIT_ONLY", "denials_by_method": dict(denials),
                    "completions_of_denied_attempts": 0}


def pinned_exporter():
    seal = os.environ["V4_RELEASE_MANIFEST_SHA256"]
    commit = os.environ["V4_CANDIDATE_COMMIT_SHA"]
    manifest = ROOT / "release_manifest.json"
    launcher = ROOT / "launch/plan_tick.py"
    if ROOT.resolve() != ROOT or any(p.is_symlink() or not p.is_file() for p in (manifest, launcher)):
        raise ValueError("ZSXQ_EXPORT_RELEASE_PATH_UNBOUND")
    raw = manifest.read_bytes()
    if sha256(raw).hexdigest() != seal:
        raise ValueError("ZSXQ_EXPORT_RELEASE_SHA_MISMATCH")
    package = json.loads(raw)
    program = launcher.read_bytes()
    if sha256(program).hexdigest() != package["files"]["launch/plan_tick.py"] or MARKER not in package["files"]:
        raise ValueError("ZSXQ_EXPORT_LAUNCHER_BINDING_INVALID")
    namespace = {"__name__": "_zsxq_pinned_plan", "__file__": str(launcher)}
    exec(compile(program, str(launcher), "exec"), namespace)
    pinned = namespace["pin_release"](ROOT, seal, commit)
    runtime = namespace["_runtime_pins"](ROOT, pinned)
    sys.meta_path.insert(0, namespace["_PinnedFinder"](ROOT, pinned["files"], runtime, namespace["_RUNTIME_PACKAGES"]))
    if pinned.get("session_calendar") != CALENDAR_MEMBER:
        raise ValueError("ZSXQ_EXPORT_CALENDAR_UNBOUND")
    calendar_path = namespace["_bound_member"](ROOT, CALENDAR_MEMBER)
    return commit, seal, calendar_path, pinned["files"][CALENDAR_MEMBER]


def select_slot(day, actual, argv, exporter):
    if not argv:
        return exporter.scheduled_owner_slot(day, actual)
    if day != ONE_SHOT_DAY or tuple(argv) != ONE_SHOT_ARGS:
        raise ValueError("ZSXQ_EXPORT_ONE_SHOT_SCOPE_UNAUTHORIZED")
    if exporter._next_role("0900") != ONE_SHOT_TARGET:
        raise ValueError("ZSXQ_EXPORT_ONE_SHOT_TARGET_UNBOUND")
    opens = actual.replace(hour=9, minute=5, second=0, microsecond=0)
    cutoff = exporter.role_cutoff(day, ONE_SHOT_TARGET)
    return "0900" if opens <= actual < cutoff else None


def run():
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != LABEL
            or os.environ.get("V4_ZSXQ_OWNER_EXPORT_LABEL") != LABEL):
        return {"status": "NOT_RUN", "reason": "ZSXQ_OWNER_EXPORT_SUPERVISOR_UNBOUND"}
    allow_env = {"HOME", "PATH", "TZ", "V4_RELEASE_MANIFEST_SHA256", "V4_CANDIDATE_COMMIT_SHA",
                 "XPC_SERVICE_NAME", "V4_ZSXQ_OWNER_EXPORT_LABEL"}
    for key in set(os.environ) - allow_env:
        del os.environ[key]
    commit, seal, calendar_path, calendar_sha = pinned_exporter()
    actual = datetime.now(ZONE)
    day = actual.date().isoformat()
    audit = install_export_boundary(day)
    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.runner import zsxq_owner_export

    calendar = SessionCalendar.load(calendar_path, calendar_sha, require_v2=True)
    sessions = [calendar.session(market, day) for market in ("A", "HK")]
    if not any(sessions):
        return {"status": "NOT_RUN", "reason": "ZSXQ_EXPORT_CALENDAR_CLOSED", "date": day}
    slot = select_slot(day, actual, sys.argv[1:], zsxq_owner_export)
    if not slot:
        return {"status": "NOT_RUN", "reason": "ZSXQ_EXPORT_OUTSIDE_EXACT_CLOCK", "date": day}
    role = zsxq_owner_export._next_role(slot)
    if role is None:
        raise ValueError("ZSXQ_EXPORT_NEXT_ROLE_UNBOUND")
    cfg = V4Config.from_env(HOME, api_port=18874, enable_native_workflows=True)
    zsxq_owner_export.require_capture_config(cfg, day, roles=frozenset({role}))
    owner = Path.home() / "Library/Application Support/com.lexi.v35.local/state/data"
    receipt = zsxq_owner_export.export_owner(owner, day, slot, actual, cfg=cfg)
    return {**receipt, "candidate_commit_sha": commit, "release_sha256": seal,
            "calendar_sha256": calendar_sha, "io_python_audit": audit()}


if __name__ == "__main__":
    try:
        result = run()
    except Exception as error:
        result = {"status": "CANNOT_CONFIRM", "reason": type(error).__name__}
    print(json.dumps({**result, **SAFE}, ensure_ascii=False, sort_keys=True))
