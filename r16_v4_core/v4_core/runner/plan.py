"""Release-independent Beijing trigger registry and scheduled event identity."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re

from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import SESSION_MARKETS
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, ZONE
from v4_core.runner.schedule import MAIN_STAGES, NATIVE_WORKFLOW_WINDOWS, slot_clock


CLAIM_WINDOW = timedelta(seconds=120)
A_DAILY_EARLY_WINDOW = timedelta(minutes=5)
ATTEMPT_LEASE_SECONDS = 600
_PREOPEN = "slot_1_preopen_research"
_REVIEW = "slot_6_review_and_maint"
_EXTRA_WINDOWS = {
    (1, 0): (_PREOPEN, "overnight_materials"),
    (2, 0): (_PREOPEN, "overnight_industry_mapping"),
    (6, 30): (_PREOPEN, "preopen_cross_check"),
    (8, 10): (_PREOPEN, "formal_preopen_publish"),
    (8, 50): ("slot_2_preopen_pool_freeze", "preopen_pool_freeze"),
}
OVERNIGHT_PREREQUISITES = {
    "overnight_materials": ("T1_PREPARED_D1", "ASOF_MATERIAL_SECURITY_IDENTITY_AND_LOGIC"),
    "overnight_industry_mapping": ("ASOF_0100_MATERIAL_INDEX", "ASOF_ATTRIBUTED_INDUSTRY_BUSINESS_MAPPING"),
    "preopen_cross_check": ("T1_PREPARED_D1", "ASOF_0100_MATERIAL_INDEX", "ASOF_0200_INDUSTRY_BUSINESS_MAPPING",
                           "COMPLETED_US_SESSION_CONTEXT"),
}
_RESEARCH_CLOCKS = frozenset(map(slot_clock, HOURLY_RESEARCH_SLOTS))
_FIXED_WINDOWS = dict(sorted({
    **dict.fromkeys(_RESEARCH_CLOCKS - NATIVE_WORKFLOW_WINDOWS.keys(), (_REVIEW, "native_workflow")),
    **NATIVE_WORKFLOW_WINDOWS,
    **_EXTRA_WINDOWS,
}.items()))
_PREOPEN_OWNER_TASKS = {
    (8, 0): "preopen_market_inputs",
    (8, 30): "preopen_market_context",
}
_PLANNED_PHASES = {(15, 30): "a_daily_preflight", (15, 40): "a_daily_primary", (16, 10): "a_daily_retry"}
POST_CLOSE_FALLBACKS = {"hk_cache_read": time(18), "evening": time(19), "review": time(21, 15)}
USER_DEFERRED_KEYS = ("fixed:1610:manager_workbench", "fixed:1630:native_workflow")

# A dynamic family is an independent trigger, even when it shares a display slot.
DYNAMIC_EVENT_TYPES = {
    "us_verified_close": {"us_close_verification": _PREOPEN},
    "chart_review": {"chart_review_deferred": _PREOPEN},
    "stage_followup": {
        "opening_visibility": "slot_3_intraday_stage",
        "stage7_carry": _REVIEW,
    },
    "conditional_housekeeping": {
        "observation_card": _PREOPEN,
        "incremental_backup": _REVIEW,
        "wake_reconciliation": _REVIEW,
    },
}
_KEY = re.compile(r"[a-zA-Z0-9_:-]{1,120}")


def beijing_time(instant: datetime) -> datetime:
    if instant.utcoffset() is None:
        raise ValueError("PLAN_TIME_REQUIRES_ZONE")
    return instant.astimezone(ZONE)


@dataclass(frozen=True)
class SessionScope:
    """Producer-provided market dates, independent of the Beijing execution day."""

    market: str
    source_session: str
    observation_date: str

    def __post_init__(self):
        if self.market not in SESSION_MARKETS:
            raise ValueError("PLAN_MARKET_INVALID")
        object.__setattr__(self, "source_session", trade_date(self.source_session))
        object.__setattr__(self, "observation_date", trade_date(self.observation_date))


@dataclass(frozen=True)
class PlanEvent:
    key: str
    execution_date: str
    task: str
    display_slot: str
    trigger: str
    scheduled_for: datetime
    claim_before: datetime
    recovery: str = "DURABLE_INPUT"
    condition_ref: str | None = None
    session_scopes: tuple[SessionScope, ...] = ()
    capture_from: datetime | None = None
    capture_through: datetime | None = None

    def __post_init__(self):
        local = beijing_time(self.scheduled_for)
        if (not isinstance(self.key, str) or not _KEY.fullmatch(self.key)
                or local.date().isoformat() != self.execution_date):
            raise ValueError("PLAN_EVENT_IDENTITY_INVALID")
        if beijing_time(self.claim_before) <= local:
            raise ValueError("PLAN_CLAIM_WINDOW_INVALID")
        if self.recovery not in {"DURABLE_INPUT", "IN_WINDOW_ONLY", "DEFERRED_USER"}:
            raise ValueError("PLAN_RECOVERY_POLICY_INVALID")
        if self.recovery == "IN_WINDOW_ONLY":
            if (self.capture_from is None or self.capture_through is None
                    or not beijing_time(self.capture_from) <= beijing_time(self.capture_through) <= local
                    or beijing_time(self.capture_from).date() != local.date()):
                raise ValueError("PLAN_CAPTURE_INTERVAL_INVALID")
        elif self.capture_from is not None or self.capture_through is not None:
            raise ValueError("PLAN_CAPTURE_POLICY_MISMATCH")
        if len({scope.market for scope in self.session_scopes}) != len(self.session_scopes):
            raise ValueError("PLAN_MARKET_SCOPE_DUPLICATE")


def fixed_windows() -> tuple[tuple[int, int], ...]:
    """Return the clock-only recurrence used to render a long-lived launcher."""
    return tuple(_FIXED_WINDOWS)


def _capture_interval(scheduled: datetime, point: tuple[int, int]) -> dict:
    stage = MAIN_STAGES[point]
    if stage.stage_id == "STAGE_0925":
        start = time.fromisoformat(min(task.starts for task in stage.tasks))
    else:
        hour, minute = slot_clock(stage.stage_id.split("_")[1])
        start = time(hour, minute)
    return {"capture_from": datetime.combine(scheduled.date(), start, ZONE), "capture_through": scheduled}


def plan_for_date(execution_date: str) -> tuple[PlanEvent, ...]:
    """Create fixed events and the user-deferred chart item for a Beijing day."""
    day = trade_date(execution_date)
    events = []
    for (hour, minute), (slot, phase) in _FIXED_WINDOWS.items():
        point = hour, minute
        scheduled = datetime.combine(date.fromisoformat(day), time(hour, minute), ZONE)
        suffix = f"{hour:02}{minute:02}"
        phase = _PLANNED_PHASES.get(point, phase)
        # A legacy native window may have dressed research and another task as a
        # single phase. Give each logical task its own attempt and outcome.
        tasks = [phase]
        if point in _RESEARCH_CLOCKS:
            if point in _PREOPEN_OWNER_TASKS:
                tasks = [_PREOPEN_OWNER_TASKS[point]]
            elif phase == "native_workflow":
                tasks = []
            tasks.append("hourly_research")
        if point == (15, 55):
            tasks.append("a_daily_early")
        if point == (16, 10):
            tasks.append("manager_workbench")
        if point in {(22, 0), (23, 0)}:
            tasks.append("d1_late_refresh")
        if point == (8, 0):
            tasks.append("preopen_asia_context")
        if point == (7, 0):
            tasks.append("preopen_materials")
        for task in tasks:
            recovery = "IN_WINDOW_ONLY" if point in MAIN_STAGES and task == phase else "DURABLE_INPUT"
            key = f"fixed:{suffix}:{task}"
            if key in USER_DEFERRED_KEYS:
                recovery = "DEFERRED_USER"
            capture = _capture_interval(scheduled, point) if recovery == "IN_WINDOW_ONLY" else {}
            claim_window = A_DAILY_EARLY_WINDOW if task == "a_daily_early" else CLAIM_WINDOW
            events.append(PlanEvent(key, day, task, slot, "fixed",
                                    scheduled, scheduled + claim_window, recovery, **capture))
    deferred = datetime.combine(date.fromisoformat(day), time(3), ZONE)
    events.append(PlanEvent("dynamic:chart_review_deferred:user", day, "chart_review_deferred",
                            _PREOPEN, "chart_review", deferred, deferred + CLAIM_WINDOW,
                            "DEFERRED_USER"))
    visibility = datetime.combine(date.fromisoformat(day), time(9, 37), ZONE)
    events.append(dynamic_event("stage_followup", "opening_visibility", visibility, occurrence="opening-stage",
                                condition_ref="fixed:0935:main_stage"))
    carry = datetime.combine(date.fromisoformat(day), time(15, 2), ZONE)
    events.append(dynamic_event("stage_followup", "stage7_carry", carry, occurrence="close-stage",
                                condition_ref="fixed:1500:main_stage7"))
    return tuple(sorted(events, key=lambda event: (event.scheduled_for, event.key)))


def post_close_event(task: str, detected_at: datetime, condition_ref: str,
                     scopes: tuple[SessionScope, ...]) -> PlanEvent:
    """An immutable, immediate declaration distinct from its fixed fallback."""
    local = beijing_time(detected_at)
    last_claim = post_close_last_claim(task, local)
    if local >= last_claim or not re.fullmatch(r"post-close:[0-9a-f]{64}", condition_ref):
        raise ValueError("PLAN_POST_CLOSE_EVENT_UNBOUND")
    slot = _REVIEW if task == "review" else "slot_5_hk_and_evening"
    return PlanEvent(f"dynamic:post_close:{task}", local.date().isoformat(), task, slot, "post_close",
                     local, min(last_claim, local + CLAIM_WINDOW), condition_ref=condition_ref,
                     session_scopes=scopes)


def post_close_last_claim(task: str, local: datetime) -> datetime:
    """Preserve the fixed claim window even if a dependency worker never returns."""
    fallback = datetime.combine(local.date(), POST_CLOSE_FALLBACKS[task], ZONE)
    return fallback - timedelta(seconds=ATTEMPT_LEASE_SECONDS)


def post_close_peer(event: dict) -> str | None:
    task = event["task"]
    if task not in POST_CLOSE_FALLBACKS:
        return None
    fixed = f"fixed:{POST_CLOSE_FALLBACKS[task]:%H%M}:{task}"
    early = f"dynamic:post_close:{task}"
    if event["key"] == fixed:
        return early
    if event["key"] == early:
        return fixed
    return None


def dynamic_event(family: str, task: str, scheduled_for: datetime, *,
                  occurrence: str, condition_ref: str,
                  session_scopes: tuple[SessionScope, ...] = ()) -> PlanEvent:
    """Bind a producer-resolved calendar or condition event to its original date."""
    if family == "chart_review" or task not in DYNAMIC_EVENT_TYPES.get(family, {}):
        raise ValueError("PLAN_DYNAMIC_TASK_INVALID")
    if not isinstance(condition_ref, str) or not condition_ref.strip() or len(condition_ref) > 500:
        raise ValueError("PLAN_DYNAMIC_CONDITION_REQUIRED")
    local = beijing_time(scheduled_for)
    return PlanEvent(f"dynamic:{task}:{occurrence}", local.date().isoformat(), task,
                     DYNAMIC_EVENT_TYPES[family][task], family, local, local + CLAIM_WINDOW,
                     condition_ref=condition_ref, session_scopes=session_scopes)
