"""Clock declarations from sealed sessions and explicitly supplied wake evidence."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from typing import Callable, Iterable

from v4_core.contracts.session_calendar import BEIJING, US_ZONE, CalendarCoverageError, SessionCalendar
from v4_core.contracts.workflows import SHA256, aware_timestamp
from v4_core.runner.plan import PlanEvent, SessionScope, beijing_time, dynamic_event


_WAKE_SCHEMA = "v4.host_wake.receipt.v1"
US_CLOSE_BUFFER = timedelta(minutes=15)
WakeReceipts = Callable[[str], Iterable[tuple[bytes, str]]]


@dataclass(frozen=True)
class SourceEvents:
    events: tuple[PlanEvent, ...] = ()
    cannot_confirm: tuple[str, ...] = ()


def _us_session_days(day: date) -> tuple[date, ...]:
    begin = datetime.combine(day, time.min, BEIJING)
    finish = begin + timedelta(days=1, microseconds=-1)
    first, last = (instant.astimezone(US_ZONE).date() for instant in (begin, finish))
    return tuple(first + timedelta(days=step) for step in range((last - first).days + 1))


def _wake_event(raw: bytes, digest: str, execution_date: str, now: datetime) -> PlanEvent:
    if (not isinstance(raw, bytes) or not 0 < len(raw) <= 4096 or not isinstance(digest, str)
            or not SHA256.fullmatch(digest) or sha256(raw).hexdigest() != digest):
        raise ValueError("PLAN_WAKE_RECEIPT_PIN_INVALID")
    receipt = json.loads(raw)
    if (not isinstance(receipt, dict) or set(receipt) != {"schema", "event", "source", "observed_at"}
            or receipt["schema"] != _WAKE_SCHEMA or receipt["event"] != "HOST_WAKE"
            or receipt["source"] != "DARWIN_POWER_LOG"):
        raise ValueError("PLAN_WAKE_RECEIPT_SCOPE_INVALID")
    occurred = aware_timestamp(receipt["observed_at"])
    if occurred.date().isoformat() != execution_date or occurred > now:
        raise ValueError("PLAN_WAKE_RECEIPT_DATE_OR_TIME_INVALID")
    return dynamic_event(
        "conditional_housekeeping", "wake_reconciliation", occurred,
        occurrence=digest, condition_ref=f"wake-receipt:{digest}",
    )


class CalendarPlanEvents:
    """Declare due-clock candidates without collecting data or claiming work.

    The optional wake supplier must already authenticate original host-log
    receipts and supply their independently pinned SHA. A late tick alone does
    not prove the host slept or supply an OS wake identity.
    """

    def __init__(self, calendar: SessionCalendar, *, wake_receipts: WakeReceipts | None = None,
                 dashboard_events: Callable[[str, datetime], SourceEvents] | None = None):
        self.calendar = SessionCalendar.from_bytes(calendar.raw, calendar.sha256)
        self.wake_receipts = wake_receipts
        self.dashboard_events = dashboard_events

    def __call__(self, execution_date: str, now: datetime) -> SourceEvents:
        day, latest = date.fromisoformat(execution_date), beijing_time(now)
        events, gaps = {}, []
        for ny_day in _us_session_days(day):
            try:
                session = self.calendar.session("US", ny_day.isoformat())
            except CalendarCoverageError:
                gaps.append(f"US_CALENDAR_COVERAGE_UNVERIFIED:{ny_day.isoformat()}")
                continue
            if session is None:
                continue
            verify_at = session.close_at + US_CLOSE_BUFFER
            if verify_at.astimezone(BEIJING).date() != day:
                continue
            event = dynamic_event(
                "us_verified_close", "us_close_verification", verify_at,
                occurrence=f"nyse-{session.date}",
                condition_ref=f"nyse-calendar:{self.calendar.sha256}:{session.date}",
                session_scopes=(SessionScope("US", session.date, session.date),),
            )
            events[event.key] = event
        if self.wake_receipts is not None:
            try:
                for raw, digest in self.wake_receipts(execution_date):
                    try:
                        event = _wake_event(raw, digest, execution_date, latest)
                    except (TypeError, UnicodeError, ValueError):
                        gaps.append("HOST_WAKE_RECEIPT_UNVERIFIED")
                    else:
                        events[event.key] = event
            except (OSError, TypeError, ValueError):
                gaps.append("HOST_WAKE_SOURCE_UNAVAILABLE")
        if self.dashboard_events is not None and day == latest.date():
            dashboard = self.dashboard_events(execution_date, latest)
            events.update((event.key, event) for event in dashboard.events)
            gaps.extend(dashboard.cannot_confirm)
        return SourceEvents(tuple(sorted(events.values(), key=lambda row: (row.scheduled_for, row.key))),
                            tuple(sorted(set(gaps))))
