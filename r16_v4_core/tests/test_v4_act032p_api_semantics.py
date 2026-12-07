"""R9 method/path evidence and exact-publication API regressions in a scratch app."""

from hashlib import sha256
import json
import os
import re
import socket
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from test_v4_act032p_composite import DAY, NEXT, exact_app, workbench
from test_v4_act032p_research_review_contract import _publish_manager
from test_v4_act032p_session_calendar import pinned_calendar
from test_v4_r9_consolidation import KEPT_92_ROUTES
from v4_core.api.app import create_app
from v4_core.read_models.review_evidence import hk_close_cache_evidence


AS = "/api/v4/research/a-share"
WB = "/api/v4/research/workbench"
RESEARCH = "/api/v4/research"
MANAGER = "/api/v4/manager-workbench"
COMPACT = DAY.replace("-", "")
FORMULA = "ACTIVE_MA_USER_20261021_V1"

# Each citation identifies the case below or a retained focused test. Routes
# outside this table are not credited for semantic parity on transport alone.
SEMANTICS = {
    f"{AS}/company-materials": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{AS}/daily-product": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{AS}/event-cases": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{AS}/history": ("formula_unsupported_and_invalid_identity", "CS01/CS06"),
    f"{AS}/original-chart": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{AS}/original-chart/{{asset}}": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{AS}/top200-hit": ("publication_history_and_unknown_pin", "CS01/CS06"),
    f"{WB}/workflow-contract": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{WB}/history": ("test_latest_materialized_workbench_excludes_prepared_pool_only_day", "API08/CS01"),
    f"{WB}/days/{{source_date}}/events": ("test_native_sse_restart_replay_and_exact_last_event_id", "CS01/CONC-07"),
    f"{WB}/days/{{source_date}}/formula-daily-k/{{symbol}}":
        ("test_original_d35c_overlay_binds_source_roster_chart_identity_and_exact_bars", "CS03/CS06"),
    f"{WB}/days/{{source_date}}/f10/{{symbol}}": ("test_stock_f10_and_scores_enforce_native_publication_revision", "CS06"),
    f"{WB}/days/{{source_date}}/single-research/{{symbol}}":
        ("test_stock_f10_and_scores_enforce_native_publication_revision", "CS06"),
    f"{WB}/days/{{source_date}}/v192-assets/{{symbol}}":
        ("test_v192_catalog_requires_model_revision_and_shows_metadata_only", "CS06"),
    f"{WB}/days/{{source_date}}/single-research/{{symbol}}/assets/{{kind}}":
        ("test_asset_bytes_require_exact_route_selectors", "CS06"),
    f"{WB}/days/{{source_date}}/v192-assets/{{symbol}}/{{kind}}":
        ("test_asset_bytes_require_exact_route_selectors", "CS06"),
    f"{WB}/days/{{source_date}}/skill-r2/assets/{{symbol}}/{{kind}}":
        ("test_asset_bytes_require_exact_route_selectors", "CS06"),
    f"{RESEARCH}/zero-to-history-high-position": ("test_position_retains_exact_pin_and_frozen_card_contract", "CS06"),
    f"{RESEARCH}/lane": ("test_native_research_projection_contracts", "API04/API08/CS01"),
    f"{RESEARCH}/machine-cards": ("test_native_research_projection_contracts", "API05/CS01"),
    f"{RESEARCH}/stock-clues": ("test_native_research_projection_contracts", "API05/CS01"),
    f"{RESEARCH}/dates": ("test_native_research_projection_contracts", "API08/CS01"),
    f"{RESEARCH}/wechat/materials/mentions": ("test_wechat_mentions_empty_retains_exact_frozen_query_and_flags", "API06"),
    "/api/v4/manual-collection/{job_id}": ("test_post_readbacks_are_bound_and_job_mutations_are_local", None),
    f"{MANAGER}/runs/{{id}}": ("test_post_readbacks_are_bound_and_job_mutations_are_local", None),
    "/api/v1/runs/date-list": ("test_exact_evidence_dates_and_legacy_research_navigation", "API08"),
    "/api/v4/workbench/stage": ("test_rich_stage_stock_evidence_and_intraday_share_one_publication", "API01/CS06"),
    f"{MANAGER}/reviews/{{date}}": ("test_mature_manager_queries_preserve_plan_and_row_bindings", "API-REVIEW-02/CS06"),
    f"{MANAGER}/announcement-flash": ("test_active_sop_and_announcement_absence", "CS01/CS06"),
    f"{RESEARCH}/single-stock-repair-sop": ("test_active_sop_and_announcement_absence", "CS01"),
    "/api/v4/operations/sop": ("test_active_sop_and_announcement_absence", None),
    "/api/v4/workbench/stage-batch": ("publication_history_and_unknown_pin", "API01/API02/CS06"),
    "/api/v4/tasks/status": ("bound_gap_and_sqlite_drift", "CS01/CS06"),
    f"{RESEARCH}/latest-event": ("publication_history_and_unknown_pin", "CS01"),
    f"{RESEARCH}/events": ("test_native_sse_restart_replay_and_exact_last_event_id", "CS01/CONC-07"),
    f"{RESEARCH}/day": ("bound_gap_and_sqlite_drift", "API03/CS01"),
    f"{RESEARCH}/pdf-documents/{{document_id}}": ("bound_gap_and_sqlite_drift", "API09/CS01"),
    f"{RESEARCH}/evidence-search": ("unsupported_evidence_filter", "API10"),
    f"{RESEARCH}/stage-report-evidence": ("unsupported_evidence_filter", "API10"),
    f"{MANAGER}/mapping-catalog": ("publication_history_and_unknown_pin", "MGR01/CS01/CS06"),
    f"{MANAGER}/days/{{date}}": ("publication_history_and_unknown_pin", "MGR03/CS01/CS06"),
    f"{MANAGER}/history": ("publication_history_and_unknown_pin", "CS01/CS06"),
    f"{MANAGER}/hk-history": ("test_hk_history_never_mixes_sqlite_and_composite (raw owner unavailable)", "CS01/CS06"),
    f"{MANAGER}/days/{{date}}/recommendations/{{lane}}":
        ("publication_history_and_unknown_pin", "MGR01/MGR02/CS01/CS06"),
    f"{MANAGER}/stocks/{{symbol}}": ("legacy_only_for_unpinned_and_unknown_pin", "MGR01/CS06"),
    "/api/v4/preselection-pools": ("test_composite_review_and_missing_pool_do_not_change_after_sqlite_writes", "API07/CS01/CS06"),
    "/api/v4/review": ("test_composite_review_and_missing_pool_do_not_change_after_sqlite_writes", "API-REVIEW-01/CS01/CS06"),
    "/api/v4/review/generate": ("test_review_complete_envelope_and_read_only_generate", "API-REVIEW-03"),
}

READBACK_POSTS = {
    "/api/v4/workbench/stage/ensure", "/api/v4/stage-center/selection/ensure", "/api/v4/review/generate",
    "/api/v4/manager/research/announcements/refresh",
}
LEDGER_POSTS = {
    f"{MANAGER}/announcement-flash/update", f"{MANAGER}/announcement-flash/resume",
    f"{MANAGER}/announcement-flash/{{job_id}}/execute-preprocessed", f"{MANAGER}/announcement-flash/{{job_id}}/stop",
    "/api/v4/manual-collection",
    f"{MANAGER}/runs", f"{MANAGER}/runs/{{id}}/retry",
}
for suffix in ("", "/context", "/top200", "/projections"):
    SEMANTICS[f"{WB}/days/{{source_date}}{suffix}"] = (
        "test_workbench_routes_use_one_pin_and_do_not_fall_back_to_sqlite", "CS01/CS06",
    )
for suffix in ("/charts", "/company/{symbol}", "/v192", "/versions", "/observations"):
    SEMANTICS[f"{WB}/days/{{source_date}}{suffix}"] = (
        "test_workbench_routes_use_one_pin_and_do_not_fall_back_to_sqlite (unknown pin only)", "CS06",
    )

