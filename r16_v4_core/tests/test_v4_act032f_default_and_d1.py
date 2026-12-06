from base64 import b64encode
from csv import DictWriter
from datetime import datetime
from hashlib import sha256
from io import StringIO
import os

import pytest
from fastapi.testclient import TestClient

from test_v4_act032p_session_calendar import native_calendar, pinned_calendar  # fixtures
from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, collect_native_inputs
from v4_core.runner import native_d1
from v4_core.runner.native_d1 import (
    HOURLY_RESEARCH_POOL, HOURLY_RESEARCH_ROLE, PREPARED_MODE, SOURCE_SCHEMA, STAGE7_POOL, build_d1,
    hourly_research_source_binding, next_market_session_binding,
)
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner

DAY = "2026-12-01"
PRIOR = "2026-11-30"
NOW = datetime.fromisoformat(PRIOR + "T19:00:00+08:00")
AVAILABLE = PRIOR + "T17:30:00+08:00"
MAIN = "a_share_main_pool"
HK = "hk_connect_pool"
FUPAN = "a_share_fupan_observation_pool"
HASH = "a" * 64


def digest(raw):
    return sha256(raw).hexdigest()


def pack(raw):
    return b64encode(raw).decode("ascii")


def csv_bytes(records):
    out = StringIO()
    writer = DictWriter(out, fieldnames=list(records[0]))
    writer.writeheader()
    writer.writerows(records)
    return out.getvalue().encode("utf-8")


