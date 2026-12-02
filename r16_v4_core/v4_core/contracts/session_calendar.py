"""Sealed trading-session calendars and Beijing execution-date evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from v4_core.contracts.publication import trade_date


CALENDAR_SCHEMA = "v4.exchange_session_calendar.v1"
US_CALENDAR_URL = "https://www.nyse.com/trade/hours-calendars"
CALENDAR_CAP = 256 * 1024
SESSION_SEARCH_DAYS = 31
BEIJING = ZoneInfo("Asia/Shanghai")
US_ZONE = ZoneInfo("America/New_York")
_ZONES = {"A": BEIJING, "HK": ZoneInfo("Asia/Hong_Kong"), "HK_CONNECT": ZoneInfo("Asia/Hong_Kong"), "US": US_ZONE}
SESSION_MARKETS = frozenset(_ZONES)
_ASIA_MARKETS = {"A": "a_share", "HK": "hk_securities", "HK_CONNECT": "hk_connect_southbound"}
_ASIA_SOURCE_HOSTS = {"a_share": {"www.sse.com.cn", "www.szse.cn"},
                      "hk_securities": {"www.hkex.com.hk"}, "hk_connect_southbound": {"www.hkex.com.hk"}}
_PIN = re.compile(r"[0-9a-f]{64}")


class CalendarCoverageError(ValueError):
    """A lookup reached an interval without a verified market-year source."""


def _clock(value: object) -> time:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}", value):
        raise ValueError("EXCHANGE_CALENDAR_CLOCK_INVALID")
    return time(int(value[:2]), int(value[2:]))


def _annual_date(value: str, year: int) -> date:
    day = date.fromisoformat(trade_date(value))
    if day.year != year:
        raise ValueError("EXCHANGE_CALENDAR_YEAR_MISMATCH")
    return day


def _annual_days(values: object, year: int) -> frozenset[date]:
    if not isinstance(values, list):
        raise ValueError("EXCHANGE_CALENDAR_DATES_INVALID")
    days = frozenset(_annual_date(value, year) for value in values)
    if len(days) != len(values):
        raise ValueError("EXCHANGE_CALENDAR_DUPLICATE_DAY")
    return days


@dataclass(frozen=True)
class _MarketYear:
    full_close: time
    half_close: time | None
    holidays: frozenset[date]
    half_days: frozenset[date]
    source_url: str

    def __post_init__(self):
        if (self.holidays & self.half_days or (self.half_close is None and self.half_days)
                or (self.half_close is not None and self.half_close >= self.full_close)
                or any(day.weekday() >= 5 for day in self.half_days)):
            raise ValueError("EXCHANGE_CALENDAR_HALF_DAY_INVALID")

    def close(self, day: date) -> time | None:
        if day.weekday() >= 5 or day in self.holidays:
            return None
        return self.half_close if day in self.half_days else self.full_close


def _us_year(record: dict, year: int) -> _MarketYear:
    if record.get("timezone") != US_ZONE.key or record["official_source"].get("url") != US_CALENDAR_URL:
        raise ValueError("EXCHANGE_CALENDAR_US_AUTHORITY_INVALID")
    return _MarketYear(_clock(record["regular_close"]), _clock(record["early_close"]),
                       _annual_days(record["holidays"], year), _annual_days(record["early_closes"], year), US_CALENDAR_URL)


def _asia_year(record: dict, year: int) -> dict[str, _MarketYear]:
    if record.get("timezone") != BEIJING.key:
        raise ValueError("EXCHANGE_CALENDAR_ASIA_ZONE_INVALID")
    raw = record["markets"]
    if set(raw) != set(_ASIA_MARKETS.values()):
        raise ValueError("EXCHANGE_CALENDAR_ASIA_MARKETS_INVALID")
    refs = record["official_sources"]
    official = {ref["market"]: ref["url"] for ref in refs}
    if set(official) != set(raw) or len(official) != len(refs):
        raise ValueError("EXCHANGE_CALENDAR_ASIA_AUTHORITY_INVALID")
    for lane, url in official.items():
        source = urlsplit(url)
        if source.scheme != "https" or source.netloc not in _ASIA_SOURCE_HOSTS[lane]:
            raise ValueError("EXCHANGE_CALENDAR_ASIA_AUTHORITY_INVALID")
    scope = raw[_ASIA_MARKETS["HK_CONNECT"]].get("derives_from")
    if not isinstance(scope, list) or sorted(scope) != sorted([_ASIA_MARKETS["A"], _ASIA_MARKETS["HK"]]):
        raise ValueError("EXCHANGE_CALENDAR_CONNECT_SCOPE_INVALID")
    result = {}
    for market, key in _ASIA_MARKETS.items():
        value = raw[key]
        holidays = set()
        for period in value["holiday_periods"]:
            start = _annual_date(period["start"], year)
            end = _annual_date(period["end"], year)
            if start > end:
                raise ValueError("EXCHANGE_CALENDAR_HOLIDAY_INTERVAL_INVALID")
            holidays.update(start + timedelta(days=offset) for offset in range((end - start).days + 1))
        result[market] = _MarketYear(
            _clock(value["full_day_close"]),
            _clock(value["half_day_close"]) if value.get("half_day_close") is not None else None,
            frozenset(holidays), _annual_days(value["half_days"], year), official[key],
        )
    return result


@dataclass(frozen=True)
class ExchangeSession:
    market: str
    date: str
    close_at: datetime


@dataclass(frozen=True)
class MarketDateContext:
    execution_date: str
    market: str
    source_session: str
    observation_session: str
    source_close_at: str
    calendar_sha256: str


class SessionCalendar:
    """A collection of independent, sealed exchange-year records."""

    def __init__(self, raw: bytes, digest: str, years: dict[tuple[str, int], _MarketYear]):
        self.raw = raw
        self.sha256 = digest
        self._years = years

    @classmethod
    def from_bytes(cls, raw: bytes, expected_sha: str) -> SessionCalendar:
        if len(raw) > CALENDAR_CAP:
            raise ValueError("EXCHANGE_CALENDAR_SIZE_INVALID")
        if not isinstance(expected_sha, str) or not _PIN.fullmatch(expected_sha) or sha256(raw).hexdigest() != expected_sha:
            raise ValueError("EXCHANGE_CALENDAR_DIGEST_MISMATCH")
        try:
            packet = json.loads(raw)
            definitions = packet["calendars"] if packet.get("schema_version") == CALENDAR_SCHEMA else [packet]
            if not isinstance(definitions, list) or not 1 <= len(definitions) <= 48:
                raise ValueError("EXCHANGE_CALENDAR_COVERAGE_INVALID")
            years = {}
            for record in definitions:
                year = record["year"]
                if type(year) is not int or not 1900 <= year <= 2199:
                    raise ValueError("EXCHANGE_CALENDAR_YEAR_INVALID")
                schema = record.get("schema_version")
                if schema == "v4.us_equity_calendar.v1":
                    by_market = {"US": _us_year(record, year)}
                elif schema == f"v3_5.market_calendar_{year}.v1":
                    by_market = _asia_year(record, year)
                else:
                    raise ValueError("EXCHANGE_CALENDAR_SCHEMA_INVALID")
                for market, rule in by_market.items():
                    key = (market, year)
                    if key in years:
                        raise ValueError("EXCHANGE_CALENDAR_DUPLICATE_MARKET_YEAR")
                    years[key] = rule
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("EXCHANGE_CALENDAR_STRUCTURE_INVALID") from exc
        return cls(raw, expected_sha, years)

    @classmethod
    def load(cls, path: Path, expected_sha: str) -> SessionCalendar:
        if not path.is_absolute() or path.resolve() != path or not path.is_file():
            raise ValueError("EXCHANGE_CALENDAR_PATH_INVALID")
        with path.open("rb") as handle:
            return cls.from_bytes(handle.read(CALENDAR_CAP + 1), expected_sha)

    @classmethod
    def from_runtime(cls) -> SessionCalendar:
        path = os.environ.get("V4_NATIVE_SESSION_CALENDAR")
        digest = os.environ.get("V4_NATIVE_SESSION_CALENDAR_SHA256")
        if not path or not digest:
            raise CalendarCoverageError("EXCHANGE_CALENDAR_RUNTIME_BINDING_UNAVAILABLE")
        return cls.load(Path(path), digest)

    def _rule(self, market: str, day: date) -> _MarketYear:
        if market not in _ZONES:
            raise ValueError("EXCHANGE_CALENDAR_MARKET_INVALID")
        try:
            return self._years[market, day.year]
        except KeyError as exc:
            raise CalendarCoverageError(f"EXCHANGE_CALENDAR_MARKET_YEAR_UNAVAILABLE:{market}:{day.year}") from exc

    def authority_url(self, market: str, value: str) -> str:
        return self._rule(market, date.fromisoformat(trade_date(value))).source_url

    def session_window(self, market: str, start: str, end: str) -> list[str]:
        first, last = (date.fromisoformat(trade_date(value)) for value in (start, end))
        days = (last - first).days
        if not 0 <= days <= 366:
            raise ValueError("EXCHANGE_CALENDAR_WINDOW_INVALID")
        sessions = []
        for offset in range(days + 1):
            day = (first + timedelta(days=offset)).isoformat()
            if self.session(market, day):
                sessions.append(day)
        return sessions

    def session(self, market: str, value: str) -> ExchangeSession | None:
        day = date.fromisoformat(trade_date(value))
        rule = self._rule(market, day)
        close = rule.close(day)
        if close is not None and market == "HK_CONNECT":
            dates = [self._rule(lane, day) for lane in ("A", "HK")]
            if any(lane.close(day) is None for lane in dates):
                close = None
            elif any(day in lane.half_days for lane in dates):
                close = min(close, rule.half_close) if rule.half_close is not None else None
        if close is None:
            return None
        return ExchangeSession(market, day.isoformat(), datetime.combine(day, close, _ZONES[market]))

    def _adjacent(self, market: str, value: str, direction: int) -> ExchangeSession:
        day = date.fromisoformat(trade_date(value))
        self._rule(market, day)
        for step in range(1, SESSION_SEARCH_DAYS + 1):
            candidate = day + timedelta(days=direction * step)
            if session := self.session(market, candidate.isoformat()):
                return session
        raise CalendarCoverageError(f"EXCHANGE_CALENDAR_ADJACENT_SESSION_UNAVAILABLE:{market}:{value}")

    def previous_session(self, market: str, value: str) -> ExchangeSession:
        return self._adjacent(market, value, -1)

    def next_session(self, market: str, value: str) -> ExchangeSession:
        return self._adjacent(market, value, 1)

    def latest_completed(self, market: str, cutoff: datetime) -> ExchangeSession:
        if cutoff.utcoffset() is None:
            raise ValueError("EXCHANGE_CALENDAR_CUTOFF_ZONE_REQUIRED")
        if market not in _ZONES:
            raise ValueError("EXCHANGE_CALENDAR_MARKET_INVALID")
        local_day = cutoff.astimezone(_ZONES[market]).date().isoformat()
        current = self.session(market, local_day)
        if current is not None and current.close_at <= cutoff:
            return current
        return self.previous_session(market, local_day)

    def date_context(self, market: str, execution_at: datetime, *, observation_session: str) -> MarketDateContext:
        if execution_at.utcoffset() is None:
            raise ValueError("EXCHANGE_CALENDAR_EXECUTION_ZONE_REQUIRED")
        observed = self.session(market, observation_session)
        if observed is None:
            raise ValueError("EXCHANGE_CALENDAR_OBSERVATION_SESSION_CLOSED")
        previous = self.previous_session(market, observed.date)
        if previous.close_at > execution_at:
            raise ValueError("EXCHANGE_CALENDAR_SOURCE_NOT_CLOSED")
        return MarketDateContext(execution_at.astimezone(BEIJING).date().isoformat(), market,
                                 previous.date, observed.date, previous.close_at.isoformat(), self.sha256)