PATH_VALUES = {
    "source_date": DAY, "date": COMPACT, "symbol": "600001.SH", "market": "A", "lane": "US_MAPPING",
    "asset": "D35C", "kind": "original", "id": "absent", "job_id": "absent", "document_id": "absent",
    "record_id": "absent", "artifact_id": "absent",
}
SEMANTICS.update({
    "/api/v4/baimao/observations": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    "/api/v4/baimao/x/latest": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    f"{RESEARCH}/articles": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    f"{RESEARCH}/articles/latest": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    f"{RESEARCH}/authoritative": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    f"{RESEARCH}/hourly": ("test_hourly_owner_status_survives_exact_and_latest", "API08/CS01/CS06"),
    f"{RESEARCH}/hourly/latest": ("test_hourly_owner_status_survives_exact_and_latest", "API08/CS01/CS06"),
    f"{RESEARCH}/pdf-relations": ("test_remaining_material_reads_bind_one_snapshot", "API09/API10/CS01/CS06"),
    f"{RESEARCH}/us-market": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    f"{RESEARCH}/wechat/materials": ("test_remaining_material_reads_bind_one_snapshot", "API06/CS01/CS06"),
    f"{RESEARCH}/wechat/materials/{{record_id}}": ("test_remaining_material_reads_bind_one_snapshot", "API06/CS01/CS06"),
    f"{RESEARCH}/wechat/materials/{{record_id}}/artifacts/{{artifact_id}}":
        ("test_remaining_material_reads_bind_one_snapshot", "API06/CS01/CS06"),
    f"{RESEARCH}/wechat/materials/{{record_id}}/mentions":
        ("test_remaining_material_reads_bind_one_snapshot", "API06/CS01/CS06"),
    "/api/v4/manager/research/announcements": ("test_manager_announcement_review_matches_frozen_date_and_owner", "CS01/CS06"),
    "/api/v4/manager/research/announcements/body": ("test_remaining_material_reads_bind_one_snapshot", "CS01/CS06"),
    "/api/v4/manager/stage-selection": ("test_remaining_stage_selectors_and_true_missing_product", "MGR06/CS01"),
    "/api/v4/stage-center/selection": ("test_remaining_stage_selectors_and_true_missing_product", "CS01/CS06"),
    f"{RESEARCH}/opening-observation": ("test_remaining_stage_selectors_and_true_missing_product", "CS01/CS06"),
    f"{RESEARCH}/selection": ("test_remaining_stage_selectors_and_true_missing_product", "MGR04/CS01/CS06"),
    f"{RESEARCH}/selection/manager-decision": ("test_remaining_stage_selectors_and_true_missing_product", "MGR05/CS01/CS06"),
    f"{WB}/classifications/{{market}}": ("test_remaining_runtime_and_static_contracts", "CS01"),
    "/api/v4/meta/stages": ("test_remaining_runtime_and_static_contracts", None),
    "/api/v4/runtime-graph/frontend-build": ("test_remaining_runtime_and_static_contracts", "CS04"),
    "/healthz": ("test_remaining_runtime_and_static_contracts", None),
    "/readyz": ("test_remaining_runtime_and_static_contracts", None),
})

# A verified negative DTO is useful API proof, but does not certify an absent owner.
BOUNDED_MISSING_OWNER = {
    f"{RESEARCH}/pdf-relations": "Native PDF relationship corpus and exact identity index unavailable",
    f"{RESEARCH}/us-market": "Official dated US sector-board archive and owner source date unavailable",
    f"{RESEARCH}/zero-to-history-high-position": "Frozen 25-stock CSV and same-generation owner binding unavailable",
    f"{RESEARCH}/wechat/materials": "Original WeChat Stage A archive/index and cursor unavailable",
    f"{RESEARCH}/wechat/materials/{{record_id}}": "Original WeChat Stage A archive unavailable",
    f"{RESEARCH}/wechat/materials/{{record_id}}/artifacts/{{artifact_id}}": "Original WeChat Stage A artifact unavailable",
    f"{RESEARCH}/wechat/materials/{{record_id}}/mentions": "Original WeChat per-record mentions unavailable",
    f"{RESEARCH}/selection": "Formal matching-native selection product unavailable",
    f"{RESEARCH}/selection/manager-decision": "Independent manager decision publication unavailable",
}

QUERY = {
    f"{RESEARCH}/events": {"once": "true"},
    f"{RESEARCH}/zero-to-history-high-position": {"asof": "20261023", "ts_code": "000156.SZ"},
    f"{WB}/days/{{source_date}}/events": {"once": "true"},
    f"{AS}/history": {"ts_code": "600001.SH", "start_date": DAY, "end_date": DAY, "formula_version": FORMULA},
    f"{RESEARCH}/day": {"archive_date": COMPACT},
    f"{RESEARCH}/pdf-documents/{{document_id}}": {"research_date": COMPACT},
}


def test_r9_response_semantic_evidence_matrix(exact_app):
    cfg, _ = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    registered = {(method.upper(), path) for path, operations in app.openapi()["paths"].items() for method in operations}
    assert len(KEPT_92_ROUTES) == 92
    assert set(SEMANTICS) >= {path for method, path in KEPT_92_ROUTES if method == "GET"}
    assert READBACK_POSTS | LEDGER_POSTS == {path for method, path in KEPT_92_ROUTES if method == "POST"}
    audit_file = os.environ.get("V4_R9_AUDIT_ORIGINAL")
    caller_file = os.environ.get("V4_R9_CALLER_BASELINE")
    callers = {}
    if caller_file:
        callers = {(row["m"], row["path"]): row["flag"]
                   for row in json.loads(Path(caller_file).read_text(encoding="utf-8"))["routes"]}
        assert set(callers) == set(KEPT_92_ROUTES)
    anchors = {}
    if audit_file:
        original = json.loads(Path(audit_file).read_text(encoding="utf-8"))
        assert {(row["method"], row["path"]) for row in original["api_inventory"]["r9_kept_routes"]} == set(KEPT_92_ROUTES)
        anchors = {(row["method"], row["path"]): f'{row["file"]}:{row["line"]}'
                   for row in original["api_inventory"]["routes"]}

    records = []
    with TestClient(app, raise_server_exceptions=False) as client:
        for method, path in KEPT_92_ROUTES:
            assert (method, path) in registered
            case, findings = SEMANTICS.get(path, (None, None))
            key = method, path
            row = {"method": method, "path": path, "registered": True, "assertion": case, "findings": findings,
                   "audit_origin": anchors.get(key), "caller_class": callers.get(key)}

            if method == "GET":
                response = client.get(path.format_map(PATH_VALUES), params=QUERY.get(path, {"date": COMPACT}))
                row["scratch_get_http_status"] = response.status_code
                if response.headers.get("content-type", "").startswith("application/json"):
                    body = response.json()
                    if isinstance(body, dict):
                        row["observed_keys"] = sorted(body)
                        row["observed_schema"] = body.get("schema_version")
                assert response.status_code < 500, (path, response.status_code)
            if method == "POST":
                row["evidence"] = "PUBLICATION_READBACK" if path in READBACK_POSTS else "SCRATCH_SQLITE_JOB_LEDGER_ONLY"
                row["assertion"] = ("test_manager_announcement_review_matches_frozen_date_and_owner"
                                   if path == "/api/v4/manager/research/announcements/refresh"
                                   else "test_post_readbacks_are_bound_and_job_mutations_are_local")
            else:
                row["evidence"] = "SCOPED_ASSERTIONS" if case else "SCRATCH_TRANSPORT_ONLY"
                if not case:
                    status = callers.get(key)
                    row["remaining_proof"] = {
                        "ACTIVE_UI": "FROZEN_CONSUMER_AND_EXACT_OWNER_DTO_NOT_EXERCISED",
                        "ZERO_CALLER": "NO_MATCHING_FROZEN_CONSUMER_IDENTIFIED",
                        "INTERNAL_OR_SCRIPT_ONLY": "INTERNAL_OWNER_CONTRACT_NOT_EXERCISED",
                    }.get(status, "CALLER_OR_OWNER_CONTRACT_CANNOT_CONFIRM")
            if path in BOUNDED_MISSING_OWNER:
                row["owner_body_scope"] = "CANNOT_CONFIRM"
                row["remaining_proof"] = BOUNDED_MISSING_OWNER[path]
            records.append(row)

    matrix_path = os.environ.get("V4_R9_SEMANTICS_OUTPUT")
    if matrix_path:
        evidence = {"inventory": "032O_ORIGINAL_R9_ROUTE_INVENTORY" if audit_file else "IN_REPO_KEEP_LIST",
                    "registrations": len(records), "scratch_gets": 81, "post_readbacks": len(READBACK_POSTS),
                    "scratch_post_job_ledger_mutations": len(LEDGER_POSTS), "live_requests": 0,
                    "scoped_assertions": sum(r["assertion"] is not None for r in records), "routes": records}
        Path(matrix_path).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_bound_gap_and_sqlite_drift(exact_app):
    cfg, native = exact_app
    workbench(native)
    pin = native.manifests.active().publication_id
    app = create_app(config=cfg, default_ui_compat=True)
    target = {"date": DAY, "publication_id": pin, "symbol": "600001.SH"}
    cases = {
        f"{AS}/company-materials": (target, "CANNOT_CONFIRM"),
        f"{AS}/daily-product": (target, "CANNOT_CONFIRM"),
        f"{AS}/event-cases": (target, "CANNOT_CONFIRM"),
        f"{AS}/original-chart": (target, "CANNOT_CONFIRM"),
        f"{AS}/original-chart/D35C": (target, "CANNOT_CONFIRM"),
        f"{RESEARCH}/day": ({"archive_date": COMPACT, "publication_id": pin}, "NOT_MATERIALIZED"),
        f"{RESEARCH}/pdf-documents/pdf-1": ({"research_date": COMPACT, "publication_id": pin}, "NOT_FOUND"),
        f"{WB}/workflow-contract": ({"source_date": DAY, "revision": pin}, None),
        "/api/v4/tasks/status": (target, None),
    }
    with TestClient(app) as client:
        before = {}
        for path, (query, status) in cases.items():
            response = client.get(path, params=query)
            assert response.status_code == 200, response.text
            body = response.json()
            if status is not None:
                assert body["status"] == status
            assert pin in {body.get("publication_id"), body.get("composite_publication_id"), body.get("revision")}
            before[path] = body
        archive = before[f"{RESEARCH}/day"]
        assert archive["schema_version"] == "v3_5.research_day_product.v1"
        assert archive["archive_date"] == COMPACT and archive["authoritative"] is False
        pdf = before[f"{RESEARCH}/pdf-documents/pdf-1"]
        assert pdf["schema_version"] == "v4.zsxq_pdf_document_detail.v1" and pdf["research_date"] == COMPACT
        assert pdf["document"] is None and pdf["pages"] == []
        task = before["/api/v4/tasks/status"]
        assert task["market_evidence"]["A"] == {"status": "CANNOT_CONFIRM", "bar_count": None}
        assert task["runtime_observation_scope"] == "CURRENT_RUNTIME_NOT_PUBLICATION_BOUND"
        assert task["task_runs"] == []
        sqlite = app.state.store
        sqlite.upsert_research_materials([
            {"record_id": "pdf-1", "trade_date": DAY, "source_type": "pdf", "symbol": "600001.SH",
             "payload": {"pages": [{"page_number": 1, "text": "uncommitted"}]}},
        ])
        sqlite.log_task_run("uncommitted", DAY, "workbench", "DONE", {})
        sqlite.record_slot_execution(DAY, "daily_bars", "daily bars", "16:10", "DONE", "uncommitted")
        for path, (query, _) in cases.items():
            assert client.get(path, params=query).json() == before[path], path
            pin_key = "revision" if "revision" in query else "publication_id"
            assert client.get(path, params={**query, pin_key: "0" * 64}).status_code == 404, path
        assert client.get(f"{AS}/company-materials", params={**target, "generation": "0" * 64}).status_code == 412
        assert client.get(f"{AS}/original-chart", params={**target, "input_sha256": "0" * 64}).status_code == 412
        current_task = client.get("/api/v4/tasks/status", params={"date": DAY}).json()
        assert current_task["task_runs"] == [] and current_task["publication_id"] == pin
        current_contract = client.get(f"{WB}/workflow-contract", params={"source_date": DAY}).json()
        assert current_contract["rows"] == before[f"{WB}/workflow-contract"]["rows"]


