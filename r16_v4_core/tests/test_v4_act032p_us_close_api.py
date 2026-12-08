"""Verify the exact composite 06:30 US benchmark API with controlled owner bytes."""
import json
from datetime import datetime, timedelta
from hashlib import sha256

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from test_v4_act032p_session_calendar import pinned_calendar
from test_v4_act032p_us_close import DAY, SESSION, START

from v4_core.api.routes_research import build_research_router
from v4_core.contracts.workflows import SAFE
from v4_core.publication_index import PublicationIndex
from v4_core.runner import live_research_owner
from v4_core.runner.native_market_context import _us_benchmarks
from v4_core.runner.native_source_capture import US_CLOSE_ROLE, capture_timed_context
from v4_core.runner.state import json_bytes
from v4_core.storage.db import V4Store


PATH = "/api/v4/research/us-market"


def test_exact_0515_sector_archive_stays_separate_from_0630_benchmarks(tmp_path, monkeypatch):
    day, source = "2026-12-08", "20261207"
    now = datetime.fromisoformat(f"{day}T09:15:00+08:00")
    captured = "2026-12-07T21:15:05Z"
    root = tmp_path / "owner"
    monkeypatch.setattr(live_research_owner, "MARKET_HOME", root)
    board = {
        "schema_version": "v3_5.futu_us_native_board_snapshot.v2", "market": "US", "provider": "Futu OpenD",
        "timezone": "America/New_York", "capture_session_date": source, "status": "READY", "RESEARCH_ONLY": True,
        "requested_board_count": 24, "available_board_count": 24, "source_response_sha256": "b" * 64,
        "rows": [{"board_code": f"US.LIST{row}", "board_name": f"Sector {row}", "status": "READY",
                  "session_date": source, "change_pct": -0.5} for row in range(24)], **SAFE,
    }
    market = {"schema_version": "v3_5.us_market_snapshot.v1", "status": "READY", "RESEARCH_ONLY": True,
              "captured_at": captured, "capture_phase": "POST_CLOSE", "capture_session_date": source,
              "futu_board_snapshot": {"native_board_snapshot": board}, **SAFE}
    identity = {"source": "external_finance", "trade_date": "20261208", "item_count": 0,
                "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY", "feed_receipts": [], **SAFE}
    original = {"capture_origin": "ORIGINAL_TIME_CAPTURE", "original_time_capture": True}
    artifact = {**identity, **original, "schema_version": "v3_5.research_peripheral.v1", "market_snapshot": market,
                "market_snapshot_status": "READY", "status": "READY_EMPTY", "raw_item_count": 0,
                "fetched_at": captured, "cannot_confirm": [], "items": [], "overview": [], "details": [],
                "us_session_captures": [{**original, "capture_phase": "POST_CLOSE", "us_session_date": source,
                                        "session_timezone": "America/New_York", "captured_at": captured}]}
    path = "research/peripherals/20261208/external_finance.json"
    receipt = {**identity, "schema_version": "v3_5.research_peripheral_receipt.v1", "payload_path": path,
               "payload_sha256": live_research_owner.canonical(artifact),
               "market_snapshot_sha256": live_research_owner.canonical(market),
               "market_snapshot_schema_version": market["schema_version"], "market_snapshot_status": "READY"}
    receipt_path = root / "receipts" / path

    def write_bundle():
        for relative, body in ((path, artifact), (f"receipts/{path}", receipt),
                               ("research/peripherals/manifest.json", {path: receipt["payload_sha256"]})):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(json_bytes(body))

    write_bundle()
    monkeypatch.setattr(live_research_owner, "_US_0515_SECTOR_PINS", {
        "20261208": (sha256((root / path).read_bytes()).hexdigest(), sha256(receipt_path.read_bytes()).hexdigest()),
    }, raising=False)

    clock = [now]
    index = PublicationIndex(tmp_path / "data", tmp_path / "logs", clock=lambda: clock[0])
    for slot in ("0200", "0630"):
        index.native.publish(day, "preopen", slot, {"status": "PARTIAL"}, input_sha256="a" * 64,
                             observed_at=f"{day}T{slot[:2]}:{slot[2:]}:00+08:00", mode="NATURAL", run_id=slot)
        if slot == "0200":
            historical_pin = index.native.manifests.active().publication_id
    head = index.native.manifests.active().publication_id
    app = FastAPI()
    app.include_router(build_research_router(V4Store(tmp_path / "legacy.db"), index, native=True))
    with TestClient(app) as client:
        params = {"publication_id": head, "owner_live": True}
        dates_path = "/api/v4/research/dates"
        dates = client.get(dates_path, params=params).json()
        assert dates["market_snapshot_dates"] == ["20261208"]
        assert dates["us_close_availability"]["available"] is False
        response = client.get(PATH, params={**params, "research_date": day}).json()
        assert response["status"] == "CANNOT_CONFIRM" and response["rows"] == response["quotes"] == []
        legacy = response["legacy_sector_snapshot"]
        assert legacy["source_date"] == source and legacy["captured_at"] == captured
        assert legacy["native_board_snapshot"] == board
        assert legacy["source_binding"]["receipt"]["sha256"] == sha256(receipt_path.read_bytes()).hexdigest()
        for extra in ({"publication_id": historical_pin}, {"owner_live": False}, {"research_date": "2026-12-07"}):
            request = {**params, "research_date": day, **extra}
            assert "legacy_sector_snapshot" not in client.get(PATH, params=request).json()
        clock[0] = datetime.fromisoformat("2026-12-08T05:15:04+08:00")
        assert "legacy_sector_snapshot" not in client.get(PATH, params={**params, "research_date": day}).json()
        clock[0] = datetime.fromisoformat("2026-12-09T00:05:00+08:00")
        assert client.get(PATH, params={**params, "research_date": day}).json()["legacy_sector_snapshot"] == legacy
        assert client.get(dates_path, params=params).json()["market_snapshot_dates"] == ["20261208"]
        receipt_path.write_bytes(json_bytes({**receipt, "market_snapshot_sha256": "0" * 64}))
        assert client.get(dates_path, params=params).json()["market_snapshot_dates"] == []
        board["rows"][0]["board_code"] = "US.LIST99999999"
        receipt.update(payload_sha256=live_research_owner.canonical(artifact),
                       market_snapshot_sha256=live_research_owner.canonical(market))
        write_bundle()
        assert "legacy_sector_snapshot" not in client.get(PATH, params={**params, "research_date": day}).json()
        assert client.get(dates_path, params=params).json()["market_snapshot_dates"] == []


