from datetime import timedelta
import os

from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.replay_transform import build_daily_replay_payload

DAY = "2026-12-02"
COMPACT = "20261202"
RELEASE = "a" * 64
API = "/api/v4"


def native_app(tmp_path, **kwargs):
    config = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    return create_app(config=config, default_ui_compat=True, **kwargs)


def material(number, *, date=DAY, source="wechat", market="A", **kw):
    return {"record_id": f"{number:064x}", "trade_date": date, "source_type": source,
            "market": market, "symbol": f"{600000 + number}.SH", "title": f"artifact {number}", **kw}


def test_native_no_manifest_full_contracts_do_not_promote_material_summary(tmp_path):
    app = native_app(tmp_path)
    app.state.store.upsert_research_materials([material(1)])
    with TestClient(app) as client:
        result = client.get(f"{API}/research/day", params={"archive_date": COMPACT}).json()
        assert result["status"] == "NOT_MATERIALIZED" and result["authoritative"] is False
        assert result["contract_id"] == result["schema_version"] and result["date_mode"] == "EXACT"
        assert result["execution_origin"] == "CANNOT_CONFIRM" and result["archive_date"] == COMPACT
        assert result["evidence_rows"] == [] and result["coverage"]["missing_slots"] == result["expected_slots"]
        listing = client.get(f"{API}/research/wechat/materials", params={"date": COMPACT, "q": " alpha "}).json()
        assert listing["schema_version"] == "v4.wechat_materials.stage_a.v1"
        assert listing["status"] == "NOT_INDEXED" and listing["query"]["q"] == "alpha"
        assert listing["query"]["date"] == COMPACT and listing["returned"] == 0
        assert listing["RESEARCH_ONLY"] and listing["WATCH_ONLY"] and listing["NO_BUY_GATE"]
        assert client.get(f"{API}/research/wechat/materials/{1:064x}").status_code == 404
        assert client.get(f"{API}/research/wechat/materials", params={"cursor": "unbound"}).status_code == 422