def test_formula_unsupported_and_invalid_identity(exact_app):
    cfg, _ = exact_app
    with TestClient(create_app(config=cfg, default_ui_compat=True)) as client:
        url = f"{AS}/history"
        query = QUERY[url]
        response = client.get(url, params=query)
        assert response.status_code == 200
        body = response.json()
        assert body["schema_version"] == "v4.a_share_original_formula_history.v1"
        assert body["profile_id"] == FORMULA and body["status"] == "CANNOT_CONFIRM" and body["rows"] == []
        assert all(body[key] == value for key, value in query.items())
        assert client.get(url, params={**query, "start_date": NEXT}).status_code == 422
        assert client.get(url, params={**query, "ts_code": "09988.HK"}).status_code == 422


def test_unsupported_evidence_filter(exact_app):
    cfg, _ = exact_app
    with TestClient(create_app(config=cfg, default_ui_compat=True)) as client:
        for route, query, reason in (
            ("evidence-search", {"as_of": DAY + "T11:00:00+08:00"}, "RESEARCH_EVIDENCE_AS_OF_FILTER_UNSUPPORTED"),
            ("stage-report-evidence", {"stage": "STAGE_1445_1500"}, "RESEARCH_STAGE_OR_SELECTION_RUN_FILTER_UNSUPPORTED"),
            ("stage-report-evidence", {"selection_run": "unknown"}, "RESEARCH_STAGE_OR_SELECTION_RUN_FILTER_UNSUPPORTED"),
        ):
            response = client.get(f"{RESEARCH}/{route}", params=query)
            assert response.status_code == 422 and response.json()["detail"] == reason


def test_publication_history_and_unknown_pin(exact_app):
    cfg, native = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    workbench(native, top_count=200)
    _publish_manager(app.state.publication_index)
    pin = native.manifests.active().publication_id
    query = {"date": DAY, "publication_id": pin, "stages": "STAGE_0925,STAGE_1445_1500"}
    cases = (f"{AS}/top200-hit", "/api/v4/workbench/stage-batch", f"{MANAGER}/mapping-catalog",
             f"{MANAGER}/days/{DAY}", f"{MANAGER}/history", f"{MANAGER}/days/{DAY}/recommendations/US_MAPPING")
    with TestClient(app) as client:
        before = {}
        for path in cases:
            response = client.get(path, params=query)
            assert response.status_code == 200, response.text
            before[path] = response.json()
        assert before["/api/v4/workbench/stage-batch"]["schema_version"] == "v4.stage_timeline_batch.v1"
        assert before["/api/v4/workbench/stage-batch"]["status"] == "CANNOT_CONFIRM"
        assert before[f"{AS}/top200-hit"]["schema_version"] == "v4.research.a_share_pool_top200.v1"
        manager = before[f"{MANAGER}/days/{DAY}/recommendations/US_MAPPING"]
        assert manager["schema_version"] == "v4.manager_workbench.v1"
        assert manager["data"]["stocks"][0]["symbol"] == "HK.09988" and manager["data"]["stocks"][0]["row_id"]
        workbench(native, name="new-head", top_count=200, hour=19)
        new_pin = native.manifests.active().publication_id
        assert new_pin != pin
        latest = client.get(f"{RESEARCH}/latest-event", params={"source_date": DAY}).json()
        assert latest["event"]["data"]["composite_publication_id"] == new_pin
        assert latest["event"]["id"] == f"{new_pin}:{DAY}"
        for path in cases:
            assert client.get(path, params=query).json() == before[path], path
            assert client.get(path, params={**query, "publication_id": "0" * 64}).status_code == 404, path


def test_legacy_only_for_unpinned_and_unknown_pin(exact_app):
    cfg, _ = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    app.state.store.upsert_research_materials([
        {"record_id": "pdf-1", "trade_date": DAY, "source_type": "pdf",
         "payload": {"pages": [{"page_number": 1, "text": "legacy evidence"}]}},
    ])
    with TestClient(app) as client:
        url = f"{RESEARCH}/pdf-documents/pdf-1"
        assert client.get(url, params={"research_date": COMPACT}).json()["status"] == "READY"
        wrong_day = client.get(url, params={"research_date": NEXT})
        assert wrong_day.json()["research_date"] == NEXT and wrong_day.json()["pages"] == []
        app.state.store.log_task_run("legacy-task", DAY, "workbench", "DONE", {})
        task = client.get("/api/v4/tasks/status", params={"date": DAY}).json()
        assert task["task_runs"][0]["run_id"] == "legacy-task"
        assert client.post("/api/v4/review/generate", json={"date": COMPACT, "publication_id": "0" * 64}).status_code == 404
        unknown = {"date": DAY, "publication_id": "0" * 64}
        assert client.get(f"{MANAGER}/stocks/09988.HK", params=unknown).status_code == 404


def test_post_readbacks_are_bound_and_job_mutations_are_local(exact_app, monkeypatch):
    cfg, native = exact_app
    workbench(native)
    pin = native.manifests.active().publication_id
    app = create_app(config=cfg, default_ui_compat=True)
    sqlite = app.state.store
    sqlite.upsert_stage_selections([{
        "trade_date": DAY, "stage": "STAGE_0930_0935", "market": "A", "symbol": "600001.SH",
        "execution_ref": "uncommitted", "name": "uncommitted",
    }])

    def deny_external(*args, **kwargs):
        raise AssertionError("external calls prohibited in scratch POST verification")

    monkeypatch.setattr(socket.socket, "connect", deny_external)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_external)
    monkeypatch.setattr(socket, "create_connection", deny_external)
    monkeypatch.setattr(subprocess, "Popen", deny_external)
    flash = f"{MANAGER}/announcement-flash"
    with TestClient(app) as client:
        for path in READBACK_POSTS - {"/api/v4/review/generate", "/api/v4/manager/research/announcements/refresh"}:
            query = {"date": COMPACT, "stage": "STAGE_0930_0935", "publication_id": pin, "force": True}
            result = client.post(path, params=query).json()
            assert result["stage_id"] == query["stage"] and result["trade_date"] == COMPACT
            assert result["ensure_status"] == "CANNOT_CONFIRM" and result["count"] == 0
            assert result["publication_id"] == pin and result["write_performed"] is False
            assert client.post(path, params={**query, "publication_id": "0" * 64}).status_code == 404
        readback = client.post("/api/v4/review/generate", json={"date": COMPACT, "publication_id": pin}).json()
        assert readback["trade_date"] == COMPACT and readback["publication_id"] == pin
        assert readback["write_policy"] == "read_only" and readback["write_performed"] is False
        assert readback["orders_sent"] is False and sqlite.get_review_record(DAY) is None
        assert client.post("/api/v4/review/generate", json={"date": COMPACT, "publication_id": "0" * 64}).status_code == 404

        update = client.post(f"{flash}/update", json={"target_date": DAY}).json()
        job_id = update["job_id"]
        assert update["requested_target_date"] == DAY and sqlite.get_announcement_job(job_id)["state"] == "QUEUED"
        resume = client.post(f"{flash}/resume", json={"source_job_id": job_id, "target_date": DAY}).json()
        resumed = sqlite.get_announcement_job(resume["job_id"])
        assert resumed["state"] == "RESUMED" and resumed["source_job_id"] == job_id
        for action, expected in (("execute-preprocessed", "EXECUTED_PREPROCESSED"), ("stop", "STOPPED")):
            body = client.post(f"{flash}/{job_id}/{action}").json()
            assert body["job_id"] == job_id and body["state"] == expected
            assert sqlite.get_announcement_job(job_id)["state"] == expected
        refresh = client.post("/api/v4/manager/research/announcements/refresh", params={
            "target_trade_date": DAY, "issuer_codes": "00700", "resume": "true",
        }).json()
        assert refresh["target_trade_date"] == COMPACT and refresh["status"] == "READBACK_FAILED"
        assert refresh["refresh_performed"] is False and refresh["write_performed"] is False
        assert refresh["official_documents"] == [] and refresh["resume_requested"] is True
        assert "BOUND_ANNOUNCEMENT_SCOPE_UNAVAILABLE" in refresh["gaps"] and "job_id" not in refresh
        queued = client.post("/api/v4/manual-collection", json={"trade_date": COMPACT, "target": "HK_STAGE"}).json()
        assert re.fullmatch(r"[a-f0-9]{32}", queued["job_id"]) and queued["step"] == "QUEUED"
        assert sqlite.get_manual_collection_job(queued["job_id"])["payload"]["trade_date"] == COMPACT
        poll = client.get(f"/api/v4/manual-collection/{queued['job_id']}").json()
        assert poll["trade_date"] == COMPACT and poll["step"] == "QUEUED"
        run = client.post(f"{MANAGER}/runs", json={"date": DAY}).json()
        assert run["run_id"] == run["id"] and sqlite.get_manager_run(run["id"])["status"] == "QUEUED"
        retry = client.post(f"{MANAGER}/runs/{run['id']}/retry").json()
        assert retry["id"] == run["id"] and retry["status"] == "RETRIED"
        assert sqlite.get_manager_run(run["id"])["trade_date"] == DAY
        read_run = client.get(f"{MANAGER}/runs/{run['id']}").json()
        assert read_run["data"]["trade_date"] == DAY and read_run["status"] == "RETRIED"
        assert native.manifests.active().publication_id == pin