def source_lane(lane, *, fupan_symbol="600000.SH", entry_pool="true", formal_allowed="false"):
    is_hk = lane == HK
    is_fupan = lane == FUPAN
    compact, signal = DAY.replace("-", ""), PRIOR.replace("-", "")
    scope = "FUPAN_ONLY_STAGE7_NOT_SYNTHESIZED"
    role = (("HK_CONNECT_D1_TOP100_0_2" if is_hk else "A_SHARE_V192_PREMARKET_POOL_V3")
            if not is_fupan else "D1_FUPAN_WATCHLIST")
    model = "3b0d5d5239342439cabf25b30012365a64d78839bc3cd4d90bad7be6ff4aaa07"
    kind, version = "FMLA04_V192_CANONICAL_CANDIDATE", "v1.9.2_FMLA04_TRACE_AWARE_WAIT_SPLIT"
    row = {"trade_date": compact, "target_date": compact, "signal_date": signal}
    if is_hk:
        records = [{**row, "code": f"HK.{n:05d}", "name": f"HK fixture {n}", "rank": n, "score_prob_active": "0.8",
                    "production_allowed": "false", "research_only": "true", "trade_status_contract": "WATCH_ONLY",
                    "selected_strategy": "prob_active", "d1_freshness_status": "PASS"} for n in range(1, 101)]
        provenance = dict.fromkeys(("panel_sha256", "daily_features_sha256", "security_master_artifact_sha256",
                                    "proxy_prob_active_sha256"), HASH)
        provenance.update(model_bundle_sha256=model, source_contract="tdx_vipdoc_71_day_prob_active",
                          security_master_trade_date=signal)
    elif is_fupan:
        records = [{**row, "ts_code": fupan_symbol, "name": "股票甲", "pool_rank": "1", "pool_score": "104",
                    "stage_id": "D_MINUS_1_FUPAN", "pool_type": "D_MINUS_1_FUPAN_OBSERVATION_POOL",
                    "source_tag": "D1_FUPAN", "role": "leader", "theme": "主题", "trigger_condition": "观察承接",
                    "fail_condition": "分歧降级"}]
    else:
        records = [{**row, "ts_code": "600000.SH", "stock_name": "股票甲", "review_rank_v19": 1,
                    "entry_pool": entry_pool, "premarket_pool_score": "67.5", "formal_recommendation_allowed": formal_allowed,
                    "rank_usage_boundary": "RANK_FOR_REVIEW_ONLY_NOT_BUY_PRIORITY",
                    "source_kind": kind, "selector_version": version, "premarket_score_formula": "V3_PREMARKET_POOL_V1"}]
        provenance = dict.fromkeys(("panel_sha256", "fmla04_role_sha256", "feature_vector_sha256",
                                    "oracle_bundle_sha256", "score_v19_multihead_sha256"), HASH)
        provenance.update(selector_version=version, source_kind=kind,
                          formula_source="computed_main_chart_formula_20260515", premarket_score_formula="V3_PREMARKET_POOL_V1")

    artifact = csv_bytes(records)
    extra = {}
    if is_fupan:
        parts = {
            "anchor_role": csv_bytes([{"stock": "股票甲", "theme": "主题", "role_type": "leader", "tomorrow_if_weak": "分歧降级"}]),
            "theme_stocks": csv_bytes([{"target_trade_date": signal, "name": "股票甲",
                                       "code": fupan_symbol.split(".")[0]}]),
            "prior_plan": csv_bytes([{"mapped_theme": "主题", "tomorrow_scenario": "观察承接"}]),
            "intraday_handoff": csv_bytes([{"theme": "主题", "close_role": "延续"}]),
        }
        extra["source_components"] = {name: pack(raw) for name, raw in parts.items()}
        receipt = json_bytes({"schema_version": "v3_5.d1_review_sources.v2", "status": "PARTIAL", "trade_date": signal,
                              "lane_scope": scope, "generated_at": AVAILABLE, "selector_sha256": HASH,
                              "inputs_sha256": HASH, "source_oracle_sha256": HASH, "public_manifest_sha256": HASH,
                              "outputs": {name: {"sha256": digest(raw)} for name, raw in parts.items()},
                              "counts": dict.fromkeys(parts, 1), **SAFE})
        manifest = json_bytes({"status": "FUPAN_WATCHLIST_POOL_READY_DATA_PARTIAL", "lane_scope": scope,
                               "fupan_pool_rule": "AUTO_FUPAN_THEN_VIDEO_SECOND_REVIEW", "stage7_row_count": 0,
                               "video_fupan_status": "VIDEO_FUPAN_POOL_NOT_READY", "video_fupan_stock_rows_added": 0,
                               "selector_source_binding": {"signal_date": signal, "sha256": HASH},
                               "signal_date": signal, "target_date": compact, "row_count": 1, "auto_fupan_row_count": 1,
                               "source_inputs_sha256": HASH, "source_receipt_sha256": digest(receipt), **SAFE})
    else:
        run = "fixture-source-run"
        manifest = json_bytes({"schema_version": "v3_shared_data.manifest.v1", "source_id": "fixture",
                               "trade_date": compact, "signal_date": signal, "captured_at": AVAILABLE,
                               "stage_id": "D1_PREMARKET", "temporal_cutoff_safe": True,
                               "market": "HK_CONNECT" if is_hk else "A_SHARE", "row_count": len(records),
                               "artifact_sha256": digest(artifact),
                               "artifact_relative": f"runs/{compact}/{role}/{run}/artifact.csv", "provenance": provenance})
        receipt = json_bytes({"schema_version": "v3_shared_data.receipt.v1", "source_id": "fixture",
                              "trade_date": compact, "stage_id": "D1_PREMARKET", "owner": "v3_shared_data", "role": role,
                              "finished_at": AVAILABLE, "status": "READY", "run_id": run,
                              "artifact_sha256": digest(artifact), "manifest_sha256": digest(manifest), **SAFE})
    return {"source_contract": role, "target_date": DAY, "signal_date": PRIOR, "available_at": AVAILABLE,
            "artifact_csv_b64": pack(artifact), "manifest_json_b64": pack(manifest), "receipt_json_b64": pack(receipt),
            "source_sha256": digest(artifact), "manifest_sha256": digest(manifest), "receipt_sha256": digest(receipt), **extra}


def binding():
    calendar = {"target_date": DAY, "prior_session": PRIOR, "source_sha256": HASH,
                "sessions": [{"trade_date": date, "is_session": True} for date in (PRIOR, DAY)]}
    return {"schema": SOURCE_SCHEMA, "calendars": {"A": calendar, "HK": calendar},
            "lanes": {lane: source_lane(lane) for lane in (MAIN, HK, FUPAN)}}