@pytest.fixture
def route(capture_home):
    index = PublicationIndex(capture_home / "data", capture_home / "logs")
    store = V4Store(capture_home / "data" / "legacy-fixture.db")
    store.upsert_research_materials([{
        "record_id": "legacy-row", "source_type": "us_market", "trade_date": DAY, "title": "legacy-only",
    }])
    app = FastAPI()
    app.include_router(build_research_router(store, index, native=True))
    with TestClient(app) as client:
        yield client, index.native


@pytest.fixture
def owner_packet(capture_home, pinned_calendar):
    observed = START + timedelta(seconds=18)
    close = pinned_calendar.session("US", SESSION).close_at

    def fetch(url, cap, *, allowed):
        code = url.rsplit("/", 1)[1].removesuffix("-US")
        assert (cap, allowed) == (1_200_000, {"www.futunn.com"})
        stock = {"marketLabel": "US", "stockCode": code}
        row = {**stock, "time": int(close.timestamp() * 1_000), "priceNominal": "101",
               "priceLastClose": "100", "changeRatio": "1.00%"}
        return "已收盘 window.__INITIAL_STATE__=".encode() + json_bytes(
            {"stock_info": stock, "index_quote": {"indexQuotes": [row]}})

    staged = capture_timed_context(capture_home, US_CLOSE_ROLE, START, calendar=pinned_calendar,
                                   clock=lambda: observed, fetch=fetch)
    digest = staged["sources"][US_CLOSE_ROLE]
    root = capture_home / "data" / "native_inputs" / DAY / "staged"
    packet = json.loads((root / f"{digest}.json").read_bytes())
    ref = f"staged:{US_CLOSE_ROLE}:{DAY}:{staged['pin']}:{digest}"
    projection = _us_benchmarks(root, DAY, packet["us"], observed,
                                {"path": f"/native_inputs/{DAY}/staged/{digest}.json", "sha256": digest},
                                sealed_calendar=pinned_calendar)
    return projection, ref, pinned_calendar.sha256