def test_native_research_projection_contracts(exact_app, monkeypatch):
    from datetime import datetime

    cfg, native = exact_app
    card = {
        "document_id": "owner-pdf", "research_date": DAY, "status": "READY", "title": "日内原件",
        "superseded_batch_ids": [], "source": {"original_filename": "owner.pdf"},
        "review": {"human_reviewed": False}, "report": {"preview": "源" * 241},
        "machine_generated": True, "read_only": True,
    }
    article = {"article_id": "owner-news", "stock_code": "600001.SH", "source_type": "zsxq",
               "published_at": DAY + "T09:30:00+08:00", "title": "真实原件"}
    payload = {"articles": [article], "market_articles": [], "stock_pool": [{"stock_code": "600001.SH"}],
               "machine_cards": [card, {**card, "document_id": "foreign-pdf", "research_date": NEXT}],
               "cannot_confirm": [], "status": "PARTIAL"}
    native.publish(DAY, "research", "1000", payload, input_sha256="c" * 64,
                   observed_at=DAY + "T10:00:00+08:00", mode="NATURAL", run_id="research-fixture")
    native.publish(NEXT, "research", "1000", payload, input_sha256="d" * 64,
                   observed_at=NEXT + "T10:00:00+08:00", mode="NATURAL", run_id="future-fixture")
    pin = native.manifests.active().publication_id
    app = create_app(config=cfg, default_ui_compat=True)
    index = app.state.publication_index
    monkeypatch.setattr(index, "clock", lambda: datetime.fromisoformat(DAY + "T23:20:00+08:00"))
    with TestClient(app) as client:
        query = {"research_date": COMPACT, "publication_id": pin}
        lane = client.get(f"{RESEARCH}/lane", params=query).json()
        assert lane["status"] == "LIVE_HOURLY" and lane["research_date"] == COMPACT
        assert lane["publication_id"] == pin and "reason" not in lane
        assert lane["stock_research_timeline"][0]["event_id"] == "owner-news"
        assert lane["external_finance"]["status"] == "CANNOT_CONFIRM"
        latest = client.get(f"{RESEARCH}/lane").json()
        assert latest["endpoint_mode"] == "LATEST" and latest["research_date"] == COMPACT
        dates = client.get(f"{RESEARCH}/dates").json()
        assert dates["dates"] == [COMPACT] and dates["latest_date"] == COMPACT
        pinned_dates = client.get(f"{RESEARCH}/dates", params={"publication_id": pin, "as_of": DAY}).json()
        monkeypatch.setattr(index, "clock", lambda: datetime.fromisoformat(NEXT + "T00:00:01+08:00"))
        assert client.get(f"{RESEARCH}/dates", params={"publication_id": pin, "as_of": DAY}).json() == pinned_dates
        assert dates["market_snapshot_dates"] == [] and dates["us_close_availability"]["available"] is False
        cards = client.get(f"{RESEARCH}/machine-cards", params=query).json()
        assert cards["status"] == "READY" and cards["card_count"] == 1
        assert cards["matched_count"] == 2 and cards["unresolved_document_ids"] == ["foreign-pdf"]
        assert cards["items"][0]["document_id"] == "owner-pdf" and len(cards["items"][0]["report"]["preview"]) == 240
        clues = client.get(f"{RESEARCH}/stock-clues", params={**query, "limit": 3}).json()
        assert clues["status"] == "NOT_MATERIALIZED" and clues["items"] == []
        assert clues["corpus_cache_status"] == "CANNOT_CONFIRM" and clues["clue_limit"] == 3
        for name in ("lane", "machine-cards", "stock-clues"):
            bad = client.get(f"{RESEARCH}/{name}", params={**query, "publication_id": "0" * 64})
            assert bad.status_code == 404 and "items" not in bad.json()
        archive = client.get(f"{RESEARCH}/day", params={"archive_date": COMPACT, "publication_id": pin}).json()
        assert archive["status"] == "NOT_MATERIALIZED"

    if os.environ.get("V4_R9_VALIDATE_BROWSER_DTOS"):
        validator = Path(__file__).resolve().parents[2] / "apps/web/src/api/research_lane.ts"
        script = """
            import fs from 'node:fs';
            const wire = JSON.parse(fs.readFileSync(0, 'utf8'));
            const v = await import(process.argv[1]);
            v.validateResearchLaneResponse(wire.lane, 'EXACT', wire.day);
            v.validateResearchLaneResponse(wire.latest, 'LATEST');
            v.validateMachineCardsResponse(wire.cards, wire.day);
            v.validateStockCluesResponse(wire.clues, wire.day);
            v.validateResearchDayResponse(wire.archive, 'EXACT', wire.day);
        """
        subprocess.run(["node", "--input-type=module", "-e", script, validator.as_uri()],
                       input=json.dumps({"lane": lane, "latest": latest, "cards": cards, "clues": clues,
                                         "day": COMPACT, "archive": archive}),
                       text=True, check=True, timeout=10)


def test_active_sop_and_announcement_absence(exact_app, tmp_path):
    cfg, native = exact_app
    workbench(native)
    pin = native.manifests.active().publication_id
    docs = tmp_path / "fixture-docs"
    docs.mkdir()
    contents = "# 运行规程\n\n此处为目标文件。\n"
    (docs / "SOP.md").write_text(contents, encoding="utf-8")
    app = create_app(config=cfg, default_ui_compat=True, sop_root=docs)
    with TestClient(app) as client:
        sop = client.get("/api/v4/operations/sop", params={"doc": "overview"}).json()
        assert sop["id"] == "overview" and sop["content"] == contents
        assert sop["relative_path"] == "SOP.md" and sop["title"] == "运行规程"
        assert sop["sha256"] == sha256(contents.encode("utf-8")).hexdigest()
        absent = client.get("/api/v4/operations/sop", params={"doc": "nonexistent"}).json()
        assert absent["status"] == "CANNOT_CONFIRM" and "content" not in absent
        single = client.get(f"{RESEARCH}/single-stock-repair-sop", params={"symbol": "600001.SH"}).json()
        assert single["status"] == "CANNOT_CONFIRM" and single["content"] is None
        assert single["symbol"] == "600001.SH" and single["source"]["sha256"] is None
        announce = f"{MANAGER}/announcement-flash"
        query = {"target_date": DAY, "publication_id": pin}
        flash = client.get(announce, params=query).json()
        assert flash["schema_version"] == "v4.manager_workbench.v1" and flash["publication_id"] == pin
        assert flash["state"] == "CANNOT_CONFIRM" and flash["data"]["target_trade_date"] == DAY
        assert flash["data"]["stocks"] == [] and flash["data"]["counts"]["model_succeeded"] is None
        assert client.get(announce, params={**query, "publication_id": "0" * 64}).status_code == 404

    if os.environ.get("V4_R9_VALIDATE_BROWSER_DTOS"):
        validator = Path(__file__).resolve().parents[2] / "apps/web/src/api/singleStockRepairSop.ts"
        script = """
            import fs from 'node:fs';
            const v = await import(process.argv[1]);
            v.validateSingleStockRepairSopResponse(JSON.parse(fs.readFileSync(0, 'utf8')));
        """
        subprocess.run(["node", "--input-type=module", "-e", script, validator.as_uri()],
                       input=json.dumps(single), text=True, check=True, timeout=10)


