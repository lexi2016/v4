"""G02 uses detached local provider fixtures and sealed annual calendars."""

from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from v4_core.contracts.session_calendar import (
    BEIJING, CALENDAR_SCHEMA, US_ZONE, CalendarCoverageError, SessionCalendar,
)
from v4_core.runner import native_market_context, native_source_capture
from v4_core.runner.native_d1 import available_adjacent_sessions, next_stage7_calendar, prior_session


_CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


def _existing(name):
    return json.loads((_CONTRACTS / name).read_bytes())


def _bundle(*entries):
    raw = json.dumps({"schema_version": CALENDAR_SCHEMA, "calendars": list(entries)}).encode()
    return raw, sha256(raw).hexdigest()


@pytest.fixture
def pinned_calendar():
    return SessionCalendar.from_bytes(*_bundle(_existing("market_calendar_2026.json"),
                                               _existing("us_equity_calendar_2026.json")))


def test_distinct_market_sessions_and_zone_based_us_early_close(pinned_calendar):
    assert pinned_calendar.session("US", "2026-11-26") is None
    assert pinned_calendar.session("US", "2026-11-27").close_at.isoformat() == "2026-11-27T13:00:00-05:00"
    assert pinned_calendar.session("US", "2026-07-02").close_at.isoformat() == "2026-07-02T16:00:00-04:00"
    cutoff = datetime.fromisoformat("2026-11-30T08:30:00+08:00")
    assert pinned_calendar.latest_completed("US", cutoff).date == "2026-11-27"
    assert pinned_calendar.latest_completed("US", cutoff.replace(hour=0)).date == "2026-11-27"
    close = pinned_calendar.session("US", "2026-11-27").close_at
    assert pinned_calendar.latest_completed("US", close - timedelta(seconds=1)).date == "2026-11-25"
    assert pinned_calendar.latest_completed("US", close).date == "2026-11-27"
    assert pinned_calendar.session("A", "2026-12-25") is not None
    assert pinned_calendar.session("HK", "2026-12-25") is None
    assert pinned_calendar.session("HK_CONNECT", "2026-12-25") is None
    assert pinned_calendar.session("HK", "2026-12-24").close_at.hour == 12
    assert pinned_calendar.session("HK_CONNECT", "2026-12-24").close_at.minute == 0

    before_christmas = datetime.fromisoformat("2026-12-24T21:15:00+08:00")
    a_scope = pinned_calendar.date_context("A", before_christmas, observation_session="2026-12-25")
    hk_scope = pinned_calendar.date_context("HK", before_christmas, observation_session="2026-12-28")
    us_scope = pinned_calendar.date_context("US", before_christmas, observation_session="2026-12-24")
    assert (a_scope.execution_date, a_scope.source_session, a_scope.observation_session) == (
        "2026-12-24", "2026-12-24", "2026-12-25",
    )
    assert (hk_scope.source_session, hk_scope.observation_session) == ("2026-12-24", "2026-12-28")
    assert (us_scope.source_session, us_scope.observation_session) == ("2026-12-23", "2026-12-24")


def test_stage7_crosses_year_only_when_destination_has_verified_calendar(tmp_path):
    annual = _existing("market_calendar_2026.json")
    path = tmp_path / "calendar.json"
    raw, pin = _bundle(annual)
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="D1_STAGE7_CALENDAR_COVERAGE_UNAVAILABLE"):
        next_stage7_calendar("2026-12-31", path, pin)

    # Synthetic next-year fixture for the cross-year algorithm, not deployed data.
    next_year = deepcopy(annual)
    next_year.update({"schema_version": "v3_5.market_calendar_2027.v1", "year": 2027})
    for market in next_year["markets"].values():
        market["half_days"] = []
        market["holiday_periods"] = [{"name": "fixture holiday", "start": "20270101", "end": "20270101"}]
    raw, pin = _bundle(annual, next_year)
    path.write_bytes(raw)
    result = next_stage7_calendar("2026-12-31", path, pin)
    assert result["target_date"] == "2027-01-04"
    assert result["source_sha256"] == pin
    assert prior_session(result["target_date"], result) == "2026-12-31"
    with pytest.raises(ValueError, match="EXCHANGE_CALENDAR_DIGEST_MISMATCH"):
        next_stage7_calendar("2026-12-31", path, "a" * 64)
    with pytest.raises(CalendarCoverageError, match=r":US:2027$"):
        SessionCalendar.load(path, pin).session("US", "2027-01-04")


def test_missing_market_calendar_does_not_close_other_market_session(pinned_calendar):
    class PartialCalendar:
        session = pinned_calendar.session

        def previous_session(self, market, day):
            if market == "HK_CONNECT":
                raise CalendarCoverageError("controlled missing HK source year")
            return pinned_calendar.previous_session(market, day)

    sessions, gaps = available_adjacent_sessions(PartialCalendar(), "2026-12-02", previous=True)
    assert sessions == {"A": "2026-12-01"}
    assert gaps == ("MARKET_CALENDAR_COVERAGE_UNAVAILABLE:HK_CONNECT",)