def _original_research_pool(tmp_path, monkeypatch, *, calendar=None, defect=None, available=AVAILABLE):
    root = tmp_path / "original-preselection"
    monkeypatch.setattr(native_d1, "_HOURLY_RESEARCH_ROOT", root)
    day, prior = DAY.replace("-", ""), PRIOR.replace("-", "")
    folder = root / day
    (folder / "receipts").mkdir(parents=True)
    filename = HOURLY_RESEARCH_POOL + ".json"
    shared = {"trade_date": day, "pool_id": HOURLY_RESEARCH_POOL, "source_role": HOURLY_RESEARCH_ROLE,
              "source_sha256": "a" * 64}
    rows = []
    for rank, code in enumerate(("600001", "920564"), 1):
        rows.append({"symbol": f"A.{code}", "code": code, "market": "A", "pool_id": HOURLY_RESEARCH_POOL,
                     "target_date": day, "signal_date": prior, "first_source_dt": PRIOR + "T10:00:00+08:00",
                     "stock_name": "Exact research name", "article_count": 1, "pool_score": 1, "pool_rank": rank,
                     "source_article_ids": [f"article-{rank}"], "recommendation_status": "RESEARCH_ONLY",
                     "trade_status_contract": "RESEARCH_ONLY_NO_BUY_GATE",
                     "entity_resolution_source": "hourly_research_stock_code", **SAFE})
    if defect == "duplicate_symbol":
        rows[1].update(code=rows[0]["code"], symbol=rows[0]["symbol"])
    if defect == "duplicate_article":
        rows[1]["source_article_ids"] = rows[0]["source_article_ids"]
    if defect == "non_equity":
        rows[0].update(code="510300", symbol="A.510300")
    if defect == "other_market":
        rows[0]["market"] = "HK"
    if defect == "live_buy":
        rows[0]["buy_gate_updated"] = True
    if defect == "wrong_date":
        rows[0]["target_date"] = prior
    if defect == "future_article":
        rows[0]["first_source_dt"] = PRIOR + "T20:00:00+08:00"
    artifact = json_bytes({"schema_version": "v3_5.preselection_pool.v1", "market": "A",
                           "producer_id": "v3_5_hourly_research_window_v1",
                           "status": "RESEARCH_RECOMMENDATION_POOL_READY",
                           "source_path": f"research/hourly/live/{prior}/1000.json", "rows": rows,
                           "cannot_confirm": ["RESEARCH_ONLY_NO_BUY_GATE", "EMPTY_ORIGINAL_VENDOR"], **shared, **SAFE})
    receipt = {"schema_version": "v3_5.preselection_pool_receipt.v1", "artifact_sha256": digest(artifact),
               "artifact_path": f"preselection_pools/{day}/{filename}", **shared}
    if defect == "receipt_role":
        receipt["source_role"] = "CALLER_CHOSEN"
    values = {folder / filename: artifact, folder / "receipts" / filename: json_bytes(receipt),
              folder / "manifest.json": json_bytes({HOURLY_RESEARCH_POOL: HASH if defect == "manifest" else digest(artifact)})}
    moment = datetime.fromisoformat(available).timestamp()
    for path, raw in values.items():
        path.write_bytes(raw)
        os.utime(path, (moment, moment))
    artifact_raw, receipt_raw, manifest_raw = values.values()
    monkeypatch.setattr(native_d1, "_HOURLY_RESEARCH_SEALS", {(PRIOR, DAY): {
        "source_sha256": digest(artifact_raw), "receipt_sha256": digest(receipt_raw),
        "manifest_sha256": digest(manifest_raw), "hourly_source_sha256": shared["source_sha256"],
        "available_at": available, "calendar_sha256": calendar.sha256 if calendar is not None else HASH,
    }})


def _add_research_source(sealed):
    source = binding()
    source["calendars"]["A"] = next_market_session_binding(PRIOR, "A", sealed)
    source["lanes"][HOURLY_RESEARCH_POOL] = hourly_research_source_binding(DAY, PRIOR)
    return source


