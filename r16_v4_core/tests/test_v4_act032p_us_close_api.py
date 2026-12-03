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
from v4_core.runner.native_market_context import _us_benchmarks
from v4_core.runner.native_source_capture import US_CLOSE_ROLE, capture_timed_context
from v4_core.runner.state import json_bytes
from v4_core.storage.db import V4Store


PATH = "/api/v4/research/us-market"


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
