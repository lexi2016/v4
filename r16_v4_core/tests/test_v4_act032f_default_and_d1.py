from base64 import b64encode
from csv import DictWriter
from datetime import datetime
from hashlib import sha256
from io import StringIO

import pytest
from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, collect_native_inputs
from v4_core.runner.native_d1 import PREPARED_MODE, SOURCE_SCHEMA, STAGE7_POOL, build_d1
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
    (dist / "v45").mkdir(parents=True)
    (dist / "v45" / "entry-nav.js").write_text("export const frozen = true;")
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
    assert "export const frozen" in client.get("/v45/entry-nav.js").text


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