def test_hk_history_never_mixes_sqlite_and_composite(exact_app):
    cfg, native = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    sqlite = app.state.store
    row = {"market": "HK", "symbol": "00001.HK", "trade_date": DAY, "open": 41.0, "high": 44.0,
           "low": 39.0, "close": 42.0, "volume": 950, "amount": 40000, "pre_close": 41.0}
    sqlite.upsert_daily_bars([row])
    url = f"{MANAGER}/hk-history"
    query = {"symbol": "00001.HK", "start": DAY, "end": DAY, "mode": "audit", "fields": "close"}
    unknown = {"publication_id": "0" * 64}
    with TestClient(app) as client:
        legacy = client.get(url, params=query).json()
        assert legacy["count"] == 1 and legacy["data"][0]["close"] == 42.0
        assert client.get(url, params={**query, **unknown}).status_code == 404
        workbench(native)
        pin = native.manifests.active().publication_id
        pinned = {**query, "publication_id": pin}
        reply = client.get(url, params=pinned)
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["publication_id"] == pin and body["state"] == "CANNOT_CONFIRM"
        assert body["schema_version"] == "v4.manager_workbench.v1"
        assert body["data"]["start"] == DAY and body["data"]["end"] == DAY
        assert body["data"]["mode"] == "audit" and body["data"]["rows"] == []
        assert body["data"]["total_matching_rows"] is None and body["data"]["scoring_allowed"] is False
        assert body["gaps"] == [{"code": "COMPOSITE_HK_RAW_HISTORY_UNAVAILABLE"}]
        sqlite.upsert_daily_bars([{**row, "close": 99.0}])
        assert client.get(url, params=query).json() == body
        workbench(native, name="next manifest", hour=18)
        newer_pin = native.manifests.active().publication_id
        assert newer_pin != pin
        assert client.get(url, params=pinned).json() == body
        assert client.get(url, params=query).json()["publication_id"] == newer_pin
        assert client.get(url, params={**query, **unknown}).status_code == 404
        assert client.get(url, params={**query, "publication_id": ""}).status_code == 404
        for invalid in ({"start": NEXT}, {"symbol": "600001.SH"}, {"fields": "xyz"}, {"mode": "any"}):
            assert client.get(url, params={**pinned, **invalid}).status_code == 422


def test_announcement_flash_defaults_to_committed_trading_day_without_rewriting_exact_date(exact_app, monkeypatch):
    from datetime import datetime

    monkeypatch.delenv("V4_NATIVE_SESSION_CALENDAR", raising=False)
    monkeypatch.delenv("V4_NATIVE_SESSION_CALENDAR_SHA256", raising=False)
    cfg, native = exact_app
    workbench(native, day="2026-12-04", observation="2026-12-07")
    app = create_app(config=cfg, default_ui_compat=True)
    monkeypatch.setattr(app.state.publication_index, "clock",
                        lambda: datetime.fromisoformat("2026-12-06T12:00:00+08:00"))
    path = f"{MANAGER}/announcement-flash"
    with TestClient(app) as client:
        unverified = client.get(path)
        assert unverified.status_code == 422
        assert unverified.json()["detail"] == "ANNOUNCEMENT_DEFAULT_TRADE_DATE_UNAVAILABLE"
    native.publish(DAY, "hk", "1730", {"source_date": DAY, "target_date": NEXT, "status": "READY",
                   "market": "HK_CONNECT"}, input_sha256="a" * 64, observed_at=f"{DAY}T17:30:00+08:00",
                   mode="NATURAL", run_id="hk-close")
    pin = native.manifests.active().publication_id
    with TestClient(app) as client:
        default = client.get(path)
        assert default.status_code == 200
        assert default.json()["target_date"] == DAY
        assert default.json()["publication_id"] == pin
        assert default.json() == client.get(path, params={"target_date": COMPACT, "publication_id": pin}).json()
        exact = client.get(path, params={"target_date": "20261206"})
        assert exact.status_code == 200 and exact.json()["target_date"] == "2026-12-06"
        for invalid in ("", "20261299", "2026-12-6"):
            assert client.get(path, params={"target_date": invalid}).status_code == 422
        pinned_default = client.get(path, params={"publication_id": pin})
        assert pinned_default.status_code == 200 and pinned_default.json() == default.json()
        for invalid_pin in ("", "malformed", "0" * 64):
            assert client.get(path, params={"publication_id": invalid_pin}).status_code == 404
        assert client.get(path, params={"target_date": DAY, "publication_id": "0" * 64}).status_code == 404
        assert client.get(path, params={"target_date": "20261206", "publication_id": pin}).status_code == 404
        native.publish(NEXT, "hk", "1730", {"source_date": NEXT, "target_date": "2026-12-03", "status": "READY",
                       "market": "HK_CONNECT"}, input_sha256="b" * 64, observed_at=f"{NEXT}T17:30:00+08:00",
                       mode="NATURAL", run_id="next-hk-close")
        newer_pin = native.manifests.active().publication_id
        latest = client.get(path, params={"publication_id": newer_pin})
        assert latest.status_code == 200 and latest.json()["target_date"] == NEXT
        assert latest.json()["publication_id"] == newer_pin
        assert client.get(path, params={"publication_id": pin}).status_code == 404
        assert client.get(path, params={"target_date": DAY, "publication_id": pin}).json() == default.json()


def test_announcement_flash_defaults_to_calendar_session_even_if_prior_day_has_articles(
    exact_app, monkeypatch, pinned_calendar,
):
    from datetime import datetime

    cfg, native = exact_app
    native.publish(DAY, "announcements", "exact", {
        "provider": "HKEX_OFFICIAL_TITLE_SEARCH", "directory_sha256": "a" * 64, "status": "READY",
        "publication_cutoff_at": f"{DAY}T10:00:00+08:00", "directory_rows": 1, "pdf_candidates": 1,
        "body_count": 1, "cannot_confirm": {}, "documents": [{
            "event_id": "official-1", "stock_symbols": ["00001.HK"], "body_text": "原件正文",
            "title": "首日原件", "issuer_name": "上市公司", "source_url": "https://www.hkexnews.hk/listedco/example.pdf",
            "published_at": f"{DAY}T08:00:00+08:00", "retrieved_at": f"{DAY}T09:00:00+08:00",
            "document_sha256": "d" * 64, "body_sha256": "e" * 64,
        }],
    }, input_sha256="b" * 64, observed_at=f"{DAY}T10:00:00+08:00", mode="NATURAL", run_id="first-day-news")
    old_pin = native.manifests.active().publication_id
    workbench(native, day=NEXT, observation="2026-12-03")
    pin = native.manifests.active().publication_id
    app = create_app(config=cfg, default_ui_compat=True)
    monkeypatch.setattr(app.state.publication_index, "clock", lambda: datetime.fromisoformat(f"{NEXT}T17:30:00+08:00"))
    monkeypatch.setattr("v4_core.api.routes_research.SessionCalendar.from_runtime", lambda: pinned_calendar)
    with TestClient(app) as client:
        path = f"{MANAGER}/announcement-flash"
        earlier = client.get(path, params={"target_date": DAY, "publication_id": pin}).json()
        assert earlier["data"]["daily_delivery"]["articles"][0]["title"] == "首日原件"
        default = client.get(path)
        assert default.status_code == 200
        assert default.json()["target_date"] == NEXT and default.json()["state"] == "CANNOT_CONFIRM"
        assert default.json() == client.get(path, params={"target_date": NEXT, "publication_id": pin}).json()
        assert default.json() == client.get(path, params={"publication_id": pin}).json()
        assert client.get(path, params={"publication_id": old_pin}).status_code == 404
        assert client.get(path, params={"target_date": DAY, "publication_id": old_pin}).json()["publication_id"] == old_pin
        workbench(native, day=NEXT, observation="2026-12-03", name="new head", hour=18)
        current_pin = native.manifests.active().publication_id
        assert current_pin != pin and client.get(path).json()["publication_id"] == current_pin
        assert default.json() == client.get(path, params={"publication_id": pin}).json()


def test_weekend_bare_routes_use_committed_date_without_rewriting_explicit_date(exact_app, monkeypatch):
    from datetime import datetime

    cfg, native = exact_app
    workbench(native)
    app = create_app(config=cfg, default_ui_compat=True)
    monkeypatch.setattr(app.state.publication_index, "clock",
                        lambda: datetime.fromisoformat("2026-12-06T12:00:00+08:00"))
    with TestClient(app) as client:
        dates = client.get("/api/v1/runs/date-list").json()
        assert dates["selected_date"] == dates["default_date"] == COMPACT
        assert dates["system_date"] == "20261206"
        for path in ("/api/v4/preselection-pools", "/api/v4/workbench/stage",
                     "/api/v4/workbench/stage-batch", "/api/v4/review"):
            response = client.get(path)
            assert response.status_code == 200, (path, response.text)
            assert response.json()["trade_date"] == COMPACT, path
            assert client.get(path, params={"date": "20261206"}).json()["trade_date"] == "20261206", path
        assert client.get(f"{WB}/days").json()["source_date"] == DAY
        assert client.get(f"{WB}/days/2026-12-06").status_code == 404


