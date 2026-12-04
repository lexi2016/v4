"""Bind the post-close dashboard chain to already admitted owner products."""
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, SHA256, aware_timestamp
from v4_core.runner.plan import SessionScope
from v4_core.runner.state import json_bytes


@dataclass(frozen=True)
class OwnerInput:
    day: str
    sha256: str
    staging_pin: str | None = None


@dataclass(frozen=True)
class DashboardInputs:
    scopes: tuple[SessionScope, ...]
    publications: tuple[str, ...]
    sources: tuple[OwnerInput, ...] = ()

    @property
    def condition_ref(self) -> str:
        return "post-close:" + sha256(json_bytes(asdict(self))).hexdigest()


def exact_product(publications, snapshot, day, kind, slot, asof, *, modes, statuses):
    """Only current immutable products observed at or before the read clock."""
    record = publications.read_pinned(snapshot, day, kind, slot)
    if (record is None or record["trade_date"] != day or record["execution_mode"] not in modes
            or aware_timestamp(record["observed_at"]) > asof
            or (statuses is not None and record["payload"].get("status") not in statuses)
            or any(record.get(flag) is not False or record["payload"].get(flag, False) is not False for flag in SAFE)
            or not SHA256.fullmatch(record["publication_id"])):
        return None
    return record


def admitted_workbench(publications, snapshot, day, asof):
    """A visible, dated board can retain published per-symbol coverage gaps."""
    record = exact_product(publications, snapshot, day, "workbench", "daily", asof,
                           modes={"NATURAL", "RECOVERY"}, statuses={"READY", "PARTIAL"})
    if record is None:
        return None
    payload = record["payload"]
    authority = payload.get("authority_panel")
    top = payload.get("top200")
    if (not isinstance(authority, dict)
            or any(not SHA256.fullmatch(str(authority.get(key, "")))
                   for key in ("sha256", "generation", "input_sha256"))
            or not isinstance(top, list) or len(top) != 200
            or payload.get("display_readiness", {}).get("snapshot_status") != "READY"):
        return None
    return record


def d1_has_a_input(record, source_day, target):
    payload = record["payload"] if record else {}
    if payload.get("target_date") != target:
        return False
    return any(lane.get("market") == "A" and lane.get("rows")
               and lane.get("source_binding", {}).get("signal_date") == source_day
               for lane in payload.get("pools", {}).values())


def before_fallback(calendar, market, day, now: datetime, fallback) -> bool:
    session = calendar.session(market, day)
    return (session is not None and session.close_at <= now
            < now.replace(hour=fallback.hour, minute=fallback.minute, second=0, microsecond=0))


def review_board_materialized(payload, day) -> bool:
    try:
        board = payload["market_reviews"]["A"]
        if trade_date(board["trade_date"]) != day:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    required = {
        "prior_plan_rows": "tomorrow_scenario",
        "board_rows": "next_trigger",
        "intraday_handoff_rows": "afternoon_handoff",
    }
    for key, field in required.items():
        rows = board.get(key)
        if (not isinstance(rows, list) or not rows or any(not isinstance(row, dict)
                or not isinstance(row.get(field), str) or not row[field].strip() for row in rows)):
            return False
    return True
