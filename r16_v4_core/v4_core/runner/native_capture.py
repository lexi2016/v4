"""Bounded acquisition for the existing native workflow owner."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from hashlib import file_digest, sha256
import json
import logging
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import signal
import stat
import subprocess
import sys
from tempfile import mkdtemp
from threading import Event, Lock, Thread
from time import monotonic

from v4_core.config import V4Config, assert_disk_space
from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workbench import ROLE as WORKBENCH_ROLE
from v4_core.contracts.workflows import SAFE, SHA256, STAGE_CLOCKS, ZONE, aware_timestamp, safe_record, timestamp
from v4_core.runner.native_d1 import PREPARED_MODE, SOURCE_SCHEMA, prior_session, stage7_supplement
from v4_core.runner.native_capture_scope import pinned_capture_roles, pinned_futu_stage_policy, require_capture_config
from v4_core.runner.state import WriterBusy, json_bytes, publish_bytes, writer_lease

STAGING_SCHEMA = "v4.native_capture_staging.v1"
REAL_CAPTURE = "REAL_OBSERVATION"
ZSXQ_CAPTURE_OWNER = "v4_core.native_zsxq_capture"
FUTU_STAGE_CAPTURE_OWNER = "v4_core.native_futu_stage_snapshot"
A_WORKBENCH_COMPLETION_OWNER = "v4_core.a_workbench_owner_completion"
PLATES = ("HK.GangGuTong", "HK.LIST1922")
CLOSE_CUTOFF = time(16, 10)
CLOSING_SESSION_START = time(16, 0)
MEMBER_LIMIT = 8 * 1024 * 1024
PACKAGE_LIMIT = 64 * 1024 * 1024
MAX_HK_UNIVERSE = 1800
MIN_HK_UNIVERSE = 600
STAGE_SNAPSHOT_A_LIMIT = 2500
STAGE_SNAPSHOT_BATCH_SIZE = 200
STAGE_SNAPSHOT_BUDGET_SECONDS = 12.0
# The provider permits 400 per snapshot request, with a separate HK BMP
# limit. Increase only the A-share close batch and preserve the HK path.
STAGE7_A_SNAPSHOT_BATCH_SIZE = 400
STAGE7_SNAPSHOT_CONNECT_TIMEOUT_SECONDS = 3.0
HK_CODE = re.compile(r"HK\.[0-9]{5}\Z")
OWNER = re.compile(r"[A-Za-z0-9._-]{1,80}\Z")
_FUTU_STAGE_ACTIVE = Event()
_FUTU_STAGE_LOCK = Lock()
_FUTU_WORKER_MEMBER = "v4_core/runner/futu_stage_worker.py"
_FUTU_WORKER_WIRE = "v4.futu_stage_worker_wire.v1"
_FUTU_WORKER_CLEANUP_SECONDS = 1.0
_FUTU_WORKER_ROOT_LIMIT = 192 * 1024 * 1024


@dataclass
class _StageChild:
    argv: tuple[str, ...]
    cwd: Path
    env: dict
    pid: int | None = None
    launched: bool = False
    opened_null: bool = False


_ACTIVE_STAGE_CHILD = ContextVar("_ACTIVE_STAGE_CHILD", default=None)


def futu_stage_worker_runtime_ready() -> bool:
    admitted = []
    sys.audit("v4.plan.futu_stage_worker_probe", admitted)
    return bool(admitted)


def futu_stage_worker_audit_allowed(event: str, args: tuple) -> bool:
    """Recognize only the approved stage launch and its own emergency cleanup."""
    child = _ACTIVE_STAGE_CHILD.get()
    if child is None:
        return False
    if (event == "open" and not child.launched and not child.opened_null
            and args == ("/dev/null", None, os.O_RDWR | os.O_CLOEXEC)):
        child.opened_null = True
        return True
    if event == "subprocess.Popen" and not child.launched and len(args) == 4:
        executable, argv, cwd, env = args
        if (executable == child.argv[0] and isinstance(argv, (list, tuple)) and tuple(argv) == child.argv
                and cwd in (child.cwd, str(child.cwd)) and env == child.env):
            child.launched = True
            return True
    return (event in {"os.kill", "os.killpg"} and child.launched and child.pid is not None
            and args == (child.pid, signal.SIGKILL))


def _now() -> datetime:
    return datetime.now(ZONE)

def bounded_error_reason(exc: BaseException, limit: int = 120) -> str:
    """Keep an attributable, bounded error identity for unattended windows."""
    text = " ".join(str(exc).split())
    if isinstance(exc, WriterBusy):
        prefix = "WRITER_BUSY"
    elif isinstance(exc, ValueError):
        if re.fullmatch(r"[A-Z][A-Z0-9_]{3,95}", text):
            return text
        prefix = "VALUE_ERROR"
    elif isinstance(exc, OSError):
        prefix = "OSERROR"
    else:
        prefix = type(exc).__name__.upper()
    return f"{prefix}:{text[:limit]}" if text else prefix



def replay_asof(day: str, now: datetime) -> datetime:
    """An exact-date evidence boundary separate from the execution clock."""
    local = aware_timestamp(now.isoformat())
    end = datetime.combine(datetime.fromisoformat(day).date(), time.max, ZONE)
    if local.date() < end.date():
        raise ValueError("CAPTURE_FUTURE_TRADE_DATE")
    return min(local, end)


def role_cutoff(day: str, role: str) -> datetime | None:
    kind, slot = role.split("/")
    clock = STAGE_CLOCKS.get(slot) if kind == "stage" else None
    if role == "pool/d1":
        clock = "09:25"
    elif role == "review/close":
        clock = "21:15"
    elif kind in {"preopen", "research", "manager", "review"} and slot.isdecimal():
        clock = f"{slot[:2]}:{slot[2:]}"
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00") if clock else None


def _reject_constant(value: str):
    raise ValueError("CAPTURE_JSON_NONFINITE")


def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("CAPTURE_JSON_DUPLICATE_KEY")
        result[key] = value
    return result


def _object(raw: bytes) -> dict:
    value = json.loads(raw, parse_constant=_reject_constant, object_pairs_hook=_unique_members)
    if not isinstance(value, dict):
        raise ValueError("CAPTURE_JSON_NOT_OBJECT")
    return value


def _read_local(root: Path, relative: str, digest: str, *, suffixes: tuple[str, ...] = (".json",)) -> bytes:
    path = Path(relative)
    if (not path.parts or path.is_absolute() or ".." in path.parts or path.suffix not in suffixes
            or len(path.parts) > 6 or not isinstance(digest, str) or not SHA256.fullmatch(digest)):
        raise ValueError("CAPTURE_REFERENCE_INVALID")
    # Open each ancestor relative to a verified directory descriptor. A renamed
    # path or symlink cannot redirect the eventual file read outside the root.
    opened = []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(root.anchor, flags)
        opened.append(fd)
        for part in (*root.parts[1:], *path.parts[:-1]):
            fd = os.open(part, flags, dir_fd=fd)
            opened.append(fd)
        member = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(member, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MEMBER_LIMIT:
                raise ValueError("CAPTURE_MEMBER_INVALID_OR_TOO_LARGE")
            raw = handle.read(MEMBER_LIMIT + 1)
        if len(raw) > MEMBER_LIMIT or sha256(raw).hexdigest() != digest:
            raise ValueError("CAPTURE_MEMBER_DIGEST_MISMATCH")
        return raw
    finally:
        for fd in reversed(opened):
            os.close(fd)


def d1_preparation_cutoff(day: str) -> datetime:
    return timestamp(f"{day}T09:25:00+08:00", day)


def validate_capture_member(item: dict, day: str, role: str, observed_before: datetime) -> dict:
    if (trade_date(item.get("trade_date")) != day or item.get("role") != role
            or item.get("capture_mode") != REAL_CAPTURE or item.get("fixture", False) is not False
            or not safe_record(item)):
        raise ValueError("CAPTURE_MEMBER_BINDING_INVALID")
    if item.get("d1_preparation") is True:
        observed = aware_timestamp(item.get("observed_at"))
        inputs = item.get("native_d1_inputs")
        if (role != "pool/d1" or not isinstance(inputs, dict) or inputs.get("schema") != SOURCE_SCHEMA
                or not isinstance(inputs.get("calendars"), dict) or not inputs["calendars"]
                or item.get("pools") or observed >= d1_preparation_cutoff(day)
                or observed.date().isoformat() <
                    min(prior_session(day, cal) for cal in inputs["calendars"].values())):
            raise ValueError("D1_PREPARATION_CAPTURE_SCOPE_INVALID")
    else:
        observed = timestamp(item.get("observed_at"), day)
    try:
        source = datetime.fromisoformat(item["source_timestamp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("CAPTURE_SOURCE_TIME_INVALID") from exc
    if (source.tzinfo is None or source > observed or observed > observed_before
            or source.astimezone(ZONE).date().isoformat() > day):
        raise ValueError("CAPTURE_SOURCE_TIME_INVALID")
    kind, _ = role.split("/")
    if cutoff := role_cutoff(day, role):
        if source > cutoff:
            raise ValueError("CAPTURE_SOURCE_AFTER_ROLE_CUTOFF")
        if kind == "stage":
            markets = item.get("markets")
            if not isinstance(markets, dict) or not markets:
                raise ValueError("CAPTURE_STAGE_CUTOFF_UNAVAILABLE")
            for market in markets.values():
                if not isinstance(market, dict):
                    raise ValueError("CAPTURE_STAGE_CUTOFF_UNAVAILABLE")
                bound = timestamp(market.get("cutoff_at"), day)
                if not source <= bound <= cutoff:
                    raise ValueError("CAPTURE_SOURCE_AFTER_MARKET_CUTOFF")
    return {"observed_at": item["observed_at"], "source_timestamp": item["source_timestamp"]}


def _member(raw: bytes, day: str, role: str, observed_before: datetime) -> dict:
    return validate_capture_member(_object(raw), day, role, observed_before)


def _staged(folder: Path, pin: str, day: str, before: datetime, allowed: frozenset, *,
            role_filter: frozenset | None = None, earliest: datetime | None = None) -> tuple[dict, dict]:
    index = _object(_read_local(folder, f"{pin}.json", pin))
    refs = index.get("sources")
    owner = index.get("capture_owner")
    if (index.get("schema") != STAGING_SCHEMA or trade_date(index.get("trade_date")) != day
            or index.get("capture_mode") != REAL_CAPTURE or index.get("fixture", False) is not False
            or not safe_record(index) or not isinstance(owner, str) or not OWNER.fullmatch(owner)
            or not isinstance(refs, dict) or not refs or not set(refs) <= allowed):
        raise ValueError("CAPTURE_STAGING_CONTRACT_INVALID")
    if owner == A_WORKBENCH_COMPLETION_OWNER and set(refs) != {WORKBENCH_ROLE}:
        raise ValueError("A_WORKBENCH_COMPLETION_INDEX_ROLE_UNBOUND")
    members, evidence, size = {}, {}, 0
    for role, ref in refs.items():
        if role_filter is not None and role not in role_filter:
            continue
        if not isinstance(ref, dict) or set(ref) != {"path", "sha256"} or not isinstance(ref["path"], str):
            raise ValueError("CAPTURE_REFERENCE_INVALID")
        raw = _read_local(folder, ref["path"], ref["sha256"])
        size += len(raw)
        if size > PACKAGE_LIMIT:
            raise ValueError("CAPTURE_PACKAGE_TOO_LARGE")
        evidence[role] = {**_member(raw, day, role, before), "sha256": ref["sha256"], "capture_owner": owner}
        if owner == A_WORKBENCH_COMPLETION_OWNER:
            value = _object(raw)
            authority = value.get("authority_panel") or {}
            top200 = (value.get("source_refs") or {}).get("top200_owner") or {}
            expected = {"completed_at": value["observed_at"], "generation": authority.get("generation"),
                        "authority_sha256": authority.get("sha256"), "owner_top200_sha256": top200.get("sha256")}
            if original := value.get("original_owner_dispatch"):
                if (not isinstance(original, dict) or set(original) != {"slot", "sha256"} or original["slot"] != "1540"
                        or not isinstance(original["sha256"], str) or not SHA256.fullmatch(original["sha256"])):
                    raise ValueError("A_WORKBENCH_COMPLETION_ORIGINAL_DISPATCH_INVALID")
                expected["original_owner_dispatch"] = original
                evidence[role]["original_owner_dispatch"] = original
            if index.get("owner_completion") != expected:
                raise ValueError("A_WORKBENCH_COMPLETION_INDEX_IDENTITY_UNBOUND")
        age_floor = earliest
        # The provider completes after the current window cutoff and prepares the next slot.
        if age_floor is not None and owner == ZSXQ_CAPTURE_OWNER and role.startswith("research/"):
            age_floor -= timedelta(minutes=50)
        if age_floor is not None and aware_timestamp(evidence[role]["observed_at"]) < age_floor:
            raise ValueError("CAPTURE_MEMBER_PRECEDES_WINDOW")
        members[role] = raw
    return members, evidence


def submit_a_workbench_completion(
    cfg: V4Config, day: str, managed_export: dict, *, top200_raw: bytes,
    completed_at: datetime, calendar: SessionCalendar, clock=_now, original_owner_dispatch: dict | None = None,
) -> dict:
    """Hand off an original owner's completed close export without admitting or scheduling it."""
    from v4_core.runner.native_workbench import read_workbench_publication_inputs
    from v4_core.runner.workbench_authority import MANAGED_SCHEMA, HistoricalNonpositivePrices, read_authority_prefix

    day = trade_date(day)
    roles = frozenset({WORKBENCH_ROLE})
    require_capture_config(cfg, day, roles=roles)
    owner_slot = "1610"
    if original_owner_dispatch is not None:
        if (not isinstance(original_owner_dispatch, dict) or set(original_owner_dispatch) != {"slot", "sha256"}
                or original_owner_dispatch["slot"] not in {"1540", "1610", "1640"}
                or not isinstance(original_owner_dispatch["sha256"], str)
                or not SHA256.fullmatch(original_owner_dispatch["sha256"])):
            raise ValueError("A_WORKBENCH_COMPLETION_ORIGINAL_DISPATCH_INVALID")
        owner_slot = original_owner_dispatch["slot"]
    retry_start = timestamp(f"{day}T{owner_slot[:2]}:{owner_slot[2:]}:00+08:00", day)
    completed = timestamp(completed_at.isoformat(), day)
    now = timestamp(clock().isoformat(), day)
    if not retry_start <= completed <= now:
        raise ValueError("A_WORKBENCH_COMPLETION_OUTSIDE_RECOVERY_WINDOW")
    if (not isinstance(managed_export, dict) or managed_export.get("schema") != MANAGED_SCHEMA
            or not isinstance(calendar, SessionCalendar)):
        raise ValueError("A_WORKBENCH_COMPLETION_MANAGED_EXPORT_REQUIRED")
    if (not isinstance(top200_raw, bytes) or not 0 < len(top200_raw) <= 16 * 1024 * 1024
            or not safe_record(managed_export) or managed_export.get("fixture", False) is not False):
        raise ValueError("A_WORKBENCH_COMPLETION_SOURCE_INVALID")

    member = {**managed_export, "trade_date": day, "role": WORKBENCH_ROLE, "capture_mode": REAL_CAPTURE,
              "observed_at": completed.isoformat(), **SAFE}
    if owner_slot == "1540":
        member["original_owner_dispatch"] = original_owner_dispatch
    validate_capture_member(member, day, WORKBENCH_ROLE, now)
    validated, coverage, _, authority, _ = read_workbench_publication_inputs(
        cfg.data_dir, day, member, calendar=calendar,
    )
    _, refs, _, _, _, ranked, *_ = validated
    top_ref = refs.get("top200_owner") or {}
    top_digest = sha256(top200_raw).hexdigest()
    top = _object(top200_raw)
    if (top_ref.get("sha256") != top_digest or not safe_record(top) or top.get("RESEARCH_ONLY") is not True
            or top.get("schema") != "V4_A_SHARE_TOP200_V1" or top.get("status") != "PARTIAL_DESCRIPTIVE"
            or top.get("data_date") != day.replace("-", "") or top.get("source_generation") != authority["generation"]
            or top.get("input_sha256") != authority["input_sha256"]
            or not isinstance(top.get("numeric_manifest"), dict)
            or top["numeric_manifest"].get("sha256") != authority["numeric_manifest_sha256"]
            or top.get("top200_count") != 200 or not isinstance(top.get("top200"), list)
            or len(top["top200"]) != 200 or len(ranked) != 200
            or any(not isinstance(row, dict) or type(row.get("rank")) is not int or row["rank"] != position
                   or row.get("symbol") != ranked[position - 1]["symbol"]
                   for position, row in enumerate(top["top200"], 1))):
        raise ValueError("A_WORKBENCH_COMPLETION_TOP200_UNBOUND")
    if not set(authority["members"]) <= coverage["symbols"].keys():
        raise ValueError("A_WORKBENCH_COMPLETION_PREFIX_SCOPE_UNBOUND")
    for symbol in authority["members"]:
        try:
            read_authority_prefix(cfg.data_dir, day, authority, symbol)
        except HistoricalNonpositivePrices:
            # The verified same-day close survives as a quote. The renderer withholds indicators.
            continue

    raw = json_bytes(member)
    if len(raw) > MEMBER_LIMIT:
        raise ValueError("A_WORKBENCH_COMPLETION_MEMBER_TOO_LARGE")
    source_sha = sha256(raw).hexdigest()
    completion = {"completed_at": completed.isoformat(), "generation": authority["generation"],
                  "authority_sha256": member["authority_panel"]["sha256"], "owner_top200_sha256": top_digest}
    if owner_slot == "1540":
        completion["original_owner_dispatch"] = original_owner_dispatch
    index_raw = json_bytes({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                            "capture_owner": A_WORKBENCH_COMPLETION_OWNER, "owner_completion": completion,
                            "sources": {WORKBENCH_ROLE: {"path": f"{source_sha}.json", "sha256": source_sha}}, **SAFE})
    pin = sha256(index_raw).hexdigest()
    staged = cfg.data_dir / "native_inputs" / day / "staged"
    if staged.resolve() != staged:
        raise ValueError("A_WORKBENCH_COMPLETION_STAGING_ESCAPES_HOME")
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    with writer_lease(staged, cfg.logs_dir, f"native-a-workbench-completion-{day}") as lease:
        for checked, path in enumerate(staged.iterdir(), 1):
            if checked > 512:
                raise ValueError("WORKBENCH_RECOVERY_STAGING_SEARCH_LIMIT")
            digest = path.stem
            if path.suffix != ".json" or not SHA256.fullmatch(digest):
                continue
            entry = path.lstat()
            if not stat.S_ISREG(entry.st_mode) or entry.st_size > 64 * 1024:
                continue
            try:
                current = _object(_read_local(staged, path.name, digest))
            except (OSError, ValueError):
                continue
            if current.get("capture_owner") == A_WORKBENCH_COMPLETION_OWNER and digest != pin:
                raise ValueError("A_WORKBENCH_COMPLETION_ALREADY_SUBMITTED")
        result = {"status": "STAGED", "stage_manifest_sha256": pin, "source_sha256": source_sha,
                  "owner_completion": completion, **SAFE}
        if (staged / f"{pin}.json").exists():
            _staged(staged, pin, day, now, roles)
            return {**result, "status": "ALREADY_STAGED"}
        target = staged / f"{source_sha}.json"
        if target.exists():
            _read_local(staged, target.name, source_sha)
        else:
            publish_bytes(target, raw, lease=lease, expected=None)
        publish_bytes(staged / f"{pin}.json", index_raw, lease=lease, expected=None)
    return result