def test_workbench_history_reports_only_verified_shanghai_calendar_days(exact_app, monkeypatch):
    from datetime import datetime

    cfg, native = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    workbench(native)
    with TestClient(app) as client:
        for instant, day, status in (
            ("2026-09-30T16:01:00+00:00", "2026-10-01", "CLOSED"),
            ("2026-12-06T16:01:00+00:00", "2026-12-07", "OPEN"),
            ("2027-01-03T16:01:00+00:00", "2027-01-04", None),
        ):
            clock = datetime.fromisoformat(instant)
            monkeypatch.setattr(app.state.publication_index, "clock", lambda: clock)
            body = client.get(f"{WB}/history")
            assert body.status_code == 200 and body.json()["days"]
            assert body.json()["current_session_calendar"] == ({
                "date": day, "status": status,
                "calendar_sha256": "9e2638b69e25495478cecb6ed551713178fcb989a63ebb4ecfd59689615f0acb",
            } if status is not None else None)


def test_remaining_material_reads_bind_one_snapshot(exact_app, monkeypatch):
    from datetime import datetime

    cfg, native = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    workbench(native)
    record_id = "a" * 64
    now = DAY + "T10:00:00+08:00"
    monkeypatch.setattr(app.state.publication_index, "clock", lambda: datetime.fromisoformat(now))

    def publish(body, when, run):
        native.publish(DAY, "research", "1000", {"articles": [{"article_id": body, "title": body}],
            "market_articles": [], "stock_pool": [], "machine_cards": [], "cannot_confirm": [], "status": "READY"},
            input_sha256=sha256(run.encode()).hexdigest(), observed_at=f"{DAY}T{when}+08:00",
            mode="NATURAL", run_id=run)

    publish("first material", "10:00:00", "first")
    native.publish(DAY, "announcements", "exact", {"documents": [{
        "event_id": "official-1", "stock_symbols": ["00001.HK"], "body_text": "original body",
        "title": "日内公告", "source_url": "https://www.hkexnews.hk/listedco/example.pdf",
        "published_at": DAY + "T08:00:00+08:00", "retrieved_at": DAY + "T09:00:00+08:00",
        "document_sha256": "d" * 64,
    }], "provider": "HKEX_OFFICIAL_TITLE_SEARCH", "directory_sha256": "b" * 64, "status": "READY",
        "publication_cutoff_at": now, "directory_rows": 1, "pdf_candidates": 1, "body_count": 1,
        "cannot_confirm": []}, input_sha256="c" * 64, observed_at=now, mode="NATURAL", run_id="hkex-fixture")
    pin = native.manifests.active().publication_id
    apps = {
        "/api/v4/baimao/observations": ({"source_date": COMPACT}, "NOT_MATERIALIZED"),
        "/api/v4/baimao/x/latest": ({}, "NOT_MATERIALIZED"),
        f"{RESEARCH}/articles": ({"archive_date": COMPACT}, "READY"),
        f"{RESEARCH}/articles/latest": ({}, "READY"),
        f"{RESEARCH}/authoritative": ({"archive_date": COMPACT}, "NOT_MATERIALIZED"),
        f"{RESEARCH}/hourly": ({"archive_date": COMPACT, "slot": "1000"}, "READY"),
        f"{RESEARCH}/hourly/latest": ({}, "READY"),
        f"{RESEARCH}/pdf-relations": ({"identity_date": COMPACT, "symbols": "600001.SH"}, "CANNOT_CONFIRM"),
        f"{RESEARCH}/us-market": ({"research_date": COMPACT}, "CANNOT_CONFIRM"),
        f"{RESEARCH}/wechat/materials": ({"date": COMPACT, "date_basis": "received", "q": "  sample  ", "limit": 7}, "NOT_INDEXED"),
        "/api/v4/manager/research/announcements": ({"target_trade_date": DAY}, "PARTIAL"),
        "/api/v4/manager/research/announcements/body": ({"target_trade_date": DAY, "event_id": "official-1"}, "READY"),
    }
    artifacts = {f"{RESEARCH}/wechat/materials/{record_id}{part}" for part in ("", "/artifacts/report", "/mentions")}
    with TestClient(app) as client:
        old = {}
        for path, (query, state) in apps.items():
            resp = client.get(path, params={**query, "publication_id": pin})
            assert resp.status_code == 200, (path, resp.text)
            body = resp.json()
            assert body["status"] == state and body["publication_id"] == pin, path
            old[path] = body
        for path in artifacts:
            resp = client.get(path, params={"publication_id": pin})
            assert resp.status_code == 404 and resp.json()["detail"]["publication_id"] == pin
            assert resp.json()["detail"]["record_id"] == record_id
        app.state.store.upsert_research_materials([
            {"record_id": record_id if kind == "wechat" else kind, "source_type": kind, "trade_date": DAY,
             "title": "uncommitted poison"} for kind in ("baimao", "baimao_x", "article", "authoritative", "hourly",
                                                       "pdf", "us_market", "wechat")])
        publish("next material", "10:01:00", "second")
        for path, (query, _) in apps.items():
            assert client.get(path, params={**query, "publication_id": pin}).json() == old[path], path
            assert client.get(path, params={**query, "publication_id": "0" * 64}).status_code == 404, path
        for path in artifacts:
            assert client.get(path, params={"publication_id": pin}).json()["detail"]["publication_id"] == pin
            assert client.get(path, params={"publication_id": "0" * 64}).json()["detail"] == "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE"
        assert old[f"{RESEARCH}/pdf-relations"]["coverage"]["matched_documents"] is None
        assert old[f"{RESEARCH}/us-market"]["source_date"] is None
        assert old[f"{RESEARCH}/articles"]["items"][0]["title"] == "first material"
        assert old[f"{RESEARCH}/articles"]["source_bindings"][0]["lane"] == "hourly"
        assert client.get(f"{RESEARCH}/articles/latest").json()["items"][0]["title"] == "next material"
        assert old[f"{RESEARCH}/hourly"]["items"][0]["title"] == "first material"
        assert client.get(f"{RESEARCH}/hourly/latest").json()["items"][0]["title"] == "next material"
        assert old["/api/v4/manager/research/announcements/body"]["body"] == "original body"
        assert old["/api/v4/manager/research/announcements"]["official_documents"][0]["source_event_id"] == "official-1"
        assert client.get(f"{RESEARCH}/wechat/materials", params={"cursor": "invalid"}).status_code == 422
        assert client.get(f"{RESEARCH}/pdf-relations", params={"identity_date": "bad"}).status_code == 422
        for query in ({}, {"publication_id": pin}, {"publication_id": "0" * 64}):
            missing_date = client.get(f"{RESEARCH}/pdf-relations", params=query)
            assert missing_date.status_code == 422
            assert missing_date.json() == {"detail": "PDF_RELATIONS_EXACT_IDENTITY_DATE_REQUIRED"}

    if os.environ.get("V4_R9_VALIDATE_BROWSER_DTOS"):
        module = Path(__file__).resolve().parents[2] / "apps/web/src/api/wechat_research.ts"
        script = """
            import fs from 'node:fs';
            const value = JSON.parse(fs.readFileSync(0, 'utf8'));
            globalThis.fetch = async () => new Response(JSON.stringify(value), {headers: {'content-type': 'application/json'}});
            const {loadWechatMaterials} = await import(process.argv[1]);
            const result = await loadWechatMaterials({date: value.query.date, date_basis: 'received', q: '  sample  ', limit: 7});
            if (result.status !== 'NOT_INDEXED' || result.next_cursor !== null) process.exit(1);
        """
        subprocess.run(["node", "--input-type=module", "-e", script, module.as_uri()],
                       input=json.dumps(old[f"{RESEARCH}/wechat/materials"]), text=True, check=True, timeout=10)


def test_remaining_stage_selectors_and_true_missing_product(exact_app):
    from test_v4_native_workflows import seed_workflows

    cfg, native = exact_app
    seed_workflows(cfg.base_dir, DAY)
    pin = native.manifests.active().publication_id
    app = create_app(config=cfg, default_ui_compat=True)
    query = {"date": DAY, "stage": "STAGE_0935_0940", "publication_id": pin}
    with TestClient(app) as client:
        manager = "/api/v4/manager/stage-selection"
        center = "/api/v4/stage-center/selection"
        hk = client.get(manager, params={**query, "market": "HK_CONNECT", "limit": 1}).json()
        assert hk["publication_id"] == pin and hk["market"] == "HK_CONNECT"
        assert hk["rows"][0]["market"] == "HK_CONNECT" and hk["rows"][0]["symbol"] == "07688.HK"
        assert hk["pagination"] == {"limit": 1, "total": 1, "returned": 1}
        assert hk["markets"]["HK"]["rows"][0]["market"] == "HK_CONNECT"
        assert hk["markets"]["HK"]["selected_rows"] == hk["markets"]["HK"]["returned_rows"] == 1
        all_rows = client.get(center, params=query).json()
        assert all_rows["publication_id"] == pin
        assert {r["symbol"] for r in all_rows["rows"]} == {"07688.HK", "920298.BJ", "301391.SZ"}
        opening = client.get(f"{RESEARCH}/opening-observation", params={**query, "symbol": "301391.SZ"}).json()
        assert opening["publication_id"] == pin and opening["date"] == COMPACT
        assert [row["symbol"] for row in opening["rows"]] == ["301391.SZ"] and opening["natural_verified"] is False
        request = {"target_trade_date": DAY, "publication_id": pin}
        selection = client.get(f"{RESEARCH}/selection", params=request)
        decision = client.get(f"{RESEARCH}/selection/manager-decision", params=request)
        assert selection.headers["x-v4-publication-id"] == decision.headers["x-v4-publication-id"] == pin
        assert selection.status_code == decision.status_code == 410
        assert selection.json()["detail"]["code"] == "NATIVE_SELECTION_PRODUCT_RETIRED"
        assert decision.json()["detail"]["code"] == "NATIVE_MANAGER_DECISION_RETIRED"
        assert selection.json()["detail"]["target_trade_date"] == decision.json()["detail"]["target_trade_date"] == COMPACT
        app.state.store.upsert_stage_selections([{"trade_date": DAY, "stage": "STAGE_0930_0935", "market": "A",
                                                   "symbol": "600999.SH", "name": "uncommitted"}])
        assert client.get(center, params=query).json() == all_rows
        assert client.get(f"{RESEARCH}/opening-observation", params={**query, "symbol": "301391.SZ"}).json() == opening
        for path in (manager, center, f"{RESEARCH}/opening-observation"):
            assert client.get(path, params={**query, "publication_id": "0" * 64}).status_code == 404
        for path in (f"{RESEARCH}/selection", f"{RESEARCH}/selection/manager-decision"):
            assert client.get(path, params={**request, "publication_id": "0" * 64}).status_code == 404
            assert client.get(path, params={**request, "target_trade_date": "bad"}).status_code == 422



