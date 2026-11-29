"""V5-41A deterministic admission tests with synthetic quotes only."""

from copy import deepcopy
from datetime import datetime
import hashlib
import json
import sys
from types import SimpleNamespace

import pytest

from ops import v5_intraday_quote as adapter

CODE = "000400.SZ"
DAY = "2026-11-30"


def clock(at):
    return datetime.fromisoformat(f"{DAY}T{at}+08:00")


@pytest.fixture
def baseline():
    row = {
        "symbol": CODE,
        "name": "许继电气",
        "membership": ["WATCHLIST"],
        "baseline_qfq_close": 26.12,
        "levels": {
            "invalidation": {
                "price": 26.0,
                "test": adapter.INVALIDATION_TEST,
                "status": "FROZEN_CONDITION",
            },
            "trigger": {"price": None, "test": None, "status": "MISSING_LEVEL"},
        },
    }
    return adapter.Baseline(adapter.PINS, "d" * 64, DAY, 1, {CODE: row})


@pytest.fixture
def calendar():
    return adapter.SealedEvidence("c" * 64, {
        "schema_version": adapter.CALENDAR_SCHEMA, "sessions": {"SZ": [DAY]},
    })


@pytest.fixture
def basis(baseline):
    return adapter.SealedEvidence("b" * 64, {
        "schema_version": adapter.PRICE_PROOF_SCHEMA,
        "authority": "V4_QFQ_ASOF",
        "trade_date": DAY,
        "generation": baseline.generation,
        "price_basis": adapter.PRICE_BASIS,
        **baseline.pins.fields(),
        "symbols": {CODE: {
            "actions_coverage_start_date": adapter.BASELINE_DATE,
            "actions_coverage_end_trade_date": DAY,
            "facts_observed_at": f"{DAY}T09:45:00+08:00",
            "actions_coverage_through_at": f"{DAY}T09:44:58+08:00",
            "corporate_actions": [],
            "corporate_action_coverage_complete": True,
            "corporate_action_source_sha256": "e" * 64,
            "official_nominal_source_sha256": "f" * 64,
            "frozen_factor_version": "a" * 64,
            "current_factor_version": "a" * 64,
            "official_baseline_nominal_close": 26.12,
            "baseline_qfq_close": 26.12,
        }},
    })


def quote(at="09:44:58", **changes):
    return {
        "code": "SZ.000400", "update_time": f"{DAY} {at}", "last_price": 25.95,
        "sec_status": "NORMAL", "suspension": False, **changes,
    }


def admit(baseline, calendar, basis, quote_row, scheduled="09:45:00", collected="09:45:00", **changes):
    return adapter.evaluate_quote(
        baseline, baseline.symbols[CODE], quote_row, clock(scheduled), clock(collected),
        calendar=calendar, basis=basis, **{"market_state": "MORNING", **changes},
    )


def test_missing_frozen_level_is_rejected(baseline, calendar, basis):
    baseline.symbols[CODE]["levels"] = {
        "trigger": {"price": None, "test": None, "status": "MISSING_LEVEL"},
    }
    row = admit(baseline, calendar, basis, quote())
    assert row["status"] == "MISSING_LEVEL"
    assert row["observations"] == []


def test_permission_denial_has_four_distinct_time_fields(baseline):
    probe = adapter.SealedEvidence("b" * 64, {
        "api": "get_market_snapshot",
        "sdk": "test-sdk",
        "symbols": ["SH.600000", "SZ.000001"],
        "orders_sent": False,
        "ret": -1,
        "error": "无权限获取SH.600000的行情，请检查A股市场股票行情权限",
        "requested_at": "2026-11-29T18:50:38.719+08:00",
        "collected_at": "2026-11-29T18:50:38.722+08:00",
    })
    doc = adapter.build_sample(baseline, adapter._probe(probe), clock("09:45:00"))
    row = doc["rows"][0]
    assert doc["status"] == "NO_API_QUOTE_PERMISSION"
    assert doc["source"]["scope"] == "PERMISSION_PROBE_EVIDENCE"
    assert row["source_at"] is row["received_at"] is row["source_price"] is None
    assert row["scheduled_for"] == f"{DAY}T09:45:00+08:00"
    assert row["collected_at"] == "2026-11-29T18:50:38.722000+08:00"
    assert row["status"] == "NO_API_QUOTE_PERMISSION" and row["observations"] == []
    assert doc["orders_sent"] is False and doc["daily_close_evaluated"] is False


def test_age_over_120_seconds_is_rejected(baseline, calendar, basis):
    row = admit(baseline, calendar, basis, quote("09:42:59"))
    assert row["status"] == "STALE_QUOTE"
    assert row["age_seconds"] == 121
    no_longer_stale = admit(baseline, calendar, basis, quote("09:43:00"))
    assert no_longer_stale["age_seconds"] == 120 and no_longer_stale["status"] == "OBSERVED"


def test_future_native_timestamp_is_rejected(baseline, calendar, basis):
    row = admit(baseline, calendar, basis, quote("09:45:01"))
    assert row["status"] == "FUTURE_SOURCE_AT"
    assert row["source_at"] == f"{DAY}T09:45:01+08:00"
    assert row["observations"] == []


def test_unverified_basis_preserves_only_the_source_price(baseline, calendar):
    row = admit(baseline, calendar, None, quote())
    assert row["status"] == "PRICE_BASIS_UNVERIFIED"
    assert row["source_price"] == 25.95 and row["source_price_basis"] == "NOMINAL"
    assert row["observations"] == []


