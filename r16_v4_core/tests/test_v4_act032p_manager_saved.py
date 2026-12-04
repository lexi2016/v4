from dataclasses import dataclass
from hashlib import sha256
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.api import manager_saved, routes_review
from v4_core.api.app import create_app
from v4_core.api.manager_annotations import build_manager_annotations_router
from v4_core.config import V4Config


@dataclass(frozen=True)
class ArchiveFixture:
    client: TestClient
    data_root: object
    path: object
    raw_sha: str


def test_scratch_annotation_refresh_preserves_the_pinned_archive(archive_fixture):
    path = "/api/v4/manager/saved/annotations"
    params = {"date": manager_saved.SAVED_DATE, "phase": manager_saved.SAVED_PHASE,
              "run_id": manager_saved.SAVED_RUN, "publication_id": archive_fixture.raw_sha}
    symbol = "HK.00001"
    headers = {"Origin": "http://127.0.0.1:18875"}

    def client(enabled):
        app = FastAPI()
        app.include_router(build_manager_annotations_router(archive_fixture.data_root, enabled=enabled))
        return TestClient(app, base_url=headers["Origin"])

    with client(False) as disabled:
        assert disabled.get(path, params=params).status_code == 404
    with client(True) as first:
        assert first.get(path, params=params).json()["annotations"] == {}
        assert first.put(f"{path}/{symbol}", params=params, json={"status": "REVIEWED"}).status_code == 403
        assert first.put(f"{path}/HK.00002", params=params, headers=headers,
                         json={"status": "REVIEWED"}).status_code == 404
        review = first.put(f"{path}/{symbol}", params=params, headers=headers, json={"status": "REVIEWED"})
        assert review.status_code == 200
        assert review.json()["annotations"][symbol]["status"] == "REVIEWED"
    with client(True) as refreshed:
        assert refreshed.get(path, params=params).json() == review.json()
        marked = refreshed.put(f"{path}/{symbol}", params=params, headers=headers, json={"status": "FLAGGED"})
        assert marked.json()["annotations"][symbol]["status"] == "FLAGGED"
        assert refreshed.get(path, params={**params, "date": "20261207"}).status_code == 404
    assert sha256(archive_fixture.path.read_bytes()).hexdigest() == archive_fixture.raw_sha