def test_bound_hourly_research_pool_keeps_pit_dedup_and_market_lanes(tmp_path, monkeypatch, native_calendar):
    _original_research_pool(tmp_path, monkeypatch, calendar=native_calendar)
    source = _add_research_source(native_calendar)
    monkeypatch.setattr(native_d1, "_hourly_research_snapshot",
                        lambda *_: pytest.fail("sealed consumer attempted to read original owner files"))
    output, rejected = build_d1(DAY, source, NOW, calendar=native_calendar)
    assert not rejected
    lane = output[HOURLY_RESEARCH_POOL]
    assert lane["source_binding"]["available_at"] == AVAILABLE
    assert lane["source_binding"]["role"] == HOURLY_RESEARCH_ROLE
    assert lane["status"] == "PARTIAL_WITH_ROWS"
    assert lane["cannot_confirm"] == ["D1_RESEARCH_OPENING_WINDOW_NOT_COMPLETE", "D1_RESEARCH_UPSTREAM_GAPS_RETAINED:1"]
    assert [(row["symbol"], row["pool_rank"]) for row in lane["rows"]] == [("600001.SH", 1), ("920564.BJ", 2)]
    assert all(row["market"] == "A" and row["recommendation_status"] == "WATCH_ONLY"
               and row["research_only"] is True and all(row[key] is False for key in SAFE) for row in lane["rows"])
    assert len(output[HK]["rows"]) == 100 and {row["market"] for row in output[HK]["rows"]} == {"HK"}
    earlier = datetime.fromisoformat(PRIOR + "T17:29:59+08:00")
    output, rejected = build_d1(DAY, source, earlier, calendar=native_calendar)
    assert rejected[HOURLY_RESEARCH_POOL] == "D1_RESEARCH_AFTER_POINT_IN_TIME"
    assert HOURLY_RESEARCH_POOL not in output
    source["lanes"][HOURLY_RESEARCH_POOL]["available_at"] = earlier.isoformat()
    assert build_d1(DAY, source, NOW, calendar=native_calendar)[1][HOURLY_RESEARCH_POOL] == (
        "D1_RESEARCH_ORIGINAL_BINDING_MISMATCH")


@pytest.mark.parametrize("defect", ["duplicate_symbol", "duplicate_article", "non_equity", "other_market",
                                    "wrong_date", "live_buy", "future_article"])
def test_hourly_research_rejects_unqualified_original_rows_without_losing_other_pools(
    tmp_path, monkeypatch, native_calendar, defect,
):
    _original_research_pool(tmp_path, monkeypatch, calendar=native_calendar, defect=defect)
    output, rejected = build_d1(DAY, _add_research_source(native_calendar), NOW, calendar=native_calendar)
    assert rejected == {HOURLY_RESEARCH_POOL: "D1_RESEARCH_OWNER_ROW_UNBOUND"}
    assert set(output) == {MAIN, HK, FUPAN}


@pytest.mark.parametrize("defect", ["receipt_role", "manifest"])
def test_hourly_research_requires_original_trio(tmp_path, monkeypatch, defect):
    _original_research_pool(tmp_path, monkeypatch, defect=defect)
    with pytest.raises(ValueError, match="D1_RESEARCH_OWNER_RECEIPT_OR_MANIFEST_UNBOUND"):
        hourly_research_source_binding(DAY, PRIOR)


def test_hourly_research_cannot_self_assert_shipping_or_calendar(tmp_path, monkeypatch, native_calendar):
    _original_research_pool(tmp_path, monkeypatch, calendar=native_calendar)
    source = _add_research_source(native_calendar)
    group = source["lanes"][HOURLY_RESEARCH_POOL]
    raw = group["artifact_json_b64"]
    group["artifact_json_b64"] = pack(b"forged wire")
    assert build_d1(DAY, source, NOW, calendar=native_calendar)[1][HOURLY_RESEARCH_POOL] == (
        "D1_SOURCE_DIGEST_MISMATCH:artifact_json_b64")
    group["artifact_json_b64"] = raw
    group["source_sha256"] = "0" * 64
    assert build_d1(DAY, source, NOW, calendar=native_calendar)[1][HOURLY_RESEARCH_POOL] == (
        "D1_RESEARCH_ORIGINAL_BINDING_MISMATCH")
    group["source_contract"] = "CALLER_CHOSEN"
    assert build_d1(DAY, source, NOW, calendar=native_calendar)[1][HOURLY_RESEARCH_POOL] == "D1_RESEARCH_SOURCE_ROLE_UNBOUND"
    source["calendars"]["A"]["source_sha256"] = HASH
    assert build_d1(DAY, source, NOW, calendar=native_calendar)[1][HOURLY_RESEARCH_POOL] == (
        "D1_RESEARCH_CALENDAR_IDENTITY_UNBOUND")


