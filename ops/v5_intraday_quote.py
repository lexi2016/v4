"""Isolated V5-41A quote reader and research-only admission gate."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
BASELINE_DATE = "2026-11-27"
PRICE_BASIS = "QFQ_ASOF"
MAX_SYMBOLS = 30
MAX_BYTES = 51_200
STALE_SECONDS = 120
NODE_TOLERANCE_SECONDS = 180
INTRADAY_NODES = {time(9, 45), time(11, 30), time(14, 35)}
MORNING_OPEN, MORNING_CLOSE = time(9, 30), time(11, 30)
AFTERNOON_OPEN, AFTERNOON_CLOSE = time(13), time(15)
SYMBOL = re.compile(r"[0-9]{6}\.(SH|SZ)")
SHA256 = re.compile(r"[0-9a-f]{64}")
FLAGS = {
    "RESEARCH_ONLY": True,
    "production_allowed": False,
    "buy_gate_updated": False,
    "orders_sent": False,
}
CALENDAR_SCHEMA = "v5.intraday.exchange_sessions.v1"
PRICE_PROOF_SCHEMA = "v5.intraday.v4_price_basis_evidence.v1"
INVALIDATION_TEST = "QFQ_DAILY_CLOSE_STRICTLY_BELOW_L2"
NO_PERMISSION = "NO_API_QUOTE_PERMISSION"
UNVERIFIED_BASIS = "PRICE_BASIS_UNVERIFIED"


@dataclass(frozen=True)
class FrozenPins:
    feature_sha256: str
    watchlist_sha256: str
    snapshot_sha256: str

    def fields(self) -> dict[str, str]:
        return {
            "feature_sha256": self.feature_sha256,
            "watchlist_sha256": self.watchlist_sha256,
            "snapshot_sha256": self.snapshot_sha256,
        }


PINS = FrozenPins(
    "f5297f6514c978f1ab9ce849b23eaafacab5e4b86d78d896aef5a831614b5ad6",
    "ae2caa86122e0d3403fc81d0d0b73ddd3c86b19d20d6d07b360b2ceb4620dce5",
    "ab8135c3a3e0a85c2ccaa40712233dfc3c133ba3bd813ddabe82a06053406357",
)


@dataclass(frozen=True)
class Baseline:
    pins: FrozenPins
    generation: str
    observe_date: str
    watchlist_revision: int
    symbols: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class SealedEvidence:
    sha256: str
    document: dict[str, Any]


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def load_sealed(path: Path, expected: str) -> SealedEvidence:
    raw = path.read_bytes()
    if not _is_digest(expected) or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError(f"expected JSON object in {path.name}")
    return SealedEvidence(expected, document)


def _is_price(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _futu_symbol(symbol: str) -> str:
    code, exchange = symbol.split(".")
    return f"{exchange}.{code}"


def _levels(feature: dict, top: dict | None) -> dict:
    # A support or resistance is only a reference. It never substitutes for
    # an owner-published trigger with an explicit comparison rule.
    levels = {
        key: {
            "price": feature[key] if _is_price(feature.get(key)) else None,
            "test": None,
            "status": "FROZEN_REFERENCE" if _is_price(feature.get(key)) else "MISSING_LEVEL",
        }
        for key in ("support", "resistance")
    }
    top_tech = (top or {}).get("technical_structure") or {}
    trigger = top_tech.get("trigger") or feature.get("trigger") or {}
    if not isinstance(trigger, dict):
        raise ValueError("expected an explicit structured frozen trigger")
    trip = trigger.get("test")
    triggered = _is_price(trigger.get("price")) and isinstance(trip, str) and bool(trip)
    levels["trigger"] = {
        "price": trigger.get("price") if triggered else None,
        "test": trip if triggered else None,
        "status": "FROZEN_CONDITION" if triggered else "MISSING_LEVEL",
    }
    invalidation = feature.get("invalidation")
    test = feature.get("invalidation_test")
    if top is not None:
        frozen = top_tech.get("invalidation") or {}
        if frozen.get("price") != invalidation or frozen.get("test") != test:
            raise ValueError(f"frozen invalidation sources disagree for {feature['symbol']}")
    present = _is_price(invalidation) and isinstance(test, str) and bool(test)
    levels["invalidation"] = {
        "price": invalidation if present else None,
        "test": test if present else None,
        "status": "FROZEN_CONDITION" if present else "MISSING_LEVEL",
    }
    return levels


def build_baseline(features: Path, watchlist: Path, snapshot: Path, pins: FrozenPins = PINS) -> Baseline:
    feature = load_sealed(features, pins.feature_sha256).document
    watch = load_sealed(watchlist, pins.watchlist_sha256).document
    snap = load_sealed(snapshot, pins.snapshot_sha256).document
    for doc, expected_date in ((feature, BASELINE_DATE), (watch, BASELINE_DATE), (snap, BASELINE_DATE.replace("-", ""))):
        if doc.get("trade_date") != expected_date or any(
            doc.get(key) is not FLAGS[key] for key in ("RESEARCH_ONLY", "production_allowed", "orders_sent")
        ):
            raise ValueError("frozen baseline date or research boundary mismatch")
    if (
        feature.get("price_basis") != PRICE_BASIS
        or feature.get("status") != "COMPLETE"
        or not _is_digest(feature.get("generation"))
        or feature.get("paired_snapshot_sha256") != pins.snapshot_sha256
        or watch.get("r02_sha256") != pins.feature_sha256
        or watch.get("snapshot_source_sha256") != pins.snapshot_sha256
        or watch.get("snapshot_id") != snap.get("snapshot_id")
    ):
        raise ValueError("frozen baseline lineage or price basis mismatch")
    shortlist = snap["shortlist_top5"]
    top_rows = shortlist["rows"]
    watch_rows = watch["items"]
    if (
        shortlist.get("status") != "COMPLETE"
        or shortlist.get("trade_date") != BASELINE_DATE
        or len(top_rows) != shortlist.get("count") or len(top_rows) != 5
        or len(watch_rows) != watch.get("watchlist_count")
        or type(watch.get("revision")) is not int or watch["revision"] < 1
    ):
        raise ValueError("frozen shortlist or watchlist metadata mismatch")
    observe = date.fromisoformat(shortlist["observe_date"]).isoformat()
    if observe <= BASELINE_DATE:
        raise ValueError("frozen observe date must be later than the baseline")
    top = {row["code"]: row for row in top_rows}
    watched = {row["symbol"]: row for row in watch_rows}
    selected = list(dict.fromkeys([*top, *watched]))
    if (
        len(top) != len(top_rows) or len(watched) != len(watch_rows)
        or not 1 <= len(selected) <= MAX_SYMBOLS
        or any(not isinstance(code, str) or not SYMBOL.fullmatch(code) for code in selected)
    ):
        raise ValueError("invalid, duplicate or excess frozen symbols")
    columns = feature["columns"]
    if len(columns) != len(set(columns)):
        raise ValueError("duplicate feature columns")
    symbol_index = columns.index("symbol")
    corresponding = {}
    for values in feature["rows"]:
        code = values[symbol_index]
        if code in selected:
            if code in corresponding:
                raise ValueError(f"duplicate frozen feature row for {code}")
            corresponding[code] = dict(zip(columns, values, strict=True))
    if corresponding.keys() != set(selected):
        raise ValueError("missing frozen feature row")
    symbols = {}
    for code in selected:
        feature_row = corresponding[code]
        aliases = [source[code].get("name") for source in (top, watched) if code in source]
        if any(name and name != feature_row["name"] for name in aliases) or not _is_price(feature_row.get("close")):
            raise ValueError(f"invalid frozen name or close for {code}")
        symbols[code] = {
            "symbol": code,
            "name": feature_row["name"],
            "membership": [group for group, source in (("TOP5", top), ("WATCHLIST", watched)) if code in source],
            "baseline_qfq_close": feature_row["close"],
            "levels": _levels(feature_row, top.get(code)),
        }
    return Baseline(pins, feature["generation"], observe, watch["revision"], symbols)


def _aware(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        clock = datetime.fromisoformat(value)
    except ValueError:
        return None
    return clock.astimezone(SHANGHAI) if clock.utcoffset() is not None else None


def _source_clock(value: object) -> datetime | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=SHANGHAI)
    except ValueError:
        return None


def _scheduled(value: str, baseline: Baseline) -> datetime:
    result = _aware(value)
    if result is None or result.time() not in INTRADAY_NODES or result.date().isoformat() != baseline.observe_date:
        raise ValueError("scheduled_for must name a frozen-date 09:45, 11:30 or 14:35 Shanghai node")
    return result


def _calendar_open(calendar: SealedEvidence | None, symbol: str, on_day: str) -> bool:
    if not calendar:
        return False
    doc = calendar.document
    if doc.get("schema_version") != CALENDAR_SCHEMA:
        return False
    exchange = symbol.split(".")[1]
    maps = doc.get("sessions")
    sessions = maps.get(exchange) if isinstance(maps, dict) else None
    return type(sessions) is list and on_day in sessions


def _valid_basis(
    proof: SealedEvidence | None, baseline: Baseline, row: dict, collected: datetime, source: datetime,
) -> bool:
    if not proof:
        return False
    doc = proof.document
    trade_day = collected.date().isoformat()
    if (
        doc.get("schema_version") != PRICE_PROOF_SCHEMA
        or doc.get("authority") != "V4_QFQ_ASOF"
        or doc.get("trade_date") != trade_day
        or doc.get("generation") != baseline.generation
        or doc.get("price_basis") != PRICE_BASIS
        or any(doc.get(k) != v for k, v in baseline.pins.fields().items())
    ):
        return False
    by_symbol = doc.get("symbols")
    item = by_symbol.get(row["symbol"]) if isinstance(by_symbol, dict) else None
    if not isinstance(item, dict):
        return False
    checked = _aware(item.get("facts_observed_at"))
    covered = _aware(item.get("actions_coverage_through_at"))
    raw_close = item.get("official_baseline_nominal_close")
    qfq_close = item.get("baseline_qfq_close")
    # No alternate formula. Only the exact unchanged nominal-to-frozen basis
    # can be established by this adapter.
    return (
        item.get("actions_coverage_start_date") == BASELINE_DATE
        and item.get("actions_coverage_end_trade_date") == trade_day
        and checked is not None and covered is not None and source <= covered <= checked <= collected
        and collected - checked <= timedelta(seconds=STALE_SECONDS)
        and isinstance(item.get("corporate_actions"), list) and not item["corporate_actions"]
        and item.get("corporate_action_coverage_complete") is True
        and _is_digest(item.get("corporate_action_source_sha256"))
        and _is_digest(item.get("official_nominal_source_sha256"))
        and _is_digest(item.get("frozen_factor_version"))
        and item.get("current_factor_version") == item["frozen_factor_version"]
        and _is_price(raw_close) and _is_price(qfq_close)
        and raw_close == qfq_close == row["baseline_qfq_close"]
    )


def _permission_error(message: str) -> bool:
    lower = message.lower()
    return (
        any(marker in message for marker in ("无权限", "沒有權限", "无行情权限", "没有权限", "無權限"))
        and any(marker in message for marker in ("行情", "报价", "報價"))
    ) or (
        any(marker in lower for marker in ("no quote permission", "no right to get quote", "no permission to get quote"))
    )


def _observations(levels: dict, price: float) -> list[dict]:
    items = []
    for kind, level in levels.items():
        frozen = level["price"]
        if frozen is None:
            continue
        side = "上方" if price > frozen else "下方" if price < frozen else "达到该位"
        relation = "ABOVE" if price > frozen else "BELOW" if price < frozen else "AT"
        if kind == "invalidation" and level["test"] == INVALIDATION_TEST and price < frozen:
            note = "本次观察达到价格条件，收盘条件尚未评估"
        elif relation == "AT":
            note = "截至该行情时间，价格达到冻结观察位"
        else:
            note = f"截至该行情时间，价格位于冻结观察位{side}"
        items.append({"level": kind, "relation": relation, "note": note})
    return items


def evaluate_quote(
    baseline: Baseline, frozen: dict, quote: dict | None, scheduled: datetime, collected: datetime,
    *, market_state: str | None = None, quote_error: str | None = None,
    calendar: SealedEvidence | None = None, basis: SealedEvidence | None = None,
) -> dict:
    update_time = quote.get("update_time") if quote else None
    source = _source_clock(update_time)
    price = quote.get("last_price") if quote else None
    security = quote.get("sec_status") if quote else None
    suspension = quote.get("suspension") if quote else None
    day = scheduled.date().isoformat()
    row = {
        **frozen,
        "baseline_trade_date": BASELINE_DATE,
        "watchlist_revision": baseline.watchlist_revision,
        "price_basis": PRICE_BASIS,
        "source_at": source.isoformat() if source else None,
        "source_update_time": update_time if isinstance(update_time, str) else None,
        "collected_at": collected.isoformat(),
        "received_at": None,
        "scheduled_for": scheduled.isoformat(),
        "source_price": price if _is_price(price) else None,
        "source_price_basis": "NOMINAL" if _is_price(price) else None,
        "market_state": market_state if isinstance(market_state, str) else None,
        "security_state": security if isinstance(security, str) else None,
        "suspension": suspension if isinstance(suspension, bool) else None,
        "price_basis_evidence_status": "UNVERIFIED",
        "age_seconds": None,
        "node_status": "IN_WINDOW",
        "observations": [],
    }
    delta = (collected - scheduled).total_seconds()
    if abs(delta) > NODE_TOLERANCE_SECONDS:
        row["node_status"] = "LATE" if delta > 0 and collected.date() == scheduled.date() else "MISSING"
    if quote_error:
        row["status"] = quote_error
    elif quote is None:
        row["status"] = "MISSING_QUOTE"
    elif source is None:
        row["status"] = "MISSING_SOURCE_AT"
    elif source > collected:
        row["status"] = "FUTURE_SOURCE_AT"
    elif source.date() != scheduled.date() or collected.date() != scheduled.date():
        row["status"] = "CROSS_TRADE_DATE"
    elif row["node_status"] != "IN_WINDOW":
        row["status"] = row["node_status"]
    elif not _calendar_open(calendar, frozen["symbol"], day):
        row["status"] = "EXCHANGE_SESSION_UNVERIFIED"
    elif suspension is not False or row["security_state"] != "NORMAL":
        row["status"] = "SECURITY_STATE_BLOCKED"
    elif not _is_price(price):
        row["status"] = "MISSING_SOURCE_PRICE"
    else:
        row.update(_session_gate(scheduled, collected, source, row["market_state"]))
        if row["status"] == "ELIGIBLE":
            if not _valid_basis(basis, baseline, frozen, collected, source):
                row["status"] = UNVERIFIED_BASIS
            else:
                row["price_basis_evidence_status"] = "VERIFIED_IDENTITY"
                observations = _observations(frozen["levels"], price)
                row["status"] = "OBSERVED" if observations else "MISSING_LEVEL"
                row["observations"] = observations
    return row


def _session_gate(scheduled: datetime, collected: datetime, source: datetime, state: str | None) -> dict:
    node = scheduled.time()
    src_clock = source.time()
    collected_clock = collected.time()
    if node == MORNING_CLOSE:
        state_matches = (
            (collected_clock <= MORNING_CLOSE and state == "MORNING")
            or (collected_clock >= MORNING_CLOSE and state == "REST")
        )
        source_in_session = MORNING_OPEN <= src_clock <= MORNING_CLOSE
        age = (scheduled - source).total_seconds()
    elif node < MORNING_CLOSE:
        state_matches = state == "MORNING"
        source_in_session = MORNING_OPEN <= src_clock <= MORNING_CLOSE
        age = (collected - source).total_seconds()
    else:
        state_matches = state == "AFTERNOON"
        source_in_session = AFTERNOON_OPEN <= src_clock <= AFTERNOON_CLOSE
        age = (collected - source).total_seconds()
    if not state_matches or not source_in_session:
        return {"status": "MARKET_STATE_BLOCKED", "age_seconds": None}
    return {"status": "ELIGIBLE" if 0 <= age <= STALE_SECONDS else "STALE_QUOTE", "age_seconds": age}


@dataclass(frozen=True)
class QuoteBatch:
    collected: datetime
    quotes: dict[str, dict]
    market_states: dict[str, str]
    source: dict
    error: str | None = None


def _probe(evidence: SealedEvidence) -> QuoteBatch:
    doc = evidence.document
    collected, requested = _aware(doc.get("collected_at")), _aware(doc.get("requested_at"))
    ret, error, tested = doc.get("ret"), doc.get("error"), doc.get("symbols")
    if (
        doc.get("api") != "get_market_snapshot" or type(ret) is not int or ret == 0
        or not isinstance(error, str) or not _permission_error(error) or doc.get("orders_sent") is not False
        or not isinstance(tested, list) or len(tested) == 0
        or any(not isinstance(x, str) or not re.fullmatch(r"(SH|SZ)\.[0-9]{6}", x) for x in tested)
        or collected is None or requested is None or collected < requested
    ):
        raise ValueError("probe evidence does not establish a native quote permission denial")
    return QuoteBatch(
        collected, {}, {},
        {"scope": "PERMISSION_PROBE_EVIDENCE", "provider": "FUTU_OPEND", "receipt_sha256": evidence.sha256,
         "provider_return_code": ret, "provider_error": error[:700], "requested_symbols": tested,
         "requested_at": requested.isoformat(), "sdk_version": doc.get("sdk")},
        NO_PERMISSION,
    )


def _by_code(frame: Any, requested_codes: set[str]) -> dict[str, dict]:
    records = frame.to_dict(orient="records")
    counts = Counter(row.get("code") for row in records)
    return {
        row["code"]: row for row in records
        if row.get("code") in requested_codes and counts[row["code"]] == 1
    }


def collect_opend(symbols: list[str]) -> QuoteBatch:
    from futu import OpenQuoteContext, RET_OK, __version__

    codes = [_futu_symbol(symbol) for symbol in symbols]
    requested = datetime.now(SHANGHAI)
    source = {
        "scope": "NATIVE_SNAPSHOT", "provider": "FUTU_OPEND", "requested_symbols": codes,
        "requested_at": requested.isoformat(), "sdk_version": __version__,
    }
    ctx = OpenQuoteContext(host="127.0.0.1", port=11111)
    try:
        ret, data = ctx.get_market_snapshot(codes)
        collected = datetime.now(SHANGHAI)
        source["provider_return_code"] = ret
        if ret != RET_OK:
            error = str(data)
            source["provider_error"] = error[:700]
            reason = NO_PERMISSION if _permission_error(error) else "QUOTE_SOURCE_ERROR"
            return QuoteBatch(collected, {}, {}, source, reason)
        quotes = _by_code(data, set(codes))
        ret_state, state_data = ctx.get_market_state(codes)
        source["market_state_checked_at"] = datetime.now(SHANGHAI).isoformat()
        source["market_state_return_code"] = ret_state
        states = {}
        if ret_state == RET_OK:
            states = {code: item.get("market_state") for code, item in _by_code(state_data, set(codes)).items()}
        return QuoteBatch(collected, quotes, states, source)
    finally:
        ctx.close()


def build_sample(
    baseline: Baseline, batch: QuoteBatch, scheduled: datetime,
    *, calendar: SealedEvidence | None = None, basis: SealedEvidence | None = None,
) -> dict:
    rows = []
    for symbol, frozen in baseline.symbols.items():
        code = _futu_symbol(symbol)
        row = evaluate_quote(
            baseline, frozen, batch.quotes.get(code), scheduled, batch.collected,
            market_state=batch.market_states.get(code), quote_error=batch.error, calendar=calendar, basis=basis,
        )
        rows.append(row)
    return {
        "schema_version": "v5.intraday.quote_sample.v1",
        "status": batch.error or "COLLECTED",
        "trade_date": scheduled.date().isoformat(),
        "scheduled_for": scheduled.isoformat(),
        "collected_at": batch.collected.isoformat(),
        "received_at": None,
        "baseline_trade_date": BASELINE_DATE,
        "watchlist_revision": baseline.watchlist_revision,
        "price_basis": PRICE_BASIS,
        "daily_close_evaluated": False,
        "baseline_hashes": baseline.pins.fields(),
        "generation": baseline.generation,
        "calendar_sha256": calendar.sha256 if calendar else None,
        "basis_proof_sha256": basis.sha256 if basis else None,
        "source": batch.source,
        "symbol_count": len(rows),
        "status_counts": dict(Counter(row["status"] for row in rows)),
        **FLAGS,
        "rows": rows,
    }


def encode_sample(doc: dict) -> bytes:
    if not 1 <= len(doc["rows"]) == doc["symbol_count"] <= MAX_SYMBOLS:
        raise ValueError("intraday sample symbol limit exceeded")
    raw = (json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError(f"UTF-8 sample exceeds {MAX_BYTES} bytes ({len(raw)} actual)")
    return raw


def _optional_evidence(path: Path | None, digest: str | None) -> SealedEvidence | None:
    if (path is None) != (digest is None):
        raise ValueError("an evidence path and expected SHA-256 must be supplied together")
    return load_sealed(path, digest) if path is not None else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("features", "watchlist", "snapshot", "output"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--scheduled-for", required=True)
    for option in ("probe-receipt", "calendar", "basis-proof"):
        parser.add_argument(f"--{option}", type=Path)
    for option in ("probe", "calendar", "basis-proof"):
        parser.add_argument(f"--{option}-sha256")
    args = parser.parse_args()
    try:
        baseline = build_baseline(args.features, args.watchlist, args.snapshot)
        scheduled = _scheduled(args.scheduled_for, baseline)
        probe = _optional_evidence(args.probe_receipt, args.probe_sha256)
        calendar = _optional_evidence(args.calendar, args.calendar_sha256)
        basis = _optional_evidence(args.basis_proof, args.basis_proof_sha256)
        batch = _probe(probe) if probe else collect_opend(list(baseline.symbols))
        doc = build_sample(baseline, batch, scheduled, calendar=calendar, basis=basis)
        raw = encode_sample(doc)
        with args.output.open("xb") as output:
            output.write(raw)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps({
        "status": doc["status"], "symbols": doc["symbol_count"], "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(), "status_counts": doc["status_counts"],
    }, separators=(",", ":")))


if __name__ == "__main__":
    main()
