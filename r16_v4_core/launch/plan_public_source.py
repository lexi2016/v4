"""Optional sealed entry for the existing US-close and JP/KR source owner."""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sys
from zoneinfo import ZoneInfo


ENTRY = "launch/plan_public_source.py"
POLICY = "pins/timed-context-owner.json"
CAPTURE_ROLES = "pins/native-capture-roles.json"
CALENDAR = "pins/calendar.json"
SCHEMA = "v4.plan_timed_context_owner.v1"
OPERATIONS = {
    "us-close": ("workbench/context-us-close", "www.futunn.com"),
    "0800-context": ("workbench/context-asia-open", "query1.finance.yahoo.com"),
}
LABEL = "com.lexi.v4core.r21-plan-public-context."
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def validate_policy(policy, owner_home):
    expected = {"schema": SCHEMA, "home": owner_home, "production_switch": "NO_GO",
                "operations": {name: {"role": role, "https_host": host} for name, (role, host) in OPERATIONS.items()}}
    if not isinstance(owner_home, str) or not Path(owner_home).is_absolute() or policy != expected:
        raise ValueError("PLAN_TIMED_CONTEXT_POLICY_UNBOUND")


def owner_clock(calendar, now, operation):
    from v4_core.runner.plan import CLAIM_WINDOW
    from v4_core.runner.plan_dynamic_events import US_CLOSE_BUFFER

    if operation == "us-close":
        bound = (calendar.latest_completed("US", now).close_at + US_CLOSE_BUFFER).astimezone(now.tzinfo)
    elif operation == "0800-context":
        bound = now.replace(hour=8, minute=0, second=0, microsecond=0)
    else:
        raise ValueError("PLAN_TIMED_CONTEXT_OPERATION_UNBOUND")
    if bound.date() != now.date() or not bound <= now < bound + CLAIM_WINDOW:
        raise ValueError("PLAN_TIMED_CONTEXT_OUTSIDE_NATURAL_WINDOW")
    return bound


def audit_hook(host, socket_allowed, stage, protected, legacy):
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def path_allowed(value, *, write=False, create_directory=False):
        if isinstance(value, os.PathLike):
            value = os.fspath(value)
        if not isinstance(value, (str, bytes)):
            return
        logical = Path(os.path.abspath(os.fsdecode(value)))
        for path in (logical, logical.resolve()):
            if path in legacy or any(path.is_relative_to(root) for root in protected):
                raise PermissionError("PLAN_TIMED_CONTEXT_PROTECTED_PATH")
            if write and not path.is_relative_to(stage) and not (
                    create_directory and path in {stage.parent, stage.parent.parent}):
                raise PermissionError("PLAN_TIMED_CONTEXT_WRITE_OUTSIDE_STAGE")

    def check(event, args):
        if event == "socket.getaddrinfo" and args[:2] == (host, 443):
            return
        if (event == "socket.__new__" and args[1] in {socket.AF_INET, socket.AF_INET6}
                and args[2] == socket.SOCK_STREAM and args[3] in {0, socket.IPPROTO_TCP}):
            return
        if (event == "socket.connect" and isinstance(args[1], tuple) and len(args[1]) >= 2
                and args[1][1] == 443 and socket_allowed(args[1])):
            return
        if event.startswith(("socket.", "subprocess.", "ctypes.", "os.exec", "os.spawn", "os.posix_spawn",
                             "os.fork", "os.system", "os.kill", "sqlite3.connect")):
            raise PermissionError("PLAN_TIMED_CONTEXT_EXTERNAL_IO_DENIED")
        if event == "import":
            name = args[0].split(".")[0]
            if name != "v4_core" and name not in sys.stdlib_module_names:
                raise ImportError("PLAN_TIMED_CONTEXT_IMPORT_DENIED")
        if event == "open":
            path_allowed(args[0], write=bool(args[2] & write_flags))
        if event in {"os.listdir", "os.scandir"}:
            path_allowed(args[0])
        if event == "os.mkdir":
            path_allowed(args[0], write=True, create_directory=True)
        if event in {"os.remove", "os.rmdir", "os.chmod", "os.chown", "os.truncate"}:
            path_allowed(args[0], write=True)
        if event in {"os.rename", "os.symlink", "os.link"}:
            path_allowed(args[0], write=True)
            path_allowed(args[1], write=True)

    return check