@pytest.mark.parametrize("patch", [
    {"current_factor_version": "9" * 64},
    {"corporate_actions": [{"type": "cash_distribution"}]},
    {"corporate_action_coverage_complete": False},
    {"actions_coverage_start_date": DAY},
    {"actions_coverage_end_trade_date": "2026-11-27"},
    {"actions_coverage_through_at": f"{DAY}T09:44:57+08:00"},
    {"facts_observed_at": f"{DAY}T09:45:01+08:00"},
    {"official_baseline_nominal_close": 26.11},
    {"official_nominal_source_sha256": "unbound"},
])
def test_rejects_incompatible_factor_or_event_evidence(baseline, calendar, basis, patch):
    invalid = deepcopy(basis)
    invalid.document["symbols"][CODE].update(patch)
    row = admit(baseline, calendar, invalid, quote())
    assert row["status"] == "PRICE_BASIS_UNVERIFIED" and row["observations"] == []


def test_verified_identity_allows_price_only_observation(baseline, calendar, basis):
    row = admit(baseline, calendar, basis, quote())
    assert row["status"] == "OBSERVED"
    assert row["price_basis_evidence_status"] == "VERIFIED_IDENTITY"
    assert row["observations"] == [{
        "level": "invalidation", "relation": "BELOW",
        "note": "本次观察达到价格条件，收盘条件尚未评估",
    }]
    at = admit(baseline, calendar, basis, quote(last_price=26.0))
    assert at["observations"][0]["relation"] == "AT"
    assert "收盘条件" not in at["observations"][0]["note"]


def test_lunch_uses_morning_close_as_age_cutoff(baseline, calendar, basis):
    item = basis.document["symbols"][CODE]
    item.update(
        facts_observed_at=f"{DAY}T11:32:50+08:00",
        actions_coverage_through_at=f"{DAY}T11:30:30+08:00",
    )
    noon = dict(scheduled="11:30:00", collected="11:33:00", market_state="REST")
    row = admit(baseline, calendar, basis, quote("11:28:00"), **noon)
    assert row["status"] == "OBSERVED" and row["age_seconds"] == 120
    stale = admit(baseline, calendar, basis, quote("11:27:59"), **noon)
    assert stale["status"] == "STALE_QUOTE"
    after = admit(baseline, calendar, basis, quote("11:30:01"), **noon)
    assert after["status"] == "MARKET_STATE_BLOCKED"


@pytest.mark.parametrize(("quote_row", "overrides", "expected"), [
    (None, {}, "MISSING_QUOTE"),
    (quote(update_time=None), {}, "MISSING_SOURCE_AT"),
    (quote(update_time="2026-11-27 09:44:58"), {}, "CROSS_TRADE_DATE"),
    (quote(suspension=True), {}, "SECURITY_STATE_BLOCKED"),
    (quote(sec_status="SUSPENDED"), {}, "SECURITY_STATE_BLOCKED"),
    (quote(), {"market_state": "REST"}, "MARKET_STATE_BLOCKED"),
    (quote(), {"collected": "09:48:01"}, "LATE"),
    (quote("09:40:00"), {"collected": "09:41:59"}, "MISSING"),
])
def test_quote_and_time_gates(baseline, calendar, basis, quote_row, overrides, expected):
    row = admit(baseline, calendar, basis, quote_row, **overrides)
    assert row["status"] == expected and row["observations"] == []


def test_market_state_cannot_replace_exchange_calendar(baseline, basis):
    row = admit(baseline, None, basis, quote())
    assert row["status"] == "EXCHANGE_SESSION_UNVERIFIED"


def test_actual_utf8_byte_cap_includes_metadata_and_newline():
    doc = {"rows": [{"name": "样"}], "symbol_count": 1, "metadata": "证" * 17070}
    body = json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n"
    assert len(body) < adapter.MAX_BYTES < len(body.encode("utf-8"))
    with pytest.raises(ValueError, match="exceeds 51200 bytes"):
        adapter.encode_sample(doc)
    doc["metadata"] = ""
    pad = adapter.MAX_BYTES - len(adapter.encode_sample(doc))
    doc["metadata"] = "x" * pad
    assert len(adapter.encode_sample(doc)) == adapter.MAX_BYTES
    doc["metadata"] += "x"
    with pytest.raises(ValueError, match="exceeds"):
        adapter.encode_sample(doc)


def test_sealed_bytes_are_authenticated_before_admission(tmp_path):
    raw = b'{"schema_version":"example"}'
    path = tmp_path / "input.json"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    assert adapter.load_sealed(path, digest).sha256 == digest
    path.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        adapter.load_sealed(path, digest)


def test_native_client_uses_only_snapshot_then_market_state(monkeypatch):
    calls = []

    class Context:
        def __init__(self, *, host, port):
            assert (host, port) == ("127.0.0.1", 11111)

        def get_market_snapshot(self, symbols):
            calls.append(("quote", symbols))
            return 0, SimpleNamespace(to_dict=lambda **_: [quote()])

        def get_market_state(self, symbols):
            calls.append(("market", symbols))
            return 0, SimpleNamespace(to_dict=lambda **_: [{"code": "SZ.000400", "market_state": "MORNING"}])

        def close(self):
            calls.append(("close", None))

    module = SimpleNamespace(OpenQuoteContext=Context, RET_OK=0, __version__="test-sdk")
    monkeypatch.setitem(sys.modules, "futu", module)
    data = adapter.collect_opend([CODE])
    assert calls == [("quote", ["SZ.000400"]), ("market", ["SZ.000400"]), ("close", None)]
    assert data.quotes["SZ.000400"]["update_time"] == f"{DAY} 09:44:58"
    assert data.market_states == {"SZ.000400": "MORNING"}