def test_hourly_research_appears_in_native_prepared_d1_and_existing_api(
    capture_home, tmp_path, monkeypatch, native_calendar,
):
    _original_research_pool(tmp_path, monkeypatch, calendar=native_calendar)
    config = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(config)
    staged = owner.inputs / DAY / "staged"
    staged.mkdir(parents=True)
    role = "pool/d1"
    body = json_bytes({"trade_date": DAY, "role": role, "capture_mode": REAL_CAPTURE,
                       "observed_at": NOW.isoformat(), "source_timestamp": AVAILABLE, "d1_preparation": True,
                       "native_d1_inputs": _add_research_source(native_calendar), **SAFE})
    (staged / "d1-research.json").write_bytes(body)
    index = json_bytes({"schema": STAGING_SCHEMA, "trade_date": DAY, "capture_mode": REAL_CAPTURE,
                        "capture_owner": "test-source-owner",
                        "sources": {role: {"path": "d1-research.json", "sha256": digest(body)}}, **SAFE})
    pin = digest(index)
    (staged / f"{pin}.json").write_bytes(index)
    collect_native_inputs(config, DAY, staged_pin=pin, admit=True, prepare_d1=True, clock=lambda: NOW)
    outcome = owner.prepare_d1(DAY, asof=NOW, calendar=native_calendar, expected_source_sha256=digest(body))
    assert outcome["execution_mode"] == PREPARED_MODE and outcome["counts"][HOURLY_RESEARCH_POOL] == 2
    response = TestClient(create_app(config=config, default_ui_compat=True)).get(
        "/api/v4/preselection-pools", params={"date": DAY},
    ).json()
    assert response["execution_mode"] == PREPARED_MODE
    assert any(pool["pool_id"] == HOURLY_RESEARCH_POOL and pool["pool_size"] == 2 for pool in response["pools"])
    assert any(row["canonical_symbol"] == "920564.BJ" for row in response["a_all_pool_rows"])


@pytest.mark.parametrize("broken", ["source_sha256", "signal_date", "available_at"])
def test_d1_independently_rejects_unbound_main_source_without_losing_hk_and_fupan(broken):
    source = binding()
    source["lanes"][MAIN][broken] = {
        "source_sha256": HASH, "signal_date": DAY, "available_at": DAY + "T09:26:00+08:00",
    }[broken]
    pools, rejected = build_d1(DAY, source, NOW)
    assert set(pools) == {HK, FUPAN}
    assert len(pools[HK]["rows"]) == 100 and pools[FUPAN]["status"] == "PARTIAL_WITH_ROWS"
    assert set(rejected) == {MAIN}


def test_fupan_rejects_rehashed_aggregate_that_disagrees_with_receipt_bound_components():
    from base64 import b64decode

    source = binding()
    fupan = source["lanes"][FUPAN]
    forged = b64decode(fupan["artifact_csv_b64"]).replace(b"600000.SH", b"600001.SH")
    fupan.update(artifact_csv_b64=pack(forged), source_sha256=digest(forged))
    pools, rejected = build_d1(DAY, source, NOW)
    assert set(pools) == {MAIN, HK}
    assert rejected[FUPAN] == "D1_FUPAN_AGGREGATE_DIFFERS_FROM_ORIGINAL_COMPONENTS"


