"""Regression coverage for isolated backend contracts read by the frozen screens."""

import os
from struct import pack
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.api.mapping_catalog import FrozenMappingCatalog, _FROZEN_FILES
from v4_core.config import V4Config
from v4_core.contracts.workbench import SAFETY_FLAGS
from v4_core.runner.tdx_daily import decode_tdx_daily_records


DAY = "2026-12-01"
CATALOG = "/api/v4/manager-workbench/mapping-catalog"
MENTIONS = "/api/v4/research/wechat/materials/mentions"


def test_frozen_catalog_rejects_unsealed_members(tmp_path):
    binding = {"root": str(tmp_path), "files": _FROZEN_FILES}
    with pytest.raises(FileNotFoundError):
        FrozenMappingCatalog(binding)
    for name in _FROZEN_FILES:
        (tmp_path / name).write_text("{}")
    with pytest.raises(ValueError, match="FROZEN_MAPPING_CATALOG_MEMBER_SHA_MISMATCH"):
        FrozenMappingCatalog(binding)


def test_frozen_catalog_reads_original_members(tmp_path):
    root = os.environ.get("V4_TEST_FROZEN_MAPPING_ROOT")
    if root is None:
        pytest.skip("requires the original frozen catalogue and overlays")
    catalog = FrozenMappingCatalog({"root": root, "files": _FROZEN_FILES})
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    with pytest.raises(ValueError, match="FROZEN_MAPPING_CATALOG_REQUIRES_EXPLICIT_READ_ONLY_18874"):
        create_app(cfg, mapping_catalog=catalog)
    app = create_app(cfg, default_ui_compat=True, read_only_replay=True,
                     same_source_replay=SimpleNamespace(root=tmp_path), mapping_catalog=catalog)
    with TestClient(app) as client:
        response = client.get(CATALOG)
        assert response.status_code == 200
        result = response.json()
        assert result["state"] == "STRUCTURE_VALID"
        assert all(result[key] is flag for key, flag in SAFETY_FLAGS.items())
        data = result["data"]
        assert data["total"] == data["coverage"]["membership_count"] == 667
        assert data["coverage"]["relation_row_count"] == 1003
        assert data["review_progress"]["source_reviewed_relations"] == 700
        assert data["recovery_v2r1"] is not None
        assert data["source"]["frozen_member_sha256"] == _FROZEN_FILES
        assert data["source"]["is_membership_snapshot"] is True
        assert data["safety"]["prediction_validation"] == "UNTESTED"
        assert data["safety"]["historical_PIT"] == "NOT_VALIDATED"
        final_page = client.get(CATALOG, params={"offset": 666, "limit": 1}).json()["data"]
        assert len(final_page["items"]) == 1 and final_page["total"] == 667
        match = client.get(CATALOG, params={"q": "R001"}).json()["data"]
        assert [row["relation_id"] for item in match["items"] for row in item["relations"]] == ["R001"]
        assert client.get(CATALOG, params={"publication_id": "0" * 64}).status_code == 404
        assert client.get(CATALOG, params={"research_use": "INVALID"}).status_code == 422


def test_native_catalog_envelope_and_source_bound_lookup(tmp_path):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    app = create_app(cfg, default_ui_compat=True)
    with TestClient(app) as client:
        empty = client.get(CATALOG).json()
        assert empty["state"] == "CANNOT_CONFIRM"
        assert empty["data"]["items"] == []
        source = {"schema": "v4.native_workbench_us_issuer_observations.v1", "session_date": "2026-11-30",
                  "rows": [
                      {"hk_symbol": hk, "us_symbol": us, "name": name,
                       "relation_type": "SAME_ISSUER_CROSS_LISTING",
                       "relation_source": {"url": "https://www.sec.gov/archives/issuer-example",
                                           "published_date": "2026-11-10", "sha256": "a" * 64}}
                      for hk, us, name in (("09988.HK", "BABA", "阿里巴巴"), ("09618.HK", "JD", "京东"))
                  ], **SAFETY_FLAGS}
        owner = app.state.publication_index.native.publish(
            DAY, "workbench", "market-context", {"us_issuer_observations": source, **SAFETY_FLAGS},
            input_sha256="a" * 64, observed_at=f"{DAY}T08:30:00+08:00", mode="BACKFILL", run_id="test",
        )
        response = client.get(CATALOG, params={"offset": 1, "limit": 1})
        assert response.status_code == 200
        value = response.json()
        assert value["schema_version"] == "v4.manager_workbench.v1"
        assert value["state"] == "PARTIAL"
        assert all(value[key] is flag for key, flag in SAFETY_FLAGS.items())
        data = value["data"]
        assert (data["catalog_state"], data["offset"], data["limit"], data["total"]) == ("STRUCTURE_VALID_ONLY", 1, 1, 2)
        assert data["catalog_integrity_sha256"] == owner["publication_id"]
        assert data["safety"]["prediction_validation"] == "UNTESTED"
        assert data["safety"]["historical_PIT"] == "NOT_VALIDATED"
        assert data["items"][0]["name"] == "京东"
        assert data["coverage"]["relation_row_count"] == 2
        match = client.get(CATALOG, params={"q": "  baba  ", "research_use": "PENDING_REVIEW"}).json()["data"]
        assert match["query"] == "baba" and match["research_use"] == "PENDING_REVIEW"
        assert match["total"] == 1
        relation, = match["items"][0]["relations"]
        assert relation["relation_id"] == "NATIVE:09988:BABA"
        assert relation["prediction_eligible"] is False
        assert relation["source_record"]["evidence_reason"].endswith("a" * 64)
        assert client.get(CATALOG, params={"research_use": "EXCLUDED_CURRENT"}).json()["data"]["total"] == 0


