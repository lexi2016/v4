"""Exact-date review and saved manager recommendation contract regressions."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.api.routes_research import build_research_router
from v4_core.api.routes_review import build_review_router
from v4_core.contracts.workflows import SAFE
from v4_core.publication_index import PublicationIndex
from v4_core.storage.db import V4Store


ISO = "2026-12-01"
DAY = "20261201"
_REVIEW = "/api/v4/review"
_RESEARCH = "/api/v4/research"
_MANAGER = "/api/v4/manager-workbench"
_US = f"{_MANAGER}/days/{DAY}/recommendations/US_MAPPING"


@pytest.fixture
def client_and_store(tmp_path):
    store = V4Store(tmp_path / "v4.db")
    store.upsert_research_materials([{
        "record_id": "pdf-v1", "source_type": "pdf", "trade_date": ISO,
        "title": "fixture", "payload": {"pages": [{"page_number": 1, "text": "same-day evidence"}]},
    }])
    index = PublicationIndex(tmp_path / "data", tmp_path / "logs")
    app = FastAPI()
    app.include_router(build_research_router(store, index, native=True))
    app.include_router(build_review_router(store, index, native=True))
    with TestClient(app) as client:
        yield client, store, index


def _publish_manager(index):
    records = [{
        "symbol": "09988.HK", "us_symbol": "BABA", "name": "甲公司", "relation_type": "SAME_ISSUER_CROSS_LISTING",
        "decision": "CONDITIONAL_WATCH", "evidence_ids": ["ev-2", "ev-1"],
    }, {
        "symbol": "09988.HK", "us_symbol": "SHOP", "name": "甲公司", "relation_type": "INDUSTRY_INFERENCE",
        "decision": "CONDITIONAL_WATCH", "evidence_ids": ["ev-3"],
    }, {"symbol": "00700.HK", "us_symbol": "XYZ", "name": "乙公司", "decision": "UNASSESSED"}]
    payload = {"phase": "PREOPEN", "stage_publication_id": None, "lanes": {
        "us_mapping": {"status": "PARTIAL", "count": None, "rows": records, "diagnostic_rows": records},
    }}
    return index.native.publish(
        ISO, "manager", "workbench-research", payload, input_sha256="b" * 64,
        observed_at=f"{ISO}T08:10:00+08:00", mode="NATURAL", run_id="schedule-fixture",
    )


def test_pdf_echo_matches_request_without_cross_day_content(client_and_store):
    client, _, _ = client_and_store
    route = _RESEARCH + "/pdf-documents/pdf-v1"
    for requested in (DAY, ISO):
        body = client.get(route, params={"research_date": requested}).json()
        assert body["research_date"] == requested and body["status"] == "READY"
        assert len(body["pages"]) == 1
    for requested in ("20261202", "undefined"):
        body = client.get(route, params={"research_date": requested}).json()
        assert body["research_date"] == requested and body["status"] == "NOT_FOUND"
        assert body["document"] is None and body["pages"] == []


def test_review_complete_envelope_and_read_only_generate(client_and_store):
    client, store, index = client_and_store
    assert store.get_review_record(ISO) is None
    review = client.get(_REVIEW, params={"date": ISO}).json()
    market = review["market_reviews"]["A"]
    for key in ("big_picture", "mainlines", "core_stocks", "observation_pool",
                "next_day_trigger_tree", "quality_gate"):
        assert market[key] == []
        assert f"A_REVIEW_FIELD_UNAVAILABLE:{key}" in market["cannot_confirm"]
    result = client.post(_REVIEW + "/generate", json={"date": DAY}).json()
    assert result["trade_date"] == DAY and result["status"] == "CANNOT_CONFIRM"
    assert result["write_performed"] is False and result["write_policy"] == "read_only"
    assert store.get_review_record(ISO) is None and store.get_slot_executions(ISO) == []
    store.save_review_record(ISO, "GENERATED", {"observed": "fixture"}, plan_run_id="bound-run")
    result = client.post(_REVIEW + "/generate", json={"date": DAY}).json()
    assert result["status"] == "ALREADY_EXISTS" and result["plan_run_id"] == "bound-run"
    assert result["write_performed"] is False and len(store.get_slot_executions(ISO)) == 0
    _publish_manager(index)
    absent = client.post(_REVIEW + "/generate", json={"date": DAY}).json()
    assert absent["status"] == "CANNOT_CONFIRM" and absent["plan_run_id"] is None
    index.native.publish(
        ISO, "review", "close", {"trade_date": ISO, "plan_run_id": "manifest-run",
                                 "status": "PARTIAL", **SAFE},
        input_sha256="d" * 64, observed_at=f"{ISO}T21:15:00+08:00",
        mode="NATURAL", run_id="published-review-fixture",
    )
    result = client.post(_REVIEW + "/generate", json={"date": DAY}).json()
    assert result["status"] == "ALREADY_EXISTS" and result["plan_run_id"] == "manifest-run"
    assert result["write_performed"] is False
    assert store.get_review_record(ISO)["plan_run_id"] == "bound-run" and store.get_slot_executions(ISO) == []


def test_manager_us_row_id_survives_pagination_and_binds_to_saved_run(client_and_store):
    client, _, index = client_and_store
    run_id = _publish_manager(index)["publication_id"]
    common = {"run_id": run_id, "symbol": "HK.09988", "limit": 1, "decision": "CONDITIONAL_WATCH"}
    first = client.get(_US, params=common).json()["data"]
    second = client.get(_US, params={**common, "offset": 1}).json()["data"]
    assert first["pagination"] == {"total": 2, "offset": 0, "limit": 1, "returned": 1}
    stocks = (first["stocks"][0], second["stocks"][0])
    assert stocks[0]["row_id"] != stocks[1]["row_id"]
    route = f"{_MANAGER}/stocks/HK.09988"
    for row in stocks:
        item = client.get(route, params={"date": DAY, "run_id": run_id, "lane": "US_MAPPING",
                                        "row_id": row["row_id"]}).json()
        assert item["data"]["recommendation_lane"] == "US_MAPPING"
        assert item["data"]["stock"]["row_id"] == row["row_id"]
        assert item["data"]["stock"]["us_symbol"] == row["us_symbol"]
    assert client.get(_US, params={**common, "q": "shop"}).json()["data"]["stocks"][0]["row_id"] == stocks[1]["row_id"]
    denied = client.get(_US, params={**common, "view": "diagnostics"})
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "MANAGER_DIAGNOSTIC_SELECTION_IDENTITY_UNAVAILABLE"