def test_remaining_runtime_and_static_contracts(exact_app, tmp_path):
    cfg, _ = exact_app
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text('<script type="module" src="/assets/main-test.js"></script>', encoding="utf-8")
    module = assets / "main-test.js"
    module.write_bytes(b"export const build = 'exact';")
    sha = sha256(module.read_bytes()).hexdigest()
    runtime = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(), "script_path": "/assets/main-test.js",
               "bundle_sha256": sha, "release_manifest_sha256": "e" * 64, "candidate_commit_sha": "f" * 40}
    app = create_app(config=cfg, web_dist=dist, default_ui_compat=True, runtime_identity=runtime)
    with TestClient(app) as client:
        health = client.get("/healthz").json()
        ready = client.get("/readyz").json()
        assert health == {"status": "ok", "mode": "v4_core_single_root", "version": "4.0.0", "port": cfg.api_port}
        assert ready == {"status": "ready", "mode": health["mode"], "version": health["version"]}
        assert app.state.publication_index.native.manifests.active() is None
        static = client.get("/api/v4/meta/stages").json()
        assert static["count"] == len(static["stages"]) == len(static["definitions"]) == 8
        assert static["stages"] == [row["stage_id"] for row in static["definitions"]]
        assert static["definitions"][0]["cutoff"] == "09:25:05"
        classifications = f"{WB}/classifications"
        for market in ("A", "HK", "BJ"):
            payload = client.get(f"{classifications}/{market}").json()
            assert payload["market"] == market and payload["status"] == "CANNOT_CONFIRM"
            assert payload["classifications"] == [] and payload["orders_sent"] is False
        assert client.get(f"{classifications}/invalid").status_code == 422
        verify = "/api/v4/runtime-graph/frontend-build"
        verified = client.get(verify).json()
        assert verified == {"status": "VERIFIED", "script_path": "/assets/main-test.js", "bundle_sha256": sha,
                            "api_manifest_sha256": "e" * 64, "api_release_id": "f" * 12}
        assert sha256(client.get(verified["script_path"]).content).hexdigest() == sha
        module.write_bytes(b"export const build = 'tampered';")
        assert client.get(verify).json()["status"] == "CANNOT_CONFIRM"
    with TestClient(create_app(config=cfg, web_dist=dist, default_ui_compat=True)) as unsealed:
        assert unsealed.get("/api/v4/runtime-graph/frontend-build").json()["status"] == "CANNOT_CONFIRM"


def test_r03_runtime_graph_and_research_preview_use_v4_sources(exact_app, tmp_path):
    cfg, native = exact_app
    workbench(native)
    pin = native.manifests.active().publication_id
    preview = "research-lane.html"
    css = "research-lane.css"
    assets = Path(__file__).resolve().parents[2] / "apps/web/public/preview"
    dist = tmp_path / "dist"
    (dist / "preview").mkdir(parents=True)
    for name in (preview, css):
        (dist / "preview" / name).write_bytes((assets / name).read_bytes())
    status_path = "/api/v4/runtime-graph/status"
    preview_path = f"/preview/{preview}"
    runtime = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(),
               "candidate_commit_sha": "a" * 40, "process_started_at": "2026-01-01T00:00:00+08:00"}
    with TestClient(create_app(cfg, web_dist=dist, default_ui_compat=True, runtime_identity=runtime)) as client:
        query = {"date": DAY, "publication_id": pin}
        graph = client.get(status_path, params=query)
        assert graph.status_code == 200
        body = graph.json()
        tasks = client.get("/api/v4/tasks/status", params=query).json()
        assert body["publication_id"] == tasks["publication_id"] == pin
        assert body["nodes"] == tasks["timeline_nodes"]
        assert body["runtime_identity"]["candidate_commit_sha"] == "a" * 40
        assert body["runtime_observation_scope"] == "CURRENT_RUNTIME_NOT_PUBLICATION_BOUND"
        assert body["status"] == tasks["scheduler_observation"]["status"] == "CANNOT_CONFIRM"
        assert body["orders_sent"] is False
        assert client.get(status_path, params={"date": "20260231"}).status_code == 422
        assert client.get(status_path, params={**query, "publication_id": "0" * 64}).status_code == 404
        assert client.post(status_path).status_code == 405

        html = client.get(preview_path)
        assert html.content == (assets / preview).read_bytes()
        assert html.headers["content-type"].startswith("text/html")
        assert "/api/v4/research/lane" in html.text and "/api/v3/" not in html.text
        assert client.get(f"/preview/{css}").content == (assets / css).read_bytes()
        assert client.head(preview_path).status_code == 200
        assert client.get("/preview/other.html").status_code == 404
        (dist / "preview" / preview).unlink()
        (dist / "preview" / preview).symlink_to(assets / preview)
        assert client.get(preview_path).status_code == 404

    with TestClient(create_app(cfg, web_dist=dist)) as client:
        assert client.get(status_path).status_code == 404
        assert client.get(preview_path).status_code == 404


def test_hourly_owner_status_survives_exact_and_latest(exact_app, monkeypatch):
    from datetime import datetime

    cfg, native = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    monkeypatch.setattr(app.state.publication_index, "clock", lambda: datetime.fromisoformat(NEXT + "T18:00:00+08:00"))

    def publish(day, status, articles, reason):
        native.publish(day, "research", "1000", {"articles": articles, "status": status, "cannot_confirm": [reason],
                       "stock_pool": [], "market_articles": [], "machine_cards": []},
                       input_sha256=sha256(status.encode()).hexdigest(), observed_at=f"{day}T10:00:05+08:00",
                       mode="BACKFILL", run_id=status.lower())
        return native.manifests.active().publication_id

    article = {"article_id": "saved", "source_title": "原生部分证据"}
    old = publish(DAY, "PARTIAL_WITH_ROWS", [article], "ONE_PROVIDER_MISSING")
    workbench(native, day=NEXT, observation="2026-12-03")
    with TestClient(app) as client:
        exact = f"{RESEARCH}/hourly"
        latest = exact + "/latest"
        historic = {"archive_date": DAY, "slot": "1000", "publication_id": old}
        payload = client.get(exact, params=historic).json()
        assert payload["status"] == "PARTIAL_WITH_ROWS" and payload["items"] == [article]
        assert payload["cannot_confirm"] == ["ONE_PROVIDER_MISSING"] and payload["count"] == 1
        assert client.get(latest, params={"publication_id": old}).json() == payload
        absent = client.get(exact, params={"archive_date": NEXT, "slot": "1000"}).json()
        assert absent["status"] == "NOT_MATERIALIZED" and absent["count"] is None
        new = publish(NEXT, "CANNOT_CONFIRM", [], "COLLECTOR_UNAVAILABLE")
        current = client.get(latest).json()
        assert current["publication_id"] == new and current["archive_date"] == NEXT
        assert current["status"] == "CANNOT_CONFIRM" and current["count"] is None and current["items"] == []
        assert current["cannot_confirm"] == ["COLLECTOR_UNAVAILABLE"]
        assert client.get(exact, params={"archive_date": NEXT, "slot": "1000", "publication_id": new}).json() == current
        assert client.get(exact, params=historic).json() == payload
        assert client.get(latest, params={"publication_id": "0" * 64}).status_code == 404