def test_fupan_reconstructs_receipt_bound_bse_920_symbol():
    source = binding()
    source["lanes"][FUPAN] = source_lane(FUPAN, fupan_symbol="920564.BJ")

    pools, rejected = build_d1(DAY, source, NOW)

    assert not rejected
    assert pools[FUPAN]["status"] == "PARTIAL_WITH_ROWS"
    assert [row["symbol"] for row in pools[FUPAN]["rows"]] == ["920564.BJ"]


def test_prepared_d1_remains_preview_only_and_same_input_can_publish_at_open(capture_home):
    config = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(config)
    staged = owner.inputs / DAY / "staged"
    staged.mkdir(parents=True)
    role = "pool/d1"
    body = json_bytes({"trade_date": DAY, "role": role, "capture_mode": REAL_CAPTURE,
                       "observed_at": NOW.isoformat(), "source_timestamp": AVAILABLE,
                       "d1_preparation": True, "native_d1_inputs": binding(), **SAFE})
    (staged / "d1.json").write_bytes(body)
    index = json_bytes({"schema": STAGING_SCHEMA, "trade_date": DAY, "capture_mode": REAL_CAPTURE,
                        "capture_owner": "test-source-owner",
                        "sources": {role: {"path": "d1.json", "sha256": digest(body)}}, **SAFE})
    pin = digest(index)
    (staged / f"{pin}.json").write_bytes(index)
    with pytest.raises(ValueError, match="CAPTURE_FUTURE_TRADE_DATE"):
        collect_native_inputs(config, DAY, staged_pin=pin, admit=True, materialize=True, clock=lambda: NOW)
    result = collect_native_inputs(config, DAY, staged_pin=pin, admit=True, materialize=True,
                                   prepare_d1=True, clock=lambda: NOW)
    assert result["execution_mode"] == PREPARED_MODE
    assert result["materialization"]["counts"] == {MAIN: 1, HK: 100, FUPAN: 1}
    assert result["materialization"]["status"] == "PARTIAL"
    client = TestClient(create_app(config=config, default_ui_compat=True))
    path = "/api/v4/preselection-pools"
    params = {"date": "20261201", "limit": 1, "offset": 0}
    first = client.get(path, params=params).json()
    assert first["execution_mode"] == PREPARED_MODE and first["pagination"]["next_offset"] == 1
    assert {pool["pool_id"]: pool["pool_size"] for pool in first["pools"]} == {
        "a_d1_premarket_pool": 1, "hkconnect_d1_top100": 100, "a_d1_fupan_watchlist_pool": 1}
    assert first["pagination"]["pools"]["hkconnect_d1_top100"]["next_offset"] == 1
    complete = client.get(path, params={"date": "20261201", "limit": 200}).json()
    assert complete["ok"] and complete["module_id"] == "unified_preselection_pools"
    hk_pool = next(group for group in complete["pools"] if group["pool_id"] == "hkconnect_d1_top100")
    assert hk_pool["status"] == "STRICT_0_2_READY" and hk_pool["source_role"] == "SHARED_VERIFIED_HK_0_2"
    assert hk_pool["returned_rows"] == 100 and hk_pool["rows"][0]["trade_date"] == "20261201"
    missing = complete["unavailable_pools"]
    for name in ("video", "trend", "bridge", "quant"):
        assert missing[f"a_share_{name}_pool"] == {
            "status": "CANNOT_CONFIRM", "row_count": None, "rows": [],
            "cannot_confirm": ["NATIVE_D1_OWNER_SOURCE_UNAVAILABLE"],
        }
    history = client.get("/api/v4/research/workbench/history").json()
    assert history["dates"] == history["days"] == []
    route = f"/api/v4/research/workbench/days/{DAY}"
    loaded = client.get(route)
    assert loaded.status_code == 200
    day_model = loaded.json()
    revision = day_model["generation"]
    assert day_model["source_date"] == DAY
    assert client.get(route, params={"revision": revision}).status_code == 200
    assert day_model["native_evidence"]["execution_mode"] == PREPARED_MODE
    assert day_model["native_evidence"]["pools"][HK] == {"row_count": 100, "status": "READY"}
    assert day_model["rows"] == [] and day_model["formula_groups"]["group_counts"] == {"b23_entry": None, "pb2_confirm": None}
    assert day_model["status"] == "CANNOT_CONFIRM"
    assert client.get(route, params={"revision": HASH}).status_code == 404
    assert client.get(f"/api/v4/research/workbench/days/{PRIOR}").status_code == 404
    catalog = client.get("/api/v1/runs/date-list").json()
    assert "20261201" in catalog["dates"]
    assert "20261201" not in catalog["stage_dates"]
    for lane in ("US_MAPPING", "OVERSOLD"):
        manager = client.get(f"/api/v4/manager-workbench/days/{DAY}/recommendations/{lane}").json()
        assert manager["status"] == "CANNOT_CONFIRM" and manager["data"]["stocks"] == []
        assert manager["lanes"][lane.lower()]["count"] is None
        assert {"code": f"NATIVE_MANAGER_{lane}_OWNER_EVIDENCE_UNAVAILABLE"} in manager["data"]["gaps"]
    params["offset"] = 1
    second = client.get(path, params=params).json()
    assert second["publication_id"] == first["publication_id"] and second["pagination"]["next_offset"] == 2
    assert second["input_fingerprint"] == first["input_fingerprint"] == revision
    due = datetime.fromisoformat(DAY + "T09:25:00+08:00")
    result = owner.run_date(DAY, asof=due, mode="NATURAL", run_id="read-test", scheduled_for=due)
    assert result["publications"][0]["kind"] == "pool"
    assert client.get(path, params=params).json()["execution_mode"] == "NATURAL"

    # A prior-minute close was admitted after the natural publication. Backfill
    # adds the narrow supplement and must leave the original active file intact.
    stage_role = "stage/STAGE_1445_1500"
    prior = owner.inputs / PRIOR
    prior.mkdir()
    source = {"trade_date": PRIOR, "role": stage_role, "capture_mode": REAL_CAPTURE,
              "source_timestamp": f"{PRIOR}T14:59:00+08:00", "observed_at": f"{PRIOR}T21:00:00+08:00",
              "upstream_evidence": {"A": {"artifact_ref": {"sha256": HASH}, "manifest_ref": {"sha256": "b" * 64},
                                           "eligible": 1, "requested": 2}},
              "markets": {"A": {"status": "PARTIAL", "cutoff_at": f"{PRIOR}T15:00:00+08:00",
                                "gaps": ["RAW_UPSTREAM_PARTIAL"], "candidate_rows": [{"symbol": "600001.SH",
                                    "name": "分钟样本", "trade_date": PRIOR, "market": "A", "last_price": 11.5,
                                    "available_at": f"{PRIOR}T14:59:00+08:00", "raw_artifact_sha256": HASH,
                                    "raw_manifest_sha256": "b" * 64}]}}, **SAFE}
    stage_raw = json_bytes(source)
    (prior / "stage7.json").write_bytes(stage_raw)
    (prior / "manifest.json").write_bytes(json_bytes({"schema": "v4.native_workflow_inputs.v1", "trade_date": PRIOR,
        "sources": {stage_role: {"path": "stage7.json", "sha256": digest(stage_raw)}}, **SAFE}))
    base = owner.publications.read(DAY, "pool", "d1")
    base_commit, _ = owner.publications.records(DAY)
    immutable = config.data_dir / "publications" / DAY / "pool" / "d1" / (base["publication_id"] + ".json")
    before = (immutable.read_bytes(), immutable.stat().st_mtime_ns)
    later = datetime.fromisoformat(DAY + "T10:00:00+08:00")
    replay = owner.run_date(DAY, asof=later, mode="BACKFILL", roles=frozenset({role}))
    assert [item["slot"] for item in replay["publications"]] == ["d1", "d1_stage7"], replay["cannot_confirm"]
    supplement_id = replay["publications"][1]["publication_id"]
    assert before == (immutable.read_bytes(), immutable.stat().st_mtime_ns)
    assert base in owner.publications.records(DAY, publication_id=base_commit)[1]
    assert replay["composite_publication_id"] != base_commit
    assert owner.publications.read(DAY, "pool", "d1") == base
    attached = client.get(path, params={"date": "20261201", "limit": 200}).json()
    lane = next(group for group in attached["pools"] if group["pool_id"] == STAGE7_POOL)
    assert attached["execution_mode"] == "NATURAL" and attached["input_fingerprint"] == base["publication_id"]
    assert lane["base_publication_id"] == base["publication_id"] and lane["execution_mode"] == "BACKFILL"
    assert lane["status"] == "PARTIAL_WITH_ROWS" and lane["pool_size"] == 1
    assert lane["rows"][0]["symbol"] == "600001.SH" and lane["rows"][0]["last_price"] == 11.5
    assert lane["rows"][0]["source_launch"]["publication_id"] == supplement_id
    assert owner.run_date(DAY, asof=later, mode="BACKFILL", roles=frozenset({role}))["publications"][1]["publication_id"] == supplement_id
    owner.publications.publish(DAY, "pool", "d1", base["payload"], input_sha256="d" * 64,
                               observed_at=later.isoformat(), mode="NATURAL", run_id="new-natural-base")
    unbound = client.get(path, params={"date": "20261201", "limit": 200}).json()
    assert not any(group["pool_id"] == STAGE7_POOL for group in unbound["pools"])


