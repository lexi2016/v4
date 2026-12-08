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
    BEIJING, CALENDAR_SCHEMA, NATIVE_CALENDAR_SCHEMA, US_ZONE, CalendarCoverageError, SessionCalendar,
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


@pytest.mark.parametrize(("historical_replay", "preopen"),
                         [(False, False), (True, False), (True, True)],
                         ids=["native-v2", "archived-v1", "sealed-preopen-backfill"])
def test_context_carries_early_us_close_separately_from_a_and_capture_date(tmp_path, monkeypatch, native_calendar,
                                                                        pinned_calendar, historical_replay, preopen):
    calendar = pinned_calendar if historical_replay and not preopen else native_calendar
    day = "2026-11-30"
    capture = datetime.fromisoformat(f"{day}T08:30:08+08:00")
    us = calendar.session("US", "2026-11-27")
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
            stock = {"marketLabel": "US", "stockCode": symbol,
                     "market_status_text": "未开盘" if preopen else "已收盘"}
            quote = {**stock, "time": int(us.close_at.timestamp() * 1_000),
                     "priceNominal": "110", "priceLastClose": "100", "changeRatio": "10.00%"}
            state = {"stock_info": stock, "index_quote": {"indexQuotes": [quote]}}
            return ("window.__INITIAL_STATE__=" + json.dumps(state, ensure_ascii=False)).encode()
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
                                                          fetch=fetch, calendar=calendar)
    raw = next(iter(captured["payloads"].values()))
    source = json.loads(raw)
    assert source["us"]["calendar"]["session_close_at"] == "2026-11-27T13:00:00-05:00"
    assert source["date_context"]["US"]["execution_date"] == day
    assert source["date_context"]["US"]["source_session"] == "2026-11-27"
    assert source["date_context"]["A"]["source_close_at"] == "2026-11-27T15:00:00+08:00"
    if preopen:
        other_raw = calendar.raw + b"\n"
        other_owner = SessionCalendar.from_bytes(other_raw, sha256(other_raw).hexdigest(), require_v2=True)
        with monkeypatch.context() as owner_pin:
            owner_pin.setattr(SessionCalendar, "from_runtime", lambda: other_owner)
            with pytest.raises(ValueError, match="MARKET_CONTEXT_US_OWNER_CALENDAR_UNBOUND"):
                native_market_context.build_market_context_payload(
                    SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
                    day, source, sha256(raw).hexdigest(), capture, historical_replay=True,
                )
        assert reads.pop() == "2026-11-27"
        monkeypatch.setattr(SessionCalendar, "from_runtime", lambda: calendar)
    payload, _, observed_at = native_market_context.build_market_context_payload(
        SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
        day, source, sha256(raw).hexdigest(), capture.astimezone(ZoneInfo("UTC")),
        calendar=None if historical_replay else calendar, historical_replay=historical_replay,
    )
    assert reads == ["2026-11-27", "2026-11-27"]
    assert payload["us_issuer_observations"]["rows"][0]["quote"]["previous_trade_date"] == "2026-11-25"
    assert payload["us_issuer_observations"]["rows"][0]["quote_source"]["recorded_at"] == capture.isoformat()
    assert payload["us_benchmarks"]["us_session_date"] == "20261127"
    assert payload["us_benchmarks"]["rows"][0]["source_asof"] != observed_at
    assert observed_at == capture.astimezone(BEIJING).isoformat()

    if preopen:
        root = tmp_path / "data" / "native_inputs" / day / "staged"
        ref = source["us"]
        digest = sha256(raw).hexdigest()
        input_ref = {"sha256": digest}
        with pytest.raises(ValueError, match="MARKET_CONTEXT_US_FUTU_SOURCE_INVALID"):
            native_market_context._us_benchmarks(root, day, ref, capture, input_ref, sealed_calendar=calendar)
        with pytest.raises(ValueError, match="MARKET_CONTEXT_US_FUTU_SOURCE_INVALID"):
            native_market_context.build_market_context_payload(
                SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
                day, source, digest, capture, calendar=calendar,
            )
        opened = calendar.next_session("US", us.date).open_at.astimezone(BEIJING)
        stale = deepcopy(ref)
        stale["benchmarks"][".DJI"]["recorded_at"] = opened.isoformat()
        with pytest.raises(ValueError, match="MARKET_CONTEXT_US_FUTU_SOURCE_INVALID"):
            native_market_context._us_benchmarks(
                root, day, stale, opened, input_ref, sealed_calendar=calendar, historical_replay=True,
            )
        for field, replacement, reason in (
            ("market_status_text", "休市", "MARKET_CONTEXT_US_FUTU_SOURCE_INVALID"),
            ("time", 0, "MARKET_CONTEXT_US_FUTU_CLOSE_MISMATCH"),
            ("changeRatio", "0.00%", "MARKET_CONTEXT_US_FUTU_CLOSE_MISMATCH"),
            ("marketLabel", "HK", "MARKET_CONTEXT_US_FUTU_IDENTITY_MISMATCH"),
        ):
            invalid = deepcopy(ref)
            benchmark = invalid["benchmarks"][".DJI"]
            member = root / benchmark["path"]
            prefix, original = member.read_text().split("=", 1)
            state = json.loads(original)
            target = state["stock_info"] if field == "market_status_text" else state["index_quote"]["indexQuotes"][0]
            target[field] = replacement
            bad_raw = (prefix + "=" + json.dumps(state, ensure_ascii=False)).encode()
            bad_sha = sha256(bad_raw).hexdigest()
            name = f"{bad_sha}.json"
            (root / name).write_bytes(bad_raw)
            benchmark.update(path=name, sha256=bad_sha)
            with pytest.raises(ValueError, match=reason):
                native_market_context._us_benchmarks(
                    root, day, invalid, capture, input_ref, sealed_calendar=calendar, historical_replay=True,
                )
    elif historical_replay:
        with pytest.raises(CalendarCoverageError, match="NATIVE_V2_REQUIRED"):
            native_market_context.build_market_context_payload(
                SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
                day, source, sha256(raw).hexdigest(), capture, calendar=calendar,
            )
    source["us"]["calendar"]["session_close_at"] = "2026-11-27T16:00:00-05:00"
    with pytest.raises(ValueError, match="MARKET_CONTEXT_US_SEALED_SESSION_UNBOUND"):
        native_market_context.build_market_context_payload(
            SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs"),
            day, source, sha256(raw).hexdigest(), capture, calendar=calendar, historical_replay=historical_replay,
        )


