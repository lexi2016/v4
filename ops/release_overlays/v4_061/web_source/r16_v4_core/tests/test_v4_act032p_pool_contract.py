"""D-1 exact publication, aggregate counts and bounded display pagination."""
from datetime import datetime
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v4_core.api.routes_stage import build_stage_router
from v4_core.config import V4Config
from v4_core.publication_index import PublicationIndex
from v4_core.publications import NativePublications
from v4_core.runner import native_capture
from v4_core.storage.db import V4Store


DAY = "2026-12-01"
COMPACT = DAY.replace("-", "")
MAIN = "a_share_main_pool"
WECHAT = "wechat_materials"
MISSING = "a_share_video_pool"
UNVERIFIED = "a_share_trend_pool"
EMPTY = "a_share_quant_pool"


def _client(tmp_path, groups, gaps=()):
    observed = "2026-11-30T21:15:00+08:00"
    index = PublicationIndex(tmp_path / "data", tmp_path / "logs")
    record = index.native.publish(
        DAY, "pool", "d1", {"pools": groups, "cannot_confirm": list(gaps),
                            "target_date": DAY, "prepared_evidence_asof": observed},
        input_sha256="b" * 64, observed_at=observed, mode="PREPARED_D1", run_id="pool-contract",
    )
    app = FastAPI()
    app.include_router(build_stage_router(V4Store(tmp_path / "v4.db"), index, native=True, default_ui_compat=True))
    return TestClient(app), record["publication_id"]


def _read(client, **params):
    response = client.get("/api/v4/preselection-pools", params={"date": COMPACT, **params})
    assert response.status_code == 200
    return response.json()


def test_authoritative_wechat_merges_without_duplicate_and_missing_pools_do_not_block(tmp_path):
    rows = [{"symbol": f"{code:06d}.SH", "name": str(code)} for code in range(600000, 600205)]
    groups = {
        MAIN: {"market": "A", "rows": rows, "status": "READY"},
        WECHAT: {"market": "A", "rows": [rows[-1], {"symbol": "002694.SZ", "name": "公众号来源样本"}],
                 "status": "READY"},
        "hk_connect_pool": {"market": "HK_CONNECT", "rows": [{"symbol": "HK.00001", "name": "港股样本"}],
                            "status": "READY"},
        UNVERIFIED: {"market": "A", "rows": [{"symbol": "600999.SH", "name": "待核"}],
                     "status": "CANNOT_CONFIRM", "cannot_confirm": ["D1_TREND_SOURCE_UNBOUND"]},
    }
    connection, pool_pin = _client(tmp_path, groups, [f"{MISSING}:D1_VIDEO_SOURCE_UNAVAILABLE"])
    with connection as client:
        first = _read(client, limit=200)
        assert first["data_status"] == "PARTIAL_WITH_ROWS"
        assert first["market_totals"] == {"A": 206, "HK": 1}
        assert first["unified_row_count"] == 208 and first["effective_row_count"] == 207
        assert first["pagination"]["returned_rows"] == 200 and first["pagination"]["next_offset"] == 200
        tail = _read(client, limit=200, offset=200)
        assert tail["pagination"]["returned_rows"] == 8 and tail["pagination"]["next_offset"] is None
        assert tail["pagination"]["arrays"]["a_all_pool_rows"]["total_rows"] == 206
        assert len(tail["a_all_pool_rows"]) == 6
        by_code = {row["symbol"]: row for row in tail["unified_rows"]}
        assert by_code[rows[-1]["symbol"]]["source_pools"] == ["a_d1_premarket_pool", WECHAT]
        assert by_code[rows[-1]["symbol"]]["source_pool_launches"][WECHAT]["publication_id"] == pool_pin
        assert by_code["002694.SZ"]["source_pools"] == [WECHAT]
        assert by_code["00001.HK"]["market"] == "HK"
        assert "600999.SH" not in by_code
        assert tail["unavailable_pools"][MISSING]["cannot_confirm"] == ["D1_VIDEO_SOURCE_UNAVAILABLE"]
        assert tail["unavailable_pools"][UNVERIFIED]["cannot_confirm"] == ["D1_TREND_SOURCE_UNBOUND"]
        hk = tail["pagination"]["pools"]["hkconnect_d1_top100"]
        wechat = tail["pagination"]["pools"][WECHAT]
        assert hk["total_rows"] == 1 and hk["returned_rows"] == 0
        assert wechat["total_rows"] == 2 and wechat["returned_rows"] == 0


def test_declared_d1_source_gaps_keep_unknown_counts_and_verified_video_reason(tmp_path):
    unavailable = ("a_share_bridge_pool", "a_share_quant_pool", "a_share_trend_pool", "a_share_video_pool")
    fupan = "a_share_fupan_observation_pool"
    video_reason = "D1_VIDEO_SECOND_REVIEW_UNAVAILABLE"
    groups = {
        fupan: {"market": "A", "rows": [{"symbol": "600000.SH", "name": "样本"}],
                "status": "PARTIAL_WITH_ROWS", "cannot_confirm": [video_reason]},
    }
    connection, _ = _client(tmp_path, groups, unavailable)
    with connection as client:
        data = _read(client)
    assert data["data_status"] == "PARTIAL_WITH_ROWS" and data["market_totals"]["A"] == 1
    assert set(data["unavailable_pools"]) == set(unavailable)
    for lane, evidence in data["unavailable_pools"].items():
        expected = video_reason if lane == MISSING else "D1_LANE_RULE_AUTHORITY_UNAVAILABLE"
        assert evidence == {"status": "CANNOT_CONFIRM", "row_count": None, "rows": [],
                            "cannot_confirm": [expected]}