@pytest.fixture
def archive_fixture(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18875, enable_native_workflows=True)
    stamp = "2026-12-03T17:41:22.092355+08:00"
    counts = {
        "not_selected": 0, "observation_only": 0, "selected": 0, "unassessed": 1, "watch": 0,
    }
    diagnostic = {
        "symbol": "HK.00001", "market": "HK_CONNECT", "name": "Fixture",
        "decision": "UNASSESSED", "lane_decisions": {"OVERSOLD": [{"decision": "UNASSESSED"}]},
        "reasons": [], "conditions": [], "invalidation_conditions": [], "risks": [], "evidence_ids": [],
    }
    lanes = [
        {"lane": lane, "run_id": manager_saved.SAVED_RUN, "input_sha256": "c" * 64, "state": state,
         "rows": rows, "gaps": [gap], "coverage": {"assessed_count": 0}}
        for lane, state, rows, gap in [
            ("OVERSOLD", "PARTIAL", [diagnostic], "SOURCE_HISTORY_MISSING"),
            ("US_MAPPING", "INPUT_MISSING", [], "US_MAPPING_EXACT_DATE_BINDING_MISSING"),
        ]
    ]
    body = {
        "schema_version": "v4.manager_workbench.v1", "run_id": manager_saved.SAVED_RUN,
        "generated_at": stamp, "available_at": stamp, "input_sha256": "b" * 64, "lanes": lanes,
        "counts": counts, "stocks": [diagnostic], "gaps": ["SOURCE_HISTORY_MISSING"],
        "context": {"market": "HK_CONNECT", "target_date": manager_saved.SAVED_DATE,
                    "phase": "NEXT_DAY", "cutoff": stamp, "trigger": "SCHEDULED",
                    "rules_version": "fixture", "source_sessions": {}},
        "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    }

    def serialize(obj):
        return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()

    product_sha = sha256(serialize(body)).hexdigest()
    raw = serialize({**body, "product_sha256": product_sha})
    raw_sha = sha256(raw).hexdigest()
    for mod, field, value in (
        (manager_saved, "SAVED_SHA", raw_sha), (routes_review, "SAVED_SHA", raw_sha),
        (manager_saved, "SAVED_PRODUCT_SHA", product_sha), (manager_saved, "SAVED_BYTES", len(raw)),
    ):
        monkeypatch.setattr(mod, field, value)
    path = cfg.data_dir / manager_saved.SAVED_RELATIVE
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    with TestClient(create_app(config=cfg, default_ui_compat=True)) as client:
        yield ArchiveFixture(client, cfg.data_dir, path, raw_sha)


def test_saved_manager_bootstrap_and_original_diagnostic_filters(archive_fixture):
    fixture = archive_fixture
    day, run = manager_saved.SAVED_DATE, manager_saved.SAVED_RUN
    base = "/api/v4/manager-workbench"
    for run_query in ("", run):
        bootstrap = fixture.client.get("/api/v1/runs/date-list", params={"date": day, "manager_run_id": run_query})
        assert bootstrap.status_code == 200
        assert bootstrap.json()["publication_id"] == fixture.raw_sha
        assert bootstrap.json()["source_scope"] == "VERIFIED_HISTORICAL_MANAGER"
    options = {"publication_id": fixture.raw_sha, "run_id": run, "phase": "NEXT_DAY"}
    day_response = fixture.client.get(f"{base}/days/{day}", params=options).json()
    assert day_response["publication_id"] == fixture.raw_sha
    assert day_response["data"]["snapshot"]["run_id"] == run
    assert day_response["data"]["snapshot"]["context"]["target_date"] == day
    assert day_response["data"]["versions"][0]["origin"] == "HISTORICAL_SAVED"
    assert day_response["data"]["pagination"]["total"] == 1
    recommendations = f"{base}/days/{day}/recommendations"
    oversold = fixture.client.get(f"{recommendations}/OVERSOLD", params=options).json()
    assert oversold["state"] == "PARTIAL"
    assert oversold["data"]["pagination"]["total"] == 0
    assert oversold["data"]["counts"]["unassessed"] == 1
    selected = fixture.client.get(f"{recommendations}/OVERSOLD",
                                  params={**options, "decision": "UNASSESSED", "q": "hk.00001"}).json()
    row = selected["data"]["stocks"][0]
    assert row["decision"] == "UNASSESSED" and row["symbol"] == "HK.00001"
    assert row["display_only"] is True and selected["production_allowed"] is False
    for projection in ("focus", "catalogue"):
        mapping = fixture.client.get(f"{recommendations}/US_MAPPING",
                                     params={**options, "view": "compact", "projection": projection}).json()
        assert mapping["state"] == "INPUT_MISSING" and mapping["data"]["stocks"] == []
        assert mapping["data"]["legacy"] is True and mapping["data"]["selection_identity"] is None
    history = fixture.client.get(f"{base}/history", params={"date": day, "publication_id": fixture.raw_sha}).json()
    assert history["publication_id"] == fixture.raw_sha
    assert history["data"]["versions"] == [{
        "origin": "LEGACY", "target_date": day, "phase": "NEXT_DAY",
        "recorded_at": day_response["data"]["snapshot"]["recorded_at"], "original_run_id": run,
        "original_schema": "v4.manager_workbench.v1", "original_sha256": fixture.raw_sha,
        "verification": "VERIFIED",
    }]


def test_saved_manager_rejects_scope_tampering_and_respects_native_default(archive_fixture, monkeypatch):
    fixture = archive_fixture
    day, run = manager_saved.SAVED_DATE, manager_saved.SAVED_RUN
    base = "/api/v4/manager-workbench"
    route = f"{base}/days/{day}"
    for path, options in [
        (route, {"run_id": run, "phase": "PREOPEN"}),
        (f"{base}/days/20261203", {"run_id": run}),
        (route, {"run_id": "0" * 32}),
        (route, {"run_id": run, "publication_id": "0" * 64}),
        (f"{base}/history", {"date": "20261203", "publication_id": fixture.raw_sha}),
        ("/api/v1/runs/date-list", {"date": "20261203", "manager_run_id": run}),
    ]:
        assert fixture.client.get(path, params=options).status_code == 404
    assert fixture.client.get(f"{route}/recommendations/US_MAPPING",
                              params={"run_id": run, "view": "diagnostics", "symbol": "HK.00001"}).status_code == 409
    index = SimpleNamespace(data=fixture.data_root, native=SimpleNamespace(manifests=SimpleNamespace(
        active=lambda: SimpleNamespace(references={"2026-12-04/manager/1630": "f" * 64}),
    )))
    assert manager_saved.select_archived_manager(index, day, None, None, None) is None
    assert manager_saved.select_archived_manager(index, day, None, run, None)["run_id"] == run
    raw = fixture.path.read_bytes()
    damaged = raw.replace(b"Fixture", b"Corrupt")
    assert len(damaged) == len(raw)
    fixture.path.write_bytes(damaged)
    assert fixture.client.get(route, params={"run_id": run}).status_code == 404
    monkeypatch.setattr(manager_saved, "SAVED_SHA", sha256(damaged).hexdigest())
    assert fixture.client.get(route, params={"run_id": run}).status_code == 404