_NATIVE_AUTHORITIES = {
    "A": ("https://www.sse.com.cn/disclosure/dealinstruc/closed/", "https://one.sse.com.cn/onething/gptz/"),
    "HK": ("https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/calendar.pdf",
           "https://www.hkex.com.hk/en/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market"),
    "HK_CONNECT": ("https://www.hkex.com.hk/-/media/HKEX-Market/Mutual-Market/Stock-Connect/Reference-Materials/Southbound.pdf",
                   "https://www.hkex.com.hk/en/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market"),
    "US": ("https://www.nyse.com/trade/hours-calendars",) * 2,
}
_NATIVE_ZONE_KEYS = {"A": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "HK_CONNECT": "Asia/Hong_Kong",
                     "US": "America/New_York"}


def _explicit_test_year(market, year, dates):
    return {"market": market, "year": year, "timezone": _NATIVE_ZONE_KEYS[market],
            "coverage_start": f"{year}-01-01", "coverage_end": f"{year}-12-31",
            "session_basis": "CONTINUOUS_TRADING_SESSION" if market.startswith("HK") else "CORE_EQUITY_SESSION",
            "authorities": [{"kind": kind, "url": url, "sha256": sha256(url.encode()).hexdigest()}
                            for kind, url in zip(("TRADING_DAYS", "TRADING_HOURS"), _NATIVE_AUTHORITIES[market], strict=True)],
            "sessions": [{"date": day, "open": "0930", "close": close} for day, close in dates]}


def _native_bundle(*entries):
    raw = json.dumps({"schema_version": NATIVE_CALENDAR_SCHEMA, "market_years": list(entries)}).encode()
    return raw, sha256(raw).hexdigest()


@pytest.fixture
def native_calendar(pinned_calendar):
    """Whole-year synthetic launch fixture derived from the historical fixtures only."""
    entries = []
    for market in _NATIVE_AUTHORITIES:
        dates = [(day, pinned_calendar.session(market, day).close_at.strftime("%H%M"))
                 for day in pinned_calendar.session_window(market, "2026-01-01", "2026-12-31")]
        entries.append(_explicit_test_year(market, 2026, dates))
    return SessionCalendar.from_bytes(*_native_bundle(*entries), require_v2=True)


