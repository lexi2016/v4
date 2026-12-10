"""Launch existing public source producers with exact timed scopes and the V50 source seal."""
from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys
from time import sleep
from typing import NamedTuple
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


_LABEL = "com.lexi.v4core.r21-plan-public-source."
_ZONE = ZoneInfo("Asia/Shanghai")
_SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


class Operation(NamedTuple):
    role: str
    clock: str
    markets: tuple[str, ...]
    hosts: tuple[str, ...]


OPERATIONS = {
    "0800-hk-daily": Operation("workbench/hk-daily", "08:00", ("HK", "HK_CONNECT"),
                              ("query1.finance.yahoo.com", "query2.finance.yahoo.com", "web.ifzq.gtimg.cn")),
    "0800-membership": Operation("announcements/connect-membership", "08:00", ("HK_CONNECT",),
                                 ("query.sse.com.cn", "www.szse.cn")),
    "0830-market-context": Operation("workbench/market-context", "08:30", ("A",), (
        "data.alibabagroup.com", "query1.finance.yahoo.com", "query2.finance.yahoo.com", "www.futunn.com",
        "www.hkexnews.hk", "www.prnewswire.com", "www1.hkexnews.hk")),
}


def owner_window(name, calendar, now, claim_window):
    operation = OPERATIONS[name]
    hour, minute = map(int, operation.clock.split(":"))
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not start <= now < start + claim_window:
        raise ValueError("PUBLIC_MORNING_OWNER_OUTSIDE_WINDOW")
    if not all(calendar.session(market, start.date().isoformat()) for market in operation.markets):
        raise ValueError("PUBLIC_MORNING_OWNER_SESSION_CLOSED")
    return start


def guarded_fetch(fetch, hosts, deadline, clock):
    def bounded(url, cap, *, allowed, headers=None):
        endpoint = urlsplit(url)
        allowed = frozenset(allowed) & hosts
        if endpoint.hostname not in allowed:
            raise ValueError("PUBLIC_MORNING_HOST_OUTSIDE_SCOPE")
        if clock() >= deadline:
            raise ValueError("PUBLIC_MORNING_FETCH_OUTSIDE_WINDOW")
        raw = fetch(url, cap, allowed=allowed, headers=headers)
        if clock() >= deadline:
            raise ValueError("PUBLIC_MORNING_FETCH_OUTSIDE_WINDOW")
        return raw
    return bounded


def stage_with_lease_retry(stage, busy, deadline, clock, pause):
    """Repeat only an unpublished, identical payload after brief local contention."""
    def publish(home, day, payloads):
        for attempt in range(3):
            try:
                return stage(home, day, payloads)
            except busy:
                if attempt == 2 or (deadline - clock()).total_seconds() <= 0.05:
                    raise
                pause(0.05)
    return publish


def stage_operation(role, day, home, deadline, clock, capture, stage):
    collected = capture()
    if clock() >= deadline:
        raise ValueError("PUBLIC_MORNING_STAGE_OUTSIDE_WINDOW")
    status = collected.get("status")
    payloads = collected.get("payloads")
    if status not in {"READY", "PARTIAL"} or not isinstance(payloads, dict) or set(payloads) != {role}:
        raise ValueError("PUBLIC_MORNING_PAYLOAD_SCOPE_UNBOUND")
    staged = stage(home, day, payloads)
    if staged.get("status") != "STAGED" or staged.get("roles") != [role]:
        raise ValueError("PUBLIC_MORNING_STAGING_UNBOUND")
    if clock() >= deadline:
        return {"status": "CANNOT_CONFIRM", "reason": "PUBLIC_MORNING_STAGE_COMPLETED_AFTER_CLAIM",
                "late_staging_pin": staged["pin"], "roles": [role]}, 2
    summary = {key: collected[key] for key in ("captured", "failed", "members", "issuers") if key in collected}
    return {**staged, **summary, "status": "STAGED" if status == "READY" else "PARTIAL"}, 0 if status == "READY" else 2


def _sealed(path, expected, limit):
    if not isinstance(expected, str) or re.fullmatch("[a-f0-9]{64}", expected) is None:
        raise ValueError("PUBLIC_MORNING_SHA_UNBOUND")
    info = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022 or not 0 < info.st_size <= limit):
        raise ValueError("PUBLIC_MORNING_FILE_UNBOUND")
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) != info.st_size or sha256(raw).hexdigest() != expected:
        raise ValueError("PUBLIC_MORNING_SHA_MISMATCH")
    return raw


