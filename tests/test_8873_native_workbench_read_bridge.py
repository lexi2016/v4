"""Exact artifact replay. No 18874 socket, producer, or state writes."""

import json
import os
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def release_manifest():
    release = os.environ.get("V4_8873_TEST_NATIVE_RELEASE")
    if not release:
        pytest.skip("Provide the sealed 18874 release manifest for local artifact replay")
    return Path(release)


@pytest.fixture(scope="module")
def exact_client(release_manifest):
    from infrastructure.workbench_native_read_bridge import create_exact_workbench_router

    app = FastAPI()
    host = APIRouter(prefix="/workbench")
    host.include_router(create_exact_workbench_router(
        release_manifest, sha256(release_manifest.read_bytes()).hexdigest(),
    ))
    app.include_router(host, prefix="/api/v4/research")
    return TestClient(app)


def test_workbench_binding_is_exact_across_legacy_clients(exact_client):
    base = "/api/v4/research/workbench/days/2026-12-07"
    day = exact_client.get(base).json()
    assert day["source_date"] == "2026-12-07"
    assert day["observation_date"] == "2026-12-08"
    assert day["formula_groups"]["group_counts"] == {"b23_entry": 54, "pb2_confirm": 8}
    assert day["rows"] and day["scope_count"] == len(day["rows"])
    assert all(row["eligible_candidate"] is True for row in day["rows"])
    for symbol, expected_score in (("600004.SH", 4), ("600060.SH", 5), ("600827.SH", 4)):
        f10 = exact_client.get(f"{base}/f10/{symbol}", params={"revision": day["generation"]}).json()
        assert f10["status"] == "OBSERVED"
        assert f10["data_date"] == "20261207"
        assert f10["input_sha256"] == day["input_sha256"]
        assert f10["source_generation"] == day["generation"]
        assert f10["owner_source_generation"] == "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79"
        score = exact_client.get(f"{base}/single-research/{symbol}", params={"revision": day["generation"]}).json()
        assert score["status"] == "MATERIALIZED"
        assert score["row"]["hold_score"]["kb_hold_score"] == expected_score
        assert score["score_source"] == ("PUBLISHED_FORMULA_SCORE" if symbol == "600004.SH" else "NUMERIC_OWNER_SCORE")
        if symbol == "600004.SH":
            assert score["numeric_owner_score_status"] == "UNKNOWN"
        assert score["numeric_manifest"] == day["numeric_manifest"]
        for limit in (60, 120):
            response = exact_client.get(f"{base}/formula-daily-k/{symbol}",
                                        params={"limit": limit, "revision": day["generation"]})
            assert response.status_code == 200, response.text[:500]
            chart = response.json()
            assert len(chart["rows"]) == limit
            assert chart["rows"][-1]["trade_date"] == "20261207"
            assert chart["numeric_manifest"] == day["numeric_manifest"]
            assert chart["formula_group_sha256"] == day["formula_groups"]["artifact"]["sha256"]
            for line in ("白线", "黄线"):
                points = chart["original_marks"]["lines"][line]
                assert len(points) == limit and points[-1]["trade_date"] == "20261207"
                assert points[-1]["y"] is not None


def test_workbench_once_events_and_fail_closed_revision(exact_client):
    base = "/api/v4/research/workbench/days/2026-12-07"
    response = exact_client.get(f"{base}/events?once=true")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: workbench_completed" in response.text
    data = json.loads(next(line.removeprefix("data: ") for line in response.text.splitlines()
                           if line.startswith("data: ")))
    assert data["source_date"] == "2026-12-07" and data["observation_date"] == "2026-12-08"
    assert data["modules"]["list"] == data["generation"]
    assert exact_client.get(base, params={"revision": "0" * 64}).status_code == 409
    assert exact_client.get("/api/v4/research/workbench/days/2026-12-06").status_code == 404
    assert exact_client.get("/api/v4/research/workbench/workbench/days/2026-12-07").status_code == 404


def test_exact_candidate_charts_use_the_release_bound_close_projection(exact_client, release_manifest):
    inputs = json.loads(release_manifest.read_bytes())["inputs"]
    close = inputs.get("workbench_release_projections", {}).get("close_prices")
    if close is None:
        pytest.skip("This sealed release predates the close-price projection")

    base = "/api/v4/research/workbench/days/2026-12-07"
    day = exact_client.get(base).json()
    members = {row["symbol"] for row in day["rows"]}
    for symbol in ("300015.SZ", "002262.SZ"):
        assert symbol in members
        for limit in (60, 120):
            response = exact_client.get(f"{base}/formula-daily-k/{symbol}",
                                        params={"limit": limit, "revision": day["revision"]})
            assert response.status_code == 200
            chart = response.json()
            assert len(chart["rows"]) == limit, (symbol, chart["status"], chart.get("cannot_confirm"))
            assert chart["rows"][-1]["trade_date"] == "20261207"
            for field in ("source_date", "observation_date", "generation", "revision", "input_sha256", "numeric_manifest"):
                assert chart[field] == day[field]
            assert chart["chart_source_sha256"] == close["sha256"]
            assert chart["RESEARCH_ONLY"] is True
            assert all(chart[field] is False for field in ("production_allowed", "buy_gate_updated", "orders_sent"))


