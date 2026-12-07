"""Filesystem fence for local native capture and collector-drop admission."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from v4_core.config import V4Config
from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import CalendarCoverageError, SessionCalendar
from v4_core.contracts.workbench import CONTEXT_ROLE, HK_DAILY_ROLE, ROLE as WORKBENCH_ROLE
from v4_core.contracts.workflows import HK_CLOSE_ROLES, HOURLY_RESEARCH_SLOTS, STAGE_CLOCKS, ZONE
from v4_core.runner.plan_dynamic_events import US_CLOSE_BUFFER

MARKER_NAME = ".v4-native-capture-scope.json"
MARKER_SCHEMA = "v4.native_capture_scope.v1"
PURPOSE = "ISOLATED_NATIVE_CAPTURE"
_LIVE_CANDIDATES = Path("Library/Application Support/com.lexi.v4.local/candidates")
_LIVE_API_PIN = "pins/live-api.json"
_CALENDAR_PIN = "pins/calendar.json"
FUTU_WORKER_POLICY_PIN = "pins/futu-stage-worker.json"
FUTU_WORKER_POLICY_SCHEMA = "v4.futu_stage_worker_policy.v1"
FUTU_WORKER_MEMBER = "v4_core/runner/futu_stage_worker.py"
_CONTINUOUS_STAGE_ROLES = frozenset(f"stage/{key}" for key in STAGE_CLOCKS if key != "STAGE_0925")
NATIVE_CAPTURE_ROLES_PIN = "pins/native-capture-roles.json"
NATIVE_CAPTURE_ROLES_SCHEMA = "v4.native_capture_roles.v1"
RESEARCH_DAY_BACKFILL_ROLE = "research/day"
RESEARCH_DAY_BACKFILL_MEMBER = "v4_core/runner/research_day_backfill.py"
RESEARCH_DAY_BACKFILL_OWNER_PIN = "pins/research-day-backfill-owner.json"
RESEARCH_DAY_BACKFILL_OWNER_SCHEMA = "v4.research_day_backfill_owner.v1"
_RESEARCH_DAY_ARCHIVE_PINS = "research_day_archive_sha256_by_date"
_FORMAL_ROLES = frozenset({
    *(f"stage/{key}" for key in STAGE_CLOCKS),
    *(f"observation/{key}" for key in STAGE_CLOCKS),
    *(f"research/{slot}" for slot in HOURLY_RESEARCH_SLOTS),
    *(f"preopen/{slot}" for slot in ("0100", "0200", "0630", "0700", "0810", "0850")),
    *(f"review/{slot}" for slot in ("0925", "0935", "1000", "1130", "1400", "1500", "close")),
    "pool/d1", "pool/d1_stage7", "stocks/exact", "manager/0925", "manager/0940", "manager/1630",
    "announcements/exact", "announcements/connect-membership", "announcements/connect-membership-late",
    "manager/workbench-research", "workbench/context-us-close", "workbench/context-asia-open",
    WORKBENCH_ROLE, CONTEXT_ROLE, HK_DAILY_ROLE, *HK_CLOSE_ROLES.values(),
})
_A_SESSION_ROLES = frozenset({WORKBENCH_ROLE, "stocks/exact", "pool/d1_stage7"})
_HK_SESSION_ROLES = frozenset({HK_CLOSE_ROLES["hk_ingest"]})
_HK_CONNECT_SESSION_ROLES = frozenset({
    HK_DAILY_ROLE, HK_CLOSE_ROLES["hk_cache_write"], HK_CLOSE_ROLES["hk_cache_read"],
    "announcements/connect-membership",
    "announcements/connect-membership-late", "manager/0925", "manager/0940",
    "manager/1630", "manager/workbench-research",
})
_US_CLOSE_ROLE = "workbench/context-us-close"
_DOMESTIC_SESSION_ROLES = _FORMAL_ROLES - _A_SESSION_ROLES - _HK_SESSION_ROLES - _HK_CONNECT_SESSION_ROLES - {_US_CLOSE_ROLE}
_LIVE_OWNER_FILES = (
    "launch/plan_tick.py", "v4_core/runner/cli.py", "v4_core/runner/native_capture_scope.py", "v4_core/runner/native_capture.py",
    "v4_core/runner/native_d1.py", "v4_core/runner/workflow_owner.py",
)
_SHA256 = re.compile(r"[a-f0-9]{64}")


def _trusted_workspace() -> Path:
    checkout = Path(__file__).resolve().parents[2]
    expected_parents = {"r16_v4_core": "source", "runtime_source": "rollout"}
    task = checkout.parent.parent
    authority = Path.home() / ".codex" / "isolated-runs"
    if (expected_parents.get(checkout.name) != checkout.parent.name
            or not task.is_relative_to(authority) or task == authority
            or authority.resolve() != authority):
        raise ValueError("CAPTURE_TRUSTED_ISOLATED_WORKSPACE_REQUIRED")
    return task


def _path_kind(path: Path, *, directory: bool, required: bool = False) -> None:
    if path.resolve() != path:
        raise ValueError("CAPTURE_SCOPE_PATH_ESCAPES")
    try:
        info = path.lstat()
    except FileNotFoundError:
        if required:
            raise ValueError("CAPTURE_SCOPE_PATH_UNAVAILABLE") from None
        return
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("CAPTURE_SCOPE_PATH_UNTRUSTED")


def _pinned_live_file(path: Path, expected: str | None) -> bytes:
    _path_kind(path, directory=False, required=True)
    if not isinstance(expected, str) or not _SHA256.fullmatch(expected):
        raise ValueError("CAPTURE_LIVE_FILE_PIN_INVALID")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ValueError("CAPTURE_SCOPE_PATH_UNTRUSTED")
        raw = handle.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != expected:
        raise ValueError("CAPTURE_LIVE_FILE_DIGEST_MISMATCH")
    return raw


def pinned_futu_stage_policy(root: Path, release: dict, home: Path, commit: str) -> dict:
    files = release.get("files")
    if (release.get("schema") != "v4.plan_candidate_bundle.v1"
            or release.get("track") != "r21_isolated_readonly_18874"
            or release.get("futu_stage_worker") != FUTU_WORKER_POLICY_PIN
            or release.get("candidate_commit_sha") != commit or not re.fullmatch(r"[a-f0-9]{40}", commit)
            or release.get("production_switch") != "NO_GO" or release.get("RESEARCH_ONLY") is not True
            or any(release.get(key) is not False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))
            or not isinstance(files, dict)):
        raise ValueError("FUTU_STAGE_WORKER_CAPABILITY_UNBOUND")
    policy = json.loads(_pinned_live_file(root / FUTU_WORKER_POLICY_PIN, files.get(FUTU_WORKER_POLICY_PIN)))
    fields = {"schema", "worker", "home", "production_switch", "python", "python_sha256",
              "sandbox_sha256", "sdk_root", "sdk_files", "stage_roles_by_date"}
    if (not isinstance(policy, dict) or not fields <= policy.keys() <= fields | {"prior_symbol_entitlement"}
            or policy["schema"] != FUTU_WORKER_POLICY_SCHEMA or policy["worker"] != FUTU_WORKER_MEMBER
            or policy["home"] != str(home) or home.resolve() != home or policy["production_switch"] != "NO_GO"):
        raise ValueError("FUTU_STAGE_WORKER_POLICY_UNBOUND")
    windows = policy["stage_roles_by_date"]
    if (not isinstance(windows, dict) or not 1 <= len(windows) <= 14
            or any(trade_date(day) != day or not isinstance(roles, list) or not roles
                   or any(not isinstance(role, str) or role not in _CONTINUOUS_STAGE_ROLES for role in roles)
                   or len(set(roles)) != len(roles) for day, roles in windows.items())):
        raise ValueError("FUTU_STAGE_WORKER_ROLE_POLICY_INVALID")
    return policy


def _pinned_capture_policy(root: Path, release: dict, home: Path) -> tuple[dict, dict]:
    if release.get("native_capture_roles") != NATIVE_CAPTURE_ROLES_PIN:
        raise ValueError("CAPTURE_LIVE_ROLE_POLICY_UNBOUND")
    policy = json.loads(_pinned_live_file(root / NATIVE_CAPTURE_ROLES_PIN,
                                       release["files"].get(NATIVE_CAPTURE_ROLES_PIN)))
    required = {"schema", "home", "production_switch", "roles_by_date"}
    if (not isinstance(policy, dict) or not required <= policy.keys() <= required | {_RESEARCH_DAY_ARCHIVE_PINS}
            or policy["schema"] != NATIVE_CAPTURE_ROLES_SCHEMA or policy["home"] != str(home)
            or policy["production_switch"] != "NO_GO"):
        raise ValueError("CAPTURE_LIVE_ROLE_POLICY_UNBOUND")
    grants = policy["roles_by_date"]
    allowed_roles = _FORMAL_ROLES | {RESEARCH_DAY_BACKFILL_ROLE}
    if (not isinstance(grants, dict) or not 1 <= len(grants) <= 14
            or any(trade_date(day) != day or not isinstance(roles, list) or not roles
                   or any(not isinstance(role, str) or role not in allowed_roles for role in roles)
                   or len(set(roles)) != len(roles) for day, roles in grants.items())):
        raise ValueError("CAPTURE_LIVE_ROLE_POLICY_INVALID")
    archive_pins = policy.get(_RESEARCH_DAY_ARCHIVE_PINS, {})
    archive_days = {day for day, roles in grants.items() if RESEARCH_DAY_BACKFILL_ROLE in roles}
    if (not isinstance(archive_pins, dict) or archive_pins.keys() != archive_days
            or any(not isinstance(pin, str) or not _SHA256.fullmatch(pin) for pin in archive_pins.values())):
        raise ValueError("CAPTURE_LIVE_RESEARCH_DAY_POLICY_INVALID")
    return grants, archive_pins


def pinned_capture_roles(root: Path, release: dict, home: Path) -> dict:
    grants, _ = _pinned_capture_policy(root, release, home)
    return grants


def _calendar_roles(calendar: SessionCalendar, day: str, now: datetime) -> frozenset[str]:
    today = now.date().isoformat()
    if day < today:
        return frozenset()
    roles = set()
    for market, market_roles in (("A", _A_SESSION_ROLES), ("HK", _HK_SESSION_ROLES),
                                 ("HK_CONNECT", _HK_CONNECT_SESSION_ROLES)):
        try:
            session = calendar.session(market, today)
            if session is None:
                continue
            if day == today:
                roles.update(market_roles)
                if market != "HK":
                    roles.update(_DOMESTIC_SESSION_ROLES)
            elif (market != "HK" and session.close_at <= now
                  and calendar.next_session(market, today).date == day):
                roles.add("pool/d1")
                if market == "A":
                    roles.add("pool/d1_stage7")
        except CalendarCoverageError:
            continue
    if day == today:
        try:
            us_close = calendar.latest_completed("US", now).close_at + US_CLOSE_BUFFER
            if us_close.astimezone(ZONE).date().isoformat() == today:
                roles.add(_US_CLOSE_ROLE)
        except CalendarCoverageError:
            pass
    return frozenset(roles)


def _release_identity(release, commit: str) -> bool:
    return (isinstance(release, dict) and release.get("schema") == "v4.plan_candidate_bundle.v1"
            and release.get("track") == "r21_isolated_readonly_18874" and release.get("production_switch") == "NO_GO"
            and release.get("live_api") == _LIVE_API_PIN and release.get("session_calendar") == _CALENDAR_PIN
            and isinstance(commit, str) and bool(re.fullmatch(r"[a-f0-9]{40}", commit))
            and release.get("candidate_commit_sha") == commit and release.get("RESEARCH_ONLY") is True
            and all(release.get(key) is False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))
            and isinstance(release.get("files"), dict))


def _bound_live_api(checkout: Path, pins: dict, home: Path) -> None:
    spec = json.loads(_pinned_live_file(checkout / _LIVE_API_PIN, pins.get(_LIVE_API_PIN)))
    if (not isinstance(spec, dict) or spec.get("schema") != "v4.plan_live_web_api.v1"
            or spec.get("port") != 18874 or spec.get("home") != str(home)):
        raise ValueError("CAPTURE_LIVE_API_BINDING_INVALID")


def _research_day_owner_workspace(checkout: Path, release: dict, home: Path) -> Path:
    member = RESEARCH_DAY_BACKFILL_OWNER_PIN
    if release.get("research_day_backfill_owner") != member:
        raise ValueError("CAPTURE_RESEARCH_DAY_OWNER_UNBOUND")
    policy = json.loads(_pinned_live_file(checkout / member, release["files"].get(member)))
    if (not isinstance(policy, dict)
            or policy.keys() != {"schema", "home", "release_sha256", "live_api_sha256", "marker_sha256"}
            or policy["schema"] != RESEARCH_DAY_BACKFILL_OWNER_SCHEMA or policy["home"] != str(home)
            or not all(isinstance(policy[key], str) and _SHA256.fullmatch(policy[key])
                       for key in ("release_sha256", "live_api_sha256", "marker_sha256"))
            or home.name != "home" or home.parent == checkout.parent or home.parent.parent != checkout.parent.parent):
        raise ValueError("CAPTURE_RESEARCH_DAY_OWNER_UNBOUND")
    owner = home.parent
    original_checkout = owner / "runtime_source"
    for path in (owner, original_checkout, original_checkout / "pins", home):
        _path_kind(path, directory=True, required=True)
    original = json.loads(_pinned_live_file(original_checkout / "release_manifest.json", policy["release_sha256"]))
    if (not isinstance(original, dict) or not _release_identity(original, original.get("candidate_commit_sha"))
            or original.get("research_day_backfill_owner") is not None
            or original["files"].get(_LIVE_API_PIN) != policy["live_api_sha256"]):
        raise ValueError("CAPTURE_RESEARCH_DAY_OWNER_RELEASE_UNBOUND")
    _bound_live_api(original_checkout, original["files"], home)
    _check_marker(home, owner, sha256_pin=policy["marker_sha256"])
    return owner


def _live_capture_workspace(
    home: Path, day: str, roles: frozenset[str], *, research_day_archive_sha256: str | None,
) -> Path | None:
    checkout = Path(__file__).resolve().parents[2]
    workspace = checkout.parent
    if checkout.name != "runtime_source" or workspace.parent != Path.home() / _LIVE_CANDIDATES:
        return None
    cross_home = home != workspace / "home"
    research_day_only = roles == {RESEARCH_DAY_BACKFILL_ROLE}
    if cross_home and not research_day_only:
        raise ValueError("CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED")
    for path in (workspace, checkout, checkout / "pins"):
        _path_kind(path, directory=True, required=True)
    release = json.loads(_pinned_live_file(checkout / "release_manifest.json", os.environ.get(
        "V4_RELEASE_MANIFEST_SHA256", "")))
    commit = os.environ.get("V4_CANDIDATE_COMMIT_SHA", "")
    if not _release_identity(release, commit):
        raise ValueError("CAPTURE_LIVE_RELEASE_SCOPE_INVALID")
    if release.get("research_day_backfill_owner") is not None and not (cross_home and research_day_only):
        raise ValueError("CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED")
    pins = release["files"]
    _bound_live_api(checkout, pins, home)
    for name in _LIVE_OWNER_FILES:
        _pinned_live_file(checkout / name, pins.get(name))
    # Dated entries authorize the separate Futu capability and explicitly
    # bound research archives. Regular scheduler slots still come from the calendar.
    _, research_day_pins = _pinned_capture_policy(checkout, release, home)
    calendar_pin = pins.get(_CALENDAR_PIN)
    calendar = SessionCalendar.from_bytes(_pinned_live_file(checkout / _CALENDAR_PIN, calendar_pin),
                                          calendar_pin, require_v2=True)
    now = datetime.now(ZONE)
    if RESEARCH_DAY_BACKFILL_ROLE in roles:
        _pinned_live_file(checkout / RESEARCH_DAY_BACKFILL_MEMBER, pins.get(RESEARCH_DAY_BACKFILL_MEMBER))
        authorized = (roles == {RESEARCH_DAY_BACKFILL_ROLE}
                      and research_day_archive_sha256 is not None
                      and research_day_archive_sha256 == research_day_pins.get(day)
                      and day <= now.date().isoformat()
                      and any(calendar.session(market, day) for market in ("A", "HK_CONNECT")))
    else:
        authorized = (roles <= _calendar_roles(calendar, day, now) if roles else day == now.date().isoformat())
    if not authorized:
        raise ValueError("CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED")
    return _research_day_owner_workspace(checkout, release, home) if cross_home else workspace


def _check_marker(home: Path, workspace: Path, *, sha256_pin: str | None = None) -> None:
    path = home / MARKER_NAME
    _path_kind(path, directory=False, required=True)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("CAPTURE_SCOPE_MARKER_UNTRUSTED")
        raw = handle.read(4097)
    if len(raw) > 4096:
        raise ValueError("CAPTURE_SCOPE_MARKER_INVALID")
    if sha256_pin is not None and sha256(raw).hexdigest() != sha256_pin:
        raise ValueError("CAPTURE_RESEARCH_DAY_OWNER_MARKER_MISMATCH")
    marker = json.loads(raw)
    expected = {"schema": MARKER_SCHEMA, "workspace": str(workspace), "home": str(home),
                "purpose": PURPOSE, "production_allowed": False}
    if not isinstance(marker, dict) or marker != expected or marker["production_allowed"] is not False:
        raise ValueError("CAPTURE_SCOPE_MARKER_INVALID")


def require_capture_home(
    value: str | Path, day: str, *, roles: frozenset[str] = frozenset(),
    research_day_archive_sha256: str | None = None,
) -> Path:
    day = trade_date(day)
    home = Path(value).expanduser().absolute()
    if research_day_archive_sha256 is not None and roles != {RESEARCH_DAY_BACKFILL_ROLE}:
        raise ValueError("CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED")
    workspace = _live_capture_workspace(home, day, roles, research_day_archive_sha256=research_day_archive_sha256)
    if workspace is None:
        if RESEARCH_DAY_BACKFILL_ROLE in roles:
            raise ValueError("CAPTURE_RESEARCH_DAY_REQUIRES_SEALED_LIVE_18874")
        workspace = _trusted_workspace()
    if home.parent != workspace or home.name in {"source", "rollout"}:
        raise ValueError("CAPTURE_HOME_OUTSIDE_TRUSTED_WORKSPACE")
    _path_kind(workspace, directory=True, required=True)
    _path_kind(home, directory=True, required=True)
    _check_marker(home, workspace)
    data, logs = home / "data", home / "logs"
    incoming = data / "native_inputs"
    day_input = incoming / day
    inbox = day_input / "inbox"
    publications = data / "publications"
    day_publications = publications / day
    paths = [data, logs, logs / "writer_assertions", incoming, day_input, day_input / "staged",
             inbox, inbox / "payloads", publications, day_publications]
    for role in roles:
        kind, slot = role.split("/")
        paths.extend((day_publications / kind, day_publications / kind / slot))
    for path in paths:
        _path_kind(path, directory=True)
    files = [day_input / "manifest.json", day_input / ".r16-writer.lock", inbox / ".r16-writer.lock"]
    for role in roles:
        kind, slot = role.split("/")
        files.append(day_publications / kind / slot / ".r16-writer.lock")
    for path in files:
        _path_kind(path, directory=False)
        if path.exists() and path.stat().st_nlink != 1:
            raise ValueError("CAPTURE_SCOPE_PATH_UNTRUSTED")
    return home


def require_capture_config(cfg: V4Config, day: str, *, roles: frozenset[str]) -> None:
    if not cfg.native_workflows or cfg.api_port != 18874:
        raise ValueError("CAPTURE_REQUIRES_ISOLATED_18874")
    home = require_capture_home(cfg.base_dir, day, roles=roles)
    if cfg.data_dir != home / "data" or cfg.logs_dir != home / "logs":
        raise ValueError("CAPTURE_CONFIG_ESCAPES_HOME")