def _module(path, raw, name):
    target = module_from_spec(spec_from_file_location(name, path))
    exec(compile(raw, str(path), "exec", dont_inherit=True), target.__dict__)
    return target


def _bootstrap(env):
    entry = Path(__file__).absolute()
    _sealed(entry, env["V4_MORNING_SOURCE_ENTRY_SHA256"], 64 * 1024)
    pins = json.loads(_sealed(entry.with_name("morning_source_manifest.json"),
                              env["V4_MORNING_SOURCE_MANIFEST_SHA256"], 64 * 1024))
    role_policy = {name: {"role": op.role, "clock": op.clock, "markets": list(op.markets),
                          "hosts": list(op.hosts)} for name, op in OPERATIONS.items()}
    if (pins.get("schema") != "v4.scheduled_public_morning_source.v1" or pins.get("operations") != role_policy
            or pins.get("base_release_sha256") != env["V4_RELEASE_MANIFEST_SHA256"]
            or pins.get("base_commit") != env["V4_CANDIDATE_COMMIT_SHA"]):
        raise ValueError("PUBLIC_MORNING_POLICY_UNBOUND")
    lazy = Path(pins["timed_context_entry"])
    lazy_mod = _module(lazy, _sealed(lazy, pins["timed_context_entry_sha256"], 64 * 1024), "_timed_v50")
    lazy_file = lazy.with_name("timed_context_addon_manifest.json")
    facade = json.loads(_sealed(lazy_file, pins["timed_context_manifest_sha256"], 64 * 1024))
    root = Path(pins["base_root"])
    release = json.loads(_sealed(root / "release_manifest.json", pins["base_release_sha256"], 8 * 1024 * 1024))
    files = release["files"]
    stock = root / "launch/plan_public_source.py"
    if (facade["original_commit"] != pins["base_commit"]
            or facade["original_release_sha256"] != pins["base_release_sha256"]
            or facade["original_entry_sha256"] != files["launch/plan_public_source.py"]):
        raise ValueError("PUBLIC_MORNING_BASE_FACADE_UNBOUND")
    replacements = lazy_mod.approved_modules(root, lazy.parent, files, facade["modules"])
    lazy_mod.register_modules(replacements)
    original = _module(stock, _sealed(stock, files["launch/plan_public_source.py"], 64 * 1024), "_public_stock")
    release = original._release(root)
    if (release.get("timed_context_owner") != original.POLICY
            or release.get("native_capture_roles") != original.CAPTURE_ROLES
            or release.get("session_calendar") != original.CALENDAR):
        raise ValueError("PUBLIC_MORNING_BASE_CAPABILITY_UNBOUND")
    capture = original._policy_member(root, original.CAPTURE_ROLES, release)
    original.validate_policy(original._policy_member(root, original.POLICY, release), capture["home"])
    from v4_core.contracts.session_calendar import SessionCalendar

    calendar = SessionCalendar.load(root / original.CALENDAR, files[original.CALENDAR], require_v2=True)
    return original, release, calendar, capture["home"], role_policy


