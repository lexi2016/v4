"""Execute due date-ledger events through explicitly bound owner adapters."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Callable, Mapping

from v4_core.runner.plan import (
    OVERNIGHT_PREREQUISITES, USER_DEFERRED_KEYS, PlanEvent, SessionScope, beijing_time, plan_for_date,
)
from v4_core.runner.plan_dynamic_events import CalendarPlanEvents, SourceEvents
from v4_core.runner.plan_ledger import CaptureEvidence, ClaimExpectation, PlanConflict, PlanDamaged, PlanLedger, RecoveryInput
from v4_core.runner.state import WriterBusy


@dataclass(frozen=True)
class SourceDecision:
    status: str
    reason: str
    session_scopes: tuple[SessionScope, ...] = ()

    def __post_init__(self):
        if (self.status not in {"READY", "WAITING_INPUT", "BLOCKED"}
                or not isinstance(self.reason, str) or not self.reason or len(self.reason) > 500
                or any(not isinstance(scope, SessionScope) for scope in self.session_scopes)
                or len({scope.market for scope in self.session_scopes}) != len(self.session_scopes)):
            raise ValueError("PLAN_SOURCE_DECISION_INVALID")


@dataclass(frozen=True)
class TaskResult:
    status: str
    refs: tuple[str, ...] = ()
    reason: str = ""
    capture: CaptureEvidence | None = None

    def __post_init__(self):
        if (self.status not in {"DONE", "PARTIAL", "FAILED"} or (self.status == "DONE" and not self.refs)
                or any(not isinstance(ref, str) or not ref.strip() or len(ref) > 500 for ref in self.refs)
                or len(set(self.refs)) != len(self.refs)
                or not isinstance(self.reason, str) or len(self.reason) > 500
                or (self.capture is not None and not isinstance(self.capture, CaptureEvidence))):
            raise ValueError("PLAN_OWNER_RESULT_INVALID")


@dataclass(frozen=True)
class TaskContext:
    execution_date: str
    event_key: str
    task: str
    scheduled_for: datetime
    capture_from: datetime | None
    capture_through: datetime | None
    attempt_id: str
    execution_mode: str
    release_sha256: str
    session_scopes: tuple[SessionScope, ...]
    recovery_input: dict | None
    heartbeat: Callable[[], None]
    condition_ref: str | None = None


Owner = Callable[[TaskContext], TaskResult]
ScopeResolver = Callable[[dict, datetime, str], SourceDecision]
EventSource = Callable[[str, datetime], SourceEvents]
RecoveryResolver = Callable[[dict, datetime], RecoveryInput | None]
CommittedResolver = Callable[[dict, datetime], TaskResult | None]


class PlanDispatcher:
    def __init__(self, ledger: PlanLedger, *, clock: Callable[[], datetime], release_sha256: str,
                 resolve_source: ScopeResolver, owners: Mapping[str, Owner],
                 auxiliary: Mapping[str, Owner] | None = None, event_source: EventSource | None = None,
                 recovery_resolver: RecoveryResolver | None = None,
                 committed_resolver: CommittedResolver | None = None):
        self.ledger = ledger
        self.clock = clock
        self.release_sha256 = release_sha256
        self.resolve_source = resolve_source
        self.owners = dict(owners)
        self.auxiliary = dict(auxiliary or {})
        self.event_source = event_source
        self.recovery_resolver = recovery_resolver
        self.committed_resolver = committed_resolver

    def _now(self) -> datetime:
        return beijing_time(self.clock())

    def _calendar_declaration_start(self, recorded: tuple[str, ...], now: datetime,
                                    calendar: CalendarPlanEvents) -> datetime | None:
        starts = []
        for day in recorded:
            try:
                events = self.ledger.read(day)["events"]
            except (OSError, PlanConflict):
                continue
            for expected in calendar(day, now).events:
                record = events.get(expected.key, {})
                if not isinstance(record, dict):
                    continue
                spec, history = record.get("spec", {}), record.get("history", ())
                if (not isinstance(spec, dict) or not isinstance(history, list) or not history
                        or not isinstance(history[0], dict) or history[0].get("reason") != "PLAN_REGISTERED"
                        or spec.get("condition_ref") != expected.condition_ref
                        or spec.get("scheduled_for") != expected.scheduled_for.isoformat()
                        or spec.get("trigger") != "us_verified_close"):
                    continue
                try:
                    registered = beijing_time(datetime.fromisoformat(history[0]["at"]))
                except (KeyError, TypeError, ValueError):
                    continue
                starts.append(max(registered, datetime.combine(date.fromisoformat(day), time.min, now.tzinfo)))
        return min(starts, default=None)

    def _ensure_elapsed_dates(self, now: datetime) -> tuple[str, ...]:
        today = now.date()
        today_key = today.isoformat()
        recorded = self.ledger.dates_through(today_key)
        known = set(recorded)
        next_day = date.fromisoformat(recorded[0]) if recorded else today
        days = []
        while next_day <= today:
            days.append(next_day.isoformat())
            next_day += timedelta(days=1)
        calendar, declaration_start = None, None
        if isinstance(self.event_source, CalendarPlanEvents) and any(day not in known for day in days[:-1]):
            # Historic eligibility comes from a persisted declaration of the
            # same calendar pin, not merely today's configured callback. Do
            # not inspect or infer host wakes for any elapsed day.
            calendar = CalendarPlanEvents(self.event_source.calendar)
            declaration_start = self._calendar_declaration_start(recorded, now, calendar)
        for day in days:
            if day not in known:
                declared = plan_for_date(day)
                if (calendar is not None and declaration_start is not None and day != today_key
                        and declaration_start < datetime.combine(date.fromisoformat(day), time.min, now.tzinfo)):
                    declared += tuple(event for event in calendar(day, now).events if event.claim_before <= now)
                self.ledger.register(day, declared, at=now)
        return tuple(days)

    def _add_current_declarations(self, day: str, now: datetime, existing: dict) -> tuple[tuple[str, ...], set[str]]:
        # A release may add an independent current-day event without replacing
        # any existing business identity or replaying completed attempts.
        declared = {event.key: event for event in plan_for_date(day) if event.key not in existing}
        gaps, blocked = [], set()
        if self.event_source is not None:
            try:
                offered = self.event_source(day, now)
                if not isinstance(offered, SourceEvents) or any(
                        not isinstance(event, PlanEvent) or event.execution_date != day or event.trigger == "fixed"
                        for event in offered.events):
                    raise ValueError("PLAN_DYNAMIC_EVENT_SOURCE_INVALID")
            except (OSError, TypeError, ValueError) as exc:
                gaps.append(f"DYNAMIC_EVENT_SOURCE_UNAVAILABLE:{type(exc).__name__}")
            else:
                gaps.extend(offered.cannot_confirm)
                for event in offered.events:
                    if event.key in existing:
                        spec = existing[event.key]["spec"]
                        if (spec.get("condition_ref") != event.condition_ref
                                or spec.get("scheduled_for") != event.scheduled_for.isoformat()):
                            blocked.add(event.key)
                            gaps.append(f"DYNAMIC_EVENT_DECLARATION_CONFLICT:{event.key}")
                    elif event.key in declared:
                        gaps.append(f"DYNAMIC_EVENT_DECLARATION_CONFLICT:{event.key}")
                    else:
                        declared[event.key] = event
        if declared:
            try:
                self.ledger.register(day, declared.values(), at=now)
            except PlanDamaged:
                raise
            except PlanConflict:
                gaps.append("CURRENT_EVENT_DECLARATION_CONFLICT")
        return tuple(sorted(set(gaps))), blocked

    @staticmethod
    def _due(event: dict, now: datetime) -> bool:
        if event["state"] == "RECOVERY":
            return True
        spec = event["spec"]
        return (event["state"] in {"NOT_DUE", "WAITING_INPUT"}
                and datetime.fromisoformat(spec["scheduled_for"]) <= now
                < datetime.fromisoformat(spec["claim_before"]))

    @staticmethod
    def _call(owner: Owner, context: TaskContext) -> TaskResult:
        try:
            result = owner(context)
            if not isinstance(result, TaskResult):
                raise ValueError("PLAN_OWNER_RESULT_REQUIRED")
            return result
        except Exception as exc:
            return TaskResult("FAILED", reason=f"OWNER_EXCEPTION:{type(exc).__name__}")

    def _run(self, day: str, key: str, event: dict, now: datetime) -> dict:
        spec = event["spec"]
        task = spec["task"]
        expected = ClaimExpectation.from_event(event)
        if task not in self.owners:
            prerequisites = OVERNIGHT_PREREQUISITES.get(task)
            if prerequisites and expected.mode == "NATURAL":
                decision = SourceDecision("WAITING_INPUT", "VERIFIED_INPUTS_UNCONFIRMED:"
                                          + ",".join(prerequisites) + "|OWNER_ADAPTER_UNBOUND")
            else:
                decision = SourceDecision("BLOCKED", "OWNER_ADAPTER_UNBOUND")
        else:
            try:
                evidence_scope = deepcopy({**spec, "recovery_input": event["pending_recovery"]})
                decision = self.resolve_source(evidence_scope, now, expected.mode)
                if not isinstance(decision, SourceDecision):
                    raise ValueError("PLAN_SOURCE_DECISION_REQUIRED")
            except Exception as exc:
                decision = SourceDecision("BLOCKED", f"SOURCE_EXCEPTION:{type(exc).__name__}")
        claimed = self.ledger.claim(
            day, key, at=self._now(), release_sha256=self.release_sha256,
            inputs_ready=decision.status != "WAITING_INPUT",
            input_reason=decision.reason[:500], session_scopes=decision.session_scopes,
            expected=expected,
        )
        if not claimed:
            return {"status": self.ledger.read(day)["events"][key]["state"]}
        attempt_id = claimed["attempt_id"]
        context = TaskContext(
            execution_date=day, event_key=key, task=task, scheduled_for=datetime.fromisoformat(spec["scheduled_for"]),
            capture_from=datetime.fromisoformat(spec["capture_from"]) if spec["capture_from"] else None,
            capture_through=datetime.fromisoformat(spec["capture_through"]) if spec["capture_through"] else None,
            attempt_id=attempt_id, execution_mode=claimed["execution_mode"], release_sha256=claimed["release_sha256"],
            session_scopes=tuple(SessionScope(**scope) for scope in claimed["session_scopes"]),
            recovery_input=claimed["recovery_input"],
            heartbeat=lambda: self.ledger.heartbeat(day, key, attempt_id, at=self._now()),
            condition_ref=spec.get("condition_ref"),
        )
        if decision.status == "BLOCKED":
            result = TaskResult("FAILED", reason=f"BLOCKED:{decision.reason[:492]}")
        elif (context.execution_mode == "NATURAL" and spec["recovery"] == "IN_WINDOW_ONLY"
              and self._now() >= datetime.fromisoformat(spec["claim_before"])):
            result = TaskResult("FAILED", reason="BLOCKED:EPHEMERAL_ACQUISITION_WINDOW_ELAPSED")
        else:
            result = self._call(self.owners[task], context)
        auxiliary = self.auxiliary.get(task) if result.status in {"DONE", "PARTIAL"} else None
        saved = self.ledger.complete(day, key, attempt_id, at=self._now(), status=result.status,
                                     refs=result.refs, reason=result.reason, capture=result.capture,
                                     auxiliary_pending=auxiliary is not None)
        auxiliary_status = None
        if auxiliary is not None and saved.get("auxiliary", {}).get("status") == "PENDING":
            follow_up = self._call(auxiliary, context)
            self.ledger.complete_auxiliary(day, key, attempt_id, at=self._now(),
                                           status=follow_up.status, reason=follow_up.reason, refs=follow_up.refs)
            auxiliary_status = follow_up.status
        return {"status": saved["status"], "attempt_id": attempt_id,
                "execution_mode": context.execution_mode, "refs": saved["refs"],
                "reason": saved["reason"], "auxiliary_status": auxiliary_status}

    def _admit_recoveries(self, day, events, now) -> dict[str, str]:
        changes = {}
        if self.recovery_resolver is None:
            return changes
        for key, event in events.items():
            if not self.ledger.recovery_due(event, now):
                continue
            try:
                proof = self.recovery_resolver(deepcopy(event), now)
                if proof is None:
                    continue
                if not isinstance(proof, RecoveryInput):
                    raise PlanConflict("PLAN_AUTOMATIC_RECOVERY_PROOF_INVALID")
                self.ledger.recover(day, key, at=self._now(), evidence=proof)
            except (AttributeError, KeyError, OSError, TypeError, ValueError, WriterBusy):
                continue
            changes[key] = "RECOVERY"
        return changes

    def _restore_committed(self, day, events, now) -> dict[str, str]:
        changes = {}
        if self.committed_resolver is None:
            return changes
        for key, event in events.items():
            if not self.ledger.reconciliation_due(event):
                continue
            try:
                primary = self.committed_resolver(deepcopy(event), now)
                if primary is None:
                    continue
                if not isinstance(primary, TaskResult):
                    raise PlanConflict("PLAN_COMMITTED_RESULT_PROOF_INVALID")
                self.ledger.restore_committed(day, key, event["attempts"][-1]["attempt_id"], at=self._now(),
                    status=primary.status, refs=primary.refs, capture=primary.capture)
            except (AttributeError, KeyError, OSError, TypeError, ValueError, WriterBusy):
                continue
            changes[key] = primary.status
        return changes

    def due(self) -> tuple[dict[str, str], list[tuple[str, str, dict]], dict[str, dict]]:
        """Scan the date ledger without starting any owner work."""
        now = self._now()
        changes, pending, ledger_issues = {}, [], {}
        for day in self._ensure_elapsed_dates(now):
            unavailable = set()
            try:
                deferred = ()
                if day == now.date().isoformat():
                    previous = self.ledger.read(day)["events"]
                    gaps, unavailable = self._add_current_declarations(day, now, previous)
                    pending_deferrals = tuple(key for key in USER_DEFERRED_KEYS
                                              if previous.get(key, {}).get("state") in {"NOT_DUE", "WAITING_INPUT"})
                    if pending_deferrals:
                        deferred = self.ledger.defer_unstarted(day, pending_deferrals, at=now)
                    if gaps:
                        ledger_issues[day] = {"status": "CANNOT_CONFIRM", "reason": "PLAN_DYNAMIC_EVENTS_PARTIAL",
                                              "conditions": list(gaps)}
                reconciled = self.ledger.reconcile(day, at=now)
                reconciled.update(dict.fromkeys(deferred, "DEFERRED_USER"))
                events = self.ledger.read(day)["events"]
                restored = self._restore_committed(day, events, now)
                if restored:
                    reconciled.update(restored)
                    events = self.ledger.read(day)["events"]
                recovered = self._admit_recoveries(day, events, now)
                if recovered:
                    reconciled.update(recovered)
                    events = self.ledger.read(day)["events"]
            except WriterBusy:
                continue
            except PlanDamaged as exc:
                ledger_issues[day] = exc.evidence
                continue
            changes.update({f"{day}/{key}": state for key, state in reconciled.items()})
            for key, event in events.items():
                if key not in unavailable and self._due(event, now):
                    pending.append((day, key, event))
        # A missed durable item can be retried later. Existing natural windows
        # get the first available workers.
        pending.sort(key=lambda job: job[2]["state"] == "RECOVERY")
        return changes, pending, ledger_issues

    def run_due(self, day: str, key: str) -> dict:
        """Recheck deadline in the worker to avoid starting a late queued capture."""
        try:
            current_event = self.ledger.read(day)["events"][key]
            now = self._now()
            if not self._due(current_event, now):
                self.ledger.reconcile(day, at=now)
                return {"status": self.ledger.read(day)["events"][key]["state"]}
            return self._run(day, key, current_event, now)
        except WriterBusy:
            return {"status": "WAITING_LEDGER"}
        except PlanDamaged as exc:
            return exc.evidence
        except PlanConflict as exc:
            return {"status": "CANNOT_CONFIRM", "reason": str(exc)}

    def tick(self) -> dict:
        """Run a controlled foreground tick, normally with synthetic owners."""
        try:
            changed, pending, ledger_issues = self.due()
        except WriterBusy:
            return {"status": "WAITING_LEDGER", "events": {}, "reconciled": {}, "ledger_issues": {}}
        return {"status": "TICK_PARTIAL" if ledger_issues else "TICK_COMPLETE", "events": {
            f"{day}/{key}": self.run_due(day, key) for day, key, _ in pending
        }, "reconciled": changed, "ledger_issues": ledger_issues}


class PlanWorkers:
    """Run bounded independent owner jobs while schedule wakeups keep moving."""

    def __init__(self, dispatch: PlanDispatcher, *, capacity: int):
        self.dispatch = dispatch
        self.capacity = capacity
        self._pool = ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="v4-plan")
        self._running = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._pool.shutdown(wait=True, cancel_futures=True)

    def poll(self) -> dict:
        outcomes = {}
        for key, future in tuple(self._running.items()):
            if future.done():
                try:
                    outcomes[key] = future.result()
                except Exception as exc:
                    outcomes[key] = {"status": "CANNOT_CONFIRM", "reason": f"WORKER_EXCEPTION:{type(exc).__name__}"}
                del self._running[key]
        try:
            changed, pending, ledger_issues = self.dispatch.due()
        except WriterBusy:
            return {"status": "WAITING_LEDGER", "events": outcomes, "reconciled": {}, "ledger_issues": {}}
        for day, key, _ in pending:
            identity = f"{day}/{key}"
            if len(self._running) >= self.capacity:
                break
            if identity not in self._running:
                self._running[identity] = self._pool.submit(self.dispatch.run_due, day, key)
        return {"status": "POLL_PARTIAL" if ledger_issues else "POLL_COMPLETE",
                "events": outcomes, "reconciled": changed, "ledger_issues": ledger_issues,
                "in_flight": sorted(self._running)}
