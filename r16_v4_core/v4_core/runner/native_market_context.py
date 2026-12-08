"""Attach exact observation-day market evidence to an isolated workbench input."""

from dataclasses import asdict
from datetime import datetime, time, timedelta
import json
import math
from pathlib import Path
import re
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import SessionCalendar, US_CALENDAR_URL, US_ZONE
from v4_core.contracts.workbench import CONTEXT_ROLE, CONTEXT_SLOT, KIND, ROLE, SAFETY_FLAGS, SLOT
from v4_core.contracts.workflows import SHA256, ZONE, aware_timestamp, safe_record, timestamp
from v4_core.publications import NativePublications
from v4_core.runner.native_capture import _object, _read_local
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.native_workbench import _number

_ASIA_ZONES = {"^N225": "Asia/Tokyo", "^KS11": "Asia/Seoul", "^KQ11": "Asia/Seoul"}
_US_SYMBOLS = (".DJI", ".SPX", ".IXIC")
_ISSUER_RELATION_HOSTS = {
    "data.alibabagroup.com", "www.prnewswire.com", "ir.baidu.com", "ir.jd.com",
    "ir.trip.com", "www.sec.gov", "www.hkexnews.hk", "www1.hkexnews.hk",
}


def _read_source_bytes(root, day, ref, *, suffixes=(".json",)):
    local = Path(ref["path"])
    if local.name != str(local):
        raise ValueError("MARKET_CONTEXT_SOURCE_PATH_INVALID")
    source = _read_local(root, local.name, ref["sha256"], suffixes=suffixes)
    return source, {"path": f"/native_inputs/{day}/staged/{local.name}", "sha256": ref["sha256"]}


def _read_source(root, day, ref):
    source, artifact = _read_source_bytes(root, day, ref)
    return _object(source), artifact


