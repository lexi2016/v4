"""Date, evidence, and price-window rules for the V5 research calendar."""

from __future__ import annotations

import re
from pathlib import Path
from datetime import date, datetime, time, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

BJT = ZoneInfo("Asia/Shanghai")
FIXED_FLAGS = {
    "RESEARCH_ONLY": True,
    "FIT": 0,
    "orders_sent": False,
    "production_allowed": False,
    "buy_gate_updated": False,
}
SEALED_START = date(2026, 11, 23)
SEALED_END = date(2026, 11, 27)
SHA256_FORMAT = re.compile(r"[a-fA-F0-9]{64}")


def is_sealed(value: date) -> bool:
    return SEALED_START <= value <= SEALED_END


def source_link(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        return bool(host and not parsed.username and not parsed.password and
                    host not in {"localhost", "127.0.0.1", "::1", "example.com", "example.org", "example.net"} and
                    not host.endswith((".test", ".localhost", ".invalid", ".example")) and
                    not (host == "jiuyangongshe.com" or host.endswith(".jiuyangongshe.com")))
    except ValueError:
        return False


def receipt_bound(row):
    locator = row.get("source_locator")
    digest = row.get("source_sha256")
    if not isinstance(locator, str) or not isinstance(digest, str) or not SHA256_FORMAT.fullmatch(digest):
        return False
    if len(set(digest.lower())) == 1 or any(ord(ch) < 32 for ch in locator):
        return False
    return row.get("verified") is True and (source_link(locator) or Path(locator).is_absolute())


def visible_time(value: object, limit: datetime) -> datetime | None:
    """Bind source time to as-of, including safe upper bounds for prior dates."""
    if not isinstance(value, str):
        return None
    if len(value) == 10:
        try:
            clock = datetime.combine(date.fromisoformat(value), time.max, BJT)
        except ValueError:
            return None
    else:
        try:
            clock = datetime.fromisoformat(value)
        except ValueError:
            return None
        if clock.tzinfo is None or clock.utcoffset() is None:
            return None
        clock = clock.astimezone(BJT)
    if is_sealed(clock.date()) or clock > limit:
        return None
    return clock


def calendar_windows(
    target: date, preview_start: str | None = None, preview_end: str | None = None,
) -> tuple[date, date, date]:
    if bool(preview_start) != bool(preview_end):
        raise ValueError("both explicit preview endpoints are required")
    if preview_start and preview_end:
        start, end = date.fromisoformat(preview_start), date.fromisoformat(preview_end)
        if not target + timedelta(days=2) <= start <= end <= target + timedelta(days=10):
            raise ValueError("explicit preview window exceeds the declared near-term horizon")
    else:
        start, end = target + timedelta(days=3), target + timedelta(days=10)
    return target + timedelta(days=1), start, end


def calendar_items(events, target: date, limit: datetime, *, preview_start=None, preview_end=None):
    open_end, start, end = calendar_windows(target, preview_start, preview_end)
    seen = set()
    findings = []
    for event in events:
        key = event.get("event_id")
        if not isinstance(key, str) or not key:
            raise ValueError("calendar event_id is required")
        if key in seen:
            raise ValueError(f"duplicate calendar event {key}")
        seen.add(key)
        day = date.fromisoformat(event["start_date"])
        if is_sealed(day) or not target <= day <= end:
            continue
        if target <= day <= open_end:
            window = "OPENING_REALIZATION_WARNING"
        elif start <= day <= end:
            window = "ADVANCE_WATCH_WINDOW"
        else:
            continue
        evidence_ok = (
            receipt_bound(event) and source_link(event.get("url"))
            and visible_time(event.get("visible_at_bjt"), limit) is not None
        )
        findings.append(dict(
            event,
            window=window if evidence_ok else "CANNOT_CONFIRM_EVENT_SOURCE",
            planned_window=window,
        ))
    return sorted(findings, key=lambda row: (row["start_date"], row["event_id"]))
