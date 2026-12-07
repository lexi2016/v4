"""Durable plan and attempt state for each Beijing execution date."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic, sleep
from typing import Callable, Iterable
import uuid

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, SHA256
from v4_core.runner.plan import ATTEMPT_LEASE_SECONDS, PlanEvent, SessionScope, beijing_time, post_close_peer
from v4_core.runner.state import WriterBusy, file_identity, json_bytes, publish_json, writer_lease


SCHEMA = "v4.execution_plan.v1"
_TERMINAL = frozenset({"DONE", "PARTIAL", "FAILED"})
_RECOVERABLE = frozenset({"MISSED", "PARTIAL", "FAILED"})
_UNCLAIMED = frozenset({"NOT_DUE", "WAITING_INPUT"})
_AUXILIARY_TTL = timedelta(minutes=10)
_METADATA_LOCK_GRACE_SECONDS = 2
EVENING_RECOVERY_KEY = "fixed:1900:evening"
_EVENING_RECOVERY_REASON = "EVENING_RECOVERY_REUSED_PREPARED_D1"


class PlanConflict(ValueError):
    """An event, attempt, or evidence does not match its durable plan identity."""


class PlanDamaged(PlanConflict):
    """Retain the corrupt bytes and report their identity per execution date."""

    def __init__(self, path: Path, raw: bytes, reason: str):
        super().__init__(reason)
        self.evidence = {"status": "CANNOT_CONFIRM", "reason": reason, "path": str(path),
                         "file_sha256": sha256(raw).hexdigest(), "bytes": len(raw)}


@dataclass(frozen=True)
class ClaimExpectation:
    mode: str
    state: str
    spec_sha256: str
    recovery_sha256: str | None

    @classmethod
    def from_event(cls, event: dict) -> ClaimExpectation:
        recovery = event["pending_recovery"]
        state = event["state"]
        return cls("RECOVERY" if state == "RECOVERY" else "NATURAL", state,
                   sha256(json_bytes(event["spec"])).hexdigest(),
                   sha256(json_bytes(recovery)).hexdigest() if recovery else None)


@dataclass(frozen=True)
class CaptureEvidence:
    source_sha256: str
    observed_at: datetime

    def __post_init__(self):
        if not isinstance(self.source_sha256, str) or not SHA256.fullmatch(self.source_sha256):
            raise PlanConflict("PLAN_CAPTURE_SOURCE_SHA_INVALID")
        beijing_time(self.observed_at)

    def record(self) -> dict:
        return {"source_sha256": self.source_sha256,
                "observed_at": beijing_time(self.observed_at).isoformat()}


@dataclass(frozen=True)
class RecoveryInput:
    """Evidence already verified by the owner for this specific event."""

    execution_date: str
    event_key: str
    source_sha256: str
    available_at: datetime
    staging_pin: str | None = None
    product_publication_id: str | None = None

    def record(self) -> dict:
        if (not SHA256.fullmatch(self.source_sha256)
                or (self.staging_pin is not None and not SHA256.fullmatch(self.staging_pin))
                or (self.product_publication_id is not None and not SHA256.fullmatch(self.product_publication_id))):
            raise PlanConflict("PLAN_RECOVERY_SOURCE_SHA_INVALID")
        record = {"execution_date": trade_date(self.execution_date), "event_key": self.event_key,
                  "source_sha256": self.source_sha256, "available_at": beijing_time(self.available_at).isoformat()}
        if self.staging_pin is not None:
            record["staging_pin"] = self.staging_pin
        if self.product_publication_id is not None:
            record["product_publication_id"] = self.product_publication_id
        return record


def _event_record(event: PlanEvent) -> dict:
    return {**asdict(event), "scheduled_for": beijing_time(event.scheduled_for).isoformat(),
            "claim_before": beijing_time(event.claim_before).isoformat(),
            "capture_from": beijing_time(event.capture_from).isoformat() if event.capture_from else None,
            "capture_through": beijing_time(event.capture_through).isoformat() if event.capture_through else None,
            "session_scopes": [asdict(scope) for scope in event.session_scopes]}


def _change(event: dict, state: str, at: datetime, reason: str) -> None:
    event["state"] = state
    event["history"].append({"state": state, "at": at.isoformat(), "reason": reason})


def _active(event: dict, attempt_id: str, at: datetime) -> dict:
    if event["state"] == "RUNNING":
        attempt = event["attempts"][-1]
        if attempt["attempt_id"] == attempt_id and at < datetime.fromisoformat(attempt["lease_expires_at"]):
            if at < datetime.fromisoformat(attempt["started_at"]):
                raise PlanConflict("PLAN_ATTEMPT_CLOCK_REVERSED")
            return attempt
    raise PlanConflict("PLAN_ATTEMPT_NOT_ACTIVE")


class PlanLedger:
    """Serialize metadata for each day independently using the publication primitives."""

    def __init__(self, root: Path, *, origin: str = "CANDIDATE"):
        self.root = Path(root)
        self.origin = origin

    def _path(self, execution_date: str) -> Path:
        return self.root / trade_date(execution_date) / "plan.json"

    def _read(self, path: Path, *, required: bool = True) -> dict:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            if required:
                raise PlanConflict("PLAN_DATE_NOT_REGISTERED") from None
            return {"schema": SCHEMA, "execution_date": path.parent.name, "events": {},
                    "origin": self.origin, "RESEARCH_ONLY": True, **SAFE}
        try:
            record = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise PlanDamaged(path, raw, "PLAN_RECORD_CORRUPT") from exc
        if (not isinstance(record, dict) or record.get("schema") != SCHEMA
                or record.get("execution_date") != path.parent.name or record.get("origin") != self.origin
                or not isinstance(record.get("events"), dict)
                or record.get("RESEARCH_ONLY") is not True
                or any(record.get(key) is not False for key in SAFE)):
            raise PlanDamaged(path, raw, "PLAN_RECORD_INVALID")
        return record

    def read(self, execution_date: str) -> dict:
        """Read an atomically published date plan without taking a writer lease."""
        return self._read(self._path(execution_date))

    def dates_through(self, execution_date: str) -> tuple[str, ...]:
        until = trade_date(execution_date)
        if not self.root.is_dir():
            return ()
        days = []
        for child in self.root.iterdir():
            try:
                canonical = date.fromisoformat(child.name).isoformat()
            except ValueError:
                continue
            if child.name == canonical <= until and (child / "plan.json").is_file():
                days.append(canonical)
        return tuple(sorted(days))

    @contextmanager
    def _edit(self, execution_date: str, *, register: bool = False):
        path = self._path(execution_date)
        # This lock is local to the execution date, independent from the domain
        # writer lock. No work or source collection runs inside it.
        with ExitStack() as stack:
            deadline = monotonic() + _METADATA_LOCK_GRACE_SECONDS
            while True:
                try:
                    lease = stack.enter_context(writer_lease(path.parent, self.root, f"plan/{path.parent.name}"))
                except WriterBusy:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise
                    sleep(min(0.01, remaining))
                else:
                    break
            expected = file_identity(path)
            plan = self._read(path, required=not register)
            previous = json_bytes(plan)
            yield plan["events"]
            if json_bytes(plan) != previous:
                publish_json(path, plan, lease=lease, expected=expected)

    def register(self, execution_date: str, events: Iterable[PlanEvent], *, at: datetime) -> None:
        """Register an additive, idempotent plan. Existing date plans remain runnable."""
        day, now = trade_date(execution_date), beijing_time(at)
        candidates = tuple(events)
        if not candidates or any(event.execution_date != day for event in candidates):
            raise PlanConflict("PLAN_REGISTRATION_DATE_MISMATCH")
        if len({event.key for event in candidates}) != len(candidates):
            raise PlanConflict("PLAN_EVENT_KEY_DUPLICATE")
        with self._edit(day, register=True) as records:
            for event in candidates:
                spec = _event_record(event)
                if existing := records.get(event.key):
                    if existing["spec"] != spec:
                        raise PlanConflict("PLAN_EVENT_SPEC_CONFLICT")
                    continue
                record = {"spec": spec, "history": [], "attempts": [], "pending_recovery": None}
                state = "DEFERRED_USER" if event.recovery == "DEFERRED_USER" else "NOT_DUE"
                _change(record, state, now, "PLAN_REGISTERED")
                records[event.key] = record

    def claim(self, execution_date: str, event_key: str, *, at: datetime,
              release_sha256: str, inputs_ready: bool = True, lease_seconds: int = ATTEMPT_LEASE_SECONDS,
              input_reason: str = "SOURCE_INPUT_NOT_READY",
              session_scopes: tuple[SessionScope, ...] = (),
              expected: ClaimExpectation | None = None) -> dict | None:
        """Claim an eligible event and return its attempt ID with the pinned release."""
        now = beijing_time(at)
        if not SHA256.fullmatch(release_sha256):
            raise PlanConflict("PLAN_RELEASE_SHA_INVALID")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds <= 0:
            raise PlanConflict("PLAN_ATTEMPT_LEASE_INVALID")
        if not isinstance(input_reason, str) or not input_reason or len(input_reason) > 500:
            raise PlanConflict("PLAN_INPUT_REASON_INVALID")
        scopes = [asdict(scope) for scope in sorted(session_scopes, key=lambda item: item.market)]
        if len({scope["market"] for scope in scopes}) != len(scopes):
            raise PlanConflict("PLAN_MARKET_SCOPE_DUPLICATE")
        with self._edit(execution_date) as records:
            event = records[event_key]
            if expected is not None and expected != ClaimExpectation.from_event(event):
                raise PlanConflict("PLAN_CLAIM_EXPECTATION_CHANGED")
            state, spec = event["state"], event["spec"]
            recovery = event["pending_recovery"]
            peer = records.get(post_close_peer(spec))
            if peer is not None and peer["state"] == "RUNNING":
                return None
            if state in _UNCLAIMED:
                if now < datetime.fromisoformat(spec["scheduled_for"]):
                    return None
                if now >= datetime.fromisoformat(spec["claim_before"]):
                    _change(event, "MISSED", now, "CLAIM_WINDOW_ELAPSED")
                    return None
                if not inputs_ready:
                    if state != "WAITING_INPUT":
                        _change(event, "WAITING_INPUT", now, input_reason)
                    return None
            elif state != "RECOVERY" or not recovery or not inputs_ready:
                return None
            elif now < datetime.fromisoformat(recovery["admitted_at"]):
                return None
            planned_scopes = sorted(spec["session_scopes"], key=lambda item: item["market"])
            if planned_scopes and scopes and scopes != planned_scopes:
                raise PlanConflict("PLAN_ATTEMPT_MARKET_SCOPE_MISMATCH")
            attempt = {
                "attempt_id": uuid.uuid4().hex,
                "execution_mode": "RECOVERY" if state == "RECOVERY" else "NATURAL",
                "release_sha256": release_sha256, "started_at": now.isoformat(),
                "lease_expires_at": (now + timedelta(seconds=lease_seconds)).isoformat(),
                "status": "RUNNING", "recovery_input": recovery, "refs": [],
                "session_scopes": planned_scopes or scopes,
            }
            event["attempts"].append(attempt)
            event["pending_recovery"] = None
            _change(event, "RUNNING", now, attempt["attempt_id"])
            return attempt

    def defer_unstarted(self, execution_date: str, keys: Iterable[str], *, at: datetime) -> tuple[str, ...]:
        """Apply current user suspension without changing older specs or attempts."""
        now = beijing_time(at)
        if execution_date != now.date().isoformat():
            return ()
        changed = []
        with self._edit(execution_date) as records:
            for key in keys:
                event = records.get(key)
                if event and event["state"] in _UNCLAIMED and not event["attempts"]:
                    _change(event, "DEFERRED_USER", now, "DEFERRED_BY_USER")
                    changed.append(key)
        return tuple(changed)

    def complete(self, execution_date: str, event_key: str, attempt_id: str, *,
                 at: datetime, status: str, refs: Iterable[str] = (), reason: str = "",
                 auxiliary_pending: bool = False, capture: CaptureEvidence | None = None) -> dict:
        now, refs = beijing_time(at), tuple(refs)
        if (status not in _TERMINAL or (status == "DONE" and not refs)
                or any(not isinstance(ref, str) or not ref.strip() or len(ref) > 500 for ref in refs)
                or len(set(refs)) != len(refs) or not isinstance(reason, str) or len(reason) > 500):
            raise PlanConflict("PLAN_RESULT_INVALID")
        with self._edit(execution_date) as records:
            event = records[event_key]
            attempt = _active(event, attempt_id, now)
            proof = capture.record() if capture is not None else None
            capture_error = ""
            spec = event["spec"]
            if (status != "FAILED" and attempt["execution_mode"] == "NATURAL"
                    and spec["recovery"] == "IN_WINDOW_ONLY"):
                if proof is None:
                    capture_error = "PLAN_EPHEMERAL_CAPTURE_MISSING"
                elif not (datetime.fromisoformat(spec["capture_from"]) <= beijing_time(capture.observed_at)
                          <= datetime.fromisoformat(spec["capture_through"]) <= now):
                    capture_error = "PLAN_EPHEMERAL_CAPTURE_OUTSIDE_WINDOW"
            if capture_error:
                attempt["rejected_result"] = {"status": status, "refs": list(refs), "capture": proof}
                status, refs, reason = "FAILED", (), capture_error
            elif proof is not None:
                attempt["capture"] = proof
            attempt.update(status=status, completed_at=now.isoformat(), refs=list(refs), reason=reason)
            if auxiliary_pending and status != "FAILED":
                attempt["auxiliary"] = {"status": "PENDING",
                                        "lease_expires_at": (now + _AUXILIARY_TTL).isoformat()}
            _change(event, status, now, reason or attempt_id)
            return attempt

    def complete_auxiliary(self, execution_date: str, event_key: str, attempt_id: str, *,
                           at: datetime, status: str, reason: str = "", refs: Iterable[str] = ()) -> None:
        """Keep an auxiliary outcome independent of an already committed primary."""
        now, refs = beijing_time(at), tuple(refs)
        if (status not in _TERMINAL or not isinstance(reason, str) or len(reason) > 500
                or any(not isinstance(ref, str) or not ref.strip() or len(ref) > 500 for ref in refs)):
            raise PlanConflict("PLAN_AUXILIARY_RESULT_INVALID")
        with self._edit(execution_date) as records:
            attempt = next((item for item in records[event_key]["attempts"]
                            if item["attempt_id"] == attempt_id), None)
            if (not attempt or attempt.get("auxiliary", {}).get("status") != "PENDING"
                    or now < datetime.fromisoformat(attempt["completed_at"])
                    or now >= datetime.fromisoformat(attempt["auxiliary"]["lease_expires_at"])):
                raise PlanConflict("PLAN_AUXILIARY_NOT_PENDING")
            attempt["auxiliary"] = {"status": status, "completed_at": now.isoformat(),
                                    "reason": reason, "refs": list(refs)}

    def heartbeat(self, execution_date: str, event_key: str, attempt_id: str, *,
                  at: datetime, lease_seconds: int = 600) -> None:
        now = beijing_time(at)
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds <= 0:
            raise PlanConflict("PLAN_ATTEMPT_LEASE_INVALID")
        with self._edit(execution_date) as records:
            attempt = _active(records[event_key], attempt_id, now)
            expiry = max(datetime.fromisoformat(attempt["lease_expires_at"]),
                         now + timedelta(seconds=lease_seconds))
            attempt["lease_expires_at"] = expiry.isoformat()

    def reconcile(self, execution_date: str, *, at: datetime) -> dict[str, str]:
        """Expire unclaimed windows and abandoned attempts after sleep/restart."""
        now, changes = beijing_time(at), {}

        def overdue(event):
            if event["state"] in _UNCLAIMED:
                return now >= datetime.fromisoformat(event["spec"]["claim_before"])
            return (event["state"] == "RUNNING"
                    and now >= datetime.fromisoformat(event["attempts"][-1]["lease_expires_at"]))

        def orphaned(attempt):
            aux = attempt.get("auxiliary", {})
            return aux.get("status") == "PENDING" and now >= datetime.fromisoformat(aux["lease_expires_at"])

        if not any(overdue(event) or any(map(orphaned, event["attempts"]))
                   for event in self.read(execution_date)["events"].values()):
            return changes
        with self._edit(execution_date) as records:
            for key, event in records.items():
                if event["state"] in _UNCLAIMED and overdue(event):
                    changes[key] = "MISSED"
                    _change(event, "MISSED", now, "CLAIM_WINDOW_ELAPSED")
                if event["state"] == "RUNNING":
                    attempt = event["attempts"][-1]
                    if overdue(event):
                        changes[key] = "FAILED"
                        attempt.update(status="FAILED", completed_at=now.isoformat(), reason="ATTEMPT_LEASE_EXPIRED")
                        _change(event, "FAILED", now, "ATTEMPT_LEASE_EXPIRED")
                for attempt in event["attempts"]:
                    if orphaned(attempt):
                        attempt["auxiliary"] = {"status": "FAILED", "completed_at": now.isoformat(),
                                                "reason": "AUXILIARY_LEASE_EXPIRED", "refs": []}
                        changes[f"{key}/auxiliary/{attempt['attempt_id']}"] = "FAILED"
        return changes

    def recover(self, execution_date: str, event_key: str, *, at: datetime, evidence: RecoveryInput) -> None:
        """Admit durable verified input for a new, explicitly recovered attempt."""
        day, now, proof = trade_date(execution_date), beijing_time(at), evidence.record()
        if (proof["execution_date"] != day or proof["event_key"] != event_key
                or datetime.fromisoformat(proof["available_at"]) > now):
            raise PlanConflict("PLAN_RECOVERY_INPUT_IDENTITY_MISMATCH")
        with self._edit(day) as records:
            event = records[event_key]
            if event["spec"]["recovery"] != "DURABLE_INPUT" or event["state"] not in _RECOVERABLE:
                raise PlanConflict("PLAN_EVENT_NOT_RECOVERABLE")
            if any((attempt["recovery_input"] or {}).get("source_sha256") == proof["source_sha256"]
                   for attempt in event["attempts"]):
                raise PlanConflict("PLAN_RECOVERY_INPUT_ALREADY_USED")
            event["pending_recovery"] = {**proof, "admitted_at": now.isoformat()}
            _change(event, "RECOVERY", now, "VERIFIED_DURABLE_INPUT_ADMITTED")

    def evening_recovery_origin(self, event: dict, day: str, now: datetime) -> dict:
        spec = event["spec"]
        start = datetime.fromisoformat(spec["scheduled_for"])
        if (self.origin != "NATURAL_ADMITTED_OWNER" or spec["key"] != EVENING_RECOVERY_KEY
                or spec["execution_date"] != day or spec["task"] != "evening" or spec["trigger"] != "fixed"
                or spec["recovery"] != "DURABLE_INPUT" or start.date().isoformat() != day
                or start.strftime("%H%M") != "1900" or now.date().isoformat() != day
                or now < datetime.fromisoformat(spec["claim_before"]) or event["state"] != "FAILED"
                or event["pending_recovery"] is not None or len(event["attempts"]) != 1):
            raise PlanConflict("EVENING_RECOVERY_ORIGINAL_FAILURE_UNBOUND")
        original = event["attempts"][0]
        if (original["execution_mode"] != "NATURAL" or original["status"] != "FAILED"
                or not any(reason.endswith(":NATIVE_D1_EXACT_STAGED_SOURCE_UNAVAILABLE")
                           for reason in (original.get("reason") or "").split("|"))):
            raise PlanConflict("EVENING_RECOVERY_ORIGINAL_FAILURE_UNBOUND")
        return original

    def complete_evening_recovery(self, expected_event: dict, *, evidence: RecoveryInput, release_sha256: str,
                                  session_scopes: tuple[SessionScope, ...], started_at: datetime, at: datetime,
                                  status: str, current_composite: Callable[[], str]) -> dict:
        """Atomically record the verified manual result with no scheduler claim state."""
        proof = evidence.record()
        day = proof["execution_date"]
        start, now = beijing_time(started_at), beijing_time(at)
        available = datetime.fromisoformat(proof["available_at"])
        original = self.evening_recovery_origin(expected_event, day, now)
        scopes = sorted(session_scopes, key=lambda scope: scope.market)
        targets = {scope.observation_date for scope in scopes}
        if (proof["event_key"] != EVENING_RECOVERY_KEY or not evidence.product_publication_id or not evidence.staging_pin
                or not SHA256.fullmatch(release_sha256) or status not in {"DONE", "PARTIAL"}
                or not datetime.fromisoformat(original["completed_at"]) <= available <= start <= now
                or len(targets) != 1 or not scopes or len({scope.market for scope in scopes}) != len(scopes)
                or any(scope.source_session != day or scope.observation_date <= day
                       or scope.market not in {"A", "HK_CONNECT"} for scope in scopes)):
            raise PlanConflict("EVENING_RECOVERY_RESULT_UNBOUND")
        target, = targets
        with self._edit(day) as records:
            event = records[EVENING_RECOVERY_KEY]
            if event != expected_event:
                raise PlanConflict("EVENING_RECOVERY_ORIGINAL_FAILURE_CHANGED")
            composite = current_composite()
            if not SHA256.fullmatch(composite):
                raise PlanConflict("EVENING_RECOVERY_COMPOSITE_UNBOUND")
            attempt = {"attempt_id": uuid.uuid4().hex, "execution_mode": "RECOVERY", "release_sha256": release_sha256,
                       "started_at": start.isoformat(), "completed_at": now.isoformat(), "lease_expires_at": now.isoformat(),
                       "status": status, "recovery_input": {**proof, "admitted_at": now.isoformat()},
                       "refs": [f"native:pool/d1:{target}:{evidence.product_publication_id}",
                                f"native:composite:{composite}"],
                       "session_scopes": [asdict(scope) for scope in scopes], "reason": _EVENING_RECOVERY_REASON}
            event["attempts"].append(attempt)
            _change(event, status, now, _EVENING_RECOVERY_REASON)
            return attempt

    @staticmethod
    def recovery_due(event: dict, now: datetime) -> bool:
        spec = event["spec"]
        return (spec["recovery"] == "DURABLE_INPUT" and event["state"] in _RECOVERABLE
                and now >= datetime.fromisoformat(spec["claim_before"]))

    @staticmethod
    def reconciliation_due(event: dict) -> bool:
        attempt = event["attempts"][-1] if event["attempts"] else {}
        reason = attempt.get("reason", "")
        return (event["state"] == "FAILED" and attempt.get("status") == "FAILED"
                and not attempt.get("refs") and not attempt.get("rejected_result")
                and (reason == "ATTEMPT_LEASE_EXPIRED" or reason.startswith("OWNER_EXCEPTION:")
                     or reason == "NATIVE_PLAN_ATTEMPT_PUBLICATION_UNBOUND"))

    def restore_committed(self, day, key, attempt_id, *, at, status, refs, capture=None) -> None:
        """Repair the original result only after verifying its exact committed identity."""
        now = beijing_time(at)
        refs = tuple(refs)
        if (status not in {"DONE", "PARTIAL"} or not refs or len(set(refs)) != len(refs)
                or any(not isinstance(ref, str) or not ref.strip() or len(ref) > 500 for ref in refs)):
            raise PlanConflict("PLAN_RECONCILED_RESULT_INVALID")
        with self._edit(day) as records:
            event = records[key]
            if not self.reconciliation_due(event):
                raise PlanConflict("PLAN_RECONCILIATION_NO_LONGER_DUE")
            original = event["attempts"][-1]
            if original["attempt_id"] != attempt_id or now < datetime.fromisoformat(original["completed_at"]):
                raise PlanConflict("PLAN_RECONCILIATION_ATTEMPT_UNBOUND")
            spec = event["spec"]
            if spec["recovery"] == "IN_WINDOW_ONLY" and (capture is None
                    or not datetime.fromisoformat(spec["capture_from"]) <= beijing_time(capture.observed_at)
                        <= datetime.fromisoformat(spec["capture_through"])):
                raise PlanConflict("PLAN_RECONCILIATION_EPHEMERAL_CAPTURE_INVALID")
            original["reconciliation"] = {"reconciled_at": now.isoformat(), "prior_status": original["status"],
                                          "prior_reason": original["reason"], "prior_completed_at": original["completed_at"]}
            original.update(status=status, refs=list(refs), reason="VERIFIED_COMMITTED_PRIMARY_RESTORED")
            if capture is not None:
                original["capture"] = capture.record()
            _change(event, status, now, original["reason"])