def _us_benchmarks(root, day, source, now, input_artifact, *, sealed_calendar: SessionCalendar | None = None,
                   historical_replay: bool = False, owner_calendar: SessionCalendar | None = None):
    calendar = source["calendar"]
    raw_calendar, calendar_ref = _read_source_bytes(root, day, calendar)
    closed = datetime.fromisoformat(calendar["session_close_at"])
    calendar_at = aware_timestamp(calendar["recorded_at"])
    if (calendar.get("source_url") != US_CALENDAR_URL or closed.utcoffset() is None
            or closed.astimezone(US_ZONE).isoformat() != closed.isoformat()
            or not closed <= calendar_at <= now or calendar_at.date().isoformat() != day):
        raise ValueError("MARKET_CONTEXT_US_CALENDAR_UNBOUND")
    if sealed_calendar is not None:
        session = sealed_calendar.latest_completed("US", calendar_at)
        if (calendar_ref["sha256"] != sealed_calendar.sha256 or raw_calendar != sealed_calendar.raw
                or closed != session.close_at):
            raise ValueError("MARKET_CONTEXT_US_SEALED_SESSION_UNBOUND")
    elif (closed.time() != time(16) or closed.weekday() > 4
          or (closed + timedelta(minutes=15)).astimezone(ZONE).date().isoformat() != day
          or b"Core Trading Session: 9:30 a.m. to 4:00 p.m. ET" not in raw_calendar
          or b"hours-calendars" not in raw_calendar):
        # Historical v1 packets predate sealed multi-year evidence.
        raise ValueError("MARKET_CONTEXT_US_CALENDAR_UNBOUND")
    benchmarks = source["benchmarks"]
    if set(benchmarks) != set(_US_SYMBOLS):
        raise ValueError("MARKET_CONTEXT_US_BENCHMARK_SCOPE_INVALID")
    earliest_capture = calendar_at if sealed_calendar is not None else closed
    rows = []
    for symbol in _US_SYMBOLS:
        ref = benchmarks[symbol]
        raw, artifact = _read_source_bytes(root, day, ref)
        source_url = f"https://www.futunn.com/index/{symbol}-US"
        captured = aware_timestamp(ref["recorded_at"])
        marker = "window.__INITIAL_STATE__="
        html = raw.decode("utf-8")
        close_label = "已收盘" in html
        if (ref.get("source_url") != source_url or marker not in html
                or not earliest_capture <= captured <= now or captured.date().isoformat() != day):
            raise ValueError("MARKET_CONTEXT_US_FUTU_SOURCE_INVALID")
        if not close_label:
            if not historical_replay or sealed_calendar is None or html.count(marker) != 1:
                raise ValueError("MARKET_CONTEXT_US_FUTU_SOURCE_INVALID")
            if owner_calendar is None:
                owner_calendar = SessionCalendar.from_runtime()
            owner_calendar.require_native()
            if owner_calendar.sha256 != calendar_ref["sha256"] or owner_calendar.raw != raw_calendar:
                raise ValueError("MARKET_CONTEXT_US_OWNER_CALENDAR_UNBOUND")
            next_open = owner_calendar.next_session("US", session.date).open_at
            if next_open is None or captured >= next_open:
                raise ValueError("MARKET_CONTEXT_US_FUTU_SOURCE_INVALID")
        state, _ = json.JSONDecoder().raw_decode(html.split(marker, 1)[1].lstrip())
        stock = state["stock_info"]
        if not close_label and stock.get("market_status_text") != "未开盘":
            raise ValueError("MARKET_CONTEXT_US_FUTU_SOURCE_INVALID")
        matches = [row for row in state["index_quote"]["indexQuotes"] if row.get("stockCode") == symbol]
        if (stock.get("marketLabel") != "US" or stock.get("stockCode") != symbol or len(matches) != 1
                or matches[0].get("marketLabel") != "US" or type(matches[0].get("time")) is not int):
            raise ValueError("MARKET_CONTEXT_US_FUTU_IDENTITY_MISMATCH")
        row = matches[0]
        stamp = datetime.fromtimestamp(row["time"] / 1000, US_ZONE)
        value = _number(float(row["priceNominal"]), positive=True)
        previous = _number(float(row["priceLastClose"]), positive=True)
        change = float(row["changeRatio"].removesuffix("%"))
        if not math.isfinite(change) or stamp != closed or abs((value / previous - 1) * 100 - change) > 0.015:
            raise ValueError("MARKET_CONTEXT_US_FUTU_CLOSE_MISMATCH")
        rows.append({"symbol": symbol, "status": "DATED_CLOSE", "provider": "Futunn", "value": value,
                     "previous_close": previous, "change_pct": change, "source_url": source_url,
                     "session_date": closed.strftime("%Y%m%d"), "timezone": US_ZONE.key,
                     "source_asof": closed.isoformat(), "read_at": captured.isoformat(),
                     "raw_sha256": artifact["sha256"], "raw_ref": artifact})
    recorded = max([calendar_at, *(aware_timestamp(row["read_at"]) for row in rows)]).isoformat()
    return {"schema": "V4_WORKBENCH_US_BENCHMARKS_V1", "status": "DATED_US_BENCHMARKS", "observation_date": day,
            "us_session_date": closed.strftime("%Y%m%d"), "session_close_at": closed.isoformat(),
            "provider": "Futunn", "recorded_at": recorded, "market_context_research_date": day.replace("-", ""),
            "rows": rows, "calendar_ref": {**calendar_ref, "source_url": US_CALENDAR_URL},
            "raw_ref": input_artifact, **SAFETY_FLAGS}


def _asia_quote(root, day, code, ref, now):
    raw, artifact = _read_source(root, day, ref)
    meta = raw["chart"]["result"][0]["meta"]
    zone = _ASIA_ZONES[code]
    url = urlparse(ref["source_url"])
    if (meta["symbol"] != code or meta["exchangeTimezoneName"] != zone or url.scheme != "https"
            or url.hostname not in {"finance.yahoo.com", "query1.finance.yahoo.com", "query2.finance.yahoo.com"}
            or unquote(url.path).rstrip("/").split("/")[-1] != code):
        raise ValueError("MARKET_CONTEXT_ASIA_SOURCE_IDENTITY_INVALID")
    stamp = datetime.fromtimestamp(meta["regularMarketTime"], ZoneInfo(zone))
    captured = aware_timestamp(ref["recorded_at"])
    if stamp.date().isoformat() != day or not stamp <= captured <= now or captured.date().isoformat() != day:
        raise ValueError("MARKET_CONTEXT_ASIA_DATE_MISMATCH")
    value = _number(meta["regularMarketPrice"], positive=True)
    previous = _number(meta["chartPreviousClose"], positive=True)
    return {"symbol": code, "source_asof": stamp.isoformat(), "recorded_at": captured.isoformat(), "value": value,
            "previous_close": previous, "change_pct": (value / previous - 1) * 100, "timezone": zone,
            "raw_sha256": artifact["sha256"], "raw_ref": artifact, "source_url": ref["source_url"]}