def futu_stage_socket_allowed() -> bool:
    return _FUTU_STAGE_ACTIVE.is_set()


def _open_futu_stage_snapshot(*, connect_timeout: float | None = None):
    """The only OpenD SDK entrypoint: intraday stage snapshots, with no K-line access."""
    if not futu_stage_socket_allowed():
        raise ValueError("FUTU_OPEND_STAGE_SNAPSHOT_ONLY")
    from futu import OpenQuoteContext, ft_logger

    ft_logger.logger.consoleHandler.setLevel(logging.CRITICAL + 1)
    if connect_timeout is None:
        return OpenQuoteContext(host="127.0.0.1", port=11111)
    context = OpenQuoteContext(host="127.0.0.1", port=11111, is_async_connect=True)
    try:
        context.set_sync_query_connect_timeout(connect_timeout)
    except Exception:
        context.close()
        raise
    return context


@contextmanager
def _stage_snapshot_access(open_quote):
    if not _FUTU_STAGE_LOCK.acquire(blocking=False):
        raise ValueError("FUTU_STAGE_SNAPSHOT_ALREADY_ACTIVE")
    _FUTU_STAGE_ACTIVE.set()
    try:
        ctx = open_quote()
        try:
            yield ctx.get_market_snapshot
        finally:
            ctx.close()
    finally:
        _FUTU_STAGE_ACTIVE.clear()
        _FUTU_STAGE_LOCK.release()