def test_manager_announcement_review_matches_frozen_date_and_owner(exact_app, monkeypatch, tmp_path):
    from datetime import datetime

    cfg, native = exact_app
    workbench(native, day=NEXT, observation="2026-12-03")
    app = create_app(config=cfg, default_ui_compat=True)
    monkeypatch.setattr(app.state.publication_index, "clock", lambda: datetime.fromisoformat(NEXT + "T15:00:00+08:00"))

    def announce(day, title, run_id, cutoff):
        return native.publish(day, "announcements", "exact", {
            "documents": [{"event_id": "official-1", "stock_symbols": ["00001.HK"], "body_text": "原件正文",
                           "title": title, "issuer_name": "上市公司", "source_url": "https://www.hkexnews.hk/listedco/example.pdf",
                           "published_at": f"{day}T08:00:00+08:00", "retrieved_at": f"{day}T09:00:00+08:00",
                           "document_sha256": "d" * 64}],
            "provider": "HKEX_OFFICIAL_TITLE_SEARCH", "directory_sha256": "b" * 64, "status": "PARTIAL",
            "publication_cutoff_at": f"{day}T{cutoff}+08:00", "directory_rows": 3, "pdf_candidates": 2, "body_count": 1,
            "cannot_confirm": {"HKEX_PDF_FETCH_UNAVAILABLE": 1},
        }, input_sha256=sha256(run_id.encode()).hexdigest(), observed_at=f"{day}T{cutoff}+08:00",
            mode="NATURAL", run_id=run_id)

    historic = announce(DAY, "首代原件", "first", "10:00:00")
    pin = native.manifests.active().publication_id
    announce(NEXT, "次日原件", "next-day", "10:00:00")
    announce(DAY, "新版原件", "second", "11:00:00")
    path = "/api/v4/manager/research/announcements"
    args = {"date": COMPACT, "publication_id": pin}
    with TestClient(app) as client:
        selected = client.get(path, params=args).json()
        assert selected["schema_version"] == "v4.manager_research.announcement_review.v1"
        assert selected["target_trade_date"] == selected["daily_publication_date"] == COMPACT
        assert selected["publication_timezone"] == "Asia/Hong_Kong" and selected["publication_id"] == pin
        assert selected["status"] == "PARTIAL" and selected["count_known"] is True
        assert selected["official_documents"][0]["title"] == "首代原件"
        assert selected["official_documents"][0]["symbol"] == "HK.00001"
        assert selected["coverage"]["observed_document_count"] == 1
        assert selected["capture_runs"][0]["source_publication_id"] == historic["publication_id"]
        assert selected["retained_cross_day"] == {"counts_by_publication_date": {}, "source_products": []}
        assert selected == client.get(path, params={"target_trade_date": DAY, "publication_id": pin}).json()
        assert selected == client.get(path, params={**args, "target_trade_date": DAY}).json()
        assert client.get(path, params={"date": COMPACT}).json()["official_documents"][0]["title"] == "新版原件"
        assert client.get(path, params={"date": NEXT.replace("-", "")}).json()["official_documents"][0]["title"] == "次日原件"
        missing = client.get(path, params={"date": "20261130"}).json()
        assert missing["status"] == "NOT_RUN" and missing["count_known"] is False
        assert missing["daily_publication_date"] == "20261130" and missing["official_documents"] == []
        unknown_scope = client.get(path, params={**args, "scope_id": "a" * 64}).json()
        assert unknown_scope["status"] == "READBACK_FAILED" and unknown_scope["count_known"] is False
        assert unknown_scope["official_documents"] == [] and unknown_scope["scope_id"] is None
        assert client.get(path, params={**args, "target_trade_date": NEXT}).status_code == 422
        assert client.get(path, params={**args, "publication_id": "0" * 64}).status_code == 404
        body = client.get(path + "/body", params={**args, "event_id": "official-1", "scope_id": "a" * 64}).json()
        assert body["body"] == "" and body["status"] == "CANNOT_CONFIRM"
        before = native.manifests.active().publication_id
        with app.state.store.connect() as connection:
            queued_before = connection.execute("SELECT COUNT(*) FROM announcement_jobs").fetchone()[0]
        posted = client.post(path + "/refresh", params=args).json()
        assert posted["target_trade_date"] == COMPACT and posted["official_documents"] == selected["official_documents"]
        assert posted["refresh_performed"] is False and posted["write_performed"] is False
        assert "ANNOUNCEMENT_REFRESH_OWNER_UNAVAILABLE" in posted["gaps"]
        assert client.post(path + "/refresh", params={"target_trade_date": DAY, "publication_id": pin}).json() == posted
        assert client.post(path + "/refresh", params={**args, "target_trade_date": NEXT}).status_code == 422
        assert client.post(path + "/refresh", params={**args, "publication_id": "0" * 64}).status_code == 404
        assert native.manifests.active().publication_id == before
        with app.state.store.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM announcement_jobs").fetchone()[0] == queued_before

    if os.environ.get("V4_R9_VALIDATE_BROWSER_DTOS"):
        web = Path(__file__).resolve().parents[2] / "apps/web"
        bundled = tmp_path / "announcement-validator.mjs"
        subprocess.run([str(web / "node_modules/.bin/esbuild"), str(web / "src/api/managerWorkspace.ts"),
                        "--bundle", "--platform=node", "--format=esm", f"--outfile={bundled}", "--log-level=error"],
                       check=True, timeout=10)
        script = """
            import fs from 'node:fs';
            const rows = JSON.parse(fs.readFileSync(0, 'utf8'));
            const v = await import(process.argv[1]);
            for (const row of rows) v.validateAnnouncementReview(row, row.daily_publication_date);
            let calls = [];
            globalThis.fetch = async (url, options) => {
              calls.push([url, options.method]);
              return new Response(JSON.stringify(options.method === 'POST' ? rows[1] : rows[0]));
            };
            const date = rows[0].daily_publication_date;
            const signal = new AbortController().signal;
            await v.requestManagerAnnouncements(date, signal);
            await v.refreshManagerAnnouncements(date, signal);
            if (calls[0][0] !== '/api/v4/manager/research/announcements?date=' + date ||
                calls[1][0] !== '/api/v4/manager/research/announcements/refresh?date=' + date) process.exit(1);
        """
        subprocess.run(["node", "--input-type=module", "-e", script, bundled.as_uri()],
                       input=json.dumps([selected, posted, unknown_scope, missing]), text=True, check=True, timeout=10)


def test_shell_latest_research_and_wechat_mentions_share_exact_bootstrap_pin(exact_app):
    cfg, native = exact_app
    workbench(native)
    prior = native.manifests.active().publication_id

    def publish(day, title):
        native.publish(day, "research", "1000", {"articles": [{"article_id": title, "source_title": title}],
                       "stock_pool": [], "market_articles": [], "machine_cards": [],
                       "cannot_confirm": [], "status": "READY"}, input_sha256=sha256(title.encode()).hexdigest(),
                       observed_at=f"{day}T10:00:05+08:00", mode="NATURAL", run_id="retained")
        return native.manifests.active().publication_id

    pin_a = publish(DAY, "旧版")
    pin_b = publish(NEXT, "新版")
    lane = "/api/v4/research/lane"
    mentions = "/api/v4/research/wechat/materials/mentions"
    with TestClient(create_app(config=cfg, default_ui_compat=True)) as client:
        for pin, day in ((pin_a, COMPACT), (pin_b, NEXT.replace("-", ""))):
            catalog = client.get("/api/v1/runs/date-list", params={"publication_id": pin}).json()
            assert catalog["publication_id"] == pin
            body = client.get(lane, params={"publication_id": pin}).json()
            assert body["publication_id"] == pin and body["research_date"] == day and body["endpoint_mode"] == "LATEST"
            wechat = client.get(mentions, params={"date": day, "publication_id": pin}).json()
            assert wechat["publication_id"] == pin and wechat["query"]["date"] == day and wechat["status"] == "NOT_INDEXED"
        absent = client.get(lane, params={"publication_id": prior}).json()
        assert absent["status"] == "NOT_MATERIALIZED" and absent["publication_id"] == prior and absent["research_date"] == ""
        assert client.get(lane, params={"publication_id": "0" * 64}).status_code == 404
        assert client.get(mentions, params={"publication_id": "0" * 64}).status_code == 404
        assert client.get(mentions, params={"date": COMPACT, "publication_id": pin_a, "cursor": "bad"}).status_code == 422



def test_hk100_close_evidence_keeps_signal_and_target_separate():
    day, target = "2026-12-04", "2026-12-07"
    published = {
        "market": "HK_CONNECT", "role": "HK_CONNECT_D1_TOP100_0_2", "status": "READY",
        "source_date": day, "signal_date": day, "target_date": target, "row_count": 100,
        "available_at": f"{day}T17:33:36+08:00", "cache_sha256": "c" * 64,
        "source_manifest_sha256": "d" * 64, "source_receipt_sha256": "e" * 64,
        "research_only": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    }
    writer = {"publication_id": "a" * 64, "payload": dict(published)}
    reader = {"publication_id": "b" * 64,
              "payload": {**published, "writer_publication_id": writer["publication_id"]}}

    def read(requested, kind, slot):
        if requested == day and kind == "hk":
            return {"1730": writer, "1800": reader}[slot]
        return None

    result = hk_close_cache_evidence(day, read)
    assert (result["row_count"], result["signal_date"], result["target_date"]) == (100, day, target)
    assert result["writer_publication_id"] == writer["publication_id"]
    assert hk_close_cache_evidence(target, read) is None
    reader["payload"]["writer_publication_id"] = "f" * 64
    assert hk_close_cache_evidence(day, read) is None
    reader["payload"]["writer_publication_id"] = writer["publication_id"]
    writer["payload"]["target_date"] = day
    assert hk_close_cache_evidence(day, read) is None