def test_wechat_mentions_empty_retains_exact_frozen_query_and_flags(tmp_path):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    with TestClient(create_app(cfg, default_ui_compat=True)) as client:
        response = client.get(MENTIONS, params={"date": "20261202", "date_basis": "article",
                                                "market": "HK", "q": "  00700 ", "limit": 50})
        assert response.status_code == 200
        data = response.json()
    assert data["schema_version"] == "v4.wechat_mentions.stage_a.v1"
    assert data["status"] == "NOT_INDEXED"
    assert data["timezone"] == "Asia/Shanghai" and data["date_basis"] == "article"
    assert data["query"] == {"record_id": None, "date": "20261202", "date_basis": "article",
                             "market": "HK", "q": "00700", "limit": 50}
    assert data["total"] == data["returned"] == 0
    assert data["rows"] == data["items"] == data["provenance"] == []
    assert data["counts"] is None and data["material"] is None and data["next_cursor"] is None
    assert data["cannot_confirm"] == ["NATIVE_WECHAT_STAGE_A_ARCHIVE_NOT_BOUND"]
    assert all(data[key] is flag for key, flag in
               {**SAFETY_FLAGS, "WATCH_ONLY": True, "NO_BUY_GATE": True}.items())


def test_review_never_renders_unknown_rate_as_nan_or_fake_zero(tmp_path):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    app = create_app(cfg, default_ui_compat=True)
    snapshots = {
        "1000": {"sample": "20", "expected_sample": "40", "up_rate": "0", "avg": "0.1",
                 "median": "-0.15", "deep_loss_5": "1", "drift_minutes": "0.5"},
        "1130": {"sample": 20, "expected_sample": 0, "up_rate": "0.5", "coverage_rate": "Infinity",
                 "avg": "NaN"},
        "1400": {"data_origin": "NATIVE_STAGE_PUBLICATION", "market_evidence": {"A": {"row_count": 10}},
                 "cannot_confirm": ["INTRADAY_OUTCOME_EVIDENCE_UNAVAILABLE"]},
        "1500": {"sample": 0, "expected_sample": 10, "up_rate": None},
    }
    for slot, payload in snapshots.items():
        app.state.publication_index.native.publish(
            DAY, "review", slot, {**payload, "trade_date": DAY, "status": "PARTIAL", **SAFETY_FLAGS},
            input_sha256="b" * 64, observed_at=f"{DAY}T{slot[:2]}:{slot[2:]}:00+08:00", mode="BACKFILL", run_id=slot,
        )
    with TestClient(app) as client:
        response = client.get("/api/v4/review", params={"date": "20261201"})
        assert response.status_code == 200
        intraday = response.json()["intraday_research"]
    a, b = intraday["slots"]
    assert (a["slot"], a["sample"], a["expected_sample"], a["coverage_rate"], a["up_rate"]) == ("10:00", 20, 40, 0.5, 0.0)
    assert (a["avg"], a["median"], a["deep_loss_5"], a["drift_minutes"]) == (0.1, -0.15, 1, 0.5)
    assert (b["slot"], b["coverage_rate"], b["avg"], b["up_rate"]) == ("11:30", None, None, 0.5)
    assert intraday["missing_slots"] == ["09:25", "09:35", "14:00", "15:00"]
    first, second = intraday["read_diagnostics"]
    assert first["stage_evidence"]["market_evidence"] == {"A": {"row_count": 10}}
    assert first["coverage_rate"] is None and first["up_rate"] is None
    assert second["coverage_rate"] == 0.0 and second["up_rate"] is None


def test_tdx_day_record_preserves_unsigned_share_volume_and_layout():
    old = pack("<iiiiifII", 20150505, 670, 760, 670, 710, 20934203392.0, 2889479173, 0)
    recent = pack("<iiiiifII", 20261201, 534, 548, 531, 546, 919000000.0, 169000000, 1)
    rows = list(decode_tdx_daily_records(old + recent))
    assert rows == [(20150505, 670, 760, 670, 710, 20934203392.0, 2889479173, 0),
                    (20261201, 534, 548, 531, 546, 919000000.0, 169000000, 1)]
    for corrupt in (b"", old[:-1]):
        with pytest.raises(ValueError, match="^TDX_RAW_RECORD_LAYOUT$"):
            decode_tdx_daily_records(corrupt)


def test_latest_materialized_workbench_excludes_prepared_pool_only_day(tmp_path):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    app = create_app(cfg, default_ui_compat=True)
    native = app.state.publication_index.native
    target, asof = "2026-12-02", f"{DAY}T18:00:00+08:00"
    ready = native.publish(DAY, "workbench", "daily", {"schema": "v4.native_workbench_day.v1",
                "observation_date": target, **SAFETY_FLAGS}, input_sha256="a" * 64,
                observed_at=f"{DAY}T15:00:00+08:00", mode="BACKFILL", run_id="workbench")
    prepared = native.publish(target, "pool", "d1", {"target_date": target, "prepared_evidence_asof": asof,
                "pools": {}, **SAFETY_FLAGS}, input_sha256="b" * 64,
                observed_at=asof, mode="PREPARED_D1", run_id="prepared")
    with TestClient(app) as client:
        result = client.get("/api/v4/research/workbench/history").json()
        assert result["dates"] == [DAY]
        assert result["days"] == [{"source_date": DAY, "observation_date": target,
                                   "revision": native.manifests.active().publication_id,
                                   "generation": ready["publication_id"],
                                   "observation_date_basis": "PINNED_NATIVE_SESSION_INPUT"}]
        assert native.read(target, "pool", "d1")["publication_id"] == prepared["publication_id"]