def _a_quotes(root, day, ref, symbols, now):
    raw, artifact = _read_source(root, day, ref)
    observed = aware_timestamp(raw["observed_at"])
    if (raw.get("source") != "FUTU_OPENAPI_GET_MARKET_SNAPSHOT" or raw.get("status") != 0
            or observed.date().isoformat() != day or observed > now or not isinstance(raw.get("rows"), list)):
        raise ValueError("MARKET_CONTEXT_A_SOURCE_IDENTITY_INVALID")
    quotes = {}
    for item in raw["rows"]:
        exchange, ticker = item["code"].split(".", 1)
        symbol = f"{ticker}.{exchange}"
        if symbol not in symbols or symbol in quotes:
            raise ValueError("MARKET_CONTEXT_A_QUOTE_SCOPE_MISMATCH")
        tick = datetime.fromisoformat(item["update_time"]).replace(tzinfo=ZONE)
        if tick.date().isoformat() != day or not 0 <= (observed - tick).total_seconds() <= 120:
            raise ValueError("MARKET_CONTEXT_A_QUOTE_DATE_MISMATCH")
        price = _number(item["last_price"], positive=True)
        previous = _number(item["prev_close_price"], positive=True)
        quotes[symbol] = {"symbol": symbol, "status": "CURRENT_VISIBLE_FIELDS_CHECKED", "currency": "CNY",
                          "price": price, "change_percent_source": (price / previous - 1) * 100,
                          "percent_change_rank_eligible": True, "amount_source": _number(item["turnover"]),
                          "comparable_volume_shares": _number(item["volume"]), "volume_rank_eligible": True,
                          "source_asof": tick.isoformat(), "observed_at_upper_bound": observed.isoformat()}
    return {"rows": list(quotes.values()), "recorded_at": observed.isoformat(), "source_ref": artifact}


def _issuer_observations(root, day, source, benchmarks, now, *, sealed_calendar: SessionCalendar | None = None):
    """Bind quoted US issuers to the same completed US session as the panel."""
    if not benchmarks or source.get("session_date", "").replace("-", "") != benchmarks["us_session_date"]:
        raise ValueError("WORKBENCH_ISSUER_US_SESSION_UNBOUND")
    session = trade_date(source["session_date"])
    captured = aware_timestamp(source["captured_at"])
    if not aware_timestamp(benchmarks["session_close_at"]) <= captured <= now or captured.date().isoformat() != day:
        raise ValueError("WORKBENCH_ISSUER_CAPTURE_TIME_INVALID")
    items = source["rows"]
    if not isinstance(items, list) or not 1 <= len(items) <= 48:
        raise ValueError("WORKBENCH_ISSUER_SCOPE_INVALID")
    rows, seen = [], set()
    for row in items:
        us, hk = row["us_symbol"], row["hk_symbol"]
        if (not isinstance(us, str) or not re.fullmatch(r"[A-Z][A-Z.]{0,9}", us)
                or not isinstance(hk, str) or not re.fullmatch(r"[0-9]{5}\.HK", hk)
                or hk in seen or row.get("relation_type") != "SAME_ISSUER_CROSS_LISTING"
                or not isinstance(row.get("name"), str) or not row["name"].strip()):
            raise ValueError("WORKBENCH_ISSUER_IDENTITY_OR_RELATION_INVALID")
        seen.add(hk)
        relation, quote = row["relation_source"], row["quote_source"]
        relation_url, quote_url = urlparse(relation["url"]), urlparse(quote["url"])
        if (relation_url.scheme != "https" or relation_url.netloc not in _ISSUER_RELATION_HOSTS
                or trade_date(relation["published_date"]) > session or quote_url.scheme != "https"
                or quote_url.netloc not in {"query1.finance.yahoo.com", "query2.finance.yahoo.com"}
                or unquote(quote_url.path) != f"/v8/finance/chart/{us}"):
            raise ValueError("WORKBENCH_ISSUER_SOURCE_IDENTITY_INVALID")
        raw_relation, relation_ref = _read_source_bytes(root, day, relation, suffixes=(".pdf", ".html"))
        raw_quote, quote_ref = _read_source(root, day, quote)
        if not raw_relation:
            raise ValueError("WORKBENCH_ISSUER_RELATION_SOURCE_EMPTY")
        encoded = raw_quote["chart"]["result"][0]
        meta = encoded["meta"]
        if meta.get("symbol") != us or meta.get("currency") != "USD" or meta.get("exchangeTimezoneName") != US_ZONE.key:
            raise ValueError("WORKBENCH_ISSUER_QUOTE_IDENTITY_INVALID")
        closes = encoded["indicators"]["quote"][0]["close"]
        stamped = [(datetime.fromtimestamp(t, US_ZONE).date().isoformat(), close)
                   for t, close in zip(encoded["timestamp"], closes, strict=True)]
        if (len(stamped) < 2 or [x[0] for x in stamped] != sorted({x[0] for x in stamped})
                or stamped[-1][0] != session):
            raise ValueError("WORKBENCH_ISSUER_QUOTE_DATE_UNBOUND")
        if sealed_calendar is not None:
            previous_session = sealed_calendar.previous_session("US", session)
            quote_at = aware_timestamp(quote["recorded_at"])
            if ([stamp for stamp, _ in stamped] != [previous_session.date, session]
                    or not aware_timestamp(benchmarks["session_close_at"]) <= quote_at <= captured
                    or quote_at.date().isoformat() != day):
                raise ValueError("WORKBENCH_ISSUER_QUOTE_SESSION_UNBOUND")
            quote_ref["recorded_at"] = quote["recorded_at"]
        close = _number(stamped[-1][1], positive=True)
        previous = _number(stamped[-2][1], positive=True)
        declared = row["quote"]
        if (declared.get("trade_date") != session or declared.get("currency") != "USD"
                or not math.isclose(close, _number(declared["close"], positive=True), abs_tol=1e-6)
                or not math.isclose(previous, _number(declared["previous_close"], positive=True), abs_tol=1e-6)):
            raise ValueError("WORKBENCH_ISSUER_QUOTE_VALUES_UNBOUND")
        rows.append({"us_symbol": us, "hk_symbol": hk, "name": row["name"], "relation_type": row["relation_type"],
                     "relation_source": {**relation_ref, "url": relation["url"], "published_date": relation["published_date"]},
                     "quote_source": {**quote_ref, "url": quote["url"]},
                     "quote": {"close": close, "previous_close": previous, "trade_date": session,
                               "previous_trade_date": stamped[-2][0], "currency": "USD",
                               "change_pct": (close / previous - 1) * 100}})
    return {"schema": "v4.native_workbench_us_issuer_observations.v1", "session_date": session,
            "session_close_at": benchmarks["session_close_at"], "captured_at": captured.isoformat(),
            "rows": rows, **SAFETY_FLAGS}