def _publish_checkpoint(native, target, owner_packet, *, mutation=None):
    packet, ref, calendar_sha = owner_packet
    cutoff = f"{target}T06:30:00+08:00"
    payload = {"schema": "v4.native_overnight_checkpoint.v1", "checkpoint": "0630", "trade_date": target,
               "status": "PARTIAL", "cutoff_at": cutoff, "calendar_sha256": calendar_sha, "source_sessions": {},
               "refs": {"verified_us": [ref]}, "source_session": SESSION, "us_close_refs": [ref],
               "us_close_benchmarks": packet, **SAFE}
    if mutation:
        mutation(payload)
    return native.publish(target, "preopen", "0630", payload,
                          input_sha256=sha256(json_bytes(payload)).hexdigest(),
                          observed_at=cutoff, mode="NATURAL", run_id="timed-us-close")


@pytest.mark.parametrize("target", [DAY, "2026-12-03"])
def test_0630_route_reads_only_bound_owner_and_preserves_distinct_source_dates(route, owner_packet, target):
    client, native = route
    assert client.get(PATH, params={"research_date": target}).json()["status"] == "CANNOT_CONFIRM"
    native.publish(target, "preopen", "0200", {"status": "PARTIAL"}, input_sha256="a" * 64,
                   observed_at=f"{target}T02:00:00+08:00", mode="NATURAL", run_id="old-pin")
    old_pin = native.manifests.active().publication_id
    record = _publish_checkpoint(native, target, owner_packet)
    pin = native.manifests.active().publication_id
    body = client.get(PATH, params={"research_date": target, "publication_id": pin}).json()
    assert body["research_date"] == body["target_date"] == target.replace("-", "")
    assert body["source_date"] == SESSION.replace("-", "") and body["source_session"] == SESSION
    assert body["capture_session_date"] == DAY.replace("-", "")
    assert body["status"] == "PARTIAL" and body["checkpoint_publication_id"] == record["publication_id"]
    assert body["publication_id"] == pin and body["staging_manifest_sha256"] == owner_packet[1].split(":")[-2]
    assert [row["symbol"] for row in body["rows"]] == [".DJI", ".SPX", ".IXIC"]
    assert body["rows"] == body["items"] and len(body["quotes"]) == 3
    assert body["quotes"][0]["last"] == 101.0
    assert body["coverage"] == {"benchmarks_available": 3, "benchmarks_requested": 3,
                                "official_sector_archive": "CANNOT_CONFIRM", "issuer_archive": "CANNOT_CONFIRM"}
    assert all(body[key] is False for key in SAFE)
    assert client.get(PATH, params={"research_date": target}).json() == body
    for parameters in ({"research_date": target, "publication_id": old_pin},
                       {"research_date": "2026-12-04", "publication_id": pin}, {"publication_id": pin}):
        missing = client.get(PATH, params=parameters).json()
        assert missing["status"] == "CANNOT_CONFIRM" and missing["source_date"] is None and missing["rows"] == []
    assert client.get(PATH, params={"research_date": target, "publication_id": "0" * 64}).status_code == 404


@pytest.mark.parametrize("mutation", [
    lambda payload: payload.update(source_session="2026-11-30"),
    lambda payload: payload.update(calendar_sha256="e" * 64),
    lambda payload: payload["us_close_benchmarks"]["rows"][0].update(source_url="https://example.invalid/"),
    lambda payload: payload["us_close_benchmarks"]["rows"][0].update(raw_sha256="e" * 64),
])
def test_0630_route_rejects_unbound_owner_bytes(route, owner_packet, mutation):
    client, native = route
    _publish_checkpoint(native, DAY, owner_packet, mutation=mutation)
    body = client.get(PATH, params={"research_date": DAY}).json()
    assert body["status"] == "CANNOT_CONFIRM" and body["rows"] == body["quotes"] == []
    assert "BOUND_US_CLOSE_0630_EVIDENCE_UNVERIFIED" in body["cannot_confirm"]