def main():
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or len(sys.argv) != 2 or sys.argv[1] not in {*OPERATIONS, "inspect"}):
        raise ValueError("PUBLIC_MORNING_INVOCATION_UNBOUND")
    operation = sys.argv[1]
    original, release, calendar, configured_home, policy = _bootstrap(os.environ)
    if operation == "inspect":
        from v4_core.contracts.session_calendar import CalendarCoverageError

        today = datetime.now(_ZONE).date()
        starts = {key: [] for key in OPERATIONS}
        for offset in range(15):
            day = today + timedelta(days=offset)
            for name, planned in OPERATIONS.items():
                try:
                    if all(calendar.session(market, day.isoformat()) for market in planned.markets):
                        hour, minute = map(int, planned.clock.split(":"))
                        starts[name].append({"Month": day.month, "Day": day.day, "Hour": hour, "Minute": minute})
                except CalendarCoverageError:
                    continue
        print(json.dumps({"status": "SEALED_OWNER_POLICY", "operation_count": len(OPERATIONS), "operations": policy,
                          "calendar_sha256": calendar.sha256, "schedule": starts, "owner_started": False, **_SAFE},
                         sort_keys=True))
        return 0
    if os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != _LABEL + operation:
        raise ValueError("PUBLIC_MORNING_SUPERVISOR_UNBOUND")
    from v4_core.config import V4Config
    from v4_core.runner.native_capture import _staged, window_staged_pin
    from v4_core.runner.native_capture_scope import require_capture_home
    from v4_core.runner import native_source_capture as capture
    from v4_core.runner.plan import CLAIM_WINDOW
    from v4_core.runner.state import WriterBusy, writer_lease

    clock = lambda: datetime.now(_ZONE)
    scheduled = owner_window(operation, calendar, clock(), CLAIM_WINDOW)
    deadline = scheduled + CLAIM_WINDOW
    day = scheduled.date().isoformat()
    slot = OPERATIONS[operation]
    roles = frozenset({slot.role})
    allowed_roles = frozenset(capture.SOURCE_WINDOWS[scheduled.strftime("%H%M")])
    if not roles <= allowed_roles:
        raise ValueError("PUBLIC_MORNING_ROLE_OUTSIDE_STOCK_ADMISSION")
    home = require_capture_home(Path(configured_home), day, roles=roles)
    stage = home / "data" / "native_inputs" / day / "staged"
    protected = tuple(Path(path) for path in release["protected_roots"])
    legacy = frozenset(Path(path) for path in release["legacy_paths"])
    if stage.resolve() != stage or not (home / "data").is_dir() or any(home.is_relative_to(p) for p in protected):
        raise ValueError("PUBLIC_MORNING_STAGE_ROOT_UNBOUND")
    hosts = frozenset(slot.hosts)
    if not hosts <= capture.PUBLIC_SOURCE_HOSTS:
        raise ValueError("PUBLIC_MORNING_STOCK_HOSTS_UNBOUND")
    hook = original.audit_hook("", capture.public_source_socket_allowed, stage, protected, legacy)
    active = False
    marker = object()

    def audit(event, args):
        nonlocal active
        if event == "v4.plan.public_morning_probe" and args == (marker,):
            active = True
        if event == "socket.getaddrinfo":
            if len(args) >= 2 and args[0] in hosts and args[1] == 443:
                return
            raise PermissionError("PUBLIC_MORNING_DNS_SCOPE_DENIED")
        hook(event, args)
        if event == "os.rename" and clock() >= deadline:
            raise PermissionError("PUBLIC_MORNING_STAGE_OUTSIDE_WINDOW")

    sys.addaudithook(audit)
    sys.audit("v4.plan.public_morning_probe", marker)
    if not active:
        raise ValueError("PUBLIC_MORNING_AUDIT_UNAVAILABLE")
    fetch = guarded_fetch(capture._fetch_bytes, hosts, deadline, clock)
    lease = stage / (".public-morning-" + operation)
    cfg = V4Config(home, home / "data", home / "data/v4_state.sqlite3", home / "data/bars", home / "logs",
                   api_port=18874, enable_native_workflows=True)
    with writer_lease(lease, lease, operation):
        existing = window_staged_pin(cfg, scheduled, roles=roles)
        if existing:
            members, proof = _staged(stage, existing, day, clock(), allowed_roles, role_filter=roles, earliest=scheduled)
            if proof[slot.role]["capture_owner"] != capture.CAPTURE_OWNER:
                raise ValueError("PUBLIC_MORNING_EXISTING_OWNER_UNBOUND")
            partial = slot.role == capture.HK_DAILY_ROLE and bool(json.loads(members[slot.role]).get("gaps"))
            result = {"status": "ALREADY_STAGED_PARTIAL" if partial else "ALREADY_STAGED",
                      "pin": existing, "roles": [slot.role]}
            code = 2 if partial else 0
        else:
            kwargs = {"clock": clock, "fetch": fetch}
            if slot.role == capture.MEMBERSHIP_ROLE:
                collect = lambda: capture.capture_membership(day, role=slot.role, **kwargs)
            else:
                method = capture.capture_hk_daily if slot.role == capture.HK_DAILY_ROLE else capture.capture_market_context
                collect = lambda: method(day, home=home, calendar=calendar, **kwargs)
            publish = stage_with_lease_retry(capture.stage_sources, WriterBusy, deadline, clock, sleep)
            result, code = stage_operation(slot.role, day, home, deadline, clock, collect, publish)
    print(json.dumps({"operation": operation, "scheduled_for": scheduled.isoformat(), **result, **_SAFE}, sort_keys=True))
    return code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ImportError, KeyError, OSError, RuntimeError, ValueError) as error:
        message = str(error)
        reason = message if re.fullmatch(r"[A-Z][A-Z_0-9]{4,96}", message) else type(error).__name__
        print(json.dumps({"status": "CANNOT_CONFIRM", "reason": reason, **_SAFE}, sort_keys=True))
        raise SystemExit(2)