def test_authoritative_zero_lane_does_not_demote_ready_result(tmp_path):
    groups = {
        MAIN: {"market": "A", "rows": [{"symbol": "600000.SH", "name": "样本"}], "status": "READY"},
        EMPTY: {"market": "A", "rows": [], "status": "READY_EMPTY"},
    }
    connection, _ = _client(tmp_path, groups)
    with connection as client:
        data = _read(client)
    assert data["data_status"] == "READY_WITH_ROWS"
    assert data["market_totals"]["A"] == 1
    empty = next(pool for pool in data["pools"] if pool["pool_id"] == EMPTY)
    assert empty["status"] == "READY_EMPTY"
    assert empty["total_rows"] == 0 and empty["returned_rows"] == 0 and empty["complete"]


def test_stage_snapshot_reads_pinned_pool_union_beyond_first_display_page(capture_home):
    config = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    main = [{"symbol": f"{code:06d}.SH", "name": "测试股"} for code in range(600000, 600205)]
    groups = {
        MAIN: {"market": "A", "rows": main, "status": "READY"},
        WECHAT: {"market": "A", "rows": [main[-1], {"symbol": "002694.SZ", "name": "公众号来源样本"}],
                 "status": "READY"},
    }
    pool = NativePublications(config.data_dir, config.logs_dir).publish(
        DAY, "pool", "d1", {"pools": groups, "cannot_confirm": [MISSING]}, input_sha256="d" * 64,
        observed_at=f"{DAY}T09:25:01+08:00", mode="NATURAL", run_id="full-d1-fixture",
    )
    requested = []

    class FixtureQuotes:
        def close(self):
            pass

        def get_market_snapshot(self, codes):
            requested.extend(codes)
            records = [{"code": "SZ.002694", "name": "公众号来源样本", "last_price": 11.0,
                        "prev_close_price": 10.0, "open_price": 10.5, "high_price": 11.5,
                        "low_price": 10.0, "turnover": 20000000.0, "update_time": f"{DAY} 13:00:05"}
                       for code in codes if code == "SZ.002694"]
            return 0, SimpleNamespace(to_dict=lambda orient: records)

    opening = datetime.fromisoformat(f"{DAY}T13:00:00+08:00")
    observed = datetime.fromisoformat(f"{DAY}T13:00:10+08:00")
    captured = native_capture.prepare_futu_stage_snapshot(
        config, opening, "stage/STAGE_1300_1315", clock=lambda: observed, open_quote=FixtureQuotes,
    )
    assert captured["status"] == "STAGED" and captured["history_requests"] == 0
    assert len(requested) == len(set(requested)) == 206 and requested.index("SZ.002694") >= 200
    assert captured["snapshot_requests"] == 2 and captured["market_counts"]["A"]["eligible_d1_rows"] == 206
    path = config.data_dir / "native_inputs" / DAY / "staged" / (captured["source_sha256"] + ".json")
    source = json.loads(path.read_bytes())
    assert source["upstream_evidence"]["d1_publication_id"] == pool["publication_id"]
    assert source["markets"]["A"]["candidate_rows"][0]["symbol"] == "002694.SZ"


def test_native_pool_page_limits_keep_pinned_pagination_and_refuse_oversize(tmp_path, monkeypatch):
    from v4_core.api import routes_stage

    rows = [{"symbol": f"{code:06d}.SH", "name": str(code)} for code in range(600000, 600004)]
    connection, _ = _client(tmp_path, {MAIN: {"market": "A", "rows": rows, "status": "READY"}})
    with connection as client:
        first = _read(client, limit=2)
        pinned = {"date": COMPACT, "publication_id": first["publication_id"]}
        accepted = client.get("/api/v4/preselection-pools", params={**pinned, "limit": 1000})
        assert accepted.status_code == 200
        second = _read(client, publication_id=first["publication_id"], limit=2,
                       offset=first["pagination"]["next_offset"])
        assert [row["symbol"] for row in first["unified_rows"] + second["unified_rows"]] == [
            row["symbol"] for row in rows
        ]
        rejected = client.get("/api/v4/preselection-pools", params={**pinned, "limit": 1001})
        assert rejected.status_code == 422
        assert rejected.json()["detail"] == "NATIVE_POOL_PAGE_LIMIT_EXCEEDED_MAX_1000"

        monkeypatch.setattr(routes_stage, "_NATIVE_POOL_PAGE_MAX_BYTES", 300)
        rejected = client.get("/api/v4/preselection-pools", params={**pinned, "limit": 3})
        assert rejected.status_code == 413
        assert rejected.json()["detail"] == "NATIVE_POOL_PAGE_TOO_LARGE_USE_SMALLER_LIMIT"