def _release(root):
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise ValueError("PLAN_TIMED_CONTEXT_PYTHON_ISOLATION_REQUIRED")
    seal = os.environ["V4_RELEASE_MANIFEST_SHA256"]
    commit = os.environ["V4_CANDIDATE_COMMIT_SHA"]
    manifest = root / "release_manifest.json"
    if manifest.resolve() != manifest or manifest.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("PLAN_TIMED_CONTEXT_RELEASE_UNBOUND")
    raw = manifest.read_bytes()
    if sha256(raw).hexdigest() != seal:
        raise ValueError("PLAN_TIMED_CONTEXT_RELEASE_UNBOUND")
    release = json.loads(raw)
    for relative in (ENTRY, "launch/plan_tick.py"):
        path = root / relative
        if path.resolve() != path or sha256(path.read_bytes()).hexdigest() != release["files"][relative]:
            raise ValueError("PLAN_TIMED_CONTEXT_ENTRY_UNBOUND")
    sys.path.insert(0, str(root))
    from launch.plan_tick import pin_release

    return pin_release(root, seal, commit)


def _policy_member(root, name, release):
    path = root / name
    if path.resolve() != path or path.stat().st_size > 64 * 1024:
        raise ValueError("PLAN_TIMED_CONTEXT_POLICY_UNBOUND")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != release["files"].get(name):
        raise ValueError("PLAN_TIMED_CONTEXT_POLICY_UNBOUND")
    return json.loads(raw)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {*OPERATIONS, "inspect"}:
        raise ValueError("PLAN_TIMED_CONTEXT_OPERATION_UNBOUND")
    root = Path(__file__).absolute().parents[1]
    if Path(__file__).absolute() != root / ENTRY:
        raise ValueError("PLAN_TIMED_CONTEXT_ENTRY_UNBOUND")
    release = _release(root)
    if (release.get("timed_context_owner") != POLICY or release.get("native_capture_roles") != CAPTURE_ROLES
            or release.get("session_calendar") != CALENDAR):
        raise ValueError("PLAN_TIMED_CONTEXT_CAPABILITY_UNSEALED")
    capture = _policy_member(root, CAPTURE_ROLES, release)
    policy = _policy_member(root, POLICY, release)
    validate_policy(policy, capture["home"])
    from v4_core.contracts.session_calendar import SessionCalendar

    calendar = SessionCalendar.load(root / CALENDAR, release["files"][CALENDAR], require_v2=True)
    operation = sys.argv[1]
    if operation == "inspect":
        print(json.dumps({"status": "SEALED_OWNER_POLICY", "calendar_sha256": calendar.sha256,
            "operations": policy["operations"], "owner_started": False,
            "clocks": {"us-close": "NYSE_CLOSE_PLUS_15_MINUTES", "0800-context": "08:00 Asia/Shanghai"},
            "network_boundary": "CPYTHON_AUDIT_AND_EXACT_HTTPS_SOURCE", **SAFE}, sort_keys=True))
        return
    if os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != LABEL + operation:
        raise ValueError("PLAN_TIMED_CONTEXT_SUPERVISOR_UNBOUND")
    from v4_core.runner.native_capture_scope import require_capture_home
    from v4_core.runner.native_source_capture import capture_timed_context, public_source_socket_allowed, timed_context_ref
    from v4_core.runner.state import writer_lease

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    scheduled = owner_clock(calendar, now, operation)
    role, host = OPERATIONS[operation]
    day = scheduled.date().isoformat()
    grants = capture["roles_by_date"].get(day)
    if not isinstance(grants, list) or role not in grants:
        raise ValueError("PLAN_TIMED_CONTEXT_DATE_ROLE_UNBOUND")
    home = require_capture_home(Path(capture["home"]), day, roles=frozenset({role}))
    stage = home / "data" / "native_inputs" / day / "staged"
    if stage.resolve() != stage or not (home / "data").is_dir():
        raise ValueError("PLAN_TIMED_CONTEXT_STAGE_ROOT_UNBOUND")
    protected = tuple(Path(path) for path in release["protected_roots"])
    legacy = frozenset(Path(path) for path in release["legacy_paths"])
    if any(home.is_relative_to(path) for path in protected):
        raise ValueError("PLAN_TIMED_CONTEXT_STAGE_HOME_UNBOUND")
    callback = audit_hook(host, public_source_socket_allowed, stage, protected, legacy)
    receipt_marker, active = object(), False

    def check(event, args):
        nonlocal active
        if event == "v4.plan.context_audit_probe" and args == (receipt_marker,):
            active = True
        callback(event, args)

    sys.addaudithook(check)
    sys.audit("v4.plan.context_audit_probe", receipt_marker)
    if not active:
        raise ValueError("PLAN_TIMED_CONTEXT_AUDIT_UNAVAILABLE")
    gate = stage / ".timed-context-owner"
    with writer_lease(gate, gate, f"native-public-context-{operation}"):
        existing = timed_context_ref(home, role, scheduled, datetime.now(now.tzinfo), calendar=calendar)
        result = ({"status": "ALREADY_STAGED", "source_ref": existing} if existing
                  else capture_timed_context(home, role, scheduled, calendar=calendar))
    print(json.dumps({"launch_capability": POLICY, **result, **SAFE}, sort_keys=True))


if __name__ == "__main__":
    main()