def test_native_binding_rejects_v1_even_with_matching_hash(tmp_path, monkeypatch, pinned_calendar, native_calendar):
    path = tmp_path / "calendar.json"
    monkeypatch.setenv("V4_NATIVE_SESSION_CALENDAR", str(path))
    for calendar in (pinned_calendar, native_calendar):
        path.write_bytes(calendar.raw)
        monkeypatch.setenv("V4_NATIVE_SESSION_CALENDAR_SHA256", calendar.sha256)
        if calendar is pinned_calendar:
            assert SessionCalendar.load(path, calendar.sha256).session("US", "2026-11-27").open_at is None
            with pytest.raises(CalendarCoverageError, match="NATIVE_V2_REQUIRED"):
                SessionCalendar.from_runtime()
        else:
            assert SessionCalendar.from_runtime().session("US", "2026-11-27").open_at.isoformat() == "2026-11-27T09:30:00-05:00"
    monkeypatch.setenv("V4_NATIVE_SESSION_CALENDAR_SHA256", "f" * 64)
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        SessionCalendar.from_runtime()


def test_native_annual_records_are_independent_and_cross_year_only_in_admitted_markets():
    a = _explicit_test_year("A", 2026, [("2026-12-30", "1500")])
    hk = _explicit_test_year("HK", 2026, [("2026-12-29", "1600"), ("2026-12-31", "1200")])
    connect = _explicit_test_year("HK_CONNECT", 2026, [("2026-12-31", "1200")])
    us26 = _explicit_test_year("US", 2026, [("2026-12-31", "1600")])
    us27 = _explicit_test_year("US", 2027, [("2027-01-04", "1600"), ("2027-07-02", "1600")])
    calendar = SessionCalendar.from_bytes(*_native_bundle(a, hk, connect, us26, us27), require_v2=True)
    assert calendar.session("A", "2026-12-31") is None
    assert calendar.session("HK_CONNECT", "2026-12-31").close_at.isoformat() == "2026-12-31T12:00:00+08:00"
    assert calendar.session("HK_CONNECT", "2026-12-29") is None
    assert calendar.session("US", "2027-07-02").open_at.isoformat() == "2027-07-02T09:30:00-04:00"
    context = calendar.date_context("US", datetime.fromisoformat("2027-01-01T06:00:00+08:00"),
                                    observation_session="2027-01-04")
    assert (context.execution_date, context.source_session, context.observation_session) == (
        "2027-01-01", "2026-12-31", "2027-01-04",
    )
    for market in ("A", "HK", "HK_CONNECT"):
        with pytest.raises(CalendarCoverageError, match=f"MARKET_YEAR_UNAVAILABLE:{market}:2027"):
            calendar.next_session(market, "2026-12-31")


@pytest.mark.parametrize("defect, reason", [
    ("sse-as-connect", "V2_AUTHORITY_INVALID"),
    ("hk-as-connect", "V2_AUTHORITY_INVALID"),
    ("unpinned", "V2_AUTHORITY_INVALID"),
    ("missing-open", "STRUCTURE_INVALID"),
    ("inverted-open", "V2_SESSION_INVALID"),
    ("duplicate-date", "V2_SESSION_INVALID"),
    ("partial-year", "V2_ANNUAL_COVERAGE_INVALID"),
    ("duplicate-market-year", "DUPLICATE_MARKET_YEAR"),
])
def test_native_authority_structural_failures(defect, reason):
    record = _explicit_test_year("HK_CONNECT", 2026, [("2026-12-31", "1200")])
    refs, rows = record["authorities"], record["sessions"]
    if defect == "sse-as-connect":
        refs[0]["url"] = _NATIVE_AUTHORITIES["A"][0]
    elif defect == "hk-as-connect":
        refs[0]["url"] = _NATIVE_AUTHORITIES["HK"][0]
    elif defect == "unpinned":
        refs[1]["sha256"] = ""
    elif defect == "missing-open":
        rows[0].pop("open")
    elif defect == "inverted-open":
        rows[0]["open"] = "1300"
    elif defect == "duplicate-date":
        rows.append(rows[0])
    elif defect == "partial-year":
        record["coverage_end"] = "2026-12-30"
    entries = (record, record) if defect == "duplicate-market-year" else (record,)
    with pytest.raises(ValueError, match=reason):
        SessionCalendar.from_bytes(*_native_bundle(*entries), require_v2=True)