def _futu_time(raw: object, day: str) -> datetime:
    if not isinstance(raw, str):
        raise ValueError("FUTU_NO_UPDATE_TIME")
    point = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZONE)
    if point.strftime("%Y-%m-%d %H:%M:%S") != raw or point.date().isoformat() != day:
        raise ValueError("FUTU_WRONG_UPDATE_DATE")
    return point


def _futu_number(value: object) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("FUTU_NONFINITE_QUOTE")
    return number


def futu_stage_role(start: datetime) -> str | None:
    day = start.date().isoformat()
    for stage in STAGE_CLOCKS:
        if stage == "STAGE_0925":
            continue  # The opening auction is outside continuous trading.
        role = f"stage/{stage}"
        cutoff = role_cutoff(day, role)
        begin = stage.split("_")[1]
        open_at = timestamp(f"{day}T{begin[:2]}:{begin[2:]}:00+08:00", day)
        if max(open_at, cutoff - timedelta(minutes=15)) <= start <= cutoff:
            return role
    return None


def _futu_stage_row(row: dict, source: dict, market: str, day: str, lower: datetime, upper: datetime) -> dict:
    stamp = _futu_time(row.get("update_time"), day)
    if not lower <= stamp <= upper:
        raise ValueError("FUTU_STAGE_QUOTE_OUTSIDE_WINDOW")
    fields = ("last_price", "open_price", "high_price", "low_price", "prev_close_price")
    values = {key: _futu_number(row.get(key)) for key in fields}
    turnover = _futu_number(row.get("turnover"))
    if min(values.values()) <= 0 or turnover < 0 or not values["low_price"] <= values["last_price"] <= values["high_price"]:
        raise ValueError("FUTU_STAGE_QUOTE_VALUES_INVALID")
    pct = (values["last_price"] / values["prev_close_price"] - 1) * 100
    name = row.get("name")
    return {"symbol": source["symbol"], "name": name if isinstance(name, str) and name else source.get("name"), "market": market,
            "trade_date": day, "available_at": stamp.isoformat(), **values, "pct_chg": pct,
            "current_change_pct": pct, "turnover": turnover,
            "turnover_cny" if market == "A" else "turnover_hkd": turnover,
            "quote_source": "FUTU_OPENAPI_GET_MARKET_SNAPSHOT", "stage_window_complete": False, **SAFE}


class _SnapshotBudgetExhausted(TimeoutError):
    def __init__(self, worker_still_running: bool, *, worker_pid: int | None = None, worker_reaped: bool | None = None):
        super().__init__("FUTU_STAGE_TOTAL_BUDGET_EXHAUSTED")
        self.worker_still_running = worker_still_running
        self.worker_pid = worker_pid
        self.worker_reaped = worker_reaped


class _SnapshotWorkerFailed(ValueError):
    def __init__(self, reason: str, *, pid: int, status: int):
        super().__init__(reason)
        self.pid, self.status = pid, status