def test_exact_daily_archive_does_not_replace_the_hourly_snapshot(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    native.publish(DAY, "research", "1000", {"articles": [], "status": "READY_EMPTY", "stock_pool": [],
                                             "market_articles": [], "machine_cards": [], "cannot_confirm": [], **SAFE},
                   input_sha256="a" * 64, observed_at=f"{DAY}T10:00:30+08:00", mode="NATURAL", run_id="fixture-hour")
    prior = native.manifests.active().publication_id
    schema = "v3_5.research_day_product.v1"
    slots = [f"{hour:02d}00" for hour in range(10, 18)]
    native.publish(DAY, "research", "day", {
        "schema_version": schema, "contract_id": schema, "workflow_name": "V4_DAILY_RESEARCH_AUTHORITY_V1",
        "pass_signal": "V4_DAILY_RESEARCH_AUTHORITY_PASS_V1", "archive_date": COMPACT, "date_mode": "EXACT",
        "timezone": "Asia/Shanghai", "expected_slots": slots, "status": "READY_WITH_DECLARED_GAPS",
        "authoritative": False, "counts": {"evidence_rows": 1}, "coverage": {"complete": False},
        "evidence_rows": [{"article_id": "fixture"}], "mention_pairs": [], "stock_rollups": [],
        "high_priority": [], "slot_matrix": [], "cannot_confirm": ["FIXTURE_HOUR_GAP"],
        "excluded_by_date": {}, "high_priority_status": {}, "jyg_coverage": {},
        "execution_origin": "NATURAL", "write_policy": "read_only", "RESEARCH_ONLY": True, **SAFE,
    }, input_sha256="b" * 64, observed_at=f"{DAY}T21:40:01+08:00", executed_at="2026-12-03T01:00:00+08:00",
        mode="BACKFILL", run_id="fixture-transfer")
    pinned = native.manifests.active().publication_id
    with TestClient(app) as client:
        exact = client.get(f"{API}/research/day", params={"archive_date": DAY, "publication_id": pinned}).json()
        assert exact["publication_id"] == pinned and exact["execution_origin"] == "CANNOT_CONFIRM"
        assert exact["source_execution_mode"] == "BACKFILL" and exact["source_executed_at"] == "2026-12-03T01:00:00+08:00"
        assert exact["status"] == "READY_WITH_DECLARED_GAPS" and exact["authoritative"] is False
        assert exact["evidence_rows"] == [{"article_id": "fixture"}] and exact["counts"]["evidence_rows"] == 1
        previous = client.get(f"{API}/research/day", params={"archive_date": DAY, "publication_id": prior}).json()
        assert previous["publication_id"] == prior and previous["status"] == "NOT_MATERIALIZED"
        hourly = client.get(f"{API}/research/hourly", params={"archive_date": DAY, "publication_id": pinned}).json()
        assert hourly["slot"] == "1000" and hourly["status"] == "READY_EMPTY" and hourly["publication_id"] == pinned
        latest = client.get(f"{API}/research/hourly/latest", params={"publication_id": pinned}).json()
        assert latest == hourly


def test_exact_compat_pool_counts_all_rows_before_pages_and_keeps_market_split(tmp_path):
    app = native_app(tmp_path)
    data = [material(i, date=DAY if i % 2 == 0 else COMPACT) for i in range(1, 503)]
    data += [material(504, market="HK", symbol="00700.HK")]
    data += [material(503, date="20261201", symbol="600001.SH", applicable_date=DAY)]
    data += [material(505, market="HK", symbol="600998.SH")]
    data += [material(506, date="20261203", applicable_date=DAY)]
    app.state.store.upsert_research_materials(data)
    with TestClient(app) as client:
        pool = client.get(f"{API}/preselection-pools", params={"date": COMPACT, "limit": 2}).json()
        assert pool["market_totals"] == {"A": 502, "HK": 1}
        assert pool["a_all_pool_row_count"] == pool["a_source_only_row_count"] == 502
        assert pool["unified_row_count"] == 503 and len(pool["unified_rows"]) == len(pool["a_all_pool_rows"]) == 2
        by_pool = {group["pool_id"]: group for group in pool["pools"]}
        assert by_pool["wechat_materials"]["market"] == "A" and by_pool["wechat_materials"]["pool_size"] == 502
        assert by_pool["wechat_materials_hk"]["market"] == "HK" and by_pool["wechat_materials_hk"]["pool_size"] == 1
        assert pool["pagination"]["arrays"]["a_all_pool_rows"]["total_rows"] == 502
        tail = client.get(f"{API}/preselection-pools",
                          params={"date": DAY, "limit": 2, "offset": 501}).json()
        assert tail["unified_row_count"] == 503
        assert len(tail["unified_rows"]) == 2 and len(tail["a_all_pool_rows"]) == 1


def test_legacy_dates_sort_by_real_session_and_unsupported_pdf_filter_fails(tmp_path):
    app = native_app(tmp_path)
    app.state.store.upsert_research_materials([
        material(1, date="20261130"), material(2, date="2026-12-01"), material(3, date="20261201"),
        material(4, date=DAY, source="pdf"), material(5, date=COMPACT, source="pdf"),
        material(6, date=DAY, source="pdf"),
    ])
    dates = app.state.store.list_run_dates()
    assert [d.replace("-", "") for d in dates] == [COMPACT, "20261201", "20261130"]
    with TestClient(app) as client:
        assert client.get(f"{API}/research/pdf-relations", params={"cursor": "old"}).status_code == 422
        out = client.get(f"{API}/research/pdf-relations", params={"identity_date": COMPACT,
                         "symbols": "600006.SH", "max_documents": 1}).json()
        assert [row["symbol"] for row in out["data"]] == ["600006.SH"]
        assert out["cursor"] is None and out["incomplete"] is False


def test_exact_ledger_attempt_must_bind_same_read_pin(tmp_path):
    runtime = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(), "candidate_commit_sha": "b" * 40,
               "started_at": "2026-12-02T01:00:00+08:00", "release_manifest_sha256": RELEASE}
    app = native_app(tmp_path, runtime_identity=runtime)
    native = app.state.publication_index.native
    ledger = PlanLedger(app.state.config.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    event = next(e for e in plan_for_date(DAY) if e.key == "fixed:0900:hourly_research")
    ledger.register(DAY, (event,), at=event.scheduled_for - timedelta(minutes=1))
    attempt = ledger.claim(DAY, event.key, at=event.scheduled_for, release_sha256=RELEASE)
    native.publish(DAY, "research", "0830", {"articles": [], **SAFE}, input_sha256="a" * 64,
                   observed_at=f"{DAY}T08:30:00+08:00", mode="BACKFILL", run_id="other")
    old = native.manifests.active().publication_id
    row = native.publish(DAY, "research", "0900", {"articles": [], **SAFE}, input_sha256="c" * 64,
                         observed_at=event.scheduled_for.isoformat(), mode="NATURAL", run_id=attempt["attempt_id"])
    latest = native.manifests.active().publication_id
    ledger.complete(DAY, event.key, attempt["attempt_id"], at=event.scheduled_for + timedelta(seconds=1), status="DONE",
                    refs=[f"native:research/0900:{row['publication_id']}", f"native:composite:{latest}"])
    with TestClient(app) as client:
        exact = client.get(f"{API}/tasks/status", params={"date": DAY, "publication_id": latest}).json()
        prior = client.get(f"{API}/tasks/status", params={"date": DAY, "publication_id": old}).json()
    assert exact["publication_id"] == latest and exact["scheduler_observation"]["executed_slots"] == 1
    assert len(exact["slots"]) == 6 and exact["scheduler_observation"]["receipt_namespace"] == "plan_ledger"
    run, = exact["task_runs"]
    assert run["status"] == "DONE" and run["execution_ref"].endswith(row["publication_id"])
    expected_slot = next(slot for slot in exact["slots"] if slot["slot_id"] == event.display_slot)
    assert expected_slot["publication_bound_window_count"] == 1 and expected_slot["attempted_window_count"] == 1
    assert prior["task_runs"][0]["status"] == "CANNOT_CONFIRM"
    assert prior["task_runs"][0]["declared_attempt_status"] == "DONE"
    assert prior["task_runs"][0]["execution_ref"] is None


def test_replay_body_reaches_its_own_read_only_review_model(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    replay = build_daily_replay_payload(DAY, [{"trade_date": DAY, "ts_code": "600000.SH", "name": "Fixture",
                                              "pct_chg": 5.2, "sector_name": "fixture-industry"}],
                                      universe_scope="FORMAL_POOL_PROXY")
    native.publish(DAY, "review", "close", {"trade_date": COMPACT, "status": "PARTIAL", "market_reviews": {
        "A": {"trade_date": COMPACT, "status": "PARTIAL_REVIEW", "replay_model": replay, **SAFE},
    }, **SAFE}, input_sha256="d" * 64, observed_at=f"{DAY}T21:20:00+08:00", mode="BACKFILL", run_id="fixture")
    with TestClient(app) as client:
        report = client.get(f"{API}/review", params={"date": COMPACT}).json()
        body = client.post(f"{API}/review/generate", json={"date": COMPACT}).json()
    market = report["market_reviews"]["A"]
    assert market["model_review"]["review_date"] == COMPACT
    assert market["model_review"]["market_summary"] == replay["market_summary"]
    assert market["model_review"]["board_rows"] == replay["board_rows"]
    assert market["core_stocks"] == [] and market["status"] == "PARTIAL_REVIEW"
    assert body["write_performed"] is False and body["operation"] == "READ_ONLY_REVIEW_READBACK"
    assert body["data"] == report and body["publication_id"] == report["publication_id"]


def test_exact_archived_a_model_retains_payload_and_does_not_claim_full_coverage(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    model = {"schema_version": "replay_model_v1", "review_date": COMPACT,
             "status": "INDEPENDENT_CLOSE_REVIEW_READY", "market_summary": {"close_scope": "FORMAL_POOL_PROXY"},
             "board_rows": [], "anchor_role_rows": [], "shadow_watch_pool": [{"symbol": "600000.SH"}]}
    archive = {"schema_version": "v3_5.a_share_review.v1", "trade_date": COMPACT, "model_review": model,
               "cannot_confirm": ["FIXTURE_NO_FULL_MARKET"], "write_policy": "review_only_read_only", **SAFE}
    native.publish(DAY, "review", "close", {"trade_date": COMPACT, "status": "PARTIAL",
                                           "market_reviews": {"A": archive}, **SAFE},
                   input_sha256="d" * 64, observed_at=f"{DAY}T20:19:15+08:00", executed_at="2026-12-03T01:00:00+08:00",
                   mode="BACKFILL", run_id="fixture-transfer")
    pinned = native.manifests.active().publication_id
    with TestClient(app) as client:
        result = client.get(f"{API}/review", params={"date": COMPACT, "publication_id": pinned}).json()
    assert result["publication_id"] == pinned and result["status"] == "PARTIAL"
    a, hk = (result["market_reviews"][key] for key in ("A", "HK"))
    assert a["status"] == "PARTIAL" and a["market"] == "A" and a["model_review"] == model
    assert "FIXTURE_NO_FULL_MARKET" in a["cannot_confirm"]
    assert hk["status"] == "CANNOT_CONFIRM" and "model_review" not in hk