@pytest.mark.parametrize("mismatch", ["asset_sha", "authority_generation", "observation_date", "source_close"])
def test_existing_chart_reader_refuses_a_mismatched_projection(release_manifest, exact_client, tmp_path, mismatch):
    inputs = json.loads(release_manifest.read_bytes())["inputs"]
    close = inputs.get("workbench_release_projections", {}).get("close_prices")
    if close is None:
        pytest.skip("This sealed release predates the close-price projection")

    from infrastructure.workbench_native_read_bridge import REVISION, SOURCE_DATE
    from v4_core.publication_index import PublicationIndex
    from v4_core.read_models.workbench_native import WorkbenchReleaseProjections, bind_workbench, native_daily_chart

    symbol = "300015.SZ"
    projection = json.loads((release_manifest.parent / close["path"]).read_bytes())
    projection["members"] = {symbol: projection["members"][symbol]}
    if mismatch == "authority_generation":
        projection["authority_panel"]["generation"] = "0" * 64
    elif mismatch == "observation_date":
        projection["observation_date"] = SOURCE_DATE
    elif mismatch == "source_close":
        projection["members"][symbol]["rows"][-1]["close"] += 0.001
    payload = json.dumps(projection).encode()
    path = tmp_path / "assets" / "test.json"
    path.parent.mkdir()
    path.write_bytes(payload)
    digest = "0" * 64 if mismatch == "asset_sha" else sha256(payload).hexdigest()
    entries = {"close_prices": {"path": "assets/test.json", "sha256": digest}}
    if mismatch == "asset_sha":
        with pytest.raises(ValueError, match="WORKBENCH_RELEASE_PROJECTION_SHA_MISMATCH"):
            WorkbenchReleaseProjections(tmp_path, entries)
        return

    root = Path(inputs["publication_root"])
    index = PublicationIndex(root, root.parent / "logs")
    binding = bind_workbench(index.native, SOURCE_DATE, REVISION)
    reader = WorkbenchReleaseProjections(tmp_path, entries)
    chart = native_daily_chart(root, binding.record, symbol, 120, binding, reader)
    assert chart["status"] == "CANNOT_CONFIRM" and chart["rows"] == []
    assert chart["cannot_confirm"] == ["WORKBENCH_CURRENT_AUTHORITY_PREFIX_UNBOUND"]


def test_legacy_workbench_perfect_pattern_control_reads_exact_manifest_and_original(exact_client):
    base = "/api/v4/research/workbench"
    response = exact_client.get(f"{base}/perfect-pattern", params={"close_date": "2026-12-07"})
    assert response.status_code == 200
    manifest = response.json()
    assert manifest["close_date"] == "2026-12-07" and manifest["observation_date"] == "2026-12-08"
    assert manifest["RESEARCH_ONLY"] is True and manifest["NO_GO"] is True
    expected = manifest["files"]["result"]["sha256"]
    result = exact_client.get(f'{manifest["original_base"]}/result', params={"sha256": expected})
    assert result.status_code == 200 and sha256(result.content).hexdigest() == expected
    assert exact_client.get(f"{base}/perfect-pattern", params={"close_date": "2026-12-06"}).status_code == 404


@pytest.mark.parametrize("binding_state", ["verified", "owner_mismatch", "native_pin_unavailable"])
def test_workbench_history_issues_a_day_revision_only_for_the_verified_owner(
    release_manifest, binding_state, monkeypatch,
):
    from infrastructure import workbench_native_read_bridge as bridge

    manifest_bytes = release_manifest.read_bytes()
    owner = json.loads(manifest_bytes)["inputs"]["workbench_owner_evidence"]["days"]
    reference = dict(owner["2026-12-07"]["numeric_manifest"])
    if binding_state == "owner_mismatch":
        reference["sha256"] = "0" * 64
    if binding_state == "native_pin_unavailable":
        monkeypatch.setattr(bridge, "REVISION", "0" * 64)
    exact = {
        "source_date": "2026-12-07", "observation_date": "2026-12-08",
        "revision": "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79",
        "numeric_manifest": reference,
    }
    other = {"source_date": "2026-12-04", "observation_date": "2026-12-07",
             "revision": "1" * 64, "numeric_manifest": {"sha256": "2" * 64}}
    original_history = {"status": "READY", "days": [exact, other]}
    app = FastAPI()
    host = APIRouter(prefix="/workbench")
    host.include_router(bridge.create_exact_workbench_router(
        release_manifest, sha256(manifest_bytes).hexdigest(),
        read_history=lambda: original_history,
    ))
    app.include_router(host, prefix="/api/v4/research")
    client = TestClient(app)
    base = "/api/v4/research/workbench"

    history = client.get(f"{base}/history")
    assert history.status_code == 200, history.text
    if binding_state == "native_pin_unavailable":
        assert history.json()["days"] == [other]
        assert history.json()["cannot_confirm"] == [
            "2026-12-07:WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE",
        ]
        assert client.get(f"{base}/days/2026-12-07").status_code == 409
        assert original_history["days"] == [exact, other]
        return

    exact_entry, unchanged = history.json()["days"]
    day = client.get(f"{base}/days/2026-12-07", params={"revision": exact_entry["revision"]})

    assert unchanged == other
    assert original_history["days"][0] == exact and "legacy_owner_revision" not in exact
    if binding_state == "verified":
        assert day.status_code == 200 and len(day.json()["rows"]) == 56
        assert exact_entry["revision"] == day.json()["generation"]
        assert exact_entry["numeric_manifest"] == day.json()["numeric_manifest"]
        assert exact_entry["legacy_owner_revision"] == exact["revision"]
        assert exact_entry["legacy_owner_numeric_manifest"] == reference
    else:
        assert exact_entry == exact
        assert day.status_code == 409
