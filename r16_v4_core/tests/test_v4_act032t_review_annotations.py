"""A scratch edit remains bound to the actual review field and archive."""
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.publications import NativePublications


def test_a_review_scratch_only_exact_key_revision_and_readback(tmp_path: Path):
    home = tmp_path / "scratch"
    cfg = V4Config.from_env(home, api_port=18875, enable_native_workflows=True)
    native = NativePublications(cfg.data_dir, cfg.logs_dir)
    day = "2026-12-03"
    a_review = {
        "prior_plan_rows": [{"mapped_theme": "甲", "planned_anchor": "乙", "tomorrow_scenario": "原预案"}],
        "board_rows": [{"id": "sector-one", "next_trigger": "原触发"}],
        "intraday_handoff_rows": [{"theme": "甲", "afternoon_handoff": "原交接"}],
    }
    archive = native.publish(day, "review", "close", {"market_reviews": {"A": a_review}, **SAFE},
        input_sha256="1" * 64, observed_at=f"{day}T18:00:00+08:00", mode="BACKFILL", run_id="review-fixture")
    close_id = archive["publication_id"]
    composite = native.manifests.active().publication_id
    path = cfg.data_dir / f"publications/{day}/review/close/{close_id}.json"
    original = path.read_bytes()

    prefix = "/api/v4/review/scratch-edits"
    origin = "http://127.0.0.1:18875"
    params = {"date": day.replace("-", ""), "publication_id": composite}
    valid_origin = {"Origin": origin}
    with pytest.raises(ValueError, match="REVIEW_ANNOTATIONS_REQUIRE_ISOLATED_NATIVE_18875"):
        live = V4Config.from_env(tmp_path / "live-port-test", api_port=18874, enable_native_workflows=True)
        create_app(config=live, allow_isolated_review_annotations=True)
    with TestClient(create_app(config=cfg), base_url=origin) as disabled:
        assert disabled.get(prefix, params=params).status_code == 404

    test_client = lambda: TestClient(create_app(config=cfg, allow_isolated_review_annotations=True), base_url=origin)
    with test_client() as client:
        baseline = client.get(prefix, params=params).json()
        assert baseline["scope"] == "SCRATCH_A_REVIEW_TEXT_EDIT"
        assert baseline["close_publication_id"] == close_id
        assert {r["field"] for r in baseline["entries"].values()} == {"tomorrow_scenario", "next_trigger", "afternoon_handoff"}
        assert all(r["original"] == r["value"] and r["revision"] is None for r in baseline["entries"].values())
        assert client.get(prefix, params={**params, "publication_id": "a" * 64}).status_code == 404
        edits = {}
        for key, row in baseline["entries"].items():
            url = f"{prefix}/{key}"
            body = {"archive_sha256": baseline["archive_sha256"], "close_publication_id": close_id,
                    "expected_revision": None, "value": f"新{row['original']}"}
            assert client.put(url, params=params, json=body).status_code == 403
            assert client.put(url, params=params, json={**body, "field": "production_allowed"}, headers=valid_origin).status_code == 422
            assert client.put(url, params=params, json={**body, "archive_sha256": "f" * 64}, headers=valid_origin).status_code == 409
            saved = client.put(url, params=params, json=body, headers=valid_origin)
            assert saved.status_code == 200
            row_after = saved.json()["entries"][key]
            assert row_after["original"] == row["original"] and row_after["value"] == body["value"]
            assert row_after["revision"].endswith("+00:00")
            assert client.put(url, params=params, json={**body, "value": "旧版本冲突"}, headers=valid_origin).status_code == 409
            edits[key] = row_after
    with test_client() as refreshed:
        assert refreshed.get(prefix, params=params).json()["entries"] == edits
    assert path.read_bytes() == original
    assert native.manifests.active().publication_id == composite
