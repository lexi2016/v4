"""Canonical business-date and selection-state contracts for research publications."""
from dataclasses import dataclass
from datetime import date
import re


SLICE_STAGE = "STAGE_0935_0940"


def trade_date(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("date must be YYYYMMDD or YYYY-MM-DD")
    return date.fromisoformat(value).isoformat()


@dataclass(frozen=True)
class PublicationState:
    data_completeness: str
    source_verified: bool
    execution_mode: str | None
    recommendation_status: str
    production_allowed: bool = False