def build_market_context_payload(cfg, day, source, input_sha, now, *, calendar: SessionCalendar | None = None,
                                 historical_replay: bool = False):
    """Validate exact observation evidence; the legacy contract is isolated to backfill."""
    day = trade_date(day)
    require_capture_config(cfg, day, roles=frozenset({CONTEXT_ROLE}))
    if not isinstance(input_sha, str) or not SHA256.fullmatch(input_sha):
        raise ValueError("MARKET_CONTEXT_INPUT_SHA256_INVALID")
    root = cfg.data_dir / "native_inputs" / day / "staged"
    legacy = source.get("schema") == "v4.native_workbench_market_context_input.v1"
    if legacy and not historical_replay:
        raise ValueError("MARKET_CONTEXT_HISTORICAL_REPLAY_REQUIRED")
    now = aware_timestamp(now.isoformat())
    if ((not legacy and source.get("schema") != "v4.native_workbench_market_context_input.v2")
            or source.get("trade_date") != day or source.get("RESEARCH_ONLY") is not True
            or not safe_record(source) or now.date().isoformat() != day):
        raise ValueError("MARKET_CONTEXT_INPUT_SCOPE_INVALID")
    source_date = trade_date(source["source_date"])
    publications = NativePublications(cfg.data_dir, cfg.logs_dir)
    workbench = publications.read(source_date, KIND, SLOT)
    if (not workbench or workbench["payload"]["observation_date"] != day
            or workbench["input_sha256"] != source.get("workbench_input_sha256")):
        raise ValueError("MARKET_CONTEXT_WORKBENCH_NOT_BOUND")
    asia = source.get("asia", {})
    if not set(asia) <= _ASIA_ZONES.keys():
        raise ValueError("MARKET_CONTEXT_ASIA_SCOPE_INVALID")
    quotes = {code: _asia_quote(root, day, code, ref, now) for code, ref in asia.items()}
    us = None
    date_context = None
    owner_calendar = calendar
    ref = source.get("us")
    if not legacy:
        if not isinstance(ref, dict):
            raise ValueError("MARKET_CONTEXT_DATE_CONTEXT_UNBOUND")
        if calendar is None:
            if historical_replay:
                calendar_raw, archived_ref = _read_source_bytes(root, day, ref["calendar"])
                calendar = SessionCalendar.from_bytes(calendar_raw, archived_ref["sha256"])
            else:
                calendar = SessionCalendar.from_runtime()
        if not historical_replay:
            calendar.require_native()
        observed = timestamp(ref["calendar"]["recorded_at"], day)
        us_session = calendar.latest_completed("US", observed)
        next_us = calendar.next_session("US", us_session.date)
        a_context = calendar.date_context("A", observed, observation_session=day)
        us_context = calendar.date_context("US", observed, observation_session=next_us.date)
        date_context = {"A": asdict(a_context), "US": asdict(us_context)}
        if source.get("date_context") != date_context or a_context.source_session != source_date:
            raise ValueError("MARKET_CONTEXT_DATE_CONTEXT_UNBOUND")
    if ref:
        us = _us_benchmarks(root, day, ref, now, {"path": f"/native_inputs/{day}/staged/{input_sha}.json",
                                                "sha256": input_sha},
                            sealed_calendar=None if legacy else calendar, historical_replay=historical_replay,
                            owner_calendar=owner_calendar)
    issuers = None
    if ref := source.get("us_issuer_observations"):
        if not legacy or "path" in ref:
            ref, _ = _read_source(root, day, ref)
            if ref.get("schema") != "v4.native_workbench_us_issuer_observations_input.v1" or not safe_record(ref):
                raise ValueError("WORKBENCH_ISSUER_INPUT_CONTRACT_INVALID")
        issuers = _issuer_observations(root, day, ref, us, now, sealed_calendar=None if legacy else calendar)
    observation = None
    if ref := source.get("a_quotes"):
        observation = _a_quotes(root, day, ref, {row["symbol"] for row in workbench["payload"]["rows"]}, now)
    captures = [quote["recorded_at"] for quote in quotes.values()]
    if us:
        captures.append(us["recorded_at"])
    if observation:
        captures.append(observation["recorded_at"])
    if issuers:
        captures.append(issuers["captured_at"])
    if not captures:
        raise ValueError("MARKET_CONTEXT_NO_VERIFIED_SOURCES")
    observed_at = max(captures, key=aware_timestamp)
    payload = {"schema": "v4.native_workbench_market_context.v1", "source_date": source_date, "observation_date": day,
               "workbench_input_sha256": workbench["input_sha256"], "asia": quotes, "a_observation": observation,
               **SAFETY_FLAGS}
    if date_context:
        payload["date_context"] = date_context
    if us:
        payload["us_benchmarks"] = us
    if issuers:
        payload["us_issuer_observations"] = issuers
    details = {"status": "READY", "trade_date": day,
               "indexes": list(_US_SYMBOLS if us else ()) + sorted(quotes),
               "quote_count": len(observation["rows"]) if observation else 0, **SAFETY_FLAGS}
    return payload, details, observed_at


def materialize_market_context(cfg, day, input_sha, *, clock=None):
    day = trade_date(day)
    require_capture_config(cfg, day, roles=frozenset({ROLE}))
    if not isinstance(input_sha, str) or not SHA256.fullmatch(input_sha):
        raise ValueError("MARKET_CONTEXT_INPUT_SHA256_INVALID")
    root = cfg.data_dir / "native_inputs" / day / "staged"
    source = _object(_read_local(root, f"{input_sha}.json", input_sha))
    now = datetime.now(ZONE) if clock is None else clock
    payload, details, observed_at = build_market_context_payload(
        cfg, day, source, input_sha, now, historical_replay=True,
    )
    publications = NativePublications(cfg.data_dir, cfg.logs_dir)
    result = publications.publish(day, KIND, CONTEXT_SLOT, payload, input_sha256=input_sha, observed_at=observed_at,
                                  mode="BACKFILL", run_id=f"market-context-{input_sha[:16]}", executed_at=now.isoformat())
    if result["payload"] != payload or result["input_sha256"] != input_sha:
        raise ValueError("MARKET_CONTEXT_ACTIVE_PUBLICATION_CONFLICT")
    return {**details, "publication_id": result["publication_id"]}
