from dataclasses import replace
from datetime import timedelta
from functools import partial
import os

from fastapi.testclient import TestClient
import pytest

from test_v4_act032p_d1_chain import stage_drop
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.research_day import COUNTS, EXCLUSIONS, PASS_SIGNAL, SCHEMA, SLOTS, WORKFLOW
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import collect_native_inputs, collect_window_inputs
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import TaskContext
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.replay_transform import build_daily_replay_payload
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner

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



def _daily_archive(*, ready=False):
    matrix = [{
        "slot": slot, "status": "READY", "raw_rows": int(slot == "1000"), "exact_rows": int(slot == "1000"),
        "excluded_rows": 0, "artifact_path": f"hourly/{slot}.json", "artifact_sha256": "a" * 64,
        "receipt_path": f"receipts/{slot}.json", "receipt_sha256": "b" * 64, "source_input_sha256": "c" * 64,
    } for slot in (SLOTS if ready else SLOTS[:1])]
    return {
        "schema_version": SCHEMA, "contract_id": SCHEMA, "workflow_name": WORKFLOW, "pass_signal": PASS_SIGNAL,
        "archive_date": COMPACT, "date_mode": "EXACT", "timezone": "Asia/Shanghai", "expected_slots": list(SLOTS),
        "status": "READY" if ready else "READY_WITH_DECLARED_GAPS", "authoritative": ready,
        "counts": {**dict.fromkeys(COUNTS, 0), "evidence_rows": 1, "raw_rows": 1},
        "coverage": {"complete": ready, "expected_slots": len(SLOTS), "ready_slots": len(matrix),
                     "missing_slots": [] if ready else list(SLOTS[1:]), "slot_matrix": matrix},
        "evidence_rows": [{"article_id": "fixture", "archive_date": COMPACT, "slot": "1000",
                           "source_row_ref": "1000:0"}],
        "mention_pairs": [], "stock_rollups": [], "high_priority": [], "slot_matrix": matrix,
        "cannot_confirm": [] if ready else ["FIXTURE_HOUR_GAP"],
        "exclusions": dict.fromkeys(EXCLUSIONS, 0), "excluded_by_date": {},
        "high_priority_status": {"status": "CANNOT_CONFIRM", "rule_id": None,
                                 "registry": "MISSING", "cannot_confirm": "FIXTURE_RULE_GAP"},
        "jyg_coverage": {"status": "CANNOT_CONFIRM", "articles": None, "expected_articles": None,
                         "stock_mentions": None, "registry": "MISSING", "gap": "FIXTURE_RULE_GAP"},
        "lineage": {"source_refs": {}, "artifact_sha256": "d" * 64, "manifest_sha256": "e" * 64,
                    "receipt_sha256": "f" * 64, "current_sha256": None, "transformer_identity_sha256": "1" * 64},
        "execution_origin": "NATURAL", "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY",
        "RESEARCH_ONLY": True, **SAFE,
    }


