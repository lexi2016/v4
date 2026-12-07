"""Exact, isolated WorkflowOwner bindings for admitted research and stage inputs."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
from itertools import islice
from math import isfinite
from typing import Callable

from v4_core.config import V4Config
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workbench import CONTEXT_ROLE, CONTEXT_SLOT, HK_DAILY_ROLE, KIND, ROLE as WORKBENCH_ROLE
from v4_core.contracts.workflows import HK_CLOSE_ROLES, HOURLY_RESEARCH_SLOTS, SHA256, aware_timestamp, timestamp
from v4_core.runner.native_capture import (
    bounded_error_reason, collect_native_inputs, collect_window_inputs, d1_preparation_cutoff,
    futu_stage_role, futu_stage_worker_runtime_ready, post_close_review_staged, replay_asof, role_cutoff,
    window_staged_pin,
)
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.native_d1 import PREPARED_MODE, available_adjacent_sessions, build_d1
from v4_core.runner.native_hk_windows import HkCloseWindows
from v4_core.runner.native_market_context import _asia_quote, _us_benchmarks
from v4_core.runner.native_source_capture import (
    ASIA_OPEN_ROLE, US_CLOSE_ROLE, timed_context_ref, timed_us_close_evidence,
)
from v4_core.runner.plan import (
    CLAIM_WINDOW, POST_CLOSE_FALLBACKS, USER_DEFERRED_KEYS, SessionScope, beijing_time, post_close_event,
    post_close_last_claim,
)
from v4_core.runner.plan_dispatch import SourceDecision, TaskContext, TaskResult
from v4_core.runner.plan_dynamic_events import SourceEvents, US_CLOSE_BUFFER
from v4_core.runner.plan_ledger import CaptureEvidence, PlanConflict, PlanLedger, RecoveryInput
from v4_core.runner.plan_post_close import (
    DashboardInputs, OwnerInput, admitted_workbench, before_fallback, d1_has_a_input, exact_product,
)
from v4_core.runner.schedule import MAIN_STAGES
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner


_PRIMARY_KEY = "fixed:1540:a_daily_primary"
_EVENING_KEY = "fixed:1900:evening"
_EVENING_D1_LANES = {"A": "a_share_main_pool", "HK_CONNECT": "hk_connect_pool"}
_MANAGER_WORKBENCH = "manager/workbench-research"
_WORKBENCH_RECOVERY_ROLES = {"a_daily_retry": WORKBENCH_ROLE, "manager_workbench": _MANAGER_WORKBENCH}
_OVERNIGHT_SLOTS = {"overnight_materials": "0100", "overnight_industry_mapping": "0200", "preopen_cross_check": "0630"}
_MEMBERSHIP = "announcements/connect-membership"
_LATE_MEMBERSHIP = "announcements/connect-membership-late"
_DOMAIN_PRODUCTS = {
    ("preopen_market_inputs", "0800"): (HK_DAILY_ROLE, _MEMBERSHIP),
    ("preopen_market_context", "0830"): (CONTEXT_ROLE,),
    ("native_workflow", "1130"): ("review/1130",),
    ("native_workflow", "1630"): ("manager/1630",),
    ("a_daily_primary", "1540"): (WORKBENCH_ROLE, "stocks/exact", "announcements/exact", _LATE_MEMBERSHIP),
    ("a_daily_retry", "1610"): (WORKBENCH_ROLE,),
    ("manager_workbench", "1610"): (_MANAGER_WORKBENCH,),
}
_DERIVED_DOMAINS = frozenset({"review/1130", "manager/1630"})
_HK_PRODUCTS = frozenset({HK_DAILY_ROLE, _MEMBERSHIP, _LATE_MEMBERSHIP, "manager/1630", _MANAGER_WORKBENCH})


class _UsClosePending(LookupError):
    """The exact original owner product is not visible yet."""


def _product_run(attempt: str, role: str) -> str:
    return f"{attempt}-{role.replace('/', '-')}"


class NativePlanOwners:
    """Admit signed owner inputs and request the sealed stage collector in its exact window."""

    def __init__(self, config: V4Config, *, calendar: SessionCalendar, clock: Callable[[], datetime],
                 owner_factory=WorkflowOwner, admit=collect_window_inputs, require_scope=require_capture_config,
                 ledger: PlanLedger | None = None, find_staged=window_staged_pin):
        if not config.native_workflows or config.api_host != "127.0.0.1" or config.api_port != 18874:
            raise ValueError("PLAN_NATIVE_OWNER_REQUIRES_ISOLATED_NATIVE_CONFIG")
        self.config, self.calendar, self.clock = config, calendar, clock
        self.owner_factory, self.admit, self.require_scope = owner_factory, admit, require_scope
        self.ledger, self.find_staged = ledger, find_staged
        self.formal_a_daily = ledger is not None and ledger.origin == "NATURAL_ADMITTED_OWNER"
        self.hk_close = HkCloseWindows(config, calendar, clock, ledger, owner_factory, admit,
                                       require_scope, find_staged)

    @property
    def tasks(self) -> dict:
        return {
            "hourly_research": self.execute,
            "main_preopen": self.execute,
            "main_stage": self.execute,
            "main_stage7": self.execute,
            "opening_visibility": self.verify_opening_visibility,
            "us_close_verification": self.verify_us_close,
            **dict.fromkeys(_OVERNIGHT_SLOTS, self.overnight_checkpoint),
            "evening": self.execute_close_dashboard,
            "review": self.execute_close_dashboard,
            "d1_late_refresh": self.prepare_evening,
            "preopen_materials": self.execute,
            "preopen_asia_context": self.verify_asia_context,
            "formal_preopen_publish": self.preopen_checkpoint,
            "preopen_pool_freeze": self.preopen_checkpoint,
            "preopen_market_inputs": self.execute_domains,
            "preopen_market_context": self.execute_domains,
            "native_workflow": self.execute_domains,
            "a_daily_preflight": self.preflight_a_daily,
            "a_daily_primary": self.execute_domains,
            "a_daily_retry": self.execute_domains,
            "manager_workbench": self.execute_domains,
            "stage7_carry": self.carry_stage7,
            **dict.fromkeys(HK_CLOSE_ROLES, self.hk_close.execute),
            "hk_cache_read": self.execute_close_dashboard,
        }

    @staticmethod
    def role(task: str, start: datetime) -> str | None:
        slot = start.strftime("%H%M")
        if task in HK_CLOSE_ROLES:
            role = HK_CLOSE_ROLES[task]
            return role if role == f"hk/{slot}" else None
        if task == "hourly_research" and slot in HOURLY_RESEARCH_SLOTS:
            return f"research/{slot}"
        if task == "preopen_materials" and slot == "0700":
            return "preopen/0700"
        point = (start.hour, start.minute)
        phase = {(9, 25): "main_preopen", (15, 0): "main_stage7"}.get(point, "main_stage")
        if task == phase and point in MAIN_STAGES:
            return f"stage/{MAIN_STAGES[point].stage_id}"
        if task == "opening_visibility" and slot == "0937":
            return "stage/STAGE_0930_0935"
        return None

    def resolve_source(self, spec: dict, now: datetime, mode: str) -> SourceDecision:
        start = aware_timestamp(spec["scheduled_for"])
        day = spec["execution_date"]
        task = spec["task"]
        if spec.get("key") in USER_DEFERRED_KEYS:
            return SourceDecision("BLOCKED", "DEFERRED_BY_USER")
        if spec.get("trigger") == "post_close":
            if mode != "NATURAL":
                return SourceDecision("BLOCKED", "POST_CLOSE_DEPENDENCY_REQUIRES_NATURAL")
            try:
                inputs = self._require_post_close(task, day, now, spec["condition_ref"])
            except (LookupError, OSError, ValueError, TypeError, KeyError) as exc:
                return SourceDecision("WAITING_INPUT", bounded_error_reason(exc))
            return SourceDecision("READY", "POST_CLOSE_IMMUTABLE_DEPENDENCIES_BOUND", inputs.scopes)
        if task in POST_CLOSE_FALLBACKS and self._early_result(task, day, now):
            return SourceDecision("READY", "POST_CLOSE_DEPENDENCY_PRODUCT_ALREADY_CURRENT")
        if task in HK_CLOSE_ROLES:
            return self.hk_close.resolve_source(task, day, start, now, mode)
        if task == "us_close_verification":
            try:
                scopes = tuple(SessionScope(**scope) for scope in spec["session_scopes"])
                if (len(scopes) != 1 or spec.get("condition_ref") !=
                        f"nyse-calendar:{self.calendar.sha256}:{scopes[0].source_session}"):
                    raise ValueError("NATIVE_US_CLOSE_CALENDAR_DECLARATION_UNBOUND")
                self._us_close_refs(day, spec["key"], start, scopes, now, mode, spec.get("recovery_input"))
            except _UsClosePending as exc:
                return SourceDecision("WAITING_INPUT", str(exc))
            except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
                return SourceDecision("BLOCKED", bounded_error_reason(exc))
            return SourceDecision("READY", "NATIVE_US_CLOSE_EXACT_CONTEXT_BOUND", scopes)
        if task in {"evening", "review", "d1_late_refresh", "stage7_carry"}:
            markets = ("A",) if task == "stage7_carry" else ("A", "HK_CONNECT")
            sessions, gaps = available_adjacent_sessions(self.calendar, day, markets)
            scopes = tuple(SessionScope(market, day, target) for market, target in sessions.items())
            reason = "NATIVE_D1_FUTURE_SESSION_SCOPED" if scopes else "NATIVE_D1_SOURCE_MARKETS_CLOSED"
            return SourceDecision("READY" if scopes else "BLOCKED", "|".join((reason, *gaps)), scopes)
        if task in {"formal_preopen_publish", "preopen_pool_freeze"} or task in _OVERNIGHT_SLOTS:
            if mode != "NATURAL":
                return SourceDecision("BLOCKED", "NATIVE_PREOPEN_RECOVERY_CANNOT_BACKDATE")
            sessions, gaps = available_adjacent_sessions(self.calendar, day, previous=True)
            scopes = tuple(SessionScope(market, source, day) for market, source in sessions.items())
            reason = "NATIVE_PREOPEN_EXACT_SESSION_SCOPED" if scopes else "NATIVE_PREOPEN_MARKETS_CLOSED"
            return SourceDecision("READY" if scopes else "BLOCKED", "|".join((reason, *gaps)), scopes)
        if task == "a_daily_preflight":
            session = self.calendar.session("A", day)
            if mode != "NATURAL" or start.strftime("%H%M") != "1530" or session is None or session.close_at > start:
                return SourceDecision("BLOCKED", "A_DAILY_PREFLIGHT_SESSION_OR_MODE_UNBOUND")
            return SourceDecision("READY", "A_DAILY_PREFLIGHT_POST_CLOSE", (SessionScope("A", day, day),))
        if task == "preopen_asia_context":
            if mode != "NATURAL" or start.strftime("%H%M") != "0800":
                return SourceDecision("BLOCKED", "NATIVE_ASIA_CONTEXT_WINDOW_UNBOUND")
            if not any(self.calendar.session(market, day) for market in ("A", "HK_CONNECT")):
                return SourceDecision("BLOCKED", "NATIVE_PREOPEN_MARKETS_CLOSED")
            try:
                self._asia_context_refs(day, start, now)
            except LookupError:
                return SourceDecision("WAITING_INPUT", "NATIVE_0800_JP_KR_CONTEXT_ORIGINAL_UNAVAILABLE")
            except (OSError, TypeError, ValueError) as exc:
                return SourceDecision("BLOCKED", bounded_error_reason(exc))
            return SourceDecision("READY", "NATIVE_0800_JP_KR_CONTEXT_BOUND")
        if (task, start.strftime("%H%M")) in _DOMAIN_PRODUCTS:
            return self._resolve_domains(task, start, now, mode, spec.get("recovery_input"))
        role = self.role(task, start)
        if role is None:
            return SourceDecision("BLOCKED", "NATIVE_PLAN_ROLE_UNBOUND")
        if role.startswith("stage/") and mode != "NATURAL":
            return SourceDecision("BLOCKED", "NATIVE_PLAN_STAGE_RECOVERY_DENIED")
        try:
            self.require_scope(self.config, day, roles=frozenset({role}))
        except ValueError as exc:
            if not role.startswith("stage/"):
                raise
            reason = bounded_error_reason(exc)
            return SourceDecision("BLOCKED", reason if reason.startswith("CAPTURE_") else "NATIVE_STAGE_SCOPE_INVALID")
        if role == "preopen/0700":
            sessions, gaps = available_adjacent_sessions(self.calendar, day, previous=True)
            scopes = tuple(SessionScope(market, source, day) for market, source in sessions.items())
            if not scopes:
                return SourceDecision("BLOCKED", "|".join(("NATIVE_PREOPEN_MARKETS_CLOSED", *gaps)))
            if not self.find_staged(self.config, start, roles=frozenset({role})):
                return SourceDecision("WAITING_INPUT", "NATIVE_0700_ANNOUNCEMENTS_AND_ARTICLES_UNAVAILABLE", scopes)
            return SourceDecision("READY", "NATIVE_0700_EXACT_MATERIALS_ADMISSION", scopes)
        if role.startswith("research/"):
            return SourceDecision("READY", "NATIVE_EXACT_RESEARCH_ADMISSION")
        markets = ("HK_CONNECT",) if role.endswith("STAGE_1545_1555") else ("A", "HK_CONNECT")
        scopes = tuple(SessionScope(market, day, day) for market in markets if self.calendar.session(market, day))
        if not scopes:
            return SourceDecision("BLOCKED", "NATIVE_PLAN_STAGE_MARKETS_CLOSED")
        return SourceDecision("READY", "NATIVE_EXACT_STAGE_ADMISSION", scopes)

    def resolve_recovery(self, event: dict, now: datetime) -> RecoveryInput | None:
        spec = event["spec"]
        day, key = spec["execution_date"], spec["key"]
        task = spec["task"]
        if key in USER_DEFERRED_KEYS or spec.get("trigger") == "post_close":
            return None
        used = {(attempt.get("recovery_input") or {}).get("source_sha256")
                for attempt in event["attempts"]}
        if self.formal_a_daily and task in _WORKBENCH_RECOVERY_ROLES:
            return self._workbench_recovery_proof(spec, now, used)
        if task == "stage7_carry":
            try:
                stage = self._stage7_primary_pin(day)
                digest = self.owner_factory(self.config).stage7_recovery_sha(day, stage, asof=now,
                                                                            calendar=self.calendar)
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                return None
            return RecoveryInput(day, key, digest, now) if digest not in used else None
        if task == "hourly_research":
            start = timestamp(spec["scheduled_for"], day)
            role = self.role(task, start)
            if role is None:
                return None
            try:
                selected = self.owner_factory(self.config).hourly_recovery_source(
                    day, role.split("/")[1], start=start, asof=now, used=used)
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                return None
            if selected:
                staging_pin, digest = selected
                return RecoveryInput(day, key, digest, now, staging_pin=staging_pin)
        return None

    def _workbench_recovery_proof(self, spec, now, used):
        task, day, key = spec["task"], spec["execution_date"], spec["key"]
        role = _WORKBENCH_RECOVERY_ROLES[task]
        start = timestamp(spec["scheduled_for"], day)
        roles, _ = self._domain_scope(task, start)
        if role not in roles or key != f"fixed:1610:{task}" or now.date().isoformat() != day:
            return None
        owner = self.owner_factory(self.config)
        if role == WORKBENCH_ROLE and self._primary_workbench(owner, day, now)[0] != "RETRY_REQUIRED":
            return None
        kind, slot = role.split("/")
        if owner.product_status(owner.publications.read(day, kind, slot)) in {"READY", "READY_EMPTY"}:
            return None
        selected = owner.workbench_recovery_source(start, role, asof=now, calendar=self.calendar, used=frozenset(used))
        if selected is None:
            return None
        digest, pin = selected
        return RecoveryInput(day, key, digest, now, staging_pin=pin)

    def _bound_workbench_recovery(self, owner, task, start, now, recovery):
        day = start.date().isoformat()
        if (not self.formal_a_daily or not isinstance(recovery, dict)
                or recovery.get("execution_date") != day or recovery.get("event_key") != f"fixed:1610:{task}"):
            raise ValueError("WORKBENCH_RECOVERY_PROOF_UNBOUND")
        available = timestamp(recovery["available_at"], day)
        if (now.date().isoformat() != day or not start + CLAIM_WINDOW <= available <= now
                or not isinstance(recovery.get("source_sha256"), str)
                or not SHA256.fullmatch(recovery["source_sha256"])
                or ("staging_pin" in recovery and (not isinstance(recovery["staging_pin"], str)
                                                   or not SHA256.fullmatch(recovery["staging_pin"])))):
            raise ValueError("WORKBENCH_RECOVERY_PROOF_UNBOUND")
        role, pin = _WORKBENCH_RECOVERY_ROLES[task], recovery.get("staging_pin")
        digest = owner.workbench_recovery_digest(start, role, asof=available, calendar=self.calendar, staging_pin=pin)
        if digest != recovery["source_sha256"]:
            raise ValueError("WORKBENCH_RECOVERY_SOURCE_PIN_MISMATCH")
        return digest, pin, False

    def resolve_committed(self, event: dict, now: datetime) -> TaskResult | None:
        """Read exact already-committed primary products after a ledger-side interruption."""
        spec, attempt = event["spec"], event["attempts"][-1]
        if spec["key"] in USER_DEFERRED_KEYS:
            return None
        day, task, run_id = spec["execution_date"], spec["task"], attempt["attempt_id"]
        start, mode = timestamp(spec["scheduled_for"], day), attempt["execution_mode"]
        role = self.role(task, start)
        direct = role is not None
        if task == "opening_visibility":
            return None
        slots = {**_OVERNIGHT_SLOTS, "formal_preopen_publish": "0810", "preopen_pool_freeze": "0850"}
        if task in slots:
            role = f"preopen/{slots[task]}"
        elif task == "review":
            role = "review/close"
        recovery = attempt.get("recovery_input") or {}
        if role:
            product_roles = {role: (role, run_id)}
            if role.startswith("research/") and mode == "RECOVERY" and recovery.get("staging_pin"):
                product_roles[f"{role}-recovery"] = (role, run_id)
        else:
            roles, _ = self._domain_scope(task, start)
            product_roles = {item if item != _LATE_MEMBERSHIP else _MEMBERSHIP: (item, _product_run(run_id, item))
                             for item in roles}
        if not product_roles:
            return None
        owner = self.owner_factory(self.config)
        publications = owner.publications
        head = publications.manifests.active()
        if not head:
            return None
        observed, contacts = {}, set()
        started, lease_end = (aware_timestamp(attempt[key]) for key in ("started_at", "lease_expires_at"))
        for snapshot in islice(publications.manifests.history(head), 256):
            for product, (source_role, expected_run) in product_roles.items():
                identifier = snapshot.references.get(f"{day}/{product}")
                if not identifier or product in observed or (product, identifier) in contacts:
                    continue
                contacts.add((product, identifier))
                kind, slot = product.split("/")
                record = publications.read_pinned(snapshot, day, kind, slot)
                if record["run_id"] != expected_run or record["execution_mode"] != mode:
                    continue
                self.require_scope(self.config, day, roles=frozenset({source_role}))
                actual = aware_timestamp(record["payload"].get("recovery_executed_at") or record["observed_at"])
                if started <= actual < lease_end and actual <= now:
                    observed[product] = (snapshot, record)
            if len(observed) == len(product_roles):
                break
        if not observed:
            return None
        refs, ready, capture = [], True, None
        for product, (snapshot, record) in observed.items():
            if spec["recovery"] == "IN_WINDOW_ONLY":
                binding = owner._manifest(day)[role]
                source, digest = owner._source(day, role, binding, aware_timestamp(record["observed_at"]))
                source_at = timestamp(source.get("source_timestamp"), day)
                if (record["input_sha256"] != digest or not aware_timestamp(spec["capture_from"]) <= source_at
                        <= aware_timestamp(spec["capture_through"]) <= aware_timestamp(record["observed_at"])):
                    return None
                capture = CaptureEvidence(digest, source_at)
            workbench_recovery = mode == "RECOVERY" and task in _WORKBENCH_RECOVERY_ROLES
            if workbench_recovery:
                digest, _, _ = self._bound_workbench_recovery(owner, task, start, now, recovery)
                if digest != record["input_sha256"]:
                    return None
            elif recovery.get("staging_pin"):
                evidence_asof = replay_asof(day, now)
                digest, evidence, _ = owner._hourly_recovery_payload(day, start.strftime("%H%M"),
                    recovery["staging_pin"], evidence_asof, start)
                if digest != record["input_sha256"] or digest != recovery["source_sha256"]:
                    return None
                capture = CaptureEvidence(digest, aware_timestamp(evidence["observed_at"]))
            reference = (product if workbench_recovery or (direct and not recovery.get("staging_pin"))
                         else f"{product}:{day}")
            refs.extend(self._refs({**record, "composite_publication_id": snapshot.publication_id}, reference, mode=mode))
            ready &= owner.product_status(record) in {"READY", "READY_EMPTY"}
        expected_count = len({source for source, _ in product_roles.values()})
        status = "DONE" if ready and len(observed) == expected_count and task != "review" else "PARTIAL"
        return TaskResult(status, tuple(dict.fromkeys(refs)), capture=capture)

    def preflight_a_daily(self, context: TaskContext) -> TaskResult:
        day, start = context.execution_date, context.scheduled_for
        now = beijing_time(self.clock())
        session = self.calendar.session("A", day)
        if (context.execution_mode != "NATURAL" or context.session_scopes != (SessionScope("A", day, day),)
                or start.date().isoformat() != day or start.strftime("%H%M") != "1530" or session is None
                or session.close_at > start or not start <= now < start + CLAIM_WINDOW):
            return TaskResult("FAILED", reason="A_DAILY_PREFLIGHT_EXECUTION_SCOPE_INVALID")
        calendar_ref = f"calendar:A:{day}:{self.calendar.sha256}"
        try:
            digest = self.owner_factory(self.config).a_daily_preflight(
                day, asof=now, calendar=self.calendar, require_managed=self.formal_a_daily,
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return TaskResult("PARTIAL", (calendar_ref,), bounded_error_reason(exc))
        return TaskResult("DONE", (calendar_ref, f"input:{WORKBENCH_ROLE}:{digest}"),
                          "A_DAILY_PREFLIGHT_RUNTIME_INPUT_VERIFIED")

    def _domain_scope(self, task, start):
        day = start.date().isoformat()
        roles = _DOMAIN_PRODUCTS.get((task, start.strftime("%H%M")), ())
        opened = tuple(market for market in ("A", "HK_CONNECT") if self.calendar.session(market, day))
        eligible, used = [], set()
        for role in roles:
            if role in {"review/1130", "announcements/exact"}:
                markets = set(opened)
            elif role == HK_DAILY_ROLE:
                markets = {"HK_CONNECT", "HK"} if "HK_CONNECT" in opened and self.calendar.session("HK", day) else set()
            else:
                market = "HK_CONNECT" if role in _HK_PRODUCTS else "A"
                markets = {market} if market in opened else set()
            if markets:
                eligible.append(role)
                used.update(markets)
        prior = task in {"preopen_market_inputs", "preopen_market_context"}
        scopes = [
            SessionScope(market, self.calendar.previous_session(market, day).date if prior else day, day)
            for market in sorted(used)
        ]
        if CONTEXT_ROLE in eligible:
            session = self.calendar.latest_completed("US", start)
            scopes.append(SessionScope("US", session.date, self.calendar.next_session("US", session.date).date))
        return tuple(eligible), tuple(scopes)

    def _primary_workbench(self, owner, day, asof):
        if self.ledger is None:
            raise ValueError("NATIVE_A_DAILY_PLAN_LEDGER_UNBOUND")
        event = self.ledger.read(day)["events"].get(_PRIMARY_KEY)
        if event is None:
            raise ValueError("NATIVE_A_DAILY_PRIMARY_PLAN_EVENT_UNBOUND")
        if event["state"] == "RUNNING":
            return "RUNNING", ()
        prefix = f"native:{WORKBENCH_ROLE}:"
        for attempt in reversed(event["attempts"]):
            for ref in attempt.get("refs", ()):
                if not ref.startswith(prefix):
                    continue
                pin = ref.removeprefix(prefix)
                if not SHA256.fullmatch(pin):
                    continue
                kind, slot = WORKBENCH_ROLE.split("/")
                record = owner.publications.read(day, kind, slot, publication_id=pin)
                if (record and record["run_id"] == _product_run(attempt["attempt_id"], WORKBENCH_ROLE)
                        and aware_timestamp(record["observed_at"]) <= asof
                        and (not self.formal_a_daily or "authority_panel" in record["payload"])
                        and owner.product_status(record) in {"READY", "READY_EMPTY"}):
                    return "READY", (ref,)
        return "RETRY_REQUIRED", ()

    def _domain_input(self, owner, role, task, start, asof, mode):
        day = start.date().isoformat()
        if role == WORKBENCH_ROLE:
            try:
                digest = owner.a_daily_preflight(day, asof=asof, calendar=self.calendar,
                                                 require_managed=self.formal_a_daily)
            except (OSError, ValueError, TypeError, KeyError):
                digest = None
            if task == "a_daily_primary" and mode == "NATURAL" and digest is None:
                primary = self.find_staged(self.config, start, roles=frozenset({role}), a_daily_primary_asof=asof)
                if primary is not None:
                    return None, primary, False
            if task == "a_daily_retry" and mode == "NATURAL":
                fresh = self.find_staged(self.config, start, roles=frozenset({role}), a_daily_retry_asof=asof,
                                         a_daily_admitted_sha256=digest, a_daily_require_managed=self.formal_a_daily)
                if fresh is not None:
                    return None, fresh, False
            return digest, None, False
        digest = owner.source_digest(day, role, asof=asof)
        if digest is not None:
            return digest, None, False
        # A derived intraday review/manager result may consume an already
        # published stage product, but must prove its exact dependency.
        pin = self.find_staged(self.config, start, roles=frozenset({role}))
        if pin is not None:
            return None, pin, False
        if role in _DERIVED_DOMAINS:
            stage = owner.latest_stage(day, asof=asof, cutoff=role_cutoff(day, role))
            if stage and (mode != "NATURAL" or stage.get("execution_mode") == "NATURAL"):
                markets = stage["payload"]["markets"]
                if any(lane.get("data_origin") == "NATIVE_RAW_RANKED"
                       for market, lane in markets.items() if role == "review/1130" or market == "HK"):
                    return stage["input_sha256"], None, True
        return None, None, False

    def _resolve_domains(self, task, start, now, mode, recovery):
        roles, scopes = self._domain_scope(task, start)
        if not roles:
            return SourceDecision("BLOCKED", "NATIVE_DOMAIN_SESSION_UNAVAILABLE")
        day = start.date().isoformat()
        asof = replay_asof(day, now)
        owner = self.owner_factory(self.config)
        if mode == "RECOVERY" and task in _WORKBENCH_RECOVERY_ROLES:
            try:
                self._bound_workbench_recovery(owner, task, start, now, recovery)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                return SourceDecision("BLOCKED", bounded_error_reason(exc), scopes)
            return SourceDecision("READY", "VERIFIED_WORKBENCH_RECOVERY_SOURCE_BOUND", scopes)
        if task == "a_daily_retry" and WORKBENCH_ROLE in roles:
            try:
                primary, _ = self._primary_workbench(owner, day, asof)
            except (OSError, ValueError, KeyError) as exc:
                return SourceDecision("BLOCKED", bounded_error_reason(exc), scopes)
            if primary == "RUNNING":
                return SourceDecision("WAITING_INPUT", "NATIVE_A_DAILY_PRIMARY_ATTEMPT_RUNNING", scopes)
            if primary == "READY":
                return SourceDecision("READY", "NATIVE_A_DAILY_PRIMARY_VERIFIED_SKIP_RETRY", scopes)
        ready = []
        source_sha = (recovery or {}).get("source_sha256")
        for role in roles:
            try:
                self.require_scope(self.config, day, roles=frozenset({role}))
                digest, pin, _ = self._domain_input(owner, role, task, start, asof, mode)
                if (digest and (mode != "RECOVERY" or digest == source_sha)) or pin:
                    ready.append(role)
            except (OSError, ValueError, TypeError, KeyError):
                continue
        if ready:
            return SourceDecision("READY", "NATIVE_DOMAIN_INPUT_AVAILABLE:" + ",".join(ready), scopes)
        return SourceDecision("WAITING_INPUT", "NATIVE_DOMAIN_EXACT_INPUT_UNAVAILABLE:" + ",".join(roles), scopes)

    def _execute_domain_product(self, owner, role, context, asof):
        day, start, mode = context.execution_date, context.scheduled_for, context.execution_mode
        roles = frozenset({role})
        self.require_scope(self.config, day, roles=roles)
        workbench_recovery = mode == "RECOVERY" and context.task in _WORKBENCH_RECOVERY_ROLES
        recovery_sha = None
        if workbench_recovery:
            recovery_sha, pin, derived = self._bound_workbench_recovery(
                owner, context.task, start, self.clock(), context.recovery_input)
            digest = recovery_sha
        else:
            digest, pin, derived = self._domain_input(owner, role, context.task, start, asof, mode)
        if pin:
            retry = ({"a_daily_retry_calendar": self.calendar} if role == WORKBENCH_ROLE and
                     context.task == "a_daily_retry" and (mode == "NATURAL" or workbench_recovery) else {})
            if retry and self.formal_a_daily:
                retry["a_daily_require_managed"] = True
            if retry and workbench_recovery:
                retry["a_daily_recovery_attempt_id"] = context.attempt_id
            intake = self.admit(self.config, start, asof, staged_pin=pin, requested_roles=roles, **retry)
            receipt = intake.get("sources", {}).get(role) if intake.get("new_capture_verified") is True else None
            if receipt is None:
                raise ValueError(intake.get("reason") or "NATIVE_DOMAIN_STAGED_ADMISSION_UNBOUND")
            digest = receipt.get("sha256")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError("NATIVE_DOMAIN_EXACT_INPUT_UNAVAILABLE")
        if mode == "RECOVERY" and digest != (context.recovery_input or {}).get("source_sha256"):
            raise ValueError("NATIVE_DOMAIN_RECOVERY_SOURCE_PIN_MISMATCH")
        run = _product_run(context.attempt_id, role)
        kwargs = {"calendar": self.calendar} if role in {WORKBENCH_ROLE, HK_DAILY_ROLE, CONTEXT_ROLE} else {}
        if role == WORKBENCH_ROLE:
            kwargs.update(a_daily_primary=context.task == "a_daily_primary",
                          a_daily_require_managed=self.formal_a_daily)
        if workbench_recovery:
            kwargs["expected_source_sha256"] = recovery_sha
        result = owner.run_date(day, asof=asof, mode=mode, scheduled_for=start, run_id=run,
                                roles=roles, derive_missing=derived, **kwargs)
        published_role = _MEMBERSHIP if role == _LATE_MEMBERSHIP else role
        kind, slot = published_role.split("/")
        outputs = [item for item in result.get("publications", ()) if (item["kind"], item["slot"]) == (kind, slot)
                   and item.get("run_id") == run]
        if len(outputs) != 1:
            reason = result.get("cannot_confirm", {}).get(role)
            raise ValueError(reason or "NATIVE_DOMAIN_PRODUCT_ATTEMPT_UNBOUND")
        output = outputs[0]
        record = owner.publications.read(day, kind, slot, publication_id=output["publication_id"])
        linked_stage = record.get("payload", {}).get("stage_publication_id") if record else None
        if role == "manager/1630" and not derived and linked_stage is not None:
            digest = sha256(json_bytes({"source": digest, "stage_publication_id": linked_stage})).hexdigest()
        if (not record or record.get("execution_mode") != mode
                or (not derived and record.get("input_sha256") != digest)):
            raise ValueError("NATIVE_DOMAIN_PRODUCT_SOURCE_UNBOUND")
        dependency = record["payload"].get("source_binding") if derived else None
        if derived and (not isinstance(dependency, dict) or dependency.get("input_sha256") != digest):
            raise ValueError("NATIVE_DOMAIN_PRODUCT_DEPENDENCY_UNBOUND")
        refs = self._refs({**record, "composite_publication_id": result.get("composite_publication_id")},
                          published_role, mode=mode)
        if role == CONTEXT_ROLE:
            payload = record["payload"]
            overseas = ({"^N225", "^KS11", "^KQ11"} <= payload.get("asia", {}).keys()
                        and payload.get("us_benchmarks", {}).get("status") == "DATED_US_BENCHMARKS")
            return refs, "READY" if overseas else "PARTIAL"
        if role == "review/1130" and not self._has_midday_review_evidence(record["payload"]):
            return refs, "PARTIAL"
        return refs, owner.product_status(record)

    @staticmethod
    def _has_midday_review_evidence(payload):
        evidence = payload.get("intraday_research")
        slots = evidence.get("slots") if isinstance(evidence, dict) else None
        return isinstance(slots, list) and any(isinstance(slot, dict) and slot.get("slot") in {"11:30", "1130"}
                   and type(slot.get("sample")) is int and type(slot.get("expected_sample")) is int
                   and 0 < slot["sample"] <= slot["expected_sample"]
                   and type(slot.get("up_rate")) in {float, int} and isfinite(slot["up_rate"])
                   and 0 <= slot["up_rate"] <= 1 for slot in slots)

    def execute_domains(self, context: TaskContext) -> TaskResult:
        day, start = context.execution_date, context.scheduled_for
        roles, scopes = self._domain_scope(context.task, start)
        if (not roles or start.date().isoformat() != day or scopes != context.session_scopes
                or context.execution_mode not in {"NATURAL", "RECOVERY"}):
            return TaskResult("FAILED", reason="NATIVE_DOMAIN_EXECUTION_SCOPE_INVALID")
        owner = self.owner_factory(self.config)
        asof = replay_asof(day, self.clock())
        refs, gaps = [], []
        if context.task == "a_daily_retry" and WORKBENCH_ROLE in roles:
            try:
                primary, previous = self._primary_workbench(owner, day, asof)
            except (OSError, ValueError, KeyError) as exc:
                return TaskResult("FAILED", reason=bounded_error_reason(exc))
            if primary == "RUNNING":
                return TaskResult("FAILED", reason="NATIVE_A_DAILY_PRIMARY_ATTEMPT_RUNNING")
            if primary == "READY":
                refs.extend(previous)
                roles = tuple(role for role in roles if role != WORKBENCH_ROLE)
        for role in roles:
            context.heartbeat()
            try:
                included, status = self._execute_domain_product(owner, role, context, asof)
                refs.extend(included)
                if status not in {"READY", "READY_EMPTY"}:
                    gaps.append(f"{role}:NATIVE_DOMAIN_PRODUCT_PARTIAL")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                gaps.append(f"{role}:{bounded_error_reason(exc)}")
        status = ("PARTIAL" if gaps else "DONE") if refs else "FAILED"
        return TaskResult(status, tuple(dict.fromkeys(refs)), "|".join(gaps)[:500])

    def execute(self, context: TaskContext) -> TaskResult:
        role = self.role(context.task, context.scheduled_for)
        if role is None or context.task == "opening_visibility" or context.execution_mode not in {"NATURAL", "RECOVERY"}:
            return TaskResult("FAILED", reason="NATIVE_PLAN_ROLE_UNBOUND")
        is_stage = role.startswith("stage/")
        if is_stage and context.execution_mode != "NATURAL":
            return TaskResult("FAILED", reason="NATIVE_PLAN_STAGE_RECOVERY_DENIED")
        if is_stage and not context.session_scopes:
            return TaskResult("FAILED", reason="NATIVE_PLAN_STAGE_SESSION_SCOPE_MISSING")

        roles = frozenset({role})
        self.require_scope(self.config, context.execution_date, roles=roles)
        executed = beijing_time(self.clock())
        recovery = context.recovery_input or {}
        if role.startswith("research/") and context.execution_mode == "RECOVERY" and recovery.get("staging_pin"):
            try:
                owner = self.owner_factory(self.config)
                record, composite, evidence = owner.recover_hourly_research(
                    context.execution_date, role.split("/")[1], start=context.scheduled_for, asof=executed,
                    run_id=context.attempt_id, staging_pin=recovery["staging_pin"], source_sha256=recovery["source_sha256"])
                refs = self._refs({**record, "composite_publication_id": composite},
                                  f"research/{record['slot']}:{context.execution_date}", mode="RECOVERY")
                capture = CaptureEvidence(evidence["sha256"], aware_timestamp(evidence["observed_at"]))
                status = "DONE" if owner.product_status(record) in {"READY", "READY_EMPTY"} else "PARTIAL"
                return TaskResult(status, refs, capture=capture)
            except (KeyError, OSError, TypeError, ValueError) as exc:
                return TaskResult("FAILED", reason=bounded_error_reason(exc))
        asof = (replay_asof(context.execution_date, executed) if context.execution_mode == "RECOVERY"
                else timestamp(executed.isoformat(), context.execution_date))
        stage_options = {}
        if (is_stage and context.execution_mode == "NATURAL" and futu_stage_role(context.scheduled_for) == role
                and futu_stage_worker_runtime_ready()):
            markets = set()
            for scope in context.session_scopes:
                if scope.source_session != context.execution_date or scope.observation_date != context.execution_date:
                    continue
                if scope.market not in {"A", "HK_CONNECT"}:
                    continue
                session = self.calendar.session(scope.market, context.execution_date)
                if session and session.open_at <= context.scheduled_for <= session.close_at:
                    markets.add("HK" if scope.market == "HK_CONNECT" else scope.market)
            if markets:
                stage_options = {"futu_stage_clock": self.clock, "futu_stage_markets": frozenset(markets)}
        intake = self.admit(self.config, context.scheduled_for, asof, requested_roles=roles, **stage_options)
        receipt = intake.get("sources", {}).get(role) if intake.get("new_capture_verified") is True else None
        if not receipt:
            return TaskResult("FAILED", reason=intake.get("reason", "NATIVE_PLAN_EXACT_INPUT_MISSING"))
        source_sha = receipt.get("sha256")
        if not isinstance(source_sha, str) or not SHA256.fullmatch(source_sha):
            return TaskResult("FAILED", reason="NATIVE_PLAN_EXACT_INPUT_SHA_INVALID")
        if stage_options and intake.get("exported_at") is not None:
            asof = timestamp(intake["exported_at"], context.execution_date)
        if (context.execution_mode == "RECOVERY"
                and source_sha != (context.recovery_input or {}).get("source_sha256")):
            return TaskResult("FAILED", reason="NATIVE_PLAN_RECOVERY_INPUT_SHA_MISMATCH")
        capture = None
        if is_stage:
            try:
                observed = timestamp(receipt["source_timestamp"], context.execution_date)
                if (context.capture_from is None or context.capture_through is None
                        or not context.capture_from <= observed <= context.capture_through):
                    raise ValueError("NATIVE_PLAN_CAPTURE_OUTSIDE_WINDOW")
            except (KeyError, TypeError, ValueError):
                return TaskResult("FAILED", reason="NATIVE_PLAN_CAPTURE_OUTSIDE_WINDOW")
            capture = CaptureEvidence(source_sha, observed)
        owner = self.owner_factory(self.config)
        outcome = owner.run_date(context.execution_date, asof=asof, mode=context.execution_mode,
                                 run_id=context.attempt_id, scheduled_for=context.scheduled_for,
                                 roles=roles, derive_missing=False, defer_stage7_carry=context.task == "main_stage7",
                                 report_hourly_partial=context.task == "hourly_research")
        kind, slot = role.split("/")
        matching = [item for item in outcome.get("publications", ()) if item.get("kind") == kind
                    and item.get("slot") == slot and item.get("run_id") == context.attempt_id
                    and item.get("input_sha256") == source_sha
                    and isinstance(item.get("publication_id"), str) and SHA256.fullmatch(item["publication_id"])]
        if len(matching) != 1:
            return TaskResult("FAILED", reason="NATIVE_PLAN_ATTEMPT_PUBLICATION_UNBOUND", capture=capture)
        publication_id = matching[0]["publication_id"]
        refs = [f"native:{kind}/{slot}:{publication_id}"]
        composite = outcome.get("composite_publication_id")
        if isinstance(composite, str) and SHA256.fullmatch(composite):
            refs.append(f"native:composite:{composite}")
        else:
            return TaskResult("PARTIAL", tuple(refs), "NATIVE_PLAN_COMPOSITE_PUBLICATION_UNBOUND", capture)
        if is_stage:
            record = owner.publications.read(context.execution_date, kind, slot, publication_id=publication_id)
            markets = record.get("payload", {}).get("markets", {}) if record else {}
            expected = {"HK" if scope.market == "HK_CONNECT" else scope.market for scope in context.session_scopes}
            if not expected <= markets.keys() or any(markets[market].get("data_completeness") not in {"READY", "READY_EMPTY"}
                                                       or markets[market].get("gaps") for market in expected):
                return TaskResult("PARTIAL", tuple(refs), "NATIVE_PLAN_STAGE_SOURCE_PARTIAL", capture)
        status = "DONE" if outcome.get("status") == "READY" else "PARTIAL"
        return TaskResult(status, tuple(refs), capture=capture)

    def verify_opening_visibility(self, context: TaskContext) -> TaskResult:
        role = self.role(context.task, context.scheduled_for)
        if role != "stage/STAGE_0930_0935" or context.execution_mode != "NATURAL":
            return TaskResult("FAILED", reason="NATIVE_PLAN_OPENING_VISIBILITY_SCOPE_MISMATCH")
        self.require_scope(self.config, context.execution_date, roles=frozenset({role}))
        record = self.owner_factory(self.config).publications.read(
            context.execution_date, "stage", "STAGE_0930_0935",
        )
        if not record or record.get("execution_mode") != "NATURAL":
            return TaskResult("FAILED", reason="NATIVE_PLAN_OPENING_STAGE_NOT_VISIBLE")
        observed = timestamp(record.get("observed_at"), context.execution_date)
        if observed < role_cutoff(context.execution_date, role):
            return TaskResult("FAILED", reason="NATIVE_PLAN_OPENING_STAGE_BEFORE_WINDOW_CLOSE")
        if observed > context.scheduled_for:
            return TaskResult("FAILED", reason="NATIVE_PLAN_OPENING_STAGE_VISIBLE_AFTER_DEADLINE")
        return TaskResult("DONE", (f"native:{role}:{record['publication_id']}",))

    def _us_close_refs(self, day, key, scheduled, scopes, now, mode, recovery) -> tuple[str, ...]:
        if (mode not in {"NATURAL", "RECOVERY"} or len(scopes) != 1 or scopes[0].market != "US"
                or scopes[0].source_session != scopes[0].observation_date):
            raise ValueError("NATIVE_US_CLOSE_SCOPE_INVALID")
        session_day = scopes[0].source_session
        session = self.calendar.session("US", session_day)
        if (not session or session.close_at + US_CLOSE_BUFFER != scheduled
                or beijing_time(scheduled).date().isoformat() != day
                or key != f"dynamic:us_close_verification:nyse-{session_day}"):
            raise ValueError("NATIVE_US_CLOSE_SESSION_UNBOUND")
        if mode == "NATURAL":
            timely = timed_context_ref(self.config.base_dir, US_CLOSE_ROLE, scheduled, now, calendar=self.calendar)
            if timely:
                return (timely,)
        self.require_scope(self.config, day, roles=frozenset({CONTEXT_ROLE}))
        owner = self.owner_factory(self.config)
        if mode == "RECOVERY":
            snapshot, record = self._us_recovery_record(owner.publications, day, key, now, recovery)
        else:
            snapshot = owner.publications.manifests.active()
            record = owner.publications.read_pinned(snapshot, day, KIND, CONTEXT_SLOT) if snapshot else None
            if record is None:
                raise _UsClosePending("NATIVE_US_CLOSE_BENCHMARK_ORIGINAL_UNAVAILABLE")
        asof = replay_asof(day, now)
        seen = timestamp(record["observed_at"], day)
        if seen > asof:
            raise _UsClosePending("NATIVE_US_CLOSE_BENCHMARK_NOT_YET_VISIBLE")
        if mode == "NATURAL" and (record["execution_mode"] != "NATURAL"
                                  or seen >= scheduled + CLAIM_WINDOW):
            raise ValueError("NATIVE_US_CLOSE_LATE_CONTEXT_RECOVERY_ONLY")
        input_sha = record["input_sha256"]
        if not isinstance(input_sha, str) or not SHA256.fullmatch(input_sha):
            raise ValueError("NATIVE_US_CLOSE_CONTEXT_ORIGINAL_PIN_UNBOUND")
        if mode == "RECOVERY":
            available = aware_timestamp(recovery["available_at"])
            if seen > available:
                raise ValueError("NATIVE_US_CLOSE_RECOVERY_PRODUCT_AFTER_EVIDENCE_AVAILABILITY")
            asof = min(asof, available)
            candidates = (f"inbox/payloads/{input_sha}.json", f"staged/{input_sha}.json")
            path = next((path for path in candidates if (owner.inputs / day / path).is_file()), None)
            if path is None:
                raise ValueError("NATIVE_US_CLOSE_RECOVERY_CONTEXT_ORIGINAL_NOT_RETAINED")
            binding = {"path": path, "sha256": input_sha}
        else:
            binding = owner._manifest(day).get(CONTEXT_ROLE)
            if binding is None:
                raise ValueError("NATIVE_US_CLOSE_CONTEXT_ORIGINAL_PIN_UNBOUND")
        original, digest = owner._source(day, CONTEXT_ROLE, binding, asof)
        if digest != input_sha:
            raise ValueError("NATIVE_US_CLOSE_CONTEXT_ORIGINAL_PIN_UNBOUND")
        body = record["payload"]
        us = body.get("us_benchmarks") or {}
        dates = body.get("date_context", {}).get("US", {})
        if (body.get("schema") != "v4.native_workbench_market_context.v1" or body.get("observation_date") != day
                or aware_timestamp(us.get("session_close_at")) != session.close_at
                or not session.close_at <= timestamp(us.get("recorded_at"), day) <= seen
                or dates.get("market") != "US" or dates.get("execution_date") != day
                or dates.get("source_session") != session_day or dates.get("calendar_sha256") != self.calendar.sha256
                or aware_timestamp(dates.get("source_close_at")) != session.close_at
                or original.get("date_context", {}).get("US") != dates):
            raise ValueError("NATIVE_US_CLOSE_PROVIDER_OR_DATE_CONTEXT_UNVERIFIED")
        verified = _us_benchmarks(owner.inputs / day / "staged", day, original["us"], seen,
                                  {"path": f"/native_inputs/{day}/staged/{input_sha}.json", "sha256": input_sha},
                                  sealed_calendar=self.calendar)
        if verified != us:
            raise ValueError("NATIVE_US_CLOSE_BENCHMARK_ORIGINAL_UNVERIFIED")
        return self._refs({**record, "composite_publication_id": snapshot.publication_id},
                          f"workbench/{CONTEXT_SLOT}:{day}", mode=record["execution_mode"])

    @staticmethod
    def _us_recovery_record(publications, day, key, now, recovery):
        if (not isinstance(recovery, dict) or recovery.get("execution_date") != day
                or recovery.get("event_key") != key or not isinstance(recovery.get("source_sha256"), str)
                or not SHA256.fullmatch(recovery["source_sha256"])
                or aware_timestamp(recovery.get("available_at")) > now):
            raise ValueError("NATIVE_US_CLOSE_RECOVERY_EVIDENCE_UNBOUND")
        pin = recovery["source_sha256"]
        head = publications.manifests.active()
        scope = f"{day}/{KIND}/{CONTEXT_SLOT}"
        inspected = set()
        matched_snapshot, matched_record = None, None
        for snapshot in publications.manifests.history(head) if head else ():
            digest = snapshot.references.get(scope)
            if matched_record and digest == matched_record["publication_id"]:
                # Unrelated products can advance the head. Cite the earliest commit for this context.
                matched_snapshot = snapshot
            elif digest is not None and digest not in inspected:
                inspected.add(digest)
                record = publications.read_pinned(snapshot, day, KIND, CONTEXT_SLOT)
                if record["input_sha256"] == pin:
                    if matched_record is not None:
                        raise ValueError("NATIVE_US_CLOSE_RECOVERY_COMMITTED_PRODUCT_AMBIGUOUS")
                    matched_snapshot, matched_record = snapshot, record
        if matched_record is None:
            raise ValueError("NATIVE_US_CLOSE_RECOVERY_COMMITTED_PRODUCT_NOT_FOUND")
        return matched_snapshot, matched_record

    def verify_us_close(self, context: TaskContext) -> TaskResult:
        try:
            refs = self._us_close_refs(context.execution_date, context.event_key, context.scheduled_for,
                                       context.session_scopes, self.clock(), context.execution_mode,
                                       context.recovery_input)
        except (AttributeError, LookupError, OSError, TypeError, ValueError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))
        return TaskResult("DONE", refs)

    @staticmethod
    def _refs(result: dict, product: str, *, mode: str) -> tuple[str, ...]:
        body, composite = result.get("publication_id"), result.get("composite_publication_id")
        if (result.get("execution_mode") != mode or not isinstance(body, str) or not SHA256.fullmatch(body)
                or not isinstance(composite, str) or not SHA256.fullmatch(composite)):
            raise ValueError("NATIVE_PLAN_PRODUCT_COMPOSITE_PIN_UNAVAILABLE")
        return f"native:{product}:{body}", f"native:composite:{composite}"

    def _post_close_inputs(self, task, day, now):
        if not self.formal_a_daily or now.date().isoformat() != day:
            return None
        market = "HK_CONNECT" if task == "hk_cache_read" else "A"
        if not before_fallback(self.calendar, market, day, now, POST_CLOSE_FALLBACKS[task]):
            return None
        owner = self.owner_factory(self.config)
        pubs = owner.publications
        snapshot = pubs.manifests.active()
        if snapshot is None:
            return None
        if task == "hk_cache_read":
            target = self.calendar.next_session("HK_CONNECT", day).date
            ingest = exact_product(pubs, snapshot, day, "hk", "1720", now, modes={"NATURAL"}, statuses={"READY"})
            writer = self.hk_close._writer_record(owner, day, target, asof=now)
            if (ingest is None or aware_timestamp(writer["observed_at"]) > now
                    or writer["payload"].get("row_count") != 100):
                return None
            return DashboardInputs((SessionScope("HK_CONNECT", day, target),),
                                   (writer["publication_id"], ingest["publication_id"]))
        if task == "evening":
            hk = exact_product(pubs, snapshot, day, "hk", "1800", now, modes={"NATURAL"}, statuses={"READY"})
            if hk is None or hk["payload"].get("row_count") != 100 or hk["payload"].get("source_date") != day:
                return None
            sessions, _ = available_adjacent_sessions(self.calendar, day, ("A", "HK_CONNECT"))
            if set(sessions) != {"A", "HK_CONNECT"} or hk["payload"].get("target_date") != sessions["HK_CONNECT"]:
                return None
            inputs = []
            for target in sorted(set(sessions.values())):
                staged = owner.staged_d1_source(target, asof=now, calendar=self.calendar)
                if staged:
                    pin, digest = staged
                else:
                    pin, digest = None, owner.source_digest(target, "pool/d1", asof=now)
                if not digest:
                    return None
                inputs.append(OwnerInput(target, digest, pin))
            workbench = admitted_workbench(pubs, snapshot, day, now)
            if workbench is None:
                return None
            scopes = tuple(SessionScope(market, day, target) for market, target in sorted(sessions.items()))
            return DashboardInputs(scopes, (workbench["publication_id"], hk["publication_id"]), tuple(inputs))
        target = self.calendar.next_session("A", day).date
        d1 = exact_product(pubs, snapshot, target, "pool", "d1", now, modes={PREPARED_MODE}, statuses=None)
        if not d1_has_a_input(d1, day, target):
            return None
        close = self.calendar.session("A", day).close_at
        staged = post_close_review_staged(self.config, close, now)
        if staged is None:
            return None
        workbench = admitted_workbench(pubs, snapshot, day, now)
        if workbench is None:
            return None
        pin, digest = staged
        return DashboardInputs((SessionScope("A", day, target),),
                               (workbench["publication_id"], d1["publication_id"]),
                               (OwnerInput(day, digest, pin),))

    def post_close_events(self, day, now):
        if not self.formal_a_daily or day != now.date().isoformat():
            return SourceEvents()
        ledger = self.ledger.read(day)["events"]
        events, issues = [], []
        for task, fallback in POST_CLOSE_FALLBACKS.items():
            if (now >= post_close_last_claim(task, now) or f"dynamic:post_close:{task}" in ledger
                    or ledger.get(f"fixed:{fallback:%H%M}:{task}", {}).get("state") in {"RUNNING", "DONE"}):
                continue
            try:
                inputs = self._post_close_inputs(task, day, now)
            except LookupError:
                continue  # An independently timed original owner has not landed.
            except (OSError, ValueError, TypeError, KeyError) as exc:
                issues.append(f"POST_CLOSE_{task.upper()}:{bounded_error_reason(exc)}")
                continue
            if inputs:
                events.append(post_close_event(task, now, inputs.condition_ref, inputs.scopes))
        return SourceEvents(tuple(events), tuple(issues))

    def _require_post_close(self, task, day, now, condition_ref):
        inputs = self._post_close_inputs(task, day, now)
        if inputs is None or inputs.condition_ref != condition_ref:
            raise ValueError("POST_CLOSE_DEPENDENCIES_CHANGED_OR_UNAVAILABLE")
        return inputs

    def _early_result(self, task, day, now):
        """A fixed fallback may reuse its still-active, successfully committed sibling."""
        if not self.formal_a_daily:
            return None
        try:
            prior = self.ledger.read(day)["events"].get(f"dynamic:post_close:{task}")
            if not prior or prior["state"] != "DONE":
                return None
            attempt = prior["attempts"][-1]
            if attempt["execution_mode"] != "NATURAL" or aware_timestamp(attempt["completed_at"]) > now:
                return None
            owner = self.owner_factory(self.config)
            active = owner.publications.manifests.active()
            if active is None:
                return None
            citations = []
            for ref in attempt["refs"]:
                fields = ref.split(":")
                if fields[0] != "native" or not SHA256.fullmatch(fields[-1]):
                    continue
                role = fields[1]
                if role == "composite":
                    continue
                date = fields[2] if len(fields) == 4 else day
                kind, slot = role.split("/")
                if active.references.get(f"{date}/{role}") != fields[-1] or not owner.publications.read_pinned(
                        active, date, kind, slot):
                    return None
                if role == "pool/d1" and owner.staged_d1_source(date, asof=now, calendar=self.calendar):
                    return None
                if role == "review/close":
                    fresh = post_close_review_staged(self.config, self.calendar.session("A", day).close_at, now)
                    record = owner.publications.read_pinned(active, day, "review", "close")
                    if record is None or (fresh and record["input_sha256"] != fresh[1]):
                        return None
                citations.append(ref)
            if citations:
                return TaskResult("DONE", tuple(dict.fromkeys((*citations, f"native:composite:{active.publication_id}"))),
                                  "POST_CLOSE_DEPENDENCY_PRODUCT_ALREADY_CURRENT")
        except (AttributeError, LookupError, OSError, ValueError, TypeError, KeyError):
            return None
        return None

    def execute_close_dashboard(self, context):
        task, day, now = context.task, context.execution_date, beijing_time(self.clock())
        if context.event_key == _EVENING_KEY and context.execution_mode == "RECOVERY":
            return self._verify_evening_recovery(context, now)
        if context.event_key != f"dynamic:post_close:{task}":
            if outcome := self._early_result(task, day, now):
                return outcome
            return self.hk_close.execute(context) if task == "hk_cache_read" else self.prepare_evening(context)
        try:
            if context.execution_mode != "NATURAL":
                raise ValueError("POST_CLOSE_DEPENDENCY_REQUIRES_NATURAL")
            if not context.scheduled_for <= now < context.scheduled_for + CLAIM_WINDOW:
                raise ValueError("POST_CLOSE_CLAIM_WINDOW_CLOSED")
            inputs = self._require_post_close(task, day, now, context.condition_ref)
            if inputs.scopes != context.session_scopes:
                raise ValueError("POST_CLOSE_SESSION_SCOPE_UNBOUND")
            if task == "hk_cache_read":
                return self.hk_close.execute(context, early_writer=inputs.publications[0])
            owner = self.owner_factory(self.config)
            if task == "review":
                return self._run_post_close_review(owner, context, inputs)
            refs, gaps = [], []
            for source in inputs.sources:
                if source.staging_pin:
                    pin, admitted = self._admit_d1_generation(owner, source.day, now,
                                                              expected=(source.staging_pin, source.sha256))
                    if (pin, admitted) != (source.staging_pin, source.sha256):
                        raise ValueError("POST_CLOSE_D1_STAGED_SOURCE_PIN_CHANGED")
                outcome = owner.prepare_d1(source.day, asof=self.clock(), calendar=self.calendar,
                                           expected_source_sha256=source.sha256)
                refs.extend(self._refs(outcome, f"pool/d1:{source.day}", mode=PREPARED_MODE))
                if outcome["status"] not in {"READY", "READY_EMPTY"}:
                    gaps.append(f"D1/{source.day}:{outcome['status']}")
            return TaskResult("PARTIAL" if gaps else "DONE", tuple(dict.fromkeys(refs)), "|".join(gaps))
        except (LookupError, OSError, ValueError, TypeError, KeyError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))

    def admit_evening_recovery(self, day, publication_id):
        """Record a manual request to verify an existing prepared D-1 product."""
        if not self.formal_a_daily or not SHA256.fullmatch(str(publication_id)):
            raise PlanConflict("EVENING_RECOVERY_LEDGER_OR_PUBLICATION_UNBOUND")
        now = beijing_time(self.clock())
        event = self.ledger.read(day)["events"][_EVENING_KEY]
        spec = event["spec"]
        start = timestamp(spec["scheduled_for"], day)
        if (event["state"] != "FAILED" or len(event["attempts"]) != 1
                or start.strftime("%H%M") != "1900" or now < aware_timestamp(spec["claim_before"])):
            raise PlanConflict("EVENING_RECOVERY_ORIGINAL_FAILURE_UNBOUND")
        original = event["attempts"][0]
        if (original["execution_mode"] != "NATURAL" or original["status"] != "FAILED"
                or not any(reason.endswith(":NATIVE_D1_EXACT_STAGED_SOURCE_UNAVAILABLE")
                           for reason in (original.get("reason") or "").split("|"))):
            raise PlanConflict("EVENING_RECOVERY_ORIGINAL_FAILURE_UNBOUND")
        owner = self.owner_factory(self.config)
        head = owner.publications.manifests.active()
        if head is None or head.publication_id != publication_id:
            raise PlanConflict("EVENING_RECOVERY_COMPOSITE_NOT_CURRENT")
        _, product, source_sha, drop_sha = self._bound_evening_recovery(owner, head, day, start, now)
        available = aware_timestamp(product["observed_at"])
        if available < aware_timestamp(original["completed_at"]):
            raise PlanConflict("EVENING_RECOVERY_INPUT_PRECEDES_ORIGINAL_FAILURE")
        proof = RecoveryInput(day, _EVENING_KEY, source_sha, available, staging_pin=drop_sha,
                              product_publication_id=product["publication_id"])
        self.ledger.recover(day, _EVENING_KEY, at=now, evidence=proof)
        return proof.record()

    def _bound_evening_recovery(self, owner, head, day, start, now):
        sessions, gaps = available_adjacent_sessions(self.calendar, day, tuple(_EVENING_D1_LANES))
        targets = set(sessions.values())
        if head is None or now.date().isoformat() != day or gaps or len(targets) != 1:
            raise ValueError("EVENING_RECOVERY_SESSION_SCOPE_UNBOUND")
        target, = targets
        if now >= d1_preparation_cutoff(target):
            raise ValueError("EVENING_RECOVERY_D1_FROZEN")
        self.require_scope(self.config, target, roles=frozenset({"pool/d1"}))
        product = owner.publications.read_pinned(head, target, "pool", "d1")
        if not product or product["execution_mode"] != PREPARED_MODE:
            raise ValueError("EVENING_RECOVERY_PREPARED_D1_UNAVAILABLE")
        body = product["payload"]
        observed = aware_timestamp(product["observed_at"])
        binding, generation = owner._d1_source_at(target, now)
        source, digest = owner._source(target, "pool/d1", binding, now)
        if (generation is None or source.get("d1_preparation") is not True
                or not start <= observed <= now or body.get("target_date") != target
                or body.get("calendar_sha256") != self.calendar.sha256
                or body.get("owner_source_sha256") != digest
                or body.get("owner_source_generation") != generation["generation"]
                or body.get("owner_drop_sha256") != generation["drop_sha256"]
                or body.get("owner_source_admitted_at") != generation["available_at"]
                or body.get("owner_source_observed_at") != source["observed_at"]):
            raise ValueError("EVENING_RECOVERY_D1_SOURCE_UNBOUND")
        lanes, _ = build_d1(target, source["native_d1_inputs"], aware_timestamp(source["observed_at"]),
                            calendar=self.calendar)
        for market in sessions:
            name = _EVENING_D1_LANES[market]
            lane = lanes.get(name)
            if (lane is None or lane["status"] not in {"READY", "READY_EMPTY"}
                    or lane["source_binding"]["signal_date"] != day or lane != body["pools"].get(name)):
                raise ValueError(f"EVENING_RECOVERY_LANE_UNBOUND:{market}")
        scopes = tuple(SessionScope(market, day, date) for market, date in sessions.items())
        return scopes, product, digest, generation["drop_sha256"]

    def _verify_evening_recovery(self, context, now):
        try:
            proof = context.recovery_input or {}
            owner = self.owner_factory(self.config)
            head = owner.publications.manifests.active()
            day = context.execution_date
            scopes, product, digest, drop_sha = self._bound_evening_recovery(
                owner, head, day, context.scheduled_for, now,
            )
            if (product["publication_id"] != proof.get("product_publication_id")
                    or scopes != context.session_scopes or proof.get("source_sha256") != digest
                    or proof.get("staging_pin") != drop_sha or proof.get("available_at") != product["observed_at"]):
                raise ValueError("EVENING_RECOVERY_ADMITTED_SOURCE_CHANGED")
            target, pin = product["trade_date"], product["publication_id"]
            refs = (f"native:pool/d1:{target}:{pin}", f"native:composite:{head.publication_id}")
            status = owner.product_status(product)
            return TaskResult("DONE" if status in {"READY", "READY_EMPTY"} else "PARTIAL", refs,
                              "EVENING_RECOVERY_REUSED_PREPARED_D1")
        except (LookupError, OSError, ValueError, TypeError, KeyError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))

    def _run_post_close_review(self, owner, context, inputs):
        day, role = context.execution_date, "review/close"
        source, = inputs.sources
        scopes = frozenset({role})
        admissions = collect_native_inputs(self.config, day, staged_pin=source.staging_pin, staged_roles=scopes,
                                            admit=True, clock=self.clock)
        if admissions.get("sources", {}).get(role, {}).get("sha256") != source.sha256:
            raise ValueError("POST_CLOSE_REVIEW_SOURCE_PIN_CHANGED")
        outcome = owner.run_date(day, asof=self.clock(), mode="NATURAL", scheduled_for=context.scheduled_for,
                                 run_id=context.attempt_id, roles=scopes, derive_missing=False, calendar=self.calendar,
                                 post_close_review=(inputs.publications[0], inputs.scopes[0].observation_date,
                                                    inputs.publications[1], source.sha256))
        products = [item for item in outcome["publications"] if item["kind"] == "review"
                    and item["slot"] == "close" and item["run_id"] == context.attempt_id]
        if len(products) != 1:
            raise ValueError("POST_CLOSE_REVIEW_PUBLICATION_UNBOUND")
        product = owner.publications.read(day, "review", "close", publication_id=products[0]["publication_id"])
        refs = self._refs({**product, "composite_publication_id": outcome["composite_publication_id"]},
                          f"{role}:{day}", mode="NATURAL")
        return TaskResult("DONE" if owner.product_status(product) == "READY" else "PARTIAL", refs)

    def _admit_d1_generation(self, owner, target, cutoff, *, expected=None):
        role, roles = "pool/d1", frozenset({"pool/d1"})
        staged = owner.staged_d1_source(target, asof=cutoff, calendar=self.calendar)
        if expected is not None and staged != expected:
            raise ValueError("POST_CLOSE_D1_STAGED_SOURCE_PIN_CHANGED")
        if staged is None:
            return None, None
        pin, expected = staged
        intake = collect_native_inputs(self.config, target, staged_pin=pin, staged_roles=roles,
                                       admit=True, prepare_d1=True, clock=self.clock)
        receipt = intake.get("admission")
        if (not isinstance(receipt, dict) or receipt.get("status") != "ADMITTED"
                or intake.get("sources", {}).get(role, {}).get("sha256") != expected):
            raise ValueError("NATIVE_D1_STAGED_ADMISSION_UNBOUND")
        return pin, expected

    def _refresh_preopen_d1(self, owner, context):
        day, cutoff = context.execution_date, context.scheduled_for
        now = beijing_time(self.clock())
        if not cutoff <= now < cutoff + CLAIM_WINDOW:
            raise ValueError("NATIVE_PREOPEN_D1_REFRESH_CLAIM_WINDOW_CLOSED")
        pin, source = self._admit_d1_generation(owner, day, cutoff)
        if pin is None:
            return None, ()
        outcome = owner.prepare_d1(day, asof=self.clock(), calendar=self.calendar, expected_source_sha256=source)
        return outcome["publication_id"], (f"staged:pool/d1:{day}:{pin}:{source}",)

    def prepare_evening(self, context: TaskContext) -> TaskResult:
        expected = {"evening": {"1900"}, "review": {"2115"}, "d1_late_refresh": {"2200", "2300"}}.get(context.task, ())
        if (context.scheduled_for.strftime("%H%M") not in expected or not context.session_scopes
                or context.execution_mode not in {"NATURAL", "RECOVERY"}):
            return TaskResult("FAILED", reason="NATIVE_D1_PREPARATION_SCOPE_INVALID")
        refs, gaps = [], []
        now = beijing_time(self.clock())
        day = context.execution_date
        if (context.scheduled_for.date().isoformat() != day or
                (context.execution_mode == "NATURAL" and not context.scheduled_for <= now < context.scheduled_for + CLAIM_WINDOW)):
            return TaskResult("FAILED", reason="NATIVE_D1_PREPARATION_CLOCK_INVALID")
        asof = replay_asof(day, now)
        recovery_sha = (context.recovery_input or {}).get("source_sha256")
        owner = self.owner_factory(self.config)
        if context.task == "review":
            try:
                role, roles = "review/close", frozenset({"review/close"})
                self.require_scope(self.config, day, roles=roles)
                intake = self.admit(self.config, context.scheduled_for, asof, requested_roles=roles)
                receipt = intake.get("sources", {}).get(role) if intake.get("new_capture_verified") is True else None
                if not receipt or (context.execution_mode == "RECOVERY" and receipt.get("sha256") != recovery_sha):
                    raise ValueError("NATIVE_REVIEW_2115_EXACT_ORIGINAL_UNBOUND")
                outcome = owner.run_date(day, asof=asof, mode=context.execution_mode,
                                         scheduled_for=context.scheduled_for, run_id=context.attempt_id,
                                         roles=roles, derive_missing=False)
                products = [item for item in outcome.get("publications", ()) if item.get("kind") == "review"
                            and item.get("slot") == "close" and item.get("run_id") == context.attempt_id]
                if len(products) != 1:
                    raise ValueError("NATIVE_REVIEW_2115_PUBLICATION_UNBOUND")
                body = owner.publications.read(day, "review", "close", publication_id=products[0]["publication_id"])
                if not body:
                    raise ValueError("NATIVE_REVIEW_2115_PUBLICATION_UNBOUND")
                refs.extend(self._refs({**body, "composite_publication_id": outcome.get("composite_publication_id")},
                                       f"review/close:{day}", mode=context.execution_mode))
                if owner.product_status(body) != "READY":
                    gaps.append("NATIVE_REVIEW_2115_PARTIAL")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                gaps.append(f"review:{bounded_error_reason(exc)}")

        for target in sorted({scope.observation_date for scope in context.session_scopes}):
            try:
                if now >= d1_preparation_cutoff(target):
                    raise ValueError("NATIVE_D1_TARGET_FREEZE_PASSED")
                role = "pool/d1"
                roles = frozenset({role})
                self.require_scope(self.config, target, roles=roles)
                expected_source = owner.source_digest(target, role, asof=asof)
                staged_pin = None
                if context.execution_mode == "RECOVERY" and expected_source != recovery_sha:
                    raise ValueError("NATIVE_D1_RECOVERY_SOURCE_PIN_MISMATCH")
                if context.execution_mode == "NATURAL":
                    staged_pin, staged_source = self._admit_d1_generation(owner, target, asof)
                    if staged_pin:
                        expected_source = staged_source
                if expected_source is None:
                    raise ValueError("NATIVE_D1_EXACT_STAGED_SOURCE_UNAVAILABLE")
                outcome = owner.prepare_d1(target, asof=self.clock() if staged_pin else asof, calendar=self.calendar,
                                           expected_source_sha256=expected_source)
                refs.extend(self._refs(outcome, f"pool/d1:{target}", mode=PREPARED_MODE))
                if staged_pin:
                    refs.append(f"staged:{role}:{target}:{staged_pin}:{expected_source}")
                if outcome["status"] not in {"READY", "READY_EMPTY"}:
                    gaps.append(f"d1/{target}:PREPARED_D1_PARTIAL")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                gaps.append(f"d1/{target}:{bounded_error_reason(exc)}")
        status = ("PARTIAL" if gaps else "DONE") if refs else "FAILED"
        return TaskResult(status, tuple(dict.fromkeys(refs)), "|".join(gaps)[:500])

    def _asia_context_refs(self, day, scheduled, observed):
        timely = timed_context_ref(self.config.base_dir, ASIA_OPEN_ROLE, scheduled, observed, calendar=self.calendar)
        if timely:
            return (timely,)
        owner = self.owner_factory(self.config)
        self.require_scope(self.config, day, roles=frozenset({CONTEXT_ROLE}))
        snapshot = owner.publications.manifests.active()
        record = owner.publications.read_pinned(snapshot, day, KIND, CONTEXT_SLOT) if snapshot else None
        if not record:
            raise LookupError("NATIVE_0800_CONTEXT_PRODUCT_UNAVAILABLE")
        cutoff = min(observed, scheduled + CLAIM_WINDOW)
        captured = timestamp(record["observed_at"], day)
        if (record["execution_mode"] != "NATURAL" or not scheduled - timedelta(minutes=15) <= captured <= cutoff
                or captured >= scheduled + CLAIM_WINDOW
                or record["payload"].get("observation_date") != day):
            raise LookupError("NATIVE_0800_CONTEXT_TIMING_UNBOUND")
        binding = owner._manifest(day).get(CONTEXT_ROLE)
        if not binding:
            raise LookupError("NATIVE_0800_CONTEXT_INPUT_UNAVAILABLE")
        original, digest = owner._source(day, CONTEXT_ROLE, binding, cutoff)
        if digest != record["input_sha256"]:
            raise ValueError("NATIVE_0800_CONTEXT_INPUT_SHA_MISMATCH")
        published, retained = record["payload"].get("asia", {}), original.get("asia", {})
        for code in ("^N225", "^KS11"):
            if code not in published or code not in retained:
                raise LookupError("NATIVE_0800_JP_KR_CONTEXT_INCOMPLETE")
            verified = _asia_quote(owner.inputs / day / "staged", day, code, retained[code], cutoff)
            if verified != published[code]:
                raise ValueError("NATIVE_0800_JP_KR_ORIGINAL_MISMATCH")
        return self._refs({**record, "composite_publication_id": snapshot.publication_id},
                          f"workbench/{CONTEXT_SLOT}:{day}", mode="NATURAL")

    def verify_asia_context(self, context: TaskContext) -> TaskResult:
        if context.execution_mode != "NATURAL" or context.scheduled_for.strftime("%H%M") != "0800":
            return TaskResult("FAILED", reason="NATIVE_ASIA_CONTEXT_WINDOW_UNBOUND")
        try:
            refs = self._asia_context_refs(context.execution_date, context.scheduled_for, self.clock())
        except (LookupError, OSError, TypeError, ValueError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))
        return TaskResult("DONE", refs)

    def _preopen_asia_ref(self, day, cutoff, publications):
        if self.ledger is None:
            return None
        try:
            event = self.ledger.read(day)["events"]["fixed:0800:preopen_asia_context"]
            attempt = event["attempts"][-1]
            if (event["state"] != "DONE" or attempt["execution_mode"] != "NATURAL"
                    or attempt["status"] != "DONE"
                    or aware_timestamp(attempt["completed_at"]) > cutoff):
                return None
            refs = attempt["refs"]
            if len(refs) == 1 and refs[0].startswith(f"staged:{ASIA_OPEN_ROLE}:{day}:"):
                start = timestamp(event["spec"]["scheduled_for"], day)
                return timed_context_ref(self.config.base_dir, ASIA_OPEN_ROLE, start,
                    aware_timestamp(attempt["completed_at"]), expected=refs[0], calendar=self.calendar)
            product, composite = refs
            prefix = f"native:workbench/{CONTEXT_SLOT}:{day}:"
            identifier = product.removeprefix(prefix)
            composite_id = composite.removeprefix("native:composite:")
            if (not product.startswith(prefix) or not composite.startswith("native:composite:")
                    or not SHA256.fullmatch(identifier) or not SHA256.fullmatch(composite_id)):
                return None
            snapshot = publications.manifests.resolve(composite_id)
            record = publications.read_pinned(snapshot, day, KIND, CONTEXT_SLOT)
            return identifier if record and record["publication_id"] == identifier else None
        except (IndexError, KeyError, OSError, PlanConflict, ValueError):
            return None

    def preopen_checkpoint(self, context: TaskContext) -> TaskResult:
        slot = {"formal_preopen_publish": "0810", "preopen_pool_freeze": "0850"}.get(context.task)
        if context.execution_mode != "NATURAL" or slot is None:
            return TaskResult("FAILED", reason="NATIVE_PREOPEN_CHECKPOINT_PROVENANCE_INVALID")
        owner = self.owner_factory(self.config)
        try:
            refreshed, staged = self._refresh_preopen_d1(owner, context) if slot == "0810" else (None, ())
            asia = self._preopen_asia_ref(context.execution_date, context.scheduled_for, owner.publications)
            outcome = owner.publish_preopen_checkpoint(context.execution_date, slot, asof=self.clock(),
                scheduled_for=context.scheduled_for, run_id=context.attempt_id, calendar=self.calendar,
                verified_asia=asia, refreshed_d1=refreshed)
            refs = (*self._refs(outcome, f"preopen/{slot}:{context.execution_date}", mode="NATURAL"), *staged)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))
        return TaskResult("DONE" if outcome["status"] == "READY" else "PARTIAL", refs)

    def _overnight_us_evidence(self, cutoff, publications) -> tuple[tuple[str, ...], dict | None]:
        if self.ledger is None:
            return (), None
        session = self.calendar.latest_completed("US", cutoff)
        due = beijing_time(session.close_at + US_CLOSE_BUFFER)
        if due > cutoff:
            return (), None
        day = due.date().isoformat()
        key = f"dynamic:us_close_verification:nyse-{session.date}"
        try:
            row = self.ledger.read(day)["events"][key]
        except (PlanConflict, KeyError):
            return (), None
        if row["state"] != "DONE" or not row["attempts"]:
            return (), None
        attempt = row["attempts"][-1]
        scope = [{"market": "US", "source_session": session.date, "observation_date": session.date}]
        if (attempt.get("status") != "DONE" or attempt.get("session_scopes") != scope
                or aware_timestamp(attempt["completed_at"]) > cutoff
                or row["spec"].get("condition_ref") != f"nyse-calendar:{self.calendar.sha256}:{session.date}"):
            return (), None
        refs = tuple(attempt["refs"])
        if len(refs) == 1 and refs[0].startswith(f"staged:{US_CLOSE_ROLE}:{day}:"):
            if attempt["execution_mode"] != "NATURAL":
                return (), None
            try:
                evidence = timed_us_close_evidence(self.config.base_dir, due,
                    aware_timestamp(attempt["completed_at"]), expected=refs[0], calendar=self.calendar)
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                return (), None
            return (refs, evidence) if evidence is not None else ((), None)
        prefixes = (f"native:workbench/{CONTEXT_SLOT}:{day}:", "native:composite:")
        if len(refs) != len(prefixes) or not all(ref.startswith(prefix)
                and SHA256.fullmatch(ref.removeprefix(prefix)) for ref, prefix in zip(refs, prefixes)):
            return (), None
        try:
            snapshot = publications.manifests.resolve(refs[1].removeprefix(prefixes[1]))
            source = publications.read_pinned(snapshot, day, KIND, CONTEXT_SLOT)
        except (OSError, ValueError):
            return (), None
        if not source or source["publication_id"] != refs[0].removeprefix(prefixes[0]):
            return (), None
        return refs, None

    def overnight_checkpoint(self, context: TaskContext) -> TaskResult:
        slot = _OVERNIGHT_SLOTS.get(context.task)
        if context.execution_mode != "NATURAL" or slot is None:
            return TaskResult("FAILED", reason="NATIVE_OVERNIGHT_CHECKPOINT_PROVENANCE_INVALID")
        try:
            owner = self.owner_factory(self.config)
            refreshed, staged = self._refresh_preopen_d1(owner, context)
            verified, us_close = (self._overnight_us_evidence(context.scheduled_for, owner.publications)
                                  if slot == "0630" else ((), None))
            outcome = owner.publish_overnight_checkpoint(context.execution_date, slot, asof=self.clock(),
                scheduled_for=context.scheduled_for, run_id=context.attempt_id, calendar=self.calendar,
                verified_us=verified, us_close=us_close, refreshed_d1=refreshed)
            refs = (*self._refs(outcome, f"preopen/{slot}:{context.execution_date}", mode="NATURAL"), *staged)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))
        return TaskResult("DONE" if outcome["status"] == "READY" else "PARTIAL", refs,
                          "|".join(outcome["cannot_confirm"])[:500])

    def _stage7_primary_pin(self, day):
        if self.ledger is None:
            raise ValueError("NATIVE_STAGE7_PLAN_LEDGER_UNBOUND")
        entry = self.ledger.read(day)["events"]["fixed:1500:main_stage7"]
        last = entry["attempts"][-1] if entry["attempts"] else {}
        prefix = "native:stage/STAGE_1445_1500:"
        pins = [ref.removeprefix(prefix) for ref in last.get("refs", ()) if ref.startswith(prefix)]
        if (entry["state"] not in {"DONE", "PARTIAL"} or last.get("execution_mode") != "NATURAL"
                or len(pins) != 1 or not SHA256.fullmatch(pins[0])):
            raise ValueError("NATIVE_STAGE7_PRIMARY_PLAN_REFERENCE_UNBOUND")
        return pins[0]

    def carry_stage7(self, context: TaskContext) -> TaskResult:
        if context.scheduled_for.strftime("%H%M") != "1502":
            return TaskResult("FAILED", reason="NATIVE_STAGE7_PLAN_LEDGER_UNBOUND")
        day = context.execution_date
        try:
            stage = self._stage7_primary_pin(day)
            recovery_sha = (context.recovery_input or {}).get("source_sha256") if context.execution_mode == "RECOVERY" else None
            result = self.owner_factory(self.config).carry_stage7(day, stage_publication_id=stage,
                                                                 asof=self.clock(), calendar=self.calendar,
                                                                 recovery_sha=recovery_sha)
            refs = self._refs(result, f"pool/d1_stage7:{result['trade_date']}", mode=PREPARED_MODE)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))
        return TaskResult("DONE", refs)