def test_default_ui_retains_native_api_and_refuses_panel_data(tmp_path):
    config = V4Config.from_env(tmp_path / "native", api_port=18874, enable_native_workflows=True)
    panel = tmp_path / "panel"
    panel.mkdir()
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<h1>Frozen shell</h1>")
    (panel / "workbench.html").write_text("<h1>Original dashboard</h1>")
    (panel / "workbench.js").write_text("let title='dashboard';")
    (panel / "data.json").write_text("{}")
    with pytest.raises(ValueError, match="DEFAULT_UI_COMPAT_REQUIRES_ISOLATED_NATIVE_BACKEND"):
        create_app(config=V4Config.from_env(tmp_path / "default"), default_ui_compat=True)
    assert TestClient(create_app(config=config)).get("/api/v3/research/dates").status_code == 404
    app = create_app(config=config, research_panel_root=panel, web_dist=dist, default_ui_compat=True)
    client = TestClient(app)
    assert client.get("/api/v4/research/dates").status_code == 200
    assert client.post("/api/v4/research/dates").status_code == 405
    assert client.get("/api/v3/research/dates").status_code == 404
    assert client.get("/api/v3/__not_allowed").status_code == 404
    assert client.get("/api/v4/preselection-pools?date=20269999").status_code == 422
    assert "Original dashboard" in client.get("/research-panel/workbench.html").text
    assert client.get("/research-panel/workbench.js").status_code == 200
    assert client.get("/research-panel/data.json").status_code == 404
    retired_script = client.get("/v45/entry-nav.js")
    assert retired_script.status_code == 404 and retired_script.json() == {"detail": "Not Found"}
    assert "Frozen shell" in client.get("/v45/selection").text
    assert client.get("/v45/research", follow_redirects=False).headers["location"] == (
        "/research-panel/workbench.html?mode=current"
    )
    assert client.get("/v45/review", follow_redirects=False).headers["location"] == "/?view=review"


@pytest.mark.parametrize(("entry", "formal", "accepted"), [
    ("true", "false", True), ("1", "0", True), ("1", "1", False), ("true", "true", False),
    ("0", "0", False), ("yes", "0", False), ("1", "no", False),
])
def test_d1_bound_a_pool_accepts_only_canonical_bool_encodings(entry, formal, accepted):
    source = binding()
    source["lanes"][MAIN] = source_lane(MAIN, entry_pool=entry, formal_allowed=formal)
    pools, rejected = build_d1(DAY, source, NOW)
    assert len(pools[HK]["rows"]) == 100
    if accepted:
        assert MAIN not in rejected and len(pools[MAIN]["rows"]) == 1
        assert pools[MAIN]["rows"][0]["recommendation_status"] == "WATCH_ONLY"
        assert pools[MAIN]["rows"][0]["production_allowed"] is False
    else:
        assert MAIN not in pools and "D1_A_FROZEN_ROW_INVALID" in rejected[MAIN]