def _wait_stage_child(argv, raw, *, cwd: Path, env: dict, budget: float) -> tuple[int, int]:
    """Send one request and require a reaped subprocess, including time spent closing the SDK."""
    started = monotonic()
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=cwd, env=env, close_fds=True, start_new_session=True)
    if (child := _ACTIVE_STAGE_CHILD.get()) is not None:
        child.pid = proc.pid
    timed_out = False
    try:
        proc.communicate(input=raw, timeout=max(0.0, budget - (monotonic() - started)))
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                # Even when group signalling is unavailable, attempt the direct child.
                try:
                    proc.kill()
                except OSError:
                    pass
        try:
            status = proc.wait(timeout=_FUTU_WORKER_CLEANUP_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise _SnapshotBudgetExhausted(True, worker_pid=proc.pid, worker_reaped=False) from exc
        finally:
            if proc.stdin is not None and not proc.stdin.closed:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
    if timed_out:
        raise _SnapshotBudgetExhausted(False, worker_pid=proc.pid, worker_reaped=True)
    return proc.pid, status


def _file_sha(path: Path) -> str:
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise ValueError("FUTU_STAGE_WORKER_FILE_UNBOUND")
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _worker_tree(root: Path, pins: dict) -> None:
    if (not root.is_absolute() or root.resolve() != root or not root.is_dir()
            or not isinstance(pins, dict) or not 1 <= len(pins) <= 8192):
        raise ValueError("FUTU_STAGE_WORKER_DEPENDENCY_ROOT_UNBOUND")
    actual, size = set(), 0
    for path in root.rglob("*"):
        if path.is_symlink() or (not path.is_dir() and not path.is_file()):
            raise ValueError("FUTU_STAGE_WORKER_DEPENDENCY_PATH_UNBOUND")
        if path.is_file():
            name = path.relative_to(root).as_posix()
            expected = pins.get(name)
            size += path.stat().st_size
            if size > _FUTU_WORKER_ROOT_LIMIT or not isinstance(expected, str) or _file_sha(path) != expected:
                raise ValueError("FUTU_STAGE_WORKER_DEPENDENCY_SHA_MISMATCH")
            actual.add(name)
    if actual != pins.keys():
        raise ValueError("FUTU_STAGE_WORKER_DEPENDENCY_CLOSURE_MISMATCH")


def _require_futu_stage_data_provenance(day: str, stage: str, policy: dict) -> dict[str, frozenset[str]] | None:
    if day != "2026-12-07":
        return None
    # A prior quote grant is independent of the closing stage's primary original.
    if stage == "stage/STAGE_1445_1500":
        raise ValueError("NATIVE_STAGE7_PRIMARY_PLAN_REFERENCE_UNBOUND")
    proof = policy.get("prior_symbol_entitlement")
    if proof is None:
        raise ValueError("FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND")
    return _prior_entitled_symbols(day, proof)


def _prior_entitled_symbols(day: str, proof: dict) -> dict[str, frozenset[str]]:
    """Verify scoped source metadata in the sealed policy, never the raw account logs."""
    invalid = "FUTU_STAGE_PREEXISTING_ENTITLEMENT_INVALID"
    endpoint = "127.0.0.1:11111"
    proof_fields = {"schema", "effective_date", "endpoint", "principal_binding_sha256", "sources", "markets"}
    if (not isinstance(proof, dict) or proof.keys() != proof_fields
            or proof["schema"] != "v4.futu_prior_symbol_entitlement.v1" or proof["effective_date"] != day
            or proof["endpoint"] != endpoint):
        raise ValueError(invalid)
    principal = proof["principal_binding_sha256"]
    sources, markets = proof["sources"], proof["markets"]
    patterns = {"A": r"(SH|SZ)\.[0-9]{6}", "HK": r"HK\.[0-9]{5}"}
    if (not isinstance(principal, str) or not SHA256.fullmatch(principal)
            or not isinstance(sources, list) or not 1 <= len(sources) <= 128
            or not isinstance(markets, dict) or not markets or not markets.keys() <= patterns.keys()):
        raise ValueError(invalid)
    target_date = datetime.fromisoformat(day).date()
    source_fields = {"source_sha256", "observed_at", "principal_binding_sha256", "endpoint"}
    source_digests = set()
    for source in sources:
        if (not isinstance(source, dict) or source.keys() != source_fields
                or source["principal_binding_sha256"] != principal or source["endpoint"] != endpoint):
            raise ValueError(invalid)
        digest = source["source_sha256"]
        if not isinstance(digest, str) or not SHA256.fullmatch(digest) or digest in source_digests:
            raise ValueError(invalid)
        try:
            observed = aware_timestamp(source["observed_at"])
        except ValueError as exc:
            raise ValueError(invalid) from exc
        if observed.date() >= target_date:
            raise ValueError(invalid)
        source_digests.add(digest)
    entitled = {}
    for market, items in markets.items():
        if not isinstance(items, list) or not 1 <= len(items) <= 10000:
            raise ValueError(invalid)
        codes = set()
        for item in items:
            if not isinstance(item, dict) or item.keys() != {"provider_symbol", "source_sha256"}:
                raise ValueError(invalid)
            code, digest = item["provider_symbol"], item["source_sha256"]
            if (not isinstance(code, str) or not re.fullmatch(patterns[market], code) or code in codes
                    or not isinstance(digest, str) or digest not in source_digests):
                raise ValueError(invalid)
            codes.add(code)
        entitled[market] = frozenset(codes)
    return entitled


def _entitled_stage_request(request: dict, entitled: dict[str, frozenset[str]]) -> dict:
    eligible = {}
    for market, items in request["candidates"].items():
        allowed = entitled.get(market, frozenset())
        selected = [item for item in items if item[0] in allowed]
        if selected:
            eligible[market] = selected
    if not eligible:
        raise ValueError("FUTU_STAGE_D1_ENTITLEMENT_INTERSECTION_EMPTY")
    return {**request, "candidates": eligible}


def _stage_worker_binding(cfg, request):
    root = Path(__file__).resolve().parents[2]
    seal = os.environ.get("V4_RELEASE_MANIFEST_SHA256", "")
    commit = os.environ.get("V4_CANDIDATE_COMMIT_SHA", "")
    if (sys.platform != "darwin" or not futu_stage_worker_runtime_ready()
            or not SHA256.fullmatch(seal) or not re.fullmatch(r"[a-f0-9]{40}", commit)):
        raise ValueError("FUTU_STAGE_WORKER_CAPABILITY_UNBOUND")
    release = _object(_read_local(root, "release_manifest.json", seal))
    policy = pinned_futu_stage_policy(root, release, cfg.base_dir, commit)
    day, stage = trade_date(request.get("day")), request.get("role")
    if (stage not in policy["stage_roles_by_date"].get(day, [])
            or stage not in pinned_capture_roles(root, release, cfg.base_dir).get(day, [])
            or timestamp(request.get("scheduled_for"), day) != role_cutoff(day, stage)):
        raise ValueError("FUTU_STAGE_WORKER_ROLE_UNBOUND")
    entitled = _require_futu_stage_data_provenance(day, stage, policy)
    files = release["files"]
    executable = Path(sys.executable).resolve()
    sandbox = Path("/usr/bin/sandbox-exec")
    worker = root / _FUTU_WORKER_MEMBER
    if (_file_sha(worker) != files[_FUTU_WORKER_MEMBER]
            or str(executable) != policy.get("python")
            or _file_sha(executable) != policy.get("python_sha256")
            or _file_sha(sandbox) != policy.get("sandbox_sha256")):
        raise ValueError("FUTU_STAGE_WORKER_EXECUTION_SHA_MISMATCH")
    sdk = Path(policy["sdk_root"])
    protected = tuple(Path(path) for path in release["protected_roots"])
    legacy = tuple(Path(path) for path in release["legacy_paths"])
    if (sdk != cfg.base_dir.parent / "futu-stage-sdk" or len(set(legacy)) != 41 or not protected
            or any(not p.is_absolute() or p.resolve() != p for p in (*protected, *legacy))
            or any(sdk.is_relative_to(p) or p.is_relative_to(sdk) for p in protected)
            or any(p.is_relative_to(sdk) for p in legacy)):
        raise ValueError("FUTU_STAGE_WORKER_PROTECTED_SCOPE_UNBOUND")
    _worker_tree(root / "v4_core", {name.removeprefix("v4_core/"): value
                                   for name, value in files.items() if name.startswith("v4_core/")})
    _worker_tree(sdk, policy["sdk_files"])
    return root, worker, executable, sandbox, sdk, protected, legacy, seal, entitled


def _sealed_stage_pull(cfg, request, budget):
    deadline = monotonic() + budget
    root, worker, executable, sandbox, sdk, protected, legacy, seal, entitled = _stage_worker_binding(cfg, request)
    if entitled is not None:
        request = _entitled_stage_request(request, entitled)
    gate = cfg.data_dir / "futu_stage_acquisition"
    lock, marker = gate / ".r16-writer.lock", gate / "unreaped.json"
    if (any(path.resolve() != path for path in (gate, lock, marker))
            or any(gate.is_relative_to(p) for p in protected)
            or (lock.exists() and (not lock.is_file() or lock.stat().st_nlink != 1))):
        raise ValueError("FUTU_STAGE_WORKER_LEASE_PATH_UNBOUND")
    with writer_lease(gate, cfg.logs_dir, "native-futu-stage-acquisition"):
        if marker.exists():
            raise ValueError("FUTU_STAGE_WORKER_UNREAPED_PREVIOUS_ATTEMPT")
        work, preserve = Path(mkdtemp(prefix="stage-", dir=gate)), False
        try:
            literal = lambda p: f"(literal {json.dumps(str(p), ensure_ascii=False)})"
            subpath = lambda p: f"(subpath {json.dumps(str(p), ensure_ascii=False)})"
            deny = " ".join([*(subpath(path) for path in protected), *(literal(path) for path in legacy)])
            python_root = Path(sys.base_prefix).resolve()
            zone_root = Path("/usr/share/zoneinfo").resolve()
            if python_root == Path("/") or zone_root == Path("/"):
                raise ValueError("FUTU_STAGE_WORKER_SYSTEM_SCOPE_UNBOUND")
            # Seatbelt blocks following the system timezone selector symlink.
            for name in ("Asia/Shanghai", "Asia/Hong_Kong", "America/New_York", "UTC", "Etc/UTC"):
                source = (zone_root / name).resolve()
                if (not source.is_relative_to(zone_root) or not source.is_file()
                        or source.stat().st_size > 64 * 1024):
                    raise ValueError("FUTU_STAGE_WORKER_TIMEZONE_UNBOUND")
                target = work / "zoneinfo" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
            admitted = " ".join(subpath(path) for path in (root, sdk, work, python_root))
            python_config = literal(executable.parent.parent / "pyvenv.cfg")
            profile = (f'(version 1)(allow default)(deny network*)(deny process-exec)(deny process-fork)(deny mach-lookup)'
                       f'(deny file-read* file-write*)'
                       f'(allow file-read* (literal "/") (subpath "/System/Library") (subpath "/usr/lib")'
                       f' (literal "/dev/null") (literal "/dev/urandom") {literal(executable)} {python_config} {admitted})'
                       f'(deny file-read* file-write* {deny})'
                       f'(allow network-outbound (remote ip "localhost:11111"))'
                       f'(allow process-exec {literal(executable)})(allow file-write* {subpath(work)})')
            raw = json_bytes(request)
            request_sha = sha256(raw).hexdigest()
            if len(raw) > MEMBER_LIMIT:
                raise ValueError("FUTU_STAGE_WORKER_REQUEST_TOO_LARGE")
            argv = [str(sandbox), "-p", profile, str(executable), "-IBS", str(worker),
                    str(root), str(sdk), str(work), request_sha, seal]
            env = {"HOME": str(work), "TMPDIR": str(work), "PATH": "/usr/bin:/bin", "TZ": "Asia/Shanghai"}
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise _SnapshotBudgetExhausted(False)
            token = _ACTIVE_STAGE_CHILD.set(_StageChild(tuple(argv), work, dict(env)))
            try:
                pid, status = _wait_stage_child(argv, raw, cwd=work, env=env, budget=remaining)
            except _SnapshotBudgetExhausted as exc:
                if exc.worker_still_running:
                    preserve = True
                    publish_bytes(marker, json_bytes(
                        {"pid": exc.worker_pid, "request_sha256": request_sha, "scratch": work.name, **SAFE}))
                raise
            except PermissionError as exc:
                raise ValueError("FUTU_STAGE_WORKER_EXECUTION_NOT_ADMITTED") from exc
            finally:
                _ACTIVE_STAGE_CHILD.reset(token)
            if status != 0:
                raise _SnapshotWorkerFailed("FUTU_STAGE_WORKER_EXECUTION_FAILED", pid=pid, status=status)
            reply = work / "reply.json"
            if reply.resolve() != reply or not reply.is_file() or reply.stat().st_size > MEMBER_LIMIT:
                raise _SnapshotWorkerFailed("FUTU_STAGE_WORKER_RESULT_UNBOUND", pid=pid, status=status)
            try:
                body = _object(reply.read_bytes())
            except (OSError, ValueError) as exc:
                raise _SnapshotWorkerFailed("FUTU_STAGE_WORKER_RESULT_UNBOUND", pid=pid, status=status) from exc
            if (body.get("schema") != _FUTU_WORKER_WIRE or body.get("request_sha256") != request_sha
                    or body.get("release_manifest_sha256") != seal
                    or body.get("pid") != pid or body.get("sdk_close_returned") is not True
                    or "result" not in body or not safe_record(body)):
                raise _SnapshotWorkerFailed("FUTU_STAGE_WORKER_RESULT_UNBOUND", pid=pid, status=status)
            if entitled is not None:
                result = body["result"]
                if not isinstance(result, list) or len(result) != 3 or not isinstance(result[0], dict):
                    raise _SnapshotWorkerFailed("FUTU_STAGE_WORKER_RESULT_UNBOUND", pid=pid, status=status)
                markets = result[0]
                sent = {market: {item[1]["symbol"] for item in items} for market, items in request["candidates"].items()}
                for market, group in markets.items():
                    rows = group.get("candidate_rows") if isinstance(group, dict) else None
                    if (market not in sent or not isinstance(rows, list)
                            or any(not isinstance(row, dict) or not isinstance(row.get("symbol"), str)
                                   or row["symbol"] not in sent[market] for row in rows)):
                        raise _SnapshotWorkerFailed("FUTU_STAGE_WORKER_RESULT_ENTITLEMENT_UNBOUND", pid=pid, status=status)
            return body["result"], {"mode": "SEALED_SUBPROCESS", "pid": pid, "reaped": True,
                                    "request_sha256": request_sha, "sdk_close_returned": True}
        finally:
            if not preserve:
                # Use absolute spellings so the launch audit can check every removal.
                for folder, dirs, files in os.walk(work, topdown=False, followlinks=False):
                    directory = Path(folder)
                    for name in files:
                        (directory / name).unlink()
                    for name in dirs:
                        member = directory / name
                        if member.is_symlink():
                            member.unlink()
                        else:
                            member.rmdir()
                work.rmdir()


def _bounded_snapshot_pull(budget: float, pull):
    """Bound deterministic injected adapters. Only the subprocess can prove OS cancellation."""
    deadline = monotonic() + budget
    cancelled = Event()
    handoff = Queue(maxsize=1)

    def ensure_budget() -> None:
        if cancelled.is_set() or monotonic() >= deadline:
            raise _SnapshotBudgetExhausted(False)

    def acquire() -> None:
        try:
            ensure_budget()
            outcome = pull(ensure_budget)
            ensure_budget()
        except Exception as exc:
            handoff.put((None, exc))
        else:
            handoff.put((outcome, None))

    worker = Thread(target=acquire, name="v4-stage-snapshot", daemon=True)
    worker.start()
    try:
        value, failure = handoff.get(timeout=max(0, deadline - monotonic()))
    except Empty as exc:
        cancelled.set()
        raise _SnapshotBudgetExhausted(worker.is_alive()) from exc
    if failure is not None:
        raise failure
    ensure_budget()
    return value


def _pull_futu_stage_rows(candidates, totals, day, cutoff, lower, *, clock, open_quote, ensure_budget):
    def ensure_window():
        ensure_budget()
        if timestamp(clock().isoformat(), day) >= cutoff + timedelta(seconds=119):
            raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")

    markets, counts, batches = {}, {}, []
    ensure_window()
    with _stage_snapshot_access(open_quote) as get_market_snapshot:
        for market, wanted in candidates.items():
            rows, seen, rejected = [], set(), 0
            codes = list(wanted)
            batch_size = (STAGE7_A_SNAPSHOT_BATCH_SIZE if market == "A" and cutoff.time() == time(15)
                          else STAGE_SNAPSHOT_BATCH_SIZE)
            for offset in range(0, len(codes), batch_size):
                batch = codes[offset:offset + batch_size]
                ensure_window()
                status, frame = get_market_snapshot(batch)
                ensure_window()
                returned = frame.to_dict(orient="records") if status == 0 else []
                batch_captured = timestamp(clock().isoformat(), day)
                added = []
                for row in returned:
                    code = row.get("code")
                    if code not in batch or code in seen:
                        continue
                    seen.add(code)
                    try:
                        added.append(_futu_stage_row(row, wanted[code], market, day, lower, min(cutoff, batch_captured)))
                    except (TypeError, ValueError, OverflowError):
                        rejected += 1
                rows.extend(added)
                batches.append({"market": market, "requested": len(batch), "returned": len(returned),
                                "eligible": len(added), "provider_status": status,
                                "recorded_at": batch_captured.isoformat(),
                                "eligible_rows_sha256": sha256(json_bytes(added)).hexdigest()})
            counts[market] = {"eligible_d1_rows": totals[market], "requested": len(wanted),
                              "same_window_verified": len(rows), "out_of_window_or_invalid": rejected}
            if rows:
                gaps = ["FUTU_SNAPSHOT_ONLY_NO_MINUTE_OR_ORDERBOOK_PROOF"]
                if market == "HK":
                    gaps.append("HK_SCOPE_IS_D1_MODEL_TOP100_NOT_HK_CONNECT_UNIVERSE")
                if len(rows) != totals[market]:
                    gaps.append(f"FUTU_STAGE_WINDOW_COVERAGE:{len(rows)}/{totals[market]}")
                markets[market] = {"status": "PARTIAL", "candidate_rows": rows, "gaps": gaps, **SAFE}
    return markets, counts, batches


def prepare_futu_stage_snapshot(cfg, start: datetime, role: str, *, clock=_now,
                                open_quote=None, budget_seconds=STAGE_SNAPSHOT_BUDGET_SECONDS,
                                market_scope: frozenset[str] | None = None) -> dict:
    """Stage a bounded, unadjusted quote observation for the existing native stage owner."""
    from v4_core.publications import NativePublications

    day = start.date().isoformat()
    base = {"role": role, "collector_invoked": False, "capture_performed": False,
            "new_capture_verified": False, "acquisition_mode": "FUTU_OPENAPI_GET_MARKET_SNAPSHOT",
            "history_requests": 0, **SAFE}
    try:
        require_capture_config(cfg, day, roles=frozenset({role}))
        if futu_stage_role(start) != role:
            raise ValueError("FUTU_STAGE_UNSCHEDULED_SCOPE")
        cutoff = role_cutoff(day, role)
        started = timestamp(clock().isoformat(), day)
        if not start <= started < cutoff + timedelta(seconds=119):
            raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")
        stage_begin = role.rsplit("/", 1)[1].split("_")[1]
        stage_start = datetime.combine(start.date(), time(int(stage_begin[:2]), int(stage_begin[2:])), ZONE)
        lower = max(stage_start, start - timedelta(seconds=120), cutoff - timedelta(minutes=15))
        if not isinstance(budget_seconds, (int, float)) or not 0 < budget_seconds <= STAGE_SNAPSHOT_BUDGET_SECONDS:
            raise ValueError("FUTU_STAGE_TOTAL_BUDGET_INVALID")
        publications = NativePublications(cfg.data_dir, cfg.logs_dir)
        snapshot = publications.manifests.active()
        pool = publications.read_pinned(snapshot, day, "pool", "d1") if snapshot else None
        if not pool or aware_timestamp(pool["observed_at"]) > start:
            raise ValueError("FUTU_STAGE_D1_OWNER_POOL_UNAVAILABLE")
        groups = pool["payload"]["pools"]
        a_scope, source_only = {}, set()
        for group in groups.values():
            if group.get("market") != "A":
                continue
            for item in group["rows"]:
                code = item["symbol"]
                if item.get("stage_selection_eligible") is False or item.get("source_merge_role") == "SOURCE_ONLY":
                    source_only.add(code)
                else:
                    a_scope.setdefault(code, item)
        stage7 = publications.read_pinned(snapshot, day, "pool", "d1_stage7")
        if supplement := stage7_supplement(pool, stage7):
            source_only.update(item["symbol"] for item in supplement["rows"])
        excluded_source_only = len(source_only - a_scope.keys())
        a_rows = list(a_scope.values())[:STAGE_SNAPSHOT_A_LIMIT]
        hk = groups.get("hk_connect_pool") or {}
        hk_binding = hk.get("source_binding") or {}
        hk_scope = {item["symbol"]: item for item in hk.get("rows", []) if item["symbol"].endswith(".HK")
                    and item.get("target_date") in {day, day.replace("-", "")}}
        hk_rows = (list(hk_scope.values()) if hk.get("status") == "READY" and not hk.get("cannot_confirm")
                   and hk_binding.get("role") == "HK_CONNECT_D1_TOP100_0_2" and len(hk_scope) == 100 else [])
        # A-share trading ended before the 15:55 Hong Kong window. The last
        # verified A-stage remains at 15:00 on its own publication.
        candidates = {"HK": hk_rows} if role == "stage/STAGE_1545_1555" else {"A": a_rows, "HK": hk_rows}
        if market_scope is not None:
            if not market_scope or not market_scope <= candidates.keys():
                raise ValueError("FUTU_STAGE_MARKET_SCOPE_UNBOUND")
            candidates = {market: rows for market, rows in candidates.items() if market in market_scope}
        totals = {"A": len(a_scope), "HK": len(hk_rows)}
        for market in candidates:
            candidates[market] = {f"{exchange}.{code}": item for item in candidates[market]
                                  for code, exchange in [item["symbol"].split(".")]
                                  if exchange in {"SH", "SZ", "HK"}}
        if not any(candidates.values()):
            raise ValueError("FUTU_STAGE_NO_ELIGIBLE_D1_CANDIDATES")
        remaining = (cutoff + timedelta(seconds=119) - timestamp(clock().isoformat(), day)).total_seconds()
        if remaining <= 0:
            raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")
        injected = open_quote is not None and open_quote is not _open_futu_stage_snapshot
        if injected:
            base["collector_invoked"] = True
            def pull(ensure_budget):
                return _pull_futu_stage_rows(candidates, totals, day, cutoff, lower, clock=clock,
                                             open_quote=open_quote, ensure_budget=ensure_budget)

            markets, counts, batches = _bounded_snapshot_pull(min(budget_seconds, remaining), pull)
            process = {"mode": "CONTROLLED_INJECTED_ADAPTER", "reaped": None}
        else:
            request = {"schema": _FUTU_WORKER_WIRE, "role": role, "day": day,
                       "production_switch": "NO_GO", "d1_composite_id": snapshot.publication_id,
                       "scheduled_for": start.isoformat(), "d1_publication_id": pool["publication_id"],
                       "candidates": {market: [[code, {"symbol": item["symbol"], "name": item.get("name")}]
                                                for code, item in entries.items()]
                                      for market, entries in candidates.items()},
                       "totals": totals}
            (markets, counts, batches), process = _sealed_stage_pull(cfg, request, min(budget_seconds, remaining))
            base["collector_invoked"] = True
            if (not isinstance(markets, dict) or not isinstance(counts, dict) or not isinstance(batches, list)
                    or not set(markets) <= candidates.keys()):
                raise ValueError("FUTU_STAGE_WORKER_RESULT_UNBOUND")
            for market, group in markets.items():
                eligible = {item["symbol"] for item in candidates[market].values()}
                symbols = [row["symbol"] for row in group["candidate_rows"]]
                if (len(symbols) != len(set(symbols)) or not set(symbols) <= eligible
                        or any(row.get("market") != market for row in group["candidate_rows"])):
                    raise ValueError("FUTU_STAGE_WORKER_RESULT_SYMBOL_UNBOUND")
        base["sdk_process"] = process
        base["capture_performed"] = True
        if not markets:
            reason = ("FUTU_STAGE_PROVIDER_SNAPSHOT_FAILED" if any(batch["provider_status"] != 0 for batch in batches)
                      else "FUTU_STAGE_NO_QUALIFIED_WINDOW_QUOTES")
            return {**base, "status": "CANNOT_CONFIRM", "reason": reason,
                    "market_counts": counts, "batches": batches, "snapshot_requests": len(batches)}
        observed = timestamp(clock().isoformat(), day)
        source_at = max((row["available_at"] for group in markets.values() for row in group["candidate_rows"]),
                        key=aware_timestamp)
        for group in markets.values():
            group["cutoff_at"] = source_at
        member = {"role": role, "trade_date": day, "capture_mode": REAL_CAPTURE, "markets": markets,
                  "observed_at": observed.isoformat(), "source_timestamp": source_at,
                  "upstream_evidence": {"acquisition_mode": base["acquisition_mode"], "batches": batches,
                                        "market_counts": counts, "d1_publication_id": pool["publication_id"],
                                        "d1_composite_id": snapshot.publication_id,
                                        "a_source_only_excluded_count": excluded_source_only,
                                        "history_requests": 0, "sdk_process": process}, **SAFE}
        validate_capture_member(member, day, role, observed)
        assert_disk_space(cfg.base_dir, cfg.min_free_gib)
        raw = json_bytes(member)
        source_sha = sha256(raw).hexdigest()
        index_raw = json_bytes({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                                "capture_owner": FUTU_STAGE_CAPTURE_OWNER,
                                "sources": {role: {"path": f"{source_sha}.json", "sha256": source_sha}}, **SAFE})
        pin = sha256(index_raw).hexdigest()
        staged = cfg.data_dir / "native_inputs" / day / "staged"
        with writer_lease(staged, cfg.logs_dir, f"native-futu-stage-{day}-{role.split('/')[1]}"):
            if not injected:
                current = timestamp(clock().isoformat(), day)
                if not observed <= current < cutoff + timedelta(seconds=119):
                    raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")
                current_pool = publications.read(day, "pool", "d1")
                current_stage7 = publications.read(day, "pool", "d1_stage7")
                if (not current_pool or current_pool["publication_id"] != pool["publication_id"]
                        or (current_stage7 or {}).get("publication_id") != (stage7 or {}).get("publication_id")):
                    raise ValueError("FUTU_STAGE_WORKER_D1_GENERATION_MOVED")
            for digest, content in ((source_sha, raw), (pin, index_raw)):
                target = staged / f"{digest}.json"
                if target.exists():
                    _read_local(staged, target.name, digest)
                else:
                    publish_bytes(target, content)
        return {**base, "status": "STAGED", "new_capture_verified": True, "stage_manifest_sha256": pin,
                "source_sha256": source_sha, "market_counts": counts, "snapshot_requests": len(batches),
                "a_source_only_excluded_count": excluded_source_only}
    except _SnapshotBudgetExhausted as exc:
        return {**base, "status": "CANNOT_CONFIRM", "reason": str(exc),
                "collector_invoked": base["collector_invoked"] or exc.worker_pid is not None,
                "sdk_worker_still_running": exc.worker_still_running,
                "sdk_cancellation_confirmed": not exc.worker_still_running,
                "sdk_worker_pid": exc.worker_pid, "sdk_worker_reaped": exc.worker_reaped}
    except _SnapshotWorkerFailed as exc:
        return {**base, "status": "CANNOT_CONFIRM", "reason": str(exc), "collector_invoked": True,
                "sdk_process": {"mode": "SEALED_SUBPROCESS", "pid": exc.pid, "returncode": exc.status, "reaped": True}}
    except (OSError, TypeError, ValueError, KeyError, AttributeError, WriterBusy) as exc:
        return {**base, "status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc)}


def prepare_a_share_non_futu_stage_fallback(
    cfg,
    start: datetime,
    role: str,
    *,
    clock=_now,
    quote_fetcher=None,
) -> dict:
    """Stage a read-only A-share non-Futu intraday quote observation from public HTTP fallback."""
    from v4_core.publications import NativePublications
    from v4_core.runner.a_share_intraday_quote_fallback import fetch_a_share_intraday_quotes

    day = start.date().isoformat()
    base = {
        "role": role,
        "collector_invoked": False,
        "capture_performed": False,
        "new_capture_verified": False,
        "acquisition_mode": "PUBLIC_READONLY_A_SHARE_FALLBACK",
        "history_requests": 0,
        "futu_history_calls": 0,
        **SAFE,
    }
    try:
        require_capture_config(cfg, day, roles=frozenset({role}))
        publications = NativePublications(cfg.data_dir, cfg.logs_dir)
        snapshot = publications.manifests.active()
        pool = publications.read_pinned(snapshot, day, "pool", "d1") if snapshot else None
        if not pool or aware_timestamp(pool["observed_at"]) > start:
            raise ValueError("A_SHARE_FALLBACK_D1_POOL_UNAVAILABLE")
        a_scope: dict[str, dict] = {}
        for group in (pool.get("payload", {}).get("pools") or {}).values():
            if group.get("market") != "A":
                continue
            for item in group.get("rows", ()):
                code = item.get("symbol")
                if code and item.get("stage_selection_eligible") is not False and item.get("source_merge_role") != "SOURCE_ONLY":
                    a_scope.setdefault(code, item)
        if not a_scope:
            raise ValueError("A_SHARE_FALLBACK_NO_ELIGIBLE_CANDIDATES")
        base["collector_invoked"] = True
        fetched = fetch_a_share_intraday_quotes(list(a_scope.keys())[:STAGE_SNAPSHOT_A_LIMIT], day=day, fetcher=quote_fetcher)
        base["capture_performed"] = True
        if not fetched.get("rows"):
            return {**base, "status": "CANNOT_CONFIRM", "reason": "A_SHARE_FALLBACK_NO_QUOTES"}
        observed = timestamp(clock().isoformat(), day)
        source_at = max((row["available_at"] for row in fetched["rows"]), key=aware_timestamp)
        candidate_rows = [
            {
                "symbol": row["symbol"],
                "market": "A",
                "trade_date": day,
                "name": a_scope[row["symbol"]].get("name") or row.get("name"),
                "price": row["last_price"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "pre_close": row["pre_close"],
                "change_pct": row["change_pct"],
                "volume": row["volume"],
                "amount": row["amount"],
                "available_at": row["available_at"],
                "quote_provider": row["provider"],
                "price_mode": row["price_mode"],
                "recommendation_status": "WATCH_ONLY",
                **SAFE,
            }
            for row in fetched["rows"]
            if row["symbol"] in a_scope
        ]
        gaps = ["PUBLIC_READONLY_A_SHARE_FALLBACK_NO_ORDERBOOK_PROOF"]
        if len(candidate_rows) != len(a_scope):
            gaps.append(f"A_SHARE_FALLBACK_COVERAGE:{len(candidate_rows)}/{len(a_scope)}")
        markets = {"A": {"status": "PARTIAL", "candidate_rows": candidate_rows, "gaps": gaps, "cutoff_at": source_at, **SAFE}}
        member = {
            "role": role,
            "trade_date": day,
            "capture_mode": REAL_CAPTURE,
            "markets": markets,
            "observed_at": observed.isoformat(),
            "source_timestamp": source_at,
            "upstream_evidence": {
                "acquisition_mode": base["acquisition_mode"],
                "providers_used": fetched["providers_used"],
                "requested_count": fetched["requested_count"],
                "fetched_count": fetched["fetched_count"],
                "d1_publication_id": pool["publication_id"],
                "d1_composite_id": snapshot.publication_id,
                "history_requests": 0,
                "futu_history_calls": 0,
            },
            **SAFE,
        }
        validate_capture_member(member, day, role, observed)
        raw = json_bytes(member)
        source_sha = sha256(raw).hexdigest()
        index_raw = json_bytes(
            {
                "schema": STAGING_SCHEMA,
                "trade_date": day,
                "capture_mode": REAL_CAPTURE,
                "capture_owner": "v4_core.a_share_intraday_quote_fallback",
                "sources": {role: {"path": f"{source_sha}.json", "sha256": source_sha}},
                **SAFE,
            }
        )
        pin = sha256(index_raw).hexdigest()
        staged = cfg.data_dir / "native_inputs" / day / "staged"
        with writer_lease(staged, cfg.logs_dir, f"native-a-fallback-{day}-{role.split('/')[1]}"):
            for digest, content in ((source_sha, raw), (pin, index_raw)):
                target = staged / f"{digest}.json"
                if target.exists():
                    _read_local(staged, target.name, digest)
                else:
                    publish_bytes(target, content)
        return {
            **base,
            "status": "STAGED",
            "new_capture_verified": True,
            "stage_manifest_sha256": pin,
            "source_sha256": source_sha,
            "providers_used": fetched["providers_used"],
            "fetched_count": len(candidate_rows),
        }
    except (OSError, TypeError, ValueError, KeyError, AttributeError, WriterBusy) as exc:
        return {**base, "status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc)}


def _quote_coverage(universe_count: int, times: list[datetime | None], supplements: int = 0,
                    supplemented_early: int = 0) -> dict:
    older_updates = sum(point is not None and point.time() < CLOSING_SESSION_START for point in times)
    full_universe = len(times) == universe_count >= MIN_HK_UNIVERSE
    return {
        "universe_count": universe_count,
        "same_date_row_count": len(times),
        "same_date_coverage_status": "READY" if full_universe else "CANNOT_CONFIRM",
        "coverage_status": "READY" if full_universe and older_updates == supplemented_early else "CANNOT_CONFIRM",
        "pre_closing_session_row_count": older_updates,
        "daily_close_attested_count": supplements,
        "pre_closing_session_unattested_count": older_updates - supplemented_early,
    }


def futu_close_review(day: str, source: dict) -> dict:
    """Validate existing upstream evidence offline; OpenD is never used for closes."""
    close = source["hk_close_observation"]
    if not isinstance(close, dict):
        raise ValueError("FUTU_CLOSE_BINDING_INVALID")
    captured = timestamp(source.get("observed_at"), day)
    observed = timestamp(close.get("quote_observed_at", source.get("observed_at")), day)
    started = timestamp(close.get("query_started_at"), day)
    if (close.get("provider") != "FUTU_OPENAPI"
            or close.get("market") != "HK" or close.get("plates") != list(PLATES)
            or source.get("capture_mode") != REAL_CAPTURE or started.time() < CLOSE_CUTOFF
            or not started <= observed <= captured):
        raise ValueError("FUTU_CLOSE_BINDING_INVALID")
    universe, rows = close.get("universe_codes"), close.get("rows")
    if (not isinstance(universe, list) or len(universe) > MAX_HK_UNIVERSE
            or not all(isinstance(code, str) and HK_CODE.fullmatch(code) for code in universe)
            or not isinstance(rows, list) or len(universe) != len(set(universe))):
        raise ValueError("FUTU_CLOSE_UNIVERSE_INVALID")
    known, seen, ranked, times = set(universe), set(), [], []
    supplements = supplemented_early = 0
    for row in rows:
        code = row["code"]
        last, prior, amount = (_futu_number(row[key]) for key in ("close", "pre_close", "amount"))
        point = _futu_time(row["update_time"], day) if row.get("update_time") else None
        if evidence := row.get("daily_close_attestation"):
            values = {"code": code, "time_key": f"{day} 00:00:00", "close": last, "pre_close": prior, "amount": amount}
            if (not isinstance(evidence, dict) or evidence.get("provider") != "FUTU_REQUEST_HISTORY_KLINE"
                    or evidence.get("ktype") != "K_DAY" or evidence.get("autype") != "NONE"
                    or any(evidence.get(key) != value for key, value in values.items())
                    or evidence.get("row_sha256") != sha256(json_bytes(values)).hexdigest()
                    or not started <= timestamp(evidence.get("retrieved_at"), day) <= observed
                    or (point is not None and point.time() >= CLOSING_SESSION_START)):
                raise ValueError("FUTU_HISTORY_CLOSE_ATTESTATION_INVALID")
            supplements += 1
            supplemented_early += point is not None
        if point is None and not evidence:
            raise ValueError("FUTU_CLOSE_ROW_NO_SOURCE_TIME")
        if (code not in known or code in seen or trade_date(row["trade_date"]) != day
                or (point is not None and point > observed) or min(last, prior) <= 0 or amount < 0):
            raise ValueError("FUTU_CLOSE_ROW_BINDING_INVALID")
        seen.add(code)
        times.append(point)
        ranked.append({**row, "trade_date": day.replace("-", ""), "pct_chg_close": (last / prior - 1) * 100})
    observed_quote_times = [point for point in times if point is not None]
    source_time = timestamp(close.get("quote_source_timestamp", source.get("source_timestamp")), day)
    if not observed_quote_times or max(observed_quote_times) != source_time:
        raise ValueError("FUTU_CLOSE_SOURCE_TIME_BINDING_INVALID")
    if close.get("universe_count") != len(universe) or close.get("same_date_row_count") != len(rows):
        raise ValueError("FUTU_CLOSE_COVERAGE_BINDING_INVALID")
    coverage = _quote_coverage(len(universe), times, supplements, supplemented_early)
    top = None
    if coverage["coverage_status"] == "READY":
        ranked.sort(key=lambda row: (-row["pct_chg_close"], -row["amount"], row["code"]))
        top = [{**row, "rank": rank} for rank, row in enumerate(ranked[:20], 1)]
    gaps = ["HK_CLOSE_MODEL_POOL_UNAVAILABLE", "HK_CLOSE_STAGE_BINDINGS_UNAVAILABLE"]
    if coverage["same_date_coverage_status"] != "READY":
        gaps.append("HK_CLOSE_QUOTE_UNIVERSE_INCOMPLETE")
    if coverage["pre_closing_session_unattested_count"]:
        gaps.append("FUTU_HK_CLOSE_MEMBER_ATTESTATION_INCOMPLETE")
    return {"trade_date": day, "status": "PARTIAL", "market_reviews": {
        "HK": {"trade_date": day, "status": "PARTIAL", "model_selection_review": {
            "status": "CANNOT_CONFIRM", "close_top20": top, "cannot_confirm": gaps,
            "close_quote_evidence": {**coverage, "status": coverage["coverage_status"],
                                     "ranking_evidence_scope": "POST_CLOSE_FUTU_SNAPSHOT",
                                     "provider": close["provider"], "observed_at": observed.isoformat(),
                                     "source_timestamp": source_time.isoformat()},
        }}
    }, **SAFE}


def collect_native_inputs(cfg: V4Config, day: str, *, staged_pin=None, futu=False, futu_history=False, hkex=False,
                          hkex_issuers=(), hkex_max_documents=48, admit=False,
                          materialize=False, prepare_d1=False, clock=_now, open_quote=None,
                          staged_roles: frozenset | None = None, earliest_staged_at: datetime | None = None,
                          a_daily_retry: tuple[datetime, SessionCalendar] | None = None,
                          a_daily_recovery_attempt_id: str | None = None) -> dict:
    from v4_core.runner.workflow_owner import _DROP_CONTRACT, _INGRESS_ROLES, WorkflowOwner

    day = trade_date(day)
    allowed_roles = frozenset({"pool/d1"}) if prepare_d1 else _INGRESS_ROLES
    capture_roles = allowed_roles if staged_roles is None else staged_roles
    if not capture_roles or not capture_roles <= allowed_roles:
        raise ValueError("CAPTURE_REQUESTED_ROLES_OUTSIDE_SCOPE")
    require_capture_config(cfg, day, roles=capture_roles)
    if futu_history:
        raise ValueError("FUTU_HISTORY_KLINE_DISABLED")
    if futu or open_quote is not None:
        raise ValueError("FUTU_OPEND_STAGE_SNAPSHOT_ONLY")
    acquire = staged_pin or hkex
    if acquire and materialize and not admit:
        raise ValueError("CAPTURE_MATERIALIZE_REQUIRES_ADMISSION")
    if not acquire and (not materialize or admit):
        raise ValueError("CAPTURE_SOURCE_REQUIRED")
    before = aware_timestamp(clock().isoformat())
    if a_daily_recovery_attempt_id is not None and a_daily_retry is None:
        raise ValueError("A_DAILY_RECOVERY_CAPTURE_SCOPE_INVALID")
    if a_daily_retry is not None and (not staged_pin or not admit or materialize or hkex or prepare_d1
                                      or staged_roles != {WORKBENCH_ROLE}):
        raise ValueError("A_DAILY_RETRY_CAPTURE_SCOPE_INVALID")
    if prepare_d1 and (not staged_pin or hkex or not admit or before >= d1_preparation_cutoff(day)
                       or (materialize and before.date().isoformat() == day)):
        raise ValueError("D1_PREPARATION_REQUIRES_PRIOR_SESSION_STAGED_POOL")
    asof = before if prepare_d1 else replay_asof(day, before)
    owner = WorkflowOwner(cfg)
    folder = owner.inputs / day
    if not acquire:
        return replay_native_inputs(cfg, day, executed_at=before)
    payloads, evidence, errors = {}, {}, {}
    if staged_pin:
        if not SHA256.fullmatch(staged_pin):
            raise ValueError("CAPTURE_STAGING_DIGEST_INVALID")
        payloads, evidence = _staged(folder / "staged", staged_pin, day, asof, allowed_roles,
                                     role_filter=staged_roles, earliest=earliest_staged_at)
    if hkex:
        from v4_core.runner.hkex_capture import ROLE, capture_hkex

        if ROLE not in capture_roles:
            raise ValueError("CAPTURE_REQUESTED_ROLES_OUTSIDE_SCOPE")
        if ROLE in payloads:
            raise ValueError("CAPTURE_HKEX_SOURCE_AMBIGUOUS")
        try:
            raw, receipt = capture_hkex(day, issuers=hkex_issuers, max_documents=hkex_max_documents, clock=clock)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            errors["hkex_announcements"] = str(exc) if str(exc).startswith("HKEX_") else type(exc).__name__
        else:
            payloads[ROLE] = raw
            evidence[ROLE] = {**receipt, "sha256": sha256(raw).hexdigest()}
    needed = staged_roles if staged_roles is not None else allowed_roles - {
        role for role in allowed_roles if role.startswith("observation/")}
    result = {"trade_date": day, "status": "PARTIAL" if payloads else "CANNOT_CONFIRM",
              "capture_mode": REAL_CAPTURE, "sources": evidence, "errors": errors,
              "missing_roles": sorted(needed - payloads.keys()), "materialization": "NOT_RUN",
              "admission": "NOT_RUN", **SAFE}
    if not payloads:
        return result
    export_time = aware_timestamp(clock().isoformat())
    if prepare_d1:
        if not before <= export_time < d1_preparation_cutoff(day):
            raise ValueError("D1_PREPARATION_EXECUTION_WINDOW_CHANGED")
    else:
        replay_asof(day, export_time)
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    inbox = folder / "inbox"
    if inbox.resolve() != inbox or (inbox / ".r16-writer.lock").resolve() != inbox / ".r16-writer.lock":
        raise ValueError("CAPTURE_OUTPUT_ESCAPES_ROOT")
    with writer_lease(inbox, cfg.logs_dir, f"native-capture-{day}"):
        refs = {}
        for role, raw in payloads.items():
            digest = sha256(raw).hexdigest()
            relative = f"inbox/payloads/{digest}.json"
            target = folder / relative
            if target.resolve() != target:
                raise ValueError("CAPTURE_OUTPUT_ESCAPES_ROOT")
            if target.exists():
                _read_local(folder, relative, digest)
            else:
                publish_bytes(target, raw)
            refs[role] = {"path": relative, "sha256": digest}
        if any(aware_timestamp(value["observed_at"]) > export_time for value in evidence.values()):
            raise ValueError("CAPTURE_OUTPUT_TIME_IN_FUTURE")
        manifest = json_bytes({"schema": _DROP_CONTRACT, "trade_date": day,
                               "capture_owner": "v4_core.native_capture", "exported_at": export_time.isoformat(),
                               "sources": refs, **SAFE})
        digest = sha256(manifest).hexdigest()
        drop = inbox / f"{digest}.json"
        if drop.resolve() != drop:
            raise ValueError("CAPTURE_OUTPUT_ESCAPES_ROOT")
        if drop.exists():
            _read_local(inbox, drop.name, digest)
        else:
            publish_bytes(drop, manifest)
    result["drop_sha256"] = digest
    result["exported_at"] = export_time.isoformat()
    if admit:
        recovery = ({"a_daily_recovery_attempt_id": a_daily_recovery_attempt_id}
                    if a_daily_recovery_attempt_id is not None else {})
        result["admission"] = owner.admit_input_drop(day, digest, asof=export_time, prepare_d1=prepare_d1,
                                                     a_daily_retry=a_daily_retry, requested_roles=capture_roles,
                                                     **recovery)
    if prepare_d1 and materialize:
        result["materialization"] = owner.prepare_d1(day, asof=export_time)
        result["status"] = result["materialization"]["status"]
        result["execution_mode"] = PREPARED_MODE
    elif materialize:
        replay = replay_native_inputs(cfg, day, executed_at=clock())
        result["materialization"] = replay["materialization"]
        result["missing_roles"] = replay["missing_roles"]
        result["role_states"] = replay["role_states"]
        result["execution_mode"] = replay["execution_mode"]
    return result


def _native_window_roles(start: datetime, *, include_primary_workbench: bool = False) -> frozenset[str]:
    from v4_core.runner.workflow_owner import _INGRESS_ROLES, role_window

    window = start.strftime("%H%M")
    return frozenset(role for role in _INGRESS_ROLES if (role_window(role) == window or (
                         include_primary_workbench and window in {"1540", "1555"} and role == WORKBENCH_ROLE))
                     and role != "pool/d1" and not role.startswith("observation/"))


def _has_managed_workbench(members):
    from v4_core.runner.workbench_authority import MANAGED_SCHEMA

    return WORKBENCH_ROLE in members and _object(members[WORKBENCH_ROLE]).get("schema") == MANAGED_SCHEMA


def window_staged_pin(cfg: V4Config, start: datetime, *, roles: frozenset[str] | None = None,
                      exclude: str | None = None, a_daily_retry_asof: datetime | None = None,
                      a_daily_admitted_sha256: str | None = None,
                      a_daily_primary_asof: datetime | None = None, a_daily_require_managed: bool = False) -> str | None:
    """Read only the exact isolated staged index; never acquire or admit here."""
    allowed = _native_window_roles(start, include_primary_workbench=roles is not None and WORKBENCH_ROLE in roles)
    roles = allowed if roles is None else roles
    if not roles or not roles <= allowed:
        raise ValueError("CAPTURE_WINDOW_ROLES_OUTSIDE_SCOPE")
    if a_daily_retry_asof is not None and (start.strftime("%H%M") != "1610" or roles != {WORKBENCH_ROLE}):
        raise ValueError("A_DAILY_RETRY_CAPTURE_SCOPE_INVALID")
    window = start.strftime("%H%M")
    if (window == "1555" and WORKBENCH_ROLE in roles
            and (a_daily_primary_asof is None or not start <= a_daily_primary_asof < start + timedelta(minutes=5))):
        raise ValueError("A_DAILY_EARLY_CAPTURE_WINDOW_INVALID")
    if a_daily_primary_asof is not None and (window not in {"1540", "1555"} or roles != {WORKBENCH_ROLE}):
        raise ValueError("A_DAILY_PRIMARY_CAPTURE_SCOPE_INVALID")
    if a_daily_require_managed and a_daily_retry_asof is None:
        raise ValueError("A_DAILY_RETRY_CAPTURE_SCOPE_INVALID")
    day = start.date().isoformat()
    require_capture_config(cfg, day, roles=roles)
    folder = cfg.data_dir / "native_inputs" / day / "staged"
    pins = []
    if folder.is_dir():
        for checked, path in enumerate(folder.iterdir(), start=1):
            if checked > 512:
                raise ValueError("CAPTURE_WINDOW_INDEX_SEARCH_LIMIT")
            if (path.stem == exclude or path.suffix != ".json" or not SHA256.fullmatch(path.stem) or path.is_symlink()
                    or not path.is_file() or path.stat().st_size > 64 * 1024):
                continue
            try:
                index = _object(_read_local(folder, path.name, path.stem))
            except (OSError, ValueError):
                continue
            if (index.get("schema") == STAGING_SCHEMA and isinstance(index.get("sources"), dict)
                    and roles.intersection(index["sources"])):
                if a_daily_primary_asof is not None:
                    try:
                        primary, evidence = _staged(folder, path.stem, day, a_daily_primary_asof, allowed, role_filter=roles,
                                             earliest=start - timedelta(minutes=15))
                    except ValueError as exc:
                        if str(exc) == "CAPTURE_MEMBER_PRECEDES_WINDOW":
                            continue
                        raise
                    if (not _has_managed_workbench(primary) or (window == "1555" and
                            not evidence[WORKBENCH_ROLE].get("original_owner_dispatch"))):
                        continue
                if a_daily_retry_asof is not None:
                    ref = index["sources"][WORKBENCH_ROLE]
                    if (a_daily_admitted_sha256 is not None and isinstance(ref, dict)
                            and ref.get("sha256") == a_daily_admitted_sha256):
                        continue
                    try:
                        retry, _ = _staged(folder, path.stem, day, a_daily_retry_asof, allowed, role_filter=roles,
                                           earliest=start - timedelta(minutes=15))
                    except ValueError as exc:
                        if str(exc) == "CAPTURE_MEMBER_PRECEDES_WINDOW":
                            continue
                        raise
                    if a_daily_require_managed and not _has_managed_workbench(retry):
                        continue
                pins.append(path.stem)
    if len(pins) > 1:
        raise ValueError("CAPTURE_WINDOW_STAGED_SOURCE_AMBIGUOUS")
    return next(iter(pins), None)


def post_close_review_staged(cfg: V4Config, close: datetime, asof: datetime) -> tuple[str, str] | None:
    """Inspect the existing exact review drop without invoking a collector."""
    from v4_core.runner.workflow_owner import _INGRESS_ROLES

    day = close.date().isoformat()
    if not close <= asof or asof.date() != close.date():
        return None
    role = "review/close"
    roles = frozenset({role})
    pin = window_staged_pin(cfg, role_cutoff(day, role), roles=roles)
    if pin is None:
        return None
    folder = cfg.data_dir / "native_inputs" / day / "staged"
    members, evidence = _staged(folder, pin, day, asof, _INGRESS_ROLES,
                                role_filter=roles, earliest=close)
    source = _object(members[role])
    if timestamp(source["source_timestamp"], day) < close:
        raise ValueError("POST_CLOSE_REVIEW_SOURCE_PRECEDES_SESSION_CLOSE")
    return pin, evidence[role]["sha256"]


def collect_window_inputs(cfg: V4Config, start: datetime, observed: datetime, *, staged_pin: str | None = None,
                          requested_roles: frozenset[str] | None = None,
                          a_daily_retry_calendar: SessionCalendar | None = None,
                          a_daily_require_managed: bool = False, a_daily_recovery_attempt_id: str | None = None,
                          futu_stage_clock=None,
                          futu_stage_markets: frozenset[str] | None = None) -> dict:
    """Admit exact-window evidence, optionally collecting a continuous stage via its sealed worker."""
    day, window = start.date().isoformat(), start.strftime("%H%M")
    allowed = _native_window_roles(start, include_primary_workbench=requested_roles is not None
                                   and WORKBENCH_ROLE in requested_roles)
    roles = allowed if requested_roles is None else requested_roles
    base = {"collector_invoked": bool(roles), "capture_performed": False, "new_capture_verified": False,
            "trade_date": day, "window": f"{window[:2]}:{window[2:]}", "expected_roles": sorted(roles), **SAFE}
    if not roles:
        return {**base, "status": "NO_ELIGIBLE_CAPTURE_ROLES"}
    stage_capture = None
    try:
        if not roles <= allowed:
            raise ValueError("CAPTURE_WINDOW_ROLES_OUTSIDE_SCOPE")
        if window == "1555" and WORKBENCH_ROLE in roles and (roles != {WORKBENCH_ROLE}
                or not start <= observed < start + timedelta(minutes=5) or futu_stage_clock is not None):
            raise ValueError("A_DAILY_EARLY_CAPTURE_WINDOW_INVALID")
        retry = (start, a_daily_retry_calendar) if a_daily_retry_calendar is not None else None
        if retry is not None and (start.strftime("%H%M") != "1610" or roles != {WORKBENCH_ROLE}):
            raise ValueError("A_DAILY_RETRY_CAPTURE_SCOPE_INVALID")
        if a_daily_require_managed and retry is None:
            raise ValueError("A_DAILY_RETRY_CAPTURE_SCOPE_INVALID")
        if a_daily_recovery_attempt_id is not None and (not a_daily_require_managed or not staged_pin):
            raise ValueError("A_DAILY_RECOVERY_CAPTURE_SCOPE_INVALID")
        require_capture_config(cfg, day, roles=roles)
        if staged_pin is None:
            staged_pin = window_staged_pin(cfg, start, roles=roles, a_daily_retry_asof=observed if retry else None,
                                          a_daily_primary_asof=observed if window in {"1540", "1555"}
                                          and roles == {WORKBENCH_ROLE} else None,
                                          a_daily_require_managed=a_daily_require_managed)
        if staged_pin is None and futu_stage_clock is not None:
            stage_role = futu_stage_role(start)
            if (stage_role is None or roles != {stage_role} or start != role_cutoff(day, stage_role)
                    or not futu_stage_markets or not futu_stage_worker_runtime_ready()):
                raise ValueError("FUTU_STAGE_WORKER_ROLE_UNBOUND")
            stage_capture = prepare_futu_stage_snapshot(cfg, start, stage_role, clock=futu_stage_clock,
                                                        market_scope=futu_stage_markets)
            if stage_capture.get("status") != "STAGED":
                return {**base, "status": "CANNOT_CONFIRM", "reason": stage_capture["reason"],
                        "futu_stage_acquisition": stage_capture}
            staged_pin = stage_capture["stage_manifest_sha256"]
            observed = timestamp(futu_stage_clock().isoformat(), day)
            if not start <= observed < start + timedelta(seconds=119):
                raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")
        if staged_pin is None:
            return {**base, "status": "CANNOT_CONFIRM", "reason": "CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE"}
        if (window in {"1540", "1555"} and WORKBENCH_ROLE in roles) or a_daily_require_managed:
            folder = cfg.data_dir / "native_inputs" / day / "staged"
            workbench, evidence = _staged(folder, staged_pin, day, observed, allowed,
                                   role_filter=frozenset({WORKBENCH_ROLE}), earliest=start - timedelta(minutes=15))
            if (not _has_managed_workbench(workbench) or (window == "1555" and
                    not evidence[WORKBENCH_ROLE].get("original_owner_dispatch"))):
                phase = {"1540": "PRIMARY", "1555": "EARLY"}.get(window, "RETRY")
                return {**base, "status": "CANNOT_CONFIRM", "reason": f"A_DAILY_{phase}_MANAGED_CAPTURE_REQUIRED"}
        recovery = ({"a_daily_recovery_attempt_id": a_daily_recovery_attempt_id}
                    if a_daily_recovery_attempt_id is not None else {})
        intake = collect_native_inputs(cfg, day, staged_pin=staged_pin, staged_roles=roles, admit=True,
                                       earliest_staged_at=start - timedelta(minutes=15), clock=lambda: observed,
                                       a_daily_retry=retry, **recovery)
    except (OSError, ValueError, WriterBusy) as exc:
        attempted = ({"attempted_stage_manifest_sha256": staged_pin}
                     if isinstance(staged_pin, str) and SHA256.fullmatch(staged_pin) else {})
        return {**base, "status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc), **attempted}
    if intake["admission"] == "NOT_RUN":
        return {**base, "status": "CANNOT_CONFIRM", "reason": "CAPTURE_WINDOW_OWNER_ROLES_ABSENT"}
    return {**base, "status": "PARTIAL" if intake["missing_roles"] else "READY", "acquisition_mode": "OWNER_DROP_ADMISSION",
            "new_capture_verified": True, "stage_manifest_sha256": staged_pin, "sources": intake["sources"],
            "admission": intake["admission"], "missing_roles": intake["missing_roles"],
            **({"futu_stage_acquisition": stage_capture, "exported_at": intake["exported_at"]} if stage_capture else {})}


def replay_native_inputs(cfg: V4Config, day: str, *, executed_at: datetime,
                         roles: frozenset[str] | None = None) -> dict:
    """Replay only digest-admitted observations without acquiring live data."""
    from v4_core.runner.workflow_owner import _INGRESS_ROLES, _STAGE_DERIVED_ROLES, WorkflowOwner

    day = trade_date(day)
    require_capture_config(cfg, day, roles=_INGRESS_ROLES)
    asof = replay_asof(day, executed_at)
    owner = WorkflowOwner(cfg)
    admitted = owner._manifest(day)
    if not admitted or not set(admitted) <= _INGRESS_ROLES:
        raise ValueError("CAPTURE_REPLAY_REQUIRES_ADMITTED_INPUTS")
    if roles is not None and (not roles or not roles <= _INGRESS_ROLES):
        raise ValueError("CAPTURE_REPLAY_ROLE_UNKNOWN")
    expected = roles if roles is not None else frozenset(
        role for role in _INGRESS_ROLES if not role.startswith("observation/")
    )
    selected = expected if roles is not None else expected | admitted.keys()
    evidence = {}
    for role in sorted(admitted.keys() & selected):
        ref = admitted[role]
        if ref.get("path") != f"inbox/payloads/{ref.get('sha256')}.json":
            raise ValueError("CAPTURE_REPLAY_INPUT_NOT_ADMITTED")
        source, digest = owner._source(day, role, ref, asof)
        evidence[role] = {**validate_capture_member(source, day, role, asof), "sha256": digest}
    derived = (selected & _STAGE_DERIVED_ROLES) - admitted.keys()
    materialized = owner.run_date(day, asof=asof, mode="BACKFILL", roles=frozenset(evidence) | derived,
                                  executed_at=executed_at, derive_missing=True)
    products = {f"{item['kind']}/{item['slot']}": item for item in materialized["publications"]}
    states = {}
    for role in sorted(selected):
        if role not in evidence and role not in products:
            states[role] = {"status": "MISSING_NATIVE_INPUT"}
            if reason := materialized["cannot_confirm"].get(role):
                states[role]["reason"] = reason
        elif role not in products:
            states[role] = {"status": "CANNOT_CONFIRM", "reason": materialized["cannot_confirm"].get(
                role, "WORKFLOW_SLOT_NOT_DUE")}
        else:
            item = products[role]
            record = owner.publications.read(day, item["kind"], item["slot"], publication_id=item["publication_id"])
            states[role] = {"status": owner.product_status(record),
                            "publication_id": item["publication_id"], "execution_mode": record["execution_mode"]}
            if role in derived and record["payload"].get("data_origin") == "NATIVE_STAGE_PUBLICATION":
                states[role]["data_origin"] = record["payload"]["data_origin"]
                states[role]["source_binding"] = record["payload"]["source_binding"]
    missing = sorted(expected - (evidence.keys() | products.keys()))
    complete = bool(expected) and all(states[role]["status"] in {"READY", "READY_EMPTY"} for role in expected)
    return {"trade_date": day, "status": "READY" if complete else "PARTIAL" if products else "CANNOT_CONFIRM",
            "capture_mode": REAL_CAPTURE, "execution_mode": "BACKFILL",
            "executed_at": aware_timestamp(executed_at.isoformat()).isoformat(), "evidence_asof": asof.isoformat(),
            "sources": evidence, "errors": {}, "missing_roles": missing, "role_states": states,
            "admission": "EXISTING_VERIFIED", "materialization": materialized, **SAFE}
