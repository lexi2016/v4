"""Date-bound contracts shared by the native workflow owner and readers."""
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo

from v4_core.contracts.publication import trade_date

ZONE = ZoneInfo("Asia/Shanghai")
SHA256 = re.compile(r"[a-f0-9]{64}")
SAFE = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
EXECUTION_MODES = frozenset({"NATURAL", "BACKFILL", "RECOVERY"})
PRODUCTS = frozenset({"stage", "observation", "research", "pool", "manager", "review", "stocks", "preopen",
                      "announcements", "workbench", "hk"})
HK_CLOSE_ROLES = {"hk_ingest": "hk/1720", "hk_cache_write": "hk/1730", "hk_cache_read": "hk/1800"}
STAGE_CLOCKS = {
    "STAGE_0925": "09:25", "STAGE_0930_0935": "09:35", "STAGE_0935_0940": "09:40",
    "STAGE_0940_0945": "09:45", "STAGE_0945_1030": "10:30", "STAGE_1300_1315": "13:15",
    "STAGE_1445_1500": "15:00", "STAGE_1545_1555": "15:55",
}
# The production owner accepts each research hour through 23:00, plus two
# timed evidence windows. The legacy launcher retains its own clock horizon.
HOURLY_RESEARCH_SLOTS = frozenset({*(f"{hour:02}00" for hour in range(7, 24)), "0830", "1530"})

WORKFLOWS = {
    "selection": "今日选股与盘中跟踪", "stock": "单股研究", "research": "研报与证据", "review": "复盘与验证",
}
# These paths mount dedicated read views in the web shell and retain their query strings.
ALIASES = {"/v45/selection": "v45_selection", "/v45/research": "v45_stock", "/v45/review": "v45_review"}
NATIVE_OWNER = "v4_core.workflow_owner"


def shanghai_request_date(now: datetime | None = None) -> date:
    instant = datetime.now(ZONE) if now is None else now
    if instant.utcoffset() is None:
        raise ValueError("REQUEST_CLOCK_REQUIRES_AWARE_DATETIME")
    return instant.astimezone(ZONE).date()


def aware_timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("WORKFLOW_TIMESTAMP_REQUIRED")
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("WORKFLOW_TIMESTAMP_DATE_OR_ZONE_MISMATCH")
    return instant.astimezone(ZONE)


def timestamp(value: object, day: str) -> datetime:
    instant = aware_timestamp(value)
    if instant.date().isoformat() != trade_date(day):
        raise ValueError("WORKFLOW_TIMESTAMP_DATE_OR_ZONE_MISMATCH")
    return instant


def safe_record(record: dict) -> bool:
    return all(record.get(key, False) is False for key in SAFE) and (
        record.get("recommendation_status") in {None, "WATCH_ONLY", "CANNOT_CONFIRM", "RESEARCH_ONLY"}
    )