def test_hot_research_reads_stay_bound_during_composite_promotion(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    archive = _daily_archive()
    native.publish(DAY, "research", "day", archive, input_sha256="b" * 64,
                   observed_at=f"{DAY}T21:40:01+08:00", mode="BACKFILL", run_id="fixture-archive")
    original_head = native.manifests.active().publication_id
    scopes = (("lane", "research_date"), ("day", "archive_date"))
    initial = {}
    with TestClient(app) as client:
        for reader, date_key in scopes:
            url = f"{API}/research/{reader}"
            response = client.get(url, params={date_key: COMPACT})
            assert response.status_code == 200
            assert response.json()["publication_id"] == original_head
            assert response.content == client.get(url, params={date_key: COMPACT}).content
            assert client.get(url).json()["endpoint_mode"] == "LATEST"
            initial[reader] = response.content

        added = native.publish(DAY, "research", "1100", {
            "articles": [{"article_id": "hour-new", "source_type": "zsxq", "title": "源核",
                          "published_at": f"{DAY}T10:41:00+08:00", "_sa_hidden": "excluded by HTTP"}],
            "market_articles": [], "stock_pool": [], "cannot_confirm": [], **SAFE,
        }, input_sha256="c" * 64, observed_at=f"{DAY}T11:01:00+08:00", mode="NATURAL", run_id="fixture-hour")
        promoted_head = native.manifests.active().publication_id
        assert promoted_head != original_head
        for reader, date_key in scopes:
            url = f"{API}/research/{reader}"
            current = client.get(url, params={date_key: COMPACT})
            assert current.json()["publication_id"] == promoted_head
            assert client.get(url, params={date_key: COMPACT, "publication_id": original_head}).content == initial[reader]
            if reader == "lane":
                assert "源核" in current.text and "_sa_hidden" not in current.text
                exact_latest = client.get(url, params={"publication_id": original_head}).json()
                assert exact_latest["publication_id"] == original_head and exact_latest["endpoint_mode"] == "LATEST"

        path = native.root / "publications" / DAY / "research" / "1100" / (added["publication_id"] + ".json")
        untouched = path.read_bytes()
        path.write_bytes(untouched.rstrip() + b" \n")
        for reader, date_key in scopes:
            url = f"{API}/research/{reader}"
            assert client.get(url, params={date_key: COMPACT}).status_code == 404
            assert client.get(url, params={date_key: COMPACT, "publication_id": original_head}).content == initial[reader]
        path.write_bytes(untouched)
        for reader, date_key in scopes:
            assert client.get(f"{API}/research/{reader}", params={date_key: COMPACT}).json()["publication_id"] == promoted_head


def test_direct_research_dashboard_keeps_grouped_http_contract(tmp_path):
    direct = native_app(tmp_path)
    direct.state.publication_index.native.publish(
        DAY, "research", "day", _daily_archive(), input_sha256="b" * 64,
        observed_at=f"{DAY}T21:40:01+08:00", mode="BACKFILL", run_id="fixture-archive",
    )
    grouped = create_app(config=direct.state.config)
    with TestClient(direct) as direct_client, TestClient(grouped) as grouped_client:
        for path, name, date_key in (
            (f"{API}/research/lane", "get_research_lane", "research_date"),
            (f"{API}/research/day", "get_instruction_day", "archive_date"),
        ):
            for date in (COMPACT, "invalid"):
                actual = direct_client.get(path, params={date_key: date})
                reference = grouped_client.get(path, params={date_key: date})
                assert actual.status_code == reference.status_code == (200 if date == COMPACT else 422)
                assert actual.content == reference.content
            assert direct_client.post(path).status_code == grouped_client.post(path).status_code == 405
            assert direct.url_path_for(name) == grouped.url_path_for(name) == path
            assert direct.openapi()["paths"][path] == grouped.openapi()["paths"][path]


def test_research_lane_combines_exact_archive_and_bound_zsxq_without_claiming_authority(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    archive = _daily_archive()
    common = {"archive_date": COMPACT, "slot": "1000", "source_type": "zsxq", "stock_code": "600030",
              "stock_name": "Exact stock", "url": "https://example.test/article-one",
              "published_at": f"{DAY}T09:56:00+08:00", "source_title": "Exact archived title"}
    archive["evidence_rows"] = [
        {**common, "article_id": "archive-1", "source_row_ref": "1000:0"},
        {**common, "article_id": "archive-2", "source_row_ref": "1000:1", "source_title": "Exact owner winner",
         "evidence_sentence": "Canonical observed sentence"},
        {**common, "article_id": "archive-3", "source_row_ref": "1000:2", "stock_code": "600031"},
    ]
    def owner_pair(winner, rows):
        return {"pair_key": winner["stock_code"], "normalized_url": common["url"], "stock_code": winner["stock_code"],
                "stock_name": winner["stock_name"], "duplicate_reason": "EXACT_URL_STOCK_PAIR",
                "winner": winner, "source_refs": [{"source_row_ref": row["source_row_ref"], "slot": "1000",
                                                  "artifact_path": "hourly/1000.json", "artifact_sha256": "a" * 64,
                                                  "receipt_path": "receipts/1000.json", "receipt_sha256": "b" * 64,
                                                  "source_input_sha256": "c" * 64} for row in rows],
                "tiebreaker": {}, "occurrence_count": len(rows), "variant_count": len(rows), "source_slots": ["1000"],
                "article_ids": [row["article_id"] for row in rows], "dedupe_keys": [winner["article_id"]],
                "recommendation_status": "RESEARCH_ONLY"}
    early, winner, second_stock = archive["evidence_rows"]
    archive["mention_pairs"] = [owner_pair(winner, [early, winner]), owner_pair(second_stock, [second_stock])]
    archive["counts"].update(raw_rows=3, evidence_rows=3, stock_rollups=2, mention_pairs=2)
    archive["stock_rollups"] = [{"stock_code": "600030", "stock_name": "Exact stock", "mention_pair_count": 1,
                                 "evidence_row_count": 2, "duplicate_pair_count": 1, "source_slots": ["1000"],
                                 "urls": [common["url"]], "pair_keys": ["exact-pair"],
                                 "recommendation_status": "RESEARCH_ONLY"}]
    archive["stock_rollups"].append({**archive["stock_rollups"][0], "stock_code": "600031", "evidence_row_count": 1})
    day_product = native.publish(DAY, "research", "day", archive, input_sha256="b" * 64,
                                 observed_at=f"{DAY}T21:40:01+08:00", mode="BACKFILL", run_id="fixture-archive")
    before_hour = native.manifests.active().publication_id
    hour_product = native.publish(DAY, "research", "1100", {
        "articles": [
            {**common, "article_id": "hour-duplicate", "title": "Exact duplicate"},
            {"article_id": "hour-new", "source_type": "ZSXQ", "title": "Bound hourly topic",
             "url": "https://example.test/article-two", "published_at": f"{DAY}T10:41:00+08:00"},
            {"article_id": "hour-future", "source_type": "zsxq", "title": "Future",
             "published_at": f"{DAY}T11:41:00+08:00"},
            {"article_id": "other-source", "source_type": "jyg", "title": "Unrelated to bound daily archive",
             "published_at": f"{DAY}T10:41:00+08:00"},
        ], "market_articles": [], "stock_pool": [], "cannot_confirm": [],
        "machine_cards": [{"card_id": "bound-card", "title": "Bound machine card"}], **SAFE,
    }, input_sha256="c" * 64, observed_at=f"{DAY}T11:01:00+08:00", mode="NATURAL", run_id="fixture-hour")
    with TestClient(app) as client:
        lane = client.get(f"{API}/research/lane", params={"research_date": COMPACT}).json()
        earlier = client.get(f"{API}/research/lane", params={"research_date": COMPACT,
                                                            "publication_id": before_hour}).json()
    assert lane["research_date"] == COMPACT and lane["endpoint_mode"] == "EXACT"
    assert lane["status"] == "READY"
    assert lane["lane_status"] == lane["data_completeness"] == "PARTIAL"
    assert lane["source_status"] == lane["daily_archive_status"] == "READY_WITH_DECLARED_GAPS"
    assert lane["write_policy"] == "read_only" and lane["recommendation_status"] == "RESEARCH_ONLY"
    assert all(lane[key] is False for key in SAFE) and "error" not in lane
    assert all(isinstance(lane[key], list) for key in (
        "stock_research_daily", "stock_research_timeline", "research_pool_bridge", "key_investment_messages"))
    assert all(isinstance(lane[key], dict) for key in (
        "research_quality_summary", "morning_news", "zsxq_hourly", "external_finance", "ai_news",
        "news_workbench", "hourly_research"))
    assert all(isinstance(gap, str) for gap in lane["cannot_confirm"])
    assert lane["daily_archive_binding"]["payload_sha256"] == day_product["publication_id"]
    assert lane["daily_archive_binding"]["authoritative"] is False
    assert lane["daily_archive_binding"]["coverage"]["ready_slots"] == 1
    assert lane["research_quality_summary"]["source_counts"] == {"zsxq": 2}
    assert lane["research_quality_summary"]["archive_counts"]["evidence_rows"] == 3
    assert lane["stock_pool_original_count"] == 2
    first = lane["stock_research_timeline"][0]
    assert first["title"] == winner["source_title"] and first["event_time"] == winner["published_at"]
    assert first["article_id"] == winner["article_id"] and first["source_row_ref"] == winner["source_row_ref"]
    assert first["evidence_sentence"] == winner["evidence_sentence"]
    assert len(first["source_publications"]) == 3
    assert {ref["publication_id"] for ref in first["source_publications"]} == {
        day_product["publication_id"], hour_product["publication_id"]}
    assert {ref["artifact_sha256"] for ref in first["source_publications"] if "artifact_sha256" in ref} == {"a" * 64}
    assert lane["zsxq_hourly"]["topic_count"] == 2 and lane["zsxq_hourly"]["slot_count"] == 1
    topic = lane["zsxq_hourly"]["items"][0]
    assert len(topic["source_publications"]) == 4
    assert {ref["source_row_ref"] for ref in topic["source_publications"]} == {
        "1000:0", "1000:1", "1000:2", "hour-duplicate"}
    assert lane["machine_cards"][0]["source_publication_id"] == hour_product["publication_id"]
    assert lane["key_investment_messages"] == [] and lane["high_priority_status"]["registry"] == "MISSING"
    assert "LANE_PERIPHERAL_NOT_MATERIALIZED:key_investment_messages" in lane["cannot_confirm"]
    assert "RESEARCH_FEED_ROW_NOT_BOUND_TO_DATE" in lane["cannot_confirm"]
    assert earlier["zsxq_hourly"]["topic_count"] == 1 and earlier["machine_cards"] == []
    assert "LANE_PERIPHERAL_NOT_MATERIALIZED:machine_cards" in earlier["cannot_confirm"]


def test_exact_daily_archive_does_not_replace_the_hourly_snapshot(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    native.publish(DAY, "research", "1000", {"articles": [], "status": "READY_EMPTY", "stock_pool": [],
                                             "market_articles": [], "machine_cards": [], "cannot_confirm": [], **SAFE},
                   input_sha256="a" * 64, observed_at=f"{DAY}T10:00:30+08:00", mode="NATURAL", run_id="fixture-hour")
    prior = native.manifests.active().publication_id
    archive = _daily_archive()
    native.publish(DAY, "research", "day", archive, input_sha256="b" * 64,
                   observed_at=f"{DAY}T21:40:01+08:00", executed_at="2026-12-03T01:00:00+08:00",
                   mode="BACKFILL", run_id="fixture-transfer")
    pinned = native.manifests.active().publication_id
    with TestClient(app) as client:
        exact = client.get(f"{API}/research/day", params={"archive_date": DAY, "publication_id": pinned}).json()
        assert exact["publication_id"] == pinned and exact["execution_origin"] == "CANNOT_CONFIRM"
        assert exact["source_execution_mode"] == "BACKFILL" and exact["source_executed_at"] == "2026-12-03T01:00:00+08:00"
        assert exact["status"] == "READY_WITH_DECLARED_GAPS" and exact["authoritative"] is False
        assert exact["evidence_rows"] == archive["evidence_rows"] and exact["counts"]["evidence_rows"] == 1
        previous = client.get(f"{API}/research/day", params={"archive_date": DAY, "publication_id": prior}).json()
        assert previous["publication_id"] == prior and previous["status"] == "NOT_MATERIALIZED"
        hourly = client.get(f"{API}/research/hourly", params={"archive_date": DAY, "publication_id": pinned}).json()
        assert hourly["slot"] == "1000" and hourly["status"] == "READY_EMPTY" and hourly["publication_id"] == pinned
        latest = client.get(f"{API}/research/hourly/latest", params={"publication_id": pinned}).json()
        assert latest == hourly



def test_complete_natural_daily_archive_preserves_materialized_complete_dto(tmp_path):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    archive = _daily_archive(ready=True)
    record = native.publish(DAY, "research", "day", archive, input_sha256="b" * 64,
                            observed_at=f"{DAY}T21:40:01+08:00", mode="NATURAL", run_id="fixture-complete")
    with TestClient(app) as client:
        result = client.get(f"{API}/research/day", params={"archive_date": DAY}).json()
    assert result["status"] == "READY" and result["authoritative"] is True
    assert result["coverage"] == archive["coverage"] and result["evidence_rows"] == archive["evidence_rows"]
    assert result["source_publication_id"] == record["publication_id"]
    assert result["execution_origin"] == result["source_execution_mode"] == "NATURAL"


@pytest.mark.parametrize(("keys", "mode"), [
    (("recommendation_status",), "BACKFILL"),
    (("counts", "raw_rows"), "BACKFILL"),
    (("coverage", "slot_matrix"), "RECOVERY"),
    (("jyg_coverage", "expected_articles"), "NATURAL"),
    (("high_priority_status", "cannot_confirm"), "BACKFILL"),
    (("lineage", "receipt_sha256"), "BACKFILL"),
    (("evidence_rows", 0, "source_row_ref"), "BACKFILL"),
    (("hourly_latest", "row_count"), "BACKFILL"),
])
def test_invalid_daily_archive_returns_complete_gap_and_keeps_exact_source(tmp_path, keys, mode):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    archive = _daily_archive()
    archive["hourly_latest"] = {"endpoint_mode": "LATEST_SLOT", "slot": "1000", "row_count": 1, "is_full_day": False}
    parent = archive
    for key in keys[:-1]:
        parent = parent[key]
    del parent[keys[-1]]
    record = native.publish(DAY, "research", "day", archive, input_sha256="b" * 64,
                            observed_at=f"{DAY}T21:40:01+08:00", mode=mode, run_id="fixture-invalid")
    pin = native.manifests.active().publication_id
    with TestClient(app) as client:
        response = client.get(f"{API}/research/day", params={"archive_date": DAY, "publication_id": pin})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "NOT_MATERIALIZED" and result["cannot_confirm"] == ["BOUND_RESEARCH_DAY_ARCHIVE_INVALID"]
    assert result["archive_date"] == result["requested_date"] == COMPACT and result["resolved_date"] is None
    assert result["publication_id"] == pin and result["source_publication_id"] == record["publication_id"]
    assert result["source_input_sha256"] == record["input_sha256"] and result["source_execution_mode"] == mode
    assert result["execution_origin"] == "CANNOT_CONFIRM" and result["loading_complete"] is True
    assert result["evidence_rows"] == result["high_priority"] == result["slot_matrix"] == []
    assert result["counts"] == dict.fromkeys(COUNTS, 0) and result["exclusions"] == dict.fromkeys(EXCLUSIONS, 0)
    assert result["lineage"] is None and result["recommendation_status"] == "RESEARCH_ONLY"
    assert result["coverage"] == {"complete": False, "expected_slots": len(SLOTS), "ready_slots": 0,
                                  "missing_slots": list(SLOTS), "slot_matrix": []}


@pytest.mark.parametrize("test_case", [
    "optional evidence field", "count mismatch evidence_rows", "slot matrix entry differs",
    "slot matrix count is boolean", "slot matrix order differs", "missing slot delimiter impersonates two entries",
    "READY with no lineage",
    "READY without authority", "READY with coherent but incomplete coverage",
    "foreign wire archive date with unchanged resolved date",
])
def test_daily_archive_contract_rejects_materialized_parity_cases(tmp_path, test_case):
    app = native_app(tmp_path)
    native = app.state.publication_index.native
    archive = _daily_archive(ready=True)
    matrix = archive["slot_matrix"]
    coverage = archive["coverage"]
    if test_case == "optional evidence field":
        archive["evidence_rows"][0]["stock_name"] = 7
    elif test_case == "count mismatch evidence_rows":
        archive["counts"]["evidence_rows"] += 1
    elif test_case == "slot matrix entry differs":
        coverage["slot_matrix"] = [{**matrix[0], "raw_rows": 999}, *matrix[1:]]
    elif test_case == "slot matrix count is boolean":
        coverage["slot_matrix"] = [{**matrix[0], "raw_rows": True}, *matrix[1:]]
    elif test_case == "slot matrix order differs":
        matrix.reverse()
    elif test_case == "missing slot delimiter impersonates two entries":
        del matrix[6:]
        coverage.update(complete=False, ready_slots=len(matrix), missing_slots=["1600,1700"])
        archive.update(status="READY_WITH_DECLARED_GAPS", authoritative=False, cannot_confirm=["FIXTURE_GAP"])
    elif test_case == "READY with no lineage":
        archive["lineage"] = None
    elif test_case == "READY without authority":
        archive["authoritative"] = False
    elif test_case == "READY with coherent but incomplete coverage":
        missing = matrix.pop()["slot"]
        coverage.update(complete=False, ready_slots=len(matrix), missing_slots=[missing])
    else:
        archive["archive_date"] = archive["evidence_rows"][0]["archive_date"] = "20261203"
        archive["resolved_date"] = COMPACT
    native.publish(DAY, "research", "day", archive, input_sha256="b" * 64,
                   observed_at=f"{DAY}T21:40:01+08:00", mode="BACKFILL", run_id="fixture-invalid")
    pin = native.manifests.active().publication_id
    with TestClient(app) as client:
        result = client.get(f"{API}/research/day", params={"archive_date": DAY, "publication_id": pin}).json()
    assert result["status"] == "NOT_MATERIALIZED" and result["cannot_confirm"] == ["BOUND_RESEARCH_DAY_ARCHIVE_INVALID"]
    assert result["publication_id"] == pin and result["source_execution_mode"] == "BACKFILL"
    assert result["archive_date"] == COMPACT and result["evidence_rows"] == []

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


@pytest.mark.parametrize("case", ["exact", "retained-parent", "no-parent", "partial", "false-done",
                                  "source", "staging", "parent", "read-pin", "cited-pin", "attempt",
                                  "canonical-missing-pin", "canonical-missing-pin-wrong-source",
                                  "legacy-exact-source", "legacy-wrong-source"])
def test_hourly_recovery_is_bound_to_both_status_routes(capture_home, native_calendar, case):
    runtime = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(), "candidate_commit_sha": "b" * 40,
               "started_at": f"{DAY}T01:00:00+08:00", "release_manifest_sha256": RELEASE}
    app = native_app(capture_home, runtime_identity=runtime)
    cfg = app.state.config
    owner = WorkflowOwner(cfg)
    native = owner.publications
    ledger = PlanLedger(cfg.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    event = next(e for e in plan_for_date(DAY) if e.key == "fixed:0900:hourly_research")
    start = event.scheduled_for
    role = "research/0900"

    def stage(observed, status, *, articles=()):
        return stage_drop(owner, DAY, role, {"observed_at": observed.isoformat(), "source_timestamp": start.isoformat(),
            "source_manifest": {"trade_date": DAY, "hourly_slot": "0900", "generated_at": observed.isoformat(),
                                "natural_execution_verified": True},
            "slot": "0900", "status": status, "default_status": "RESEARCH_ONLY", "write_policy": "read_only",
            "buy_gate_effect": "none", "live_order_effect": "none", "stock_research_timeline": list(articles),
            "stock_research_daily": [], "research_pool_bridge": [], "cannot_confirm": []})

    ledger.register(DAY, (event,), at=start - timedelta(minutes=1))
    recovery_at = start + timedelta(minutes=6)
    legacy = case in {"legacy-exact-source", "legacy-wrong-source"}
    canonical = legacy or case in {"no-parent", "canonical-missing-pin", "canonical-missing-pin-wrong-source"}
    if canonical:
        assert ledger.claim(DAY, event.key, at=recovery_at, release_sha256=RELEASE) is None
        natural = None
    else:
        natural_attempt = ledger.claim(DAY, event.key, at=start, release_sha256=RELEASE)
        original_pin = stage(start, "PARTIAL_WITH_ROWS")
        intake = collect_native_inputs(cfg, DAY, staged_pin=original_pin, staged_roles=frozenset({role}),
                                       admit=True, clock=lambda: start)
        assert intake["admission"]["status"] == "ADMITTED"
        original = owner.run_date(DAY, asof=start, mode="NATURAL", run_id=natural_attempt["attempt_id"],
                                  scheduled_for=start, roles=frozenset({role}), report_hourly_partial=True)
        assert original["status"] == "PARTIAL"
        natural, = original["publications"]
        natural_pin = original["composite_publication_id"]
        ledger.complete(DAY, event.key, natural_attempt["attempt_id"], at=start + timedelta(seconds=1), status="PARTIAL",
                        refs=(f"native:{role}:{natural['publication_id']}", f"native:composite:{natural_pin}"))

    partial_recovery = case in {"partial", "false-done"}
    articles = [{"trade_date": DAY, "stock_code": "301391.SZ", "source_type": "zsxq", "source_title": "fixture",
                 "event_time": start.isoformat(), "url": "https://example.test/articles/late"}] if partial_recovery else []
    staged_pin = stage(start + timedelta(minutes=2), "PARTIAL_WITH_ROWS" if partial_recovery else "READY", articles=articles)
    worker = NativePlanOwners(cfg, calendar=native_calendar, clock=lambda: recovery_at, ledger=ledger,
                              admit=partial(collect_window_inputs, staged_pin=staged_pin))
    proof = worker.resolve_recovery(ledger.read(DAY)["events"][event.key], recovery_at)
    assert proof.staging_pin == staged_pin
    ledger.recover(DAY, event.key, at=recovery_at, evidence=replace(proof, staging_pin=None) if legacy else proof)
    attempt = ledger.claim(DAY, event.key, at=recovery_at, release_sha256=RELEASE)
    outcome = worker.execute(TaskContext(DAY, event.key, event.task, start, None, None, attempt["attempt_id"],
                                         "RECOVERY", RELEASE, (), attempt["recovery_input"], lambda: None))
    assert outcome.status == ("PARTIAL" if partial_recovery else "DONE")
    ledger.complete(DAY, event.key, attempt["attempt_id"], at=recovery_at, status=outcome.status,
                    refs=outcome.refs, capture=outcome.capture)
    exact = native.manifests.active().publication_id
    slot_name = "0900" if natural is None else "0900-recovery"
    product = native.read(DAY, "research", slot_name)
    assert product["payload"].get("natural_publication_id") == (natural["publication_id"] if natural else None)
    if legacy:
        assert "recovery_stage_manifest_sha256" not in product["payload"]
    else:
        assert product["payload"]["recovery_stage_manifest_sha256"] == staged_pin
    execution_ref = f"native:research/{slot_name}:{product['publication_id']}"

    if case in {"source", "staging", "cited-pin", "attempt", "false-done", "canonical-missing-pin",
                "canonical-missing-pin-wrong-source", "legacy-wrong-source"}:
        document = ledger.read(DAY)
        changed_event = document["events"][event.key]
        changed = changed_event["attempts"][-1]
        if case.startswith("canonical-missing-pin"):
            del changed["recovery_input"]["staging_pin"]
            if case.endswith("wrong-source"):
                changed["recovery_input"]["source_sha256"] = "e" * 64
        elif case in {"source", "legacy-wrong-source"}:
            changed["recovery_input"]["source_sha256"] = "e" * 64
        elif case == "staging":
            changed["recovery_input"]["staging_pin"] = original_pin
        elif case == "cited-pin":
            changed["refs"][-1] = f"native:composite:{natural_pin}"
        elif case == "attempt":
            changed["attempt_id"] = "e" * 32
        else:
            changed_event["state"] = changed["status"] = "DONE"
        (ledger.root / DAY / "plan.json").write_bytes(json_bytes(document))
    elif case == "parent":
        # A later composite can retain the recovered object while superseding its logical-slot parent.
        parent = native.read(DAY, "research", "0900")
        native.publish(DAY, "research", "0900", parent["payload"], input_sha256="e" * 64,
                       observed_at=(start + timedelta(minutes=7)).isoformat(), mode="NATURAL", run_id="other")
        assert native.manifests.active().references[f"{DAY}/research/0900"] != natural["publication_id"]
        exact = native.manifests.active().publication_id
    elif case == "read-pin":
        exact = natural_pin
    elif case == "retained-parent":
        native.publish(DAY, "research", "1000", {"articles": [], **SAFE}, input_sha256="c" * 64,
                       observed_at=f"{DAY}T10:00:00+08:00", mode="BACKFILL", run_id="independent")
        exact = native.manifests.active().publication_id
    with TestClient(app) as client:
        tasks = client.get(f"{API}/tasks/status", params={"date": DAY, "publication_id": exact})
        workbench = client.get(f"{API}/research/workbench/workflow-contract", params={"source_date": DAY, "revision": exact})
    assert tasks.status_code == workbench.status_code == 200
    for response, slot_key in ((tasks, "slots"), (workbench, "rows")):
        body = response.json()
        run, = body["task_runs"]
        declared = "PARTIAL" if case == "partial" else "DONE"
        assert run["declared_attempt_status"] == declared
        assert run["execution_mode"] == "RECOVERY"
        slot = next(slot for slot in body[slot_key] if slot["slot_id"] == event.display_slot)
        if case in {"exact", "retained-parent", "no-parent", "partial", "legacy-exact-source"}:
            assert run["status"] == declared and run["execution_ref"] == execution_ref
            assert slot["publication_bound_window_count"] == 1
        else:
            assert run["status"] == "CANNOT_CONFIRM" and run["execution_ref"] is None
            assert slot["publication_bound_window_count"] == 0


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
