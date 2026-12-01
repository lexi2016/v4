"""Attach exact observation-day market evidence to an isolated workbench input."""

from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workbench import CONTEXT_SLOT, KIND, ROLE, SAFETY_FLAGS, SLOT
from v4_core.contracts.workflows import SHA256, ZONE, aware_timestamp, safe_record
from v4_core.publications import NativePublications
from v4_core.runner.native_capture import _object, _read_local
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.native_workbench import _number

_ASIA_ZONES = {"^N225": "Asia/Tokyo", "^KS11": "Asia/Seoul", "^KQ11": "Asia/Seoul"}


def _read_source(root, day, ref):
    local = Path(ref["path"])
    if local.name != str(local):
        raise ValueError("MARKET_CONTEXT_SOURCE_PATH_INVALID")
    source = _object(_read_local(root, local.name, ref["sha256"]))
    return source, {"path": f"/native_inputs/{day}/staged/{local.name}", "sha256": ref["sha256"]}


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


def materialize_market_context(cfg, day, input_sha, *, clock=None):
    day = trade_date(day)
    require_capture_config(cfg, day, roles=frozenset({ROLE}))
    if not isinstance(input_sha, str) or not SHA256.fullmatch(input_sha):
        raise ValueError("MARKET_CONTEXT_INPUT_SHA256_INVALID")
    root = cfg.data_dir / "native_inputs" / day / "staged"
    source = _object(_read_local(root, f"{input_sha}.json", input_sha))
    now = datetime.now(ZONE) if clock is None else clock
    if (source.get("schema") != "v4.native_workbench_market_context_input.v1" or source.get("trade_date") != day
            or source.get("RESEARCH_ONLY") is not True or not safe_record(source) or now.date().isoformat() != day):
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
    observation = None
    if ref := source.get("a_quotes"):
        observation = _a_quotes(root, day, ref, {row["symbol"] for row in workbench["payload"]["rows"]}, now)
    captures = [quote["recorded_at"] for quote in quotes.values()]
    if observation:
        captures.append(observation["recorded_at"])
    if not captures:
        raise ValueError("MARKET_CONTEXT_NO_VERIFIED_SOURCES")
    observed_at = max(captures, key=aware_timestamp)
    payload = {"schema": "v4.native_workbench_market_context.v1", "source_date": source_date, "observation_date": day,
               "workbench_input_sha256": workbench["input_sha256"], "asia": quotes, "a_observation": observation,
               **SAFETY_FLAGS}
    result = publications.publish(day, KIND, CONTEXT_SLOT, payload, input_sha256=input_sha, observed_at=observed_at,
                                  mode="BACKFILL", run_id=f"market-context-{input_sha[:16]}", executed_at=now.isoformat())
    if result["payload"] != payload or result["input_sha256"] != input_sha:
        raise ValueError("MARKET_CONTEXT_ACTIVE_PUBLICATION_CONFLICT")
    return {"status": "READY", "trade_date": day, "publication_id": result["publication_id"],
            "indexes": sorted(quotes), "quote_count": len(observation["rows"]) if observation else 0, **SAFETY_FLAGS}