def test_context_carries_early_us_close_separately_from_a_and_capture_date(tmp_path, monkeypatch, pinned_calendar):
    day = "2026-11-30"
    capture = datetime.fromisoformat(f"{day}T08:30:08+08:00")
    us = pinned_calendar.session("US", "2026-11-27")
    group_digest = "b" * 64
    reads = []

    class StubPublications:
        def __init__(self, *_):
            pass

        def read(self, source, kind, slot):
            reads.append(source)
            assert source == "2026-11-27"
            return {"payload": {"observation_date": day}, "input_sha256": group_digest}

    for module in (native_source_capture, native_market_context):
        monkeypatch.setattr(module, "NativePublications", StubPublications)
    monkeypatch.setattr(native_market_context, "require_capture_config", lambda *a, **k: None)
    monkeypatch.setattr(native_source_capture, "ISSUERS", native_source_capture.ISSUERS[:1])

    def fetch(url, cap, *, allowed):
        parsed = urlsplit(url)
        assert parsed.hostname in allowed
        symbol = parsed.path.rsplit("/", 1)[-1]
        if parsed.hostname == "www.futunn.com":
            symbol = symbol.removesuffix("-US")
            stock = {"marketLabel": "US", "stockCode": symbol}
            quote = {**stock, "time": int(us.close_at.timestamp() * 1_000),
                     "priceNominal": "110", "priceLastClose": "100", "changeRatio": "10.00%"}
            state = {"stock_info": stock, "index_quote": {"indexQuotes": [quote]}}
            return ("已收盘 window.__INITIAL_STATE__=" + json.dumps(state)).encode()
        if parsed.hostname == "data.alibabagroup.com":
            return b"%PDF fixture"
        if symbol == "BABA":
            params = parse_qs(parsed.query)
            assert datetime.fromtimestamp(int(params["period1"][0]), US_ZONE).isoformat() == "2026-11-25T00:00:00-05:00"
            assert datetime.fromtimestamp(int(params["period2"][0]), US_ZONE).isoformat() == "2026-11-28T00:00:00-05:00"
            instants = [datetime.fromisoformat(d + "T09:30:00-05:00").timestamp()
                        for d in ("2026-11-25", "2026-11-27")]
            value = {"meta": {"symbol": symbol, "currency": "USD", "exchangeTimezoneName": US_ZONE.key},
                     "timestamp": instants, "indicators": {"quote": [{"close": [100, 110]}]}}
        else:
            zone = ZoneInfo("Asia/Tokyo" if symbol == "^N225" else "Asia/Seoul")
            value = {"meta": {"symbol": symbol, "exchangeTimezoneName": zone.key, "regularMarketTime": capture.timestamp(),
                              "regularMarketPrice": 100, "chartPreviousClose": 99}}
        return json.dumps({"chart": {"result": [value]}}).encode()

    captured = native_source_capture.capture_market_context(day, home=tmp_path, clock=lambda: capture,
                                                          fetch=fetch, calendar=pinned_calendar)
    raw = next(iter(captured["payloads"].values()))
    source = json.loads(raw)
    assert source["us"]["calendar"]["session_close_at"] == "2026-11-27T13:00:00-05:00"
    assert source["date_context"]["US"]["execution_date"] == day
    assert source["date_context"]["US"]["source_session"] == "2026-11-27"
    assert source["date_context"]["A"]["source_close_at"] == "2026-11-27T15:00:00+08:00"
    payload, _, observed_at = native_market_context.build_market_context_payload(
        SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
        day, source, sha256(raw).hexdigest(), capture.astimezone(ZoneInfo("UTC")), calendar=pinned_calendar,
    )
    assert reads == ["2026-11-27", "2026-11-27"]
    assert payload["us_issuer_observations"]["rows"][0]["quote"]["previous_trade_date"] == "2026-11-25"
    assert payload["us_issuer_observations"]["rows"][0]["quote_source"]["recorded_at"] == capture.isoformat()
    assert payload["us_benchmarks"]["us_session_date"] == "20261127"
    assert payload["us_benchmarks"]["rows"][0]["source_asof"] != observed_at
    assert observed_at == capture.astimezone(BEIJING).isoformat()

    source["us"]["calendar"]["session_close_at"] = "2026-11-27T16:00:00-05:00"
    with pytest.raises(ValueError, match="MARKET_CONTEXT_US_SEALED_SESSION_UNBOUND"):
        native_market_context.build_market_context_payload(
            SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
            day, source, sha256(raw).hexdigest(), capture, calendar=pinned_calendar,
        )
