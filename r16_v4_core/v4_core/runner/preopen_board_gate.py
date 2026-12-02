"""Run and persist the isolated browser gate without taking the workflow writer lock."""
from __future__ import annotations

from base64 import b64encode
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import fcntl
import json
import os
from pathlib import Path
import re
from selectors import DefaultSelector, EVENT_READ, EVENT_WRITE
import signal
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, ZONE
from v4_core.runner.plan import beijing_time
from v4_core.runner.plan_dispatch import TaskContext, TaskResult
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.state import json_bytes, publish_json

SCHEMA = "v4.preopen_board_gate.v2"
_LEGACY_SCHEMA = "v4.preopen_board_gate.v1"
NATURAL_OBSERVER = "NATURAL_OBSERVER"
_NATURAL_PLAN_ORIGINS = frozenset({NATURAL_OBSERVER, "NATURAL_ADMITTED_OWNER"})
_REJECTED_PLAN = "REJECTED_PLAN_CONTEXT"
_CONTROLLED = ("CONTROLLED_REPLAY", "CONTROLLED_LEGACY")
_DEFAULT_WINDOW = "0700"
_PREOPEN_EVENT = "fixed:0700:preopen_research"
_CHROME_TIMEOUT = 35.0
_ATTEMPT_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
_WINDOW = re.compile(r"(?:[01][0-9]|2[0-3])[0-5][0-9]")
_SEAL = re.compile(r"[0-9a-f]{64}")
STATUSES = {"PASS", "PASS_WITH_STAGE7_GAP", "BLOCKED"}
_SANDBOX = (
    '(version 1)(allow default)(deny network*)'
    '(allow network-bind network-inbound (local unix-socket (path-regex #"/SingletonSocket$")))'
)
_LIMIT = 16 * 1024
_BODY_LIMIT = 2 * 1024 * 1024
_BROKER_REQUESTS = 160
_BROKER_TOTAL = 24 * 1024 * 1024
_ORIGIN = "http://127.0.0.1:18874"
_PANEL = "/api/v4/research/workbench"
_HISTORY = _PANEL + "/history"
_D1_PATH = "/api/v4/preselection-pools"
_SYMBOL = r"[0-9]{6}\.(?:SH|SZ|BJ)"
_DAY_READ = re.compile(
    rf"{_PANEL}/days/(?P<date>[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})(?P<part>"
    rf"/(?:context|top200|observations)|/(?:company|f10|single-research|formula-daily-k)/{_SYMBOL}"
    r"|/perfect-pattern/original/(?:report|result|script))?"
)
_STATIC = re.compile(r"/(?:assets|research-panel)/(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*"
                     r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.(?:js|mjs|css|html|json|svg|png|jpg|ico|woff2)")
_STAGE_IDS = frozenset({"STAGE_0930_0935"})


def _now() -> datetime:
    return datetime.now(ZONE)


def _scope(logs: Path, day: str, window: str, origin: str) -> Path:
    if not isinstance(window, str) or not _WINDOW.fullmatch(window):
        raise ValueError("PREOPEN_GATE_WINDOW_INVALID")
    if origin not in (NATURAL_OBSERVER, _REJECTED_PLAN, *_CONTROLLED):
        raise ValueError("PREOPEN_GATE_ORIGIN_INVALID")
    return logs / "preopen_board_gate" / day / window / origin


def _receipt_bytes(path: Path) -> bytes:
    if path.resolve() != path:
        raise ValueError("PREOPEN_GATE_RECEIPT_PATH_UNBOUND")
    with path.open("rb") as handle:
        data = handle.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("PREOPEN_GATE_RECEIPT_TOO_LARGE")
    return data


def _read_json(path: Path) -> dict:
    record = json.loads(_receipt_bytes(path))
    if not isinstance(record, dict):
        raise ValueError("PREOPEN_GATE_RECEIPT_INVALID")
    return record


def _latest(scope: Path) -> dict | None:
    try:
        return _read_json(scope / "current.json")
    except FileNotFoundError:
        return None


@contextmanager
def _claim_lock(scope: Path):
    # The lock covers short receipt writes only. A browser run owns no write lock.
    if scope.resolve() != scope:
        raise ValueError("PREOPEN_GATE_RECEIPT_PATH_UNBOUND")
    scope.mkdir(parents=True, exist_ok=True)
    fd = os.open(scope / ".gate.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _bound_plan(logs: Path, ref: dict, record: dict, *, running: bool) -> tuple[datetime, dict]:
    root = logs / ref["path"]
    if root.resolve() != root or not root.is_relative_to(logs) or root == logs:
        raise ValueError("PREOPEN_GATE_NATURAL_PLAN_PATH_INVALID")
    day = record["observation_date"]
    plan_path = root / day / "plan.json"
    if plan_path.resolve() != plan_path:
        raise ValueError("PREOPEN_GATE_NATURAL_PLAN_PATH_INVALID")
    origin = ref.get("origin", NATURAL_OBSERVER)
    if origin not in _NATURAL_PLAN_ORIGINS:
        raise ValueError("PREOPEN_GATE_NATURAL_PLAN_ORIGIN_INVALID")
    event = PlanLedger(root, origin=origin).read(day)["events"][ref["event_key"]]
    attempt = event["attempts"][-1]
    scheduled = datetime.fromisoformat(event["spec"]["scheduled_for"]).astimezone(ZONE)
    if (
        scheduled.date().isoformat() != day or scheduled.strftime("%H%M") != record["window"]
        or attempt["attempt_id"] != record["attempt_id"] or attempt["execution_mode"] != "NATURAL"
        or attempt["release_sha256"] != record["release_manifest_sha256"]
        or event["state"] not in {"RUNNING", "DONE", "PARTIAL", "FAILED"}
        or attempt["status"] != event["state"]
    ):
        raise ValueError("PREOPEN_GATE_NATURAL_ATTEMPT_CHANGED")
    if running and event["state"] != "RUNNING":
        raise ValueError("PREOPEN_GATE_NATURAL_ATTEMPT_NOT_ACTIVE")
    lease_end = datetime.fromisoformat(attempt["lease_expires_at"])
    if event["state"] == "RUNNING" and not datetime.fromisoformat(attempt["started_at"]) <= _now() < lease_end:
        raise ValueError("PREOPEN_GATE_NATURAL_ATTEMPT_NOT_ACTIVE")
    return min(lease_end, datetime.fromisoformat(event["spec"]["claim_before"])), attempt


def _matches_release(record: dict, release_seal: str | None, commit: str | None) -> bool:
    return ((release_seal is None or release_seal == record.get("release_manifest_sha256"))
            and (commit is None or commit == record.get("commit")))


def read_gate(logs: Path, day: str, *, release_seal: str | None = None, commit: str | None = None,
              origin: str | None = None, window: str = _DEFAULT_WINDOW, attempt_id: str | None = None) -> dict:
    day = trade_date(day)
    chosen = NATURAL_OBSERVER if origin is None else origin
    empty = {"schema": SCHEMA, "observation_date": day, "origin": chosen, "window": window,
             "status": "NOT_RUN", "RESEARCH_ONLY": True, **SAFE}
    try:
        record = _latest(_scope(logs, day, window, chosen))
        if record is None and origin is None and window == _DEFAULT_WINDOW and attempt_id is None:
            controlled = [item for item in (_latest(_scope(logs, day, window, name)) for name in _CONTROLLED)
                          if item is not None]
            historical = max(controlled, key=lambda item: item["started_at"], default=None)
            if historical is None:
                try:
                    historical = _read_json(logs / "preopen_board_gate" / f"{day}.json")
                except FileNotFoundError:
                    pass
            if historical is not None:
                if not _matches_release(historical, release_seal, commit):
                    return {**empty, "reason": "PREOPEN_GATE_RECEIPT_RELEASE_CHANGED"}
                # Only an explicitly unbound historical read can display controlled evidence.
                if release_seal is not None or commit is not None or historical.get("origin") not in _CONTROLLED:
                    return {**empty, "reason": "PREOPEN_GATE_NATURAL_RECEIPT_UNAVAILABLE"}
                record = historical
                chosen = record["origin"]
        if record is None:
            return empty
        if not _matches_release(record, release_seal, commit):
            return {**empty, "reason": "PREOPEN_GATE_RECEIPT_RELEASE_CHANGED"}
        if attempt_id is not None and record.get("attempt_id") != attempt_id:
            return {**empty, "reason": "PREOPEN_GATE_RECEIPT_ATTEMPT_CHANGED"}
        if (record.get("observation_date") != day or record.get("origin") != chosen
                or record.get("status") not in STATUSES or any(record.get(key) is not value for key, value in SAFE.items())):
            raise ValueError("PREOPEN_GATE_RECEIPT_INVALID")
        if record.get("schema") == _LEGACY_SCHEMA and chosen in _CONTROLLED and origin is None:
            return record
        if (record.get("schema") != SCHEMA or record.get("window") != window
                or record.get("RESEARCH_ONLY") is not True
                or not _ATTEMPT_ID.fullmatch(record.get("attempt_id", ""))
                or not _SEAL.fullmatch(record.get("release_manifest_sha256", ""))):
            raise ValueError("PREOPEN_GATE_RECEIPT_SCOPE_INVALID")
        _gate_result(record, day)
        if chosen == NATURAL_OBSERVER:
            try:
                _, attempt = _bound_plan(logs, record["plan_ref"], record, running=False)
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                return {**empty, "reason": "PREOPEN_GATE_NATURAL_ATTEMPT_CHANGED"}
            if record["status"] in {"PASS", "PASS_WITH_STAGE7_GAP"}:
                if attempt["status"] == "RUNNING":
                    return {**empty, "status": "BLOCKED", "attempt_id": record["attempt_id"],
                            "reason": "PREOPEN_GATE_PLAN_COMMIT_PENDING"}
                expected = "DONE" if record["status"] == "PASS" else "PARTIAL"
                if (attempt["status"] != expected or _result_ref(logs, record) not in attempt["refs"]
                        or _receipt_bytes(_attempt_path(logs, record)) != json_bytes(record)):
                    return {**empty, "reason": "PREOPEN_GATE_PLAN_RECEIPT_UNCOMMITTED"}
        return record
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {**empty, "reason": "PREOPEN_GATE_RECEIPT_INVALID"}


def _sandbox_profile(protected_roots: tuple[str, ...]) -> str:
    restrictions = "(deny file-read* file-write* " + " ".join(
        f"(subpath {json.dumps(str(Path(path)), ensure_ascii=False)})" for path in protected_roots
    ) + ")" if protected_roots else ""
    return _SANDBOX + restrictions


def _browser_environment(scratch: str) -> dict[str, str]:
    return {"HOME": scratch, "TMPDIR": scratch, "PATH": "/usr/bin:/bin"}


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired("preopen-gate-broker", 0)
    return remaining


def _read_http(method: str, target: str, deadline: float, *, port: int = 18874) -> tuple[int, dict, bytes]:
    # Only the broker supplies this destination. Never use proxy settings,
    # browser headers, URL authority, or redirect handling.
    connection = HTTPConnection("127.0.0.1", port, timeout=min(2.0, _remaining(deadline)))
    try:
        connection.request(method, target, headers={"Accept-Encoding": "identity", "Connection": "close"})
        sock = connection.sock
        response = connection.getresponse()
        with response:
            if 300 <= response.status < 400:
                return response.status, {}, b""
            headers = {key.lower(): value for key, value in response.getheaders()
                       if key.lower() in {"content-type", "content-security-policy", "x-content-type-options"}}
            data = bytearray()
            while True:
                if sock is not None:
                    sock.settimeout(min(2.0, _remaining(deadline)))
                chunk = response.read1(min(65536, _BODY_LIMIT + 1 - len(data)))
                if not chunk:
                    return response.status, headers, bytes(data)
                data.extend(chunk)
                if len(data) > _BODY_LIMIT:
                    raise ValueError("PREOPEN_GATE_BROKER_BODY_LIMIT")
    finally:
        connection.close()


class _GateReadBroker:
    """Authorize immutable same-session reads before any connection."""

    def __init__(self, day: str, transfer: Callable = _read_http):
        self.day = trade_date(day)
        self.source: str | None = None
        self.pin: str | None = None
        self.transfer = transfer
        self.history: tuple[int, dict, bytes] | None = None
        self.forwarded = self.refused = self.received = self.size = 0
        self.responses = self.redirects = 0

    def _address(self, url: str) -> tuple[str, dict]:
        if (not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 for c in url)):
            raise ValueError
        value = urlsplit(url)
        if (value.scheme, value.netloc) != ("http", "127.0.0.1:18874") or value.fragment:
            raise ValueError
        pairs = parse_qsl(value.query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
        query = dict(pairs)
        if len(query) != len(pairs):
            raise ValueError
        return value.path, query

    @staticmethod
    def _query_keys(query: dict, keys: set[str]) -> None:
        if query.keys() - keys:
            raise ValueError

    def _pinned(self, query: dict, key: str) -> None:
        if not self.pin or query.get(key, self.pin) != self.pin:
            raise ValueError
        query[key] = self.pin

    def _target(self, path: str, query: dict) -> str:
        compact = self.day.replace("-", "")
        if path in {_HISTORY, "/api/v1/runs/date-list"}:
            self._query_keys(query, set())
        elif path == "/":
            self._query_keys(query, {"stage", "date"})
            if query.get("date") != compact or query.get("stage") not in _STAGE_IDS:
                raise ValueError
        elif path == "/research-panel/workbench.html":
            self._query_keys(query, {"source_date", "observation_date", "symbol"})
            if (not self.source or query.get("source_date") != self.source
                    or query.get("observation_date") != self.day
                    or not re.fullmatch(_SYMBOL, query.get("symbol", ""))):
                raise ValueError
        elif _STATIC.fullmatch(path):
            self._query_keys(query, set())
        elif path == _D1_PATH:
            self._query_keys(query, {"date", "limit", "offset", "page", "publication_id"})
            if query.get("date") != compact:
                raise ValueError
            for key, low, high in (("limit", 1, 200), ("offset", 0, 10000), ("page", 1, 100)):
                if key in query and (not re.fullmatch("[0-9]{1,5}", query[key]) or not low <= int(query[key]) <= high):
                    raise ValueError
            self._pinned(query, "publication_id")
        elif path == _PANEL + "/perfect-pattern":
            self._query_keys(query, {"close_date", "observation_date", "revision"})
            if (not self.source or query.get("close_date") != self.source
                    or query.get("observation_date", self.day) != self.day):
                raise ValueError
            query["observation_date"] = self.day
            self._pinned(query, "revision")
        elif match := _DAY_READ.fullmatch(path):
            if match["date"] != self.source:
                raise ValueError
            part = match["part"] or ""
            keys = {"revision"}
            if part == "/observations":
                keys.add("observation_date")
                if query.get("observation_date", self.day) != self.day:
                    raise ValueError
                query["observation_date"] = self.day
            if part.startswith("/perfect-pattern/original/"):
                keys.add("sha256")
                if not _SEAL.fullmatch(query.get("sha256", "")):
                    raise ValueError
            self._query_keys(query, keys)
            self._pinned(query, "revision")
        else:
            raise ValueError
        return path + ("?" + urlencode(query) if query else "")

    def _learn_history(self, raw: bytes) -> None:
        try:
            catalog = json.loads(raw)
            pin = catalog["composite_publication_id"]
            rows = [row for row in catalog["days"] if row.get("observation_date") == self.day]
            if (not _SEAL.fullmatch(pin) or len(rows) != 1 or rows[0]["revision"] != pin
                    or not _SEAL.fullmatch(rows[0]["generation"])):
                return
            source = rows[0]["source_date"]
            if trade_date(source) == source and source < self.day:
                self.source, self.pin = source, pin
        except (ValueError, TypeError, KeyError, AttributeError):
            return

    def reply(self, message: dict, deadline: float) -> dict:
        self.received += 1
        if self.received > _BROKER_REQUESTS:
            raise ValueError("PREOPEN_GATE_BROKER_REQUEST_LIMIT")
        method = message.get("method")
        if method not in ("GET", "HEAD"):
            self.refused += 1
            return {"ok": False, "reason": "METHOD_DENIED"}
        try:
            path, query = self._address(message.get("url"))
            target = self._target(path, query)
        except (ValueError, TypeError):
            self.refused += 1
            return {"ok": False, "reason": "SCOPE_DENIED"}
        if path == _HISTORY and method == "GET" and self.history is not None:
            status, headers, body = self.history
        else:
            self.forwarded += 1
            try:
                status, headers, body = self.transfer(method, target, deadline)
            except (OSError, HTTPException):
                return {"ok": False, "reason": "UPSTREAM_UNAVAILABLE"}
            self.responses += 1
            if 300 <= status < 400:
                self.redirects += 1
                return {"ok": False, "reason": "REDIRECT_DENIED"}
            if path == _HISTORY and method == "GET" and status == 200:
                self.history = status, headers, body
                self._learn_history(body)
        self.size += len(body)
        if len(body) > _BODY_LIMIT or self.size > _BROKER_TOTAL:
            raise ValueError("PREOPEN_GATE_BROKER_RESPONSE_LIMIT")
        return {"ok": True, "status": status, "headers": headers, "body_base64": b64encode(body).decode("ascii")}


def _broker_exchange(child, broker: _GateReadBroker, deadline: float) -> dict:
    # Read a bounded request frame and write one bounded response before
    # accepting another. A stalled child cannot hold the workflow writer lock.
    def wait(stream, readiness):
        with DefaultSelector() as ready:
            ready.register(stream, readiness)
            if not ready.select(_remaining(deadline)):
                raise subprocess.TimeoutExpired("preopen-gate-broker", 0)

    os.set_blocking(child.stdin.fileno(), False)
    pending = b""
    while True:
        while b"\n" not in pending:
            wait(child.stdout, EVENT_READ)
            chunk = os.read(child.stdout.fileno(), 4096)
            if not chunk:
                raise ValueError("PREOPEN_GATE_BROKER_EOF")
            pending += chunk
            if len(pending) > _LIMIT + 4096:
                raise ValueError("PREOPEN_GATE_BROKER_FRAME_LIMIT")
        line, pending = pending.split(b"\n", 1)
        if len(line) > _LIMIT:
            raise ValueError("PREOPEN_GATE_BROKER_FRAME_LIMIT")
        frame = json.loads(line)
        if frame.get("type") == "result":
            return frame["result"]
        if frame.get("type") != "request":
            raise ValueError("PREOPEN_GATE_BROKER_PROTOCOL_INVALID")
        reply = memoryview(json_bytes(broker.reply(frame, deadline)))
        while reply:
            wait(child.stdin, EVENT_WRITE)
            try:
                reply = reply[os.write(child.stdin.fileno(), reply):]
            except BlockingIOError:
                continue


def _chrome(day: str, config: dict, protected_roots: tuple[str, ...], *, timeout: float = _CHROME_TIMEOUT) -> dict:
    deadline = monotonic() + timeout
    node, playwright = (Path(config[key]) for key in ("node", "playwright"))
    if not all(path.is_absolute() and path.resolve() == path and path.is_file() for path in (node, playwright)):
        raise ValueError("INVALID_BROWSER_TOOL_PATH")
    profile = _sandbox_profile(protected_roots)
    script = Path(__file__).with_name("preopen_board_gate.cjs")
    broker = _GateReadBroker(day)
    with TemporaryDirectory(prefix="v4-preopen-chrome-") as scratch:
        child = subprocess.Popen(
            ("/usr/bin/sandbox-exec", "-p", profile, str(node), str(script), day, str(playwright)),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
            env=_browser_environment(scratch),
        )
        try:
            result = _broker_exchange(child, broker, deadline)
            child.wait(timeout=_remaining(deadline))
            if child.returncode:
                raise ValueError("INVALID_BROWSER_GATE_OUTPUT")
        finally:
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait(timeout=2)
            child.stdin.close()
            child.stdout.close()
    result["browser_broker"] = {
        "observation_scope": "BROWSER_PIPE_TO_ISOLATED_18874", "child_policy_configured": "DENY_ALL_TCP",
        "parent_http_attempts": broker.forwarded, "upstream_http_responses": broker.responses,
        "requests_refused_before_connect": broker.refused, "redirects_refused": broker.redirects,
        "response_bytes": broker.size, "composite_publication_id": broker.pin,
    }
    return result


def _gate_result(result: dict, day: str) -> None:
    if not isinstance(result, dict) or result.get("observation_date") != day or result.get("status") not in STATUSES:
        raise ValueError("INVALID_BROWSER_GATE_RESULT")
    status = result["status"]
    if status != "BLOCKED":
        checks = result.get("checks")
        stage_status = "GAP_ONLY" if status == "PASS_WITH_STAGE7_GAP" else "PASS"
        expected = {"d35c": "PASS", "perfect_group": "PASS", "stage7": stage_status}
        if not isinstance(checks, dict) or checks.keys() != expected.keys() or any(
            not isinstance(checks[key], dict) or checks[key].get("status") != value
            for key, value in expected.items()
        ):
            raise ValueError("INVALID_BROWSER_GATE_RESULT")


def run_gate(logs: Path, day: str, config: dict, *, release_seal: str, commit: str,
             protected_roots=(), execute=_chrome, origin="CONTROLLED_LEGACY",
             window: str | None = None, attempt_id: str | None = None,
             plan: PlanLedger | None = None, event_key: str | None = None) -> dict:
    day = trade_date(day)
    if origin == NATURAL_OBSERVER and (window is None or attempt_id is None or plan is None or not event_key):
        raise ValueError("PREOPEN_GATE_NATURAL_PLAN_REQUIRED")
    window = _DEFAULT_WINDOW if window is None else window
    attempt_id = uuid4().hex if attempt_id is None else attempt_id
    if (not isinstance(attempt_id, str) or not _ATTEMPT_ID.fullmatch(attempt_id)
            or not isinstance(release_seal, str) or not _SEAL.fullmatch(release_seal)
            or not isinstance(commit, str) or not 0 < len(commit) <= 128):
        raise ValueError("PREOPEN_GATE_ATTEMPT_SCOPE_INVALID")
    scope = _scope(logs, day, window, origin)
    fields = {
        "schema": SCHEMA, "observation_date": day, "origin": origin, "window": window, "attempt_id": attempt_id,
        "started_at": _now().isoformat(), "commit": commit, "release_manifest_sha256": release_seal,
        "RESEARCH_ONLY": True, **SAFE,
    }
    if origin == NATURAL_OBSERVER:
        ref = {"path": str(plan.root.relative_to(logs)), "event_key": event_key, "origin": plan.origin}
        _bound_plan(logs, ref, fields, running=True)
        fields["plan_ref"] = ref

    target = scope / "attempts" / f"{attempt_id}.json"
    current = scope / "current.json"
    pending = {**fields, "status": "BLOCKED", "reason": "PREOPEN_GATE_ATTEMPT_NOT_COMPLETED", "verified_at": None}
    with _claim_lock(scope):
        if target.resolve() != target or current.resolve() != current:
            raise ValueError("PREOPEN_GATE_RECEIPT_PATH_UNBOUND")
        if target.exists():
            raise ValueError("PREOPEN_GATE_ATTEMPT_ALREADY_RECORDED")
        publish_json(target, pending)
        publish_json(current, pending)

    try:
        result = execute(day, config, tuple(protected_roots))
        _gate_result(result, day)
        if origin == NATURAL_OBSERVER:
            _bound_plan(logs, fields["plan_ref"], fields, running=True)
        record = {**result, **fields, "verified_at": _now().isoformat()}
        if len(json_bytes(record)) > _LIMIT:
            raise ValueError("INVALID_BROWSER_GATE_OUTPUT")
    except Exception as error:
        reason = str(error) if isinstance(error, _GateBlocked) else f"PREOPEN_GATE_{type(error).__name__.upper()}"
        record = {**fields, "status": "BLOCKED", "reason": reason, "verified_at": _now().isoformat()}

    with _claim_lock(scope):
        if target.resolve() != target:
            raise ValueError("PREOPEN_GATE_RECEIPT_PATH_UNBOUND")
        publish_json(target, record)
        active = _latest(scope)
        if active is not None and active.get("attempt_id") == attempt_id:
            publish_json(current, record)
    return record


class _GateBlocked(RuntimeError):
    """A known browser admission gap after reserving the real attempt."""


def _attempt_path(logs: Path, receipt: dict) -> Path:
    scope = _scope(logs, receipt["observation_date"], receipt["window"], receipt["origin"])
    return scope / "attempts" / f"{receipt['attempt_id']}.json"


def _result_ref(logs: Path, receipt: dict) -> str:
    path = _attempt_path(logs, receipt).relative_to(logs).as_posix()
    return f"preopen_gate:{sha256(json_bytes(receipt)).hexdigest()}:{path}"


def make_preopen_gate_owner(
    logs: Path, *, plan: PlanLedger, config: dict | None, release_seal: str, commit: str,
    protected_roots: tuple[str, ...], execute: Callable[..., dict] = _chrome,
) -> Callable[[TaskContext], TaskResult]:
    """Bind the sealed 07:00 gate to the scheduler's already-claimed primary attempt."""
    roots = tuple(protected_roots) if isinstance(protected_roots, (tuple, list)) else ()
    browser_config = dict(config) if isinstance(config, dict) else None

    def reject(context: TaskContext, reason: str) -> TaskResult:
        # Failed proofs are diagnostics. They cannot supersede any verified natural attempt.
        try:
            receipt = run_gate(
                logs, context.execution_date, {}, release_seal=release_seal, commit=commit,
                origin=_REJECTED_PLAN, window=_DEFAULT_WINDOW, attempt_id=context.attempt_id,
                execute=lambda day, *_: {"observation_date": day, "status": "BLOCKED", "reason": reason},
            )
        except (OSError, ValueError, TypeError, AttributeError):
            return TaskResult("FAILED", reason=reason)
        return TaskResult("FAILED", (_result_ref(logs, receipt),), reason)

    def run(context: TaskContext) -> TaskResult:
        if (context.task != "preopen_research" or context.event_key != _PREOPEN_EVENT
                or context.execution_mode != "NATURAL" or context.recovery_input is not None
                or context.release_sha256 != release_seal
                or not isinstance(context.attempt_id, str) or not _ATTEMPT_ID.fullmatch(context.attempt_id)):
            return reject(context, "PREOPEN_GATE_PLAN_CONTEXT_UNBOUND")
        try:
            day = trade_date(context.execution_date)
            scheduled = datetime.fromisoformat(f"{day}T07:00:00+08:00")
            if context.execution_date != day or beijing_time(context.scheduled_for) != scheduled:
                return reject(context, "PREOPEN_GATE_SCHEDULED_WINDOW_UNBOUND")
            ref = {"path": str(plan.root.relative_to(logs)), "event_key": context.event_key, "origin": plan.origin}
            identity = {"observation_date": day, "window": _DEFAULT_WINDOW, "attempt_id": context.attempt_id,
                        "release_manifest_sha256": release_seal}
            deadline, _ = _bound_plan(logs, ref, identity, running=True)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return reject(context, "PREOPEN_GATE_NATURAL_PROOF_UNAVAILABLE")

        def admitted_browser(observation_date, installed_config, forbidden_roots):
            now = _now()
            timeout = (deadline - now).total_seconds()
            if now < scheduled or timeout <= 0:
                raise _GateBlocked("PREOPEN_GATE_WINDOW_ELAPSED")
            if (not isinstance(installed_config, dict)
                    or not all(isinstance(installed_config.get(key), str) and installed_config[key].strip()
                               for key in ("node", "playwright"))
                    or not forbidden_roots or not all(
                        isinstance(path, str) and Path(path).is_absolute() and ".." not in Path(path).parts
                        for path in forbidden_roots
                    )):
                raise _GateBlocked("PREOPEN_GATE_BROWSER_POLICY_UNBOUND")
            result = execute(observation_date, installed_config, forbidden_roots, timeout=min(_CHROME_TIMEOUT, timeout))
            if _now() >= deadline:
                raise _GateBlocked("PREOPEN_GATE_WINDOW_ELAPSED")
            return result

        try:
            receipt = run_gate(
                logs, day, browser_config, release_seal=release_seal, commit=commit, protected_roots=roots,
                execute=admitted_browser, origin=NATURAL_OBSERVER, window=_DEFAULT_WINDOW,
                attempt_id=context.attempt_id, plan=plan, event_key=context.event_key,
            )
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return reject(context, "PREOPEN_GATE_ATTEMPT_RECEIPT_UNAVAILABLE")
        refs = (_result_ref(logs, receipt),)
        if receipt["status"] == "PASS":
            return TaskResult("DONE", refs)
        if receipt["status"] == "PASS_WITH_STAGE7_GAP":
            gap = receipt["checks"]["stage7"].get("reason")
            reason = "PREOPEN_GATE_STAGE7_GAP" if not isinstance(gap, str) or not gap else f"PREOPEN_GATE_STAGE7_GAP:{gap}"
            return TaskResult("PARTIAL", refs, reason[:500])
        reason = receipt.get("reason")
        return TaskResult("FAILED", refs, reason[:500] if isinstance(reason, str) and reason else "PREOPEN_GATE_CHROME_BLOCKED")

    return run
