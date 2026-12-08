from datetime import datetime
import os
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.publication_index import Publication, PublicationState
from v4_core.read_models import live_owner_view as owner
from v4_core.runner.evidence import EvidenceError


DAY = "2026-12-07"
HEAD = "a" * 64
OLD = "b" * 64
STAGE = "STAGE_0925"


def _identity(digest):
    return {"path": "source", "sha256": digest * 64}


@pytest.fixture
def app_and_owner(tmp_path, monkeypatch):
    now = datetime(2026, 12, 7, 9, 37, tzinfo=owner.ZONE)
    references = {f"{DAY}/pool/d1": "1" * 64, "2026-12-04/pool/d1": "2" * 64}
    head = SimpleNamespace(publication_id=HEAD, references=references)
    old = SimpleNamespace(publication_id=OLD, references=references)
    manifests = SimpleNamespace(claimed=lambda: True, active=lambda: head,
                                resolve=lambda pin: {HEAD: head, OLD: old}[pin])
    sources = SimpleNamespace(calls=[], active_stages={STAGE}, native_stages={}, native_index={}, now=now, root=tmp_path)

    def resolve(day, *, publication_id=None, snapshot=None, **_options):
        snapshot = snapshot or (manifests.resolve(publication_id) if publication_id else head)
        return Publication(snapshot.publication_id, day, sources.native_index, {}, None, None, {},
                           PublicationState("CANNOT_CONFIRM", False, None, "RESEARCH_ONLY"),
                           ("RESEARCH_OWNER_PUBLICATION_UNAVAILABLE",),
                           owned_stages=sources.native_stages,
                           owned={"research": {}}, composite_snapshot=snapshot)

    index = SimpleNamespace(reference=False, native=SimpleNamespace(
        manifests=manifests, read_pinned=lambda *args: None), resolve=resolve, clock=lambda: sources.now)

    def hourly(root, day, asof):
        sources.calls.append(("hourly", day))
        binding = {"slot": "0900", "artifact": _identity("3"), "receipt": _identity("4")}
        payload = {"status": "READY", "articles": [{"article_id": "today", "url": "https://example.test/1"}],
                   "stock_pool": []}
        return payload, binding, [binding], []

    def news(root, day, *, asof):
        sources.calls.append(("morning", day))
        row = {"url": "https://example.test/2"}
        return {"status": "MORNING_NEWS_READY", "article_count": 1, "articles": [row],
                "source_binding": {"artifact": _identity("5")}}

    def observe(root, start, stage, asof):
        sources.calls.append(("stage", stage))
        if stage not in sources.active_stages:
            raise EvidenceError("STAGE_RECEIPT_MISSING")
        return SimpleNamespace(identity=lambda: _identity("6")), {}

    def market(root, day, stage, market, receipt):
        if market == "A":
            raise EvidenceError("STAGE_OWNER_MARKET_SELECTION_UNBOUND")
        refs = {key: _identity(value) for key, value in zip(("artifact", "manifest", "receipt"), "789")}
        return {
            "status": "PARTIAL", "owner_rows": [{"symbol": "00700.HK", "owner_selection_status": "WATCH_ONLY"}],
            "owner_selection": {**refs, "manifest_canonical_sha256": "8" * 64, "receipt_canonical_sha256": "9" * 64,
                                "cannot_confirm": []},
            "source": {**refs, "row_count": 20, "cutoff_at": "2026-12-07T09:25:00+08:00"},
            "cannot_confirm": ["STAGE_RAW_TEMPORAL_CUTOFF_UNVERIFIED"],
        }

    monkeypatch.setattr(owner, "read_hourly_publication", hourly)
    monkeypatch.setattr(owner, "read_morning_news", news)
    monkeypatch.setattr(owner, "observe_stage_receipt", observe)
    monkeypatch.setattr(owner, "_materialize_market", market)
    replay = SimpleNamespace(root=tmp_path, a_auction_stage=lambda data: None, research=lambda data: data,
                             review=lambda data: data, morning_archive_date=lambda pin: None)
    config = V4Config.from_env(tmp_path / "config", api_port=18874, enable_native_workflows=True)
    app = create_app(config, publication_index=index, default_ui_compat=True,
                     same_source_replay=replay, read_only_replay=True, owner_research_peripherals=True)
    with TestClient(app) as client:
        yield client, sources


def test_research_owner_is_bound_to_today_and_current_generation(app_and_owner):
    client, sources = app_and_owner
    exact = "/api/v4/research/lane?research_date=20261207"
    for suffix in (f"&publication_id={HEAD}", f"&publication_id={OLD}&owner_live=true"):
        response = client.get(exact + suffix)
        assert response.status_code == 200 and response.json()["status"] == "NOT_MATERIALIZED"
        assert "owner_live_generation" not in response.json()
    old_day = client.get("/api/v4/research/lane?research_date=20261204&owner_live=true").json()
    assert "owner_live_generation" not in old_day and not sources.calls

    result = client.get(exact).json()
    lagged = client.get(f"{exact}&publication_id={HEAD}&owner_live=true").json()
    latest = client.get("/api/v4/research/lane").json()
    assert result == lagged
    assert result["publication_id"] == HEAD and result["owner_live_generation"] != HEAD
    assert latest["owner_live_generation"] == result["owner_live_generation"]
    assert result["status"] == "LIVE_HOURLY" and result["daily_archive_status"] == "NOT_MATERIALIZED"
    assert result["research_event_count"] == 1 and result["morning_news"]["article_count"] == 1
    assert "reason" not in result
    archive = client.get("/api/v4/research/articles?archive_date=20261207").json()
    assert archive["available_count"] == 2 and archive["owner_live_generation"] == result["owner_live_generation"]
    assert all(result[key] is False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))


def test_research_owner_reads_exact_original_peripheral_capture(app_and_owner):
    source_root = os.environ.get("V4_TEST_RESEARCH_PERIPHERAL_CAPTURE")
    if source_root is None:
        pytest.skip("requires the isolated 20261208 original producer capture")
    client, sources = app_and_owner
    (sources.root / "data").symlink_to(Path(source_root), target_is_directory=True)
    url = "/api/v4/research/lane?research_date=20261208"
    sources.now = datetime(2026, 12, 8, 1, 5, tzinfo=owner.ZONE)
    assert "external_finance" not in client.get(url).json().get("owner_live_sources", {})
    sources.now = datetime(2026, 12, 8, 1, 30, tzinfo=owner.ZONE)
    result = client.get(url).json()
    finance, ai = result["external_finance"], result["ai_news"]
    assert (finance["status"], finance["item_count"], finance["raw_item_count"]) == ("CANNOT_CONFIRM", 1, 21)
    assert (ai["status"], ai["item_count"]) == ("READY_EMPTY", 0)
    assert finance["source_binding"] == result["owner_live_sources"]["external_finance"]
    assert ai["source_binding"] == result["owner_live_sources"]["ai_news"]
    for channel in (finance, ai):
        assert channel["coverage_status"] == "CANNOT_CONFIRM"
        assert "FULL_DAY_PROVIDER_COVERAGE_NOT_VERIFIED" in channel["cannot_confirm"]
    assert "external_finance" not in client.get(url + f"&publication_id={HEAD}").json().get("owner_live_sources", {})
    assert "external_finance" not in client.get(
        url + f"&publication_id={OLD}&owner_live=true"
    ).json().get("owner_live_sources", {})


def test_stage_batch_refreshes_verified_owner_without_overriding_native_empty(app_and_owner):
    client, sources = app_and_owner
    exact = "/api/v4/workbench/stage?date=20261207&stage=STAGE_0925"
    assert client.get(f"{exact}&publication_id={HEAD}").json()["status"] == "CANNOT_CONFIRM"
    assert "owner_live_generation" not in client.get(f"{exact}&publication_id={OLD}&owner_live=true").json()
    assert not sources.calls
    response = client.get(f"{exact}&publication_id={HEAD}&owner_live=true").json()
    assert response["markets"]["A"]["status"] == "CANNOT_CONFIRM"
    assert response["markets"]["HK"]["status"] == "PARTIAL_WITH_ROWS"
    assert response["markets"]["HK"]["source_rows"] == 20 and response["selected_hk_rows"] == 1
    assert response["rows"][0]["data_cutoff"] is None
    assert response["rows"][0]["trade_status"] == "WATCH_ONLY"
    assert response["rows"][0]["formal_eligible"] is False
    assert "owner_live_generation" not in client.get(exact + "&market=A").json()

    following = "STAGE_0930_0935"
    batch = f"/api/v4/workbench/stage-batch?date=20261207&stages={STAGE},{following},{STAGE}"
    initial = client.get(batch).json()
    assert initial["stage_ids"] == [STAGE, following, STAGE]
    assert initial["items"][0] == initial["items"][2]
    assert initial["stages"][following]["selected_hk_rows"] is None
    sources.active_stages.add(following)
    fresh = client.get(batch).json()
    assert fresh["stages"][following]["selected_hk_rows"] == 1
    assert fresh["owner_live_generation"] != initial["owner_live_generation"]

    sources.native_stages[STAGE] = {"HK": {"rows": [], "data_completeness": "READY_EMPTY", "gaps": []}}
    sources.native_index[f"HK/{STAGE}"] = {"execution_mode": "NATURAL", "manifest_sha256": "e" * 64,
                                          "cutoff_at": None, "source_rows": 0}
    native = client.get(exact).json()
    assert native["markets"]["HK"]["status"] == "READY_EMPTY"
    assert native["selected_hk_rows"] == 0 and "owner_live_generation" not in native


def test_manager_owner_product_pin_survives_head_and_pointer_rotation(tmp_path):
    from hashlib import sha256
    import json

    from v4_core.api.manager_saved import archived_manager_response, select_current_owner_manager

    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    root = tmp_path / "com.lexi.v4.local/state/manager_workbench/manager_workbench"
    replay = SimpleNamespace(root=tmp_path / "com.lexi.v35.local/state")
    source = SimpleNamespace(head=SimpleNamespace(publication_id=HEAD, references={}))
    native = SimpleNamespace(manifests=SimpleNamespace(active=lambda: source.head))
    index = SimpleNamespace(native=native, clock=lambda: datetime(2026, 12, 7, 10, tzinfo=owner.ZONE))
    day = "20261207"
    cut = "2026-12-07T09:25:00+08:00"

    def publish(run, phase, generated, state):
        snap = {
            "schema_version": "v4.manager_workbench.v1", "run_id": run, "input_sha256": "f" * 64,
            "generated_at": generated, "available_at": generated, "stocks": [], "gaps": [], "counts": {},
            "lanes": [{"lane": "US_MAPPING", "state": state, "coverage": {}, "input_sha256": None,
                       "run_id": None, "gaps": ["OWNER_INPUT_MISSING"] if state == "NOT_RUN" else [], "rows": []}],
            "context": {"target_date": day, "phase": phase, "market": "HK_CONNECT", "cutoff": cut,
                        "trigger": "OPENING", "source_sessions": [], "rules_version": "test"},
            "RESEARCH_ONLY": True, "orders_sent": False, "production_allowed": False, "buy_gate_updated": False,
        }
        if phase == "INTRADAY":
            reason = "CONNECT_MEMBERSHIP_NOT_VERIFIED"
            row = {"symbol": "HK.00001", "decision": "UNASSESSED", "reason": reason}
            snap["lanes"].append({"lane": "OVERSOLD", "state": "PARTIAL", "coverage": {},
                                  "input_sha256": None, "run_id": None, "rows": [row],
                                  "gaps": ["MONTHLY_CONNECT_MEMBERSHIP_UNVERIFIED",
                                           "TDXPY_EXACT_HISTORY_UNAVAILABLE:HK.00001"]})
            snap["stocks"] = [{"market": "HK_CONNECT", "symbol": row["symbol"], "name": None,
                               "decision": row["decision"], "lane_decisions": {"OVERSOLD": [row]},
                               "reasons": [reason], "conditions": [], "invalidation_conditions": [],
                               "risks": [], "evidence_ids": []}]
        raw = json.dumps(snap, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        product = sha256((raw + "\n").encode()).hexdigest()
        pointer = {"run_id": run, "product_sha256": product, "generated_at": generated}
        write(root / "snapshots" / f"{run}.json", {**snap, "product_sha256": product})
        write(root / "pointers" / day / f"{phase}.json", pointer)
        write(root / "catalog" / day / phase / f"{run}.json", {**pointer, "input_sha256": snap["input_sha256"]})
        return product

    opening_run = "a" * 32
    first_pin = publish(opening_run, "PREOPEN", "2026-12-07T09:25:30+08:00", "NOT_RUN")
    saved, versions, pin = select_current_owner_manager(index, replay, day, "PREOPEN", None, None)
    result = archived_manager_response(saved, lane="US_MAPPING", recommendations=True,
                                       owner_versions=versions, current_pin=pin)
    assert result["publication_id"] == first_pin and result["state"] == "NOT_RUN"
    assert set(result["data"]["counts"].values()) == {None}
    assert result["data"]["versions"][0]["publication_id"] == first_pin
    assert result["data"]["snapshot"]["source_sha256"]

    source.head = SimpleNamespace(publication_id=OLD, references={})
    latest_run = "c" * 32
    latest_pin = publish(latest_run, "PREOPEN", "2026-12-07T09:27:00+08:00", "READY_EMPTY")
    intraday_pin = publish("d" * 32, "INTRADAY", "2026-12-07T09:28:00+08:00", "INPUT_MISSING")
    assert select_current_owner_manager(index, replay, day, None, None, None)[2] == intraday_pin

    from fastapi import FastAPI
    from v4_core.api.routes_research import build_research_router

    app = FastAPI()
    app.include_router(build_research_router(SimpleNamespace(), index, native=True, same_source_replay=replay))
    with TestClient(app) as client:
        endpoint = f"/api/v4/manager-workbench/days/{day}/recommendations/OVERSOLD"
        for decision in (None, "UNASSESSED"):
            params = {"publication_id": intraday_pin, "phase": "INTRADAY"}
            if decision:
                params["decision"] = decision
            response = client.get(endpoint, params=params)
            assert response.status_code == 200
            body = response.json()
            # The frontend exact-view assertPublicationPin compares this outer field.
            assert body["publication_id"] == intraday_pin
            assert body["state"] == "PARTIAL" and body["data"]["counts"]["unassessed"] == 1
            assert body["data"]["evaluation_input_gaps"]["missing_input_count"] == 1
            if decision:
                assert body["data"]["stocks"][0]["evaluation_missing_inputs"] == [
                    "MONTHLY_CONNECT_MEMBERSHIP_UNVERIFIED", "TDXPY_EXACT_HISTORY_UNAVAILABLE",
                ]
    saved, versions, pin = select_current_owner_manager(index, replay, day, "PREOPEN", opening_run, first_pin)
    assert archived_manager_response(saved, lane="US_MAPPING", recommendations=True,
                                     owner_versions=versions, current_pin=pin) == result
    saved, versions, pin = select_current_owner_manager(index, replay, day, "PREOPEN", latest_run, latest_pin)
    latest = archived_manager_response(saved, lane="US_MAPPING", recommendations=True,
                                       owner_versions=versions, current_pin=pin)
    assert latest["state"] == "READY_EMPTY" and set(latest["data"]["counts"].values()) == {0}
    assert select_current_owner_manager(index, replay, day, None, latest_run, first_pin) is None
    assert select_current_owner_manager(index, replay, day, None, None, OLD) is None
    assert select_current_owner_manager(index, replay, "20261204", None, None, first_pin) is None
    index.clock = lambda: datetime(2026, 12, 8, 0, 1, tzinfo=owner.ZONE)
    # The next-session pointer directory alone must not become today's actual plan.
    (root / "catalog" / "20261208" / "NEXT_DAY").mkdir(parents=True)
    from v4_core.api.routes_review import build_review_router

    app.include_router(build_review_router(SimpleNamespace(), index, native=True, same_source_replay=replay))
    with TestClient(app) as client:
        explicit = client.get(f"/api/v4/manager-workbench/days/{day}").json()
        assert explicit["date"] == day and explicit["publication_id"] == intraday_pin
        assert explicit["data"]["versions"]
        history = client.get("/api/v4/manager-workbench/history").json()
        assert history["date"] == day and history["data"]["versions"]
        exact_history = client.get("/api/v4/manager-workbench/history", params={"date": day}).json()
        assert exact_history == history
        current = client.get("/api/v1/runs/date-list", params={"manager_owner": "true"}).json()
        assert current["default_date"] == day and current["publication_id"] == intraday_pin
        pinned = client.get("/api/v4/manager-workbench/history", params={"date": day, "publication_id": intraday_pin})
        assert pinned.status_code == 200 and pinned.json() == history
    catalog = root / "catalog" / day / "PREOPEN" / f"{opening_run}.json"
    corrupt = json.loads(catalog.read_text())
    write(catalog, {**corrupt, "input_sha256": "e" * 64})
    assert select_current_owner_manager(index, replay, day, None, opening_run, first_pin) is None


def test_isolated_plan_source_uses_only_adjacent_owner_seal(tmp_path):
    from hashlib import sha256
    import json

    from v4_core.api.plan_status import read_isolated_owner_plan_source

    home = tmp_path / "home"
    logs = home / "logs"
    ledger = logs / "plan_ledger" / DAY / "plan.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{}")
    manifest = tmp_path / "runtime_source" / "release_manifest.json"
    manifest.parent.mkdir()
    safety = {"schema": "v4.plan_candidate_bundle.v1", "track": "r21_isolated_readonly_18874",
              "production_switch": "NO_GO", "RESEARCH_ONLY": True, "production_allowed": False,
              "buy_gate_updated": False, "orders_sent": False}
    manifest.write_text(json.dumps(safety))
    index = SimpleNamespace(data=home / "data", logs=logs)
    assert read_isolated_owner_plan_source(index, DAY) == (logs, sha256(manifest.read_bytes()).hexdigest())
    assert read_isolated_owner_plan_source(index, "2026-12-04") is None
    manifest.write_text(json.dumps({**safety, "production_switch": "GO"}))
    assert read_isolated_owner_plan_source(index, DAY) is None


def test_native_hourly_reports_input_custody_without_unsigned_stock_attribution(tmp_path):
    from v4_core.runner.workflow_owner import WorkflowOwner

    timestamp = "2026-12-07T09:00:15+08:00"
    src = {
        "source_rows": [{
            "crawl_time": timestamp, "first_seen_at": timestamp, "published_at": timestamp,
            "raw_id": "unverified-1", "raw_text": "未归属个股的原始研报", "require_verified_body_entity": True,
            "source_name": "知识星球", "source_type": "ZSXQ", "title": "盘前动态",
            "url": "https://example.test/topic/1",
        }],
        "stock_master": {}, "pool_rows": [], "observed_at": timestamp, "source_timestamp": timestamp,
        "status": "PARTIAL_WITH_ROWS", "cannot_confirm": ["NATIVE_ZSXQ_BODY_STOCK_EVIDENCE_UNAVAILABLE"],
    }
    cfg = V4Config.from_env(tmp_path / "config", api_port=18874, enable_native_workflows=True)
    payload = WorkflowOwner(cfg)._research(
        DAY, "1000", src, "example.json", "d" * 64, datetime(2026, 12, 7, 10, tzinfo=owner.ZONE),
    )
    assert payload["raw_source_row_count"] == 1 and payload["article_count"] == 0
    assert "NATIVE_ZSXQ_BODY_STOCK_EVIDENCE_UNAVAILABLE" in payload["cannot_confirm"]
    assert payload["status"] == "PARTIAL"


def test_hk_owner_close_optin_preserves_old_composite_and_other_market(app_and_owner, monkeypatch):
    client, sources = app_and_owner

    def close(root, day, now):
        sources.calls.append(("hk-close", day))
        return {"status": "PARTIAL", "model_selection_review": {
            "owner_observation": {"verified_stage_count": 0, "expected_stage_count": 7, "native_publication_id": None}
        }}

    monkeypatch.setattr("v4_core.api.routes_review.read_hk_owner_close", close)
    url = "/api/v4/review"
    base = client.get(url, params={"date": DAY, "publication_id": HEAD})
    assert base.status_code == 200 and base.json()["market_reviews"]["HK"]["status"] == "CANNOT_CONFIRM"
    for params in ({"date": DAY, "publication_id": OLD, "owner_live": True},
                   {"date": "2026-12-04", "publication_id": HEAD, "owner_live": True}):
        hidden = client.get(url, params=params)
        assert hidden.status_code == 200 and hidden.json()["market_reviews"]["HK"]["status"] == "CANNOT_CONFIRM"
    assert sources.calls == []
    for params in ({"date": DAY, "publication_id": HEAD, "owner_live": True}, {"date": DAY}):
        active = client.get(url, params=params)
        assert active.status_code == 200
        result = active.json()
        assert result["market_reviews"]["HK"]["status"] == "PARTIAL"
        assert result["market_reviews"]["A"] == base.json()["market_reviews"]["A"]
        assert result["publication_id"] == HEAD and result["orders_sent"] is False
    assert sources.calls == [("hk-close", DAY), ("hk-close", DAY)]


@pytest.mark.parametrize("status", ["READY", "READY_EMPTY", "NON_TRADING_DAY"])
def test_hk_owner_close_never_overwrites_native_status_without_model(app_and_owner, monkeypatch, status):
    client, sources = app_and_owner
    native_hk = {"status": status, "close_summary": {"verified": True}}

    def unexpected_owner_read(*args):
        pytest.fail("native HK status must take precedence over owner observation")

    monkeypatch.setattr("v4_core.api.routes_review.read_hk_owner_close", unexpected_owner_read)
    monkeypatch.setattr("v4_core.read_models.workflows.WorkflowReads.review", lambda self: {
        "publication_id": self.publication.publication_id, "status": status,
        "market_reviews": {"A": {"status": "CANNOT_CONFIRM"}, "HK": native_hk},
    })
    result = client.get("/api/v4/review", params={"date": DAY, "publication_id": HEAD, "owner_live": True})
    assert result.status_code == 200
    hk = result.json()["market_reviews"]["HK"]
    assert hk["status"] == status and hk["close_summary"] == {"verified": True}
    assert "model_selection_review" not in hk and sources.calls == []


def test_native_task_date_scope_separates_today_recent_raw_empty_and_failed_source(tmp_path):
    from hashlib import sha256
    import json

    from fastapi import FastAPI
    from v4_core.api.routes_review import build_review_router
    from v4_core.composite_manifest import PublicationUnavailable
    from v4_core.contracts.workflows import SAFE
    from v4_core.runner.plan import plan_for_date
    from v4_core.runner.plan_ledger import PlanLedger

    home = tmp_path / "home"
    logs = home / "logs"
    manifest = tmp_path / "runtime_source" / "release_manifest.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"schema": "v4.plan_candidate_bundle.v1",
                                    "track": "r21_isolated_readonly_18874",
                                    "production_switch": "NO_GO", "RESEARCH_ONLY": True, **SAFE}))
    release = sha256(manifest.read_bytes()).hexdigest()
    ledger = PlanLedger(logs / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    today, historic = "2026-12-08", DAY
    current_clock = datetime(2026, 12, 8, 0, 1, tzinfo=owner.ZONE)
    historic_event = next(x for x in plan_for_date(historic) if x.key == "fixed:1900:evening")
    ledger.register(historic, (historic_event,), at=historic_event.scheduled_for)
    attempt = ledger.claim(historic, historic_event.key, at=historic_event.scheduled_for, release_sha256=release)
    ledger.complete(historic, historic_event.key, attempt["attempt_id"], at=historic_event.scheduled_for,
                    status="FAILED", reason="FIXTURE_SOURCE_NOT_AVAILABLE")

    current_event = next(x for x in plan_for_date(today) if x.key == "fixed:1900:evening")
    early_event = next(x for x in plan_for_date(today) if x.scheduled_for.hour == 1)
    ledger.register(today, (current_event, early_event), at=current_clock)
    head = SimpleNamespace(publication_id=HEAD)
    def snapshot_records(day, **_):
        if day not in {historic, today}:
            raise PublicationUnavailable("NATIVE_COMPOSITE_DATE_UNBOUND")
        return head, {}
    native = SimpleNamespace(manifests=SimpleNamespace(claimed=lambda: True, active=lambda: head,
                                                       resolve=lambda _: head),
                             snapshot_records=snapshot_records, read_pinned=lambda *_: None)
    index = SimpleNamespace(data=home / "data", logs=logs, native=native, clock=lambda: current_clock)
    app = FastAPI()
    app.state.config = V4Config.from_env(tmp_path / "web", api_port=18874)
    app.include_router(build_review_router(SimpleNamespace(), index, native=True,
                                           same_source_replay=SimpleNamespace(root=tmp_path / "owner")))
    url = "/api/v4/tasks/status"
    with TestClient(app) as client:
        pinned = client.get(url, params={"date": historic, "publication_id": HEAD})
        assert pinned.status_code == 200
        historical = pinned.json()
        assert historical["business_date"] == historic and historical["publication_id"] == HEAD
        assert historical["native_plan"]["execution_date"] == historic
        assert historical["native_plan"]["recorded_attempt_count"] == 1
        assert historical["native_plan"]["recorded_attempts"][0]["declared_status"] == "FAILED"
        assert historical["native_plan"]["ledger_sha256"] == sha256(ledger._path(historic).read_bytes()).hexdigest()
        assert client.get(url, params={"date": "2026-12-06", "publication_id": HEAD}).status_code == 404

        default = client.get(url).json()
        assert default["business_date"] == today and default["plan_date_scope"] == "TODAY"
        assert default["native_plan"]["recorded_attempt_count"] == 0
        assert default["native_plan"]["recorded_attempts"] == []
        assert default["latest_completed_native_plan"] == historical["native_plan"]
        waiting = next(row for row in default["groups"]["logical"] if row["workload_id"] == current_event.key)
        assert waiting["status"] == "SCHEDULED" and waiting["declared_plan_state"] == "NOT_DUE"

        current_clock = early_event.scheduled_for
        early_attempt = ledger.claim(today, early_event.key, at=current_clock, release_sha256=release)
        ledger.complete(today, early_event.key, early_attempt["attempt_id"], at=current_clock,
                        status="FAILED", reason="FIXTURE_SOURCE_NOT_AVAILABLE")
        after_first_attempt = client.get(url).json()
        assert after_first_attempt["native_plan"]["recorded_attempt_count"] == 1
        assert after_first_attempt["native_plan"]["recorded_attempts"][0]["execution_date"] == today
        assert after_first_attempt["latest_completed_native_plan"] == historical["native_plan"]

        ledger._path(today).write_text("{")
        failed = client.get(url).json()
        assert failed["native_plan"]["status"] == "CANNOT_CONFIRM"
        assert failed["native_plan"]["recorded_attempt_count"] is None
        assert failed["scheduler_observation"]["receipt_count"] is None
        assert failed["latest_completed_native_plan_status"] == "READY"
        assert failed["latest_completed_native_plan"] == historical["native_plan"]

        ledger._path(historic).write_text("{")
        failed_recent = client.get(url).json()
        assert failed_recent["latest_completed_native_plan_status"] == "CANNOT_CONFIRM"
        assert failed_recent["latest_completed_native_plan"] is None

        # A plausible plan in the web logs must not replace the configured native owner.
        untrusted = PlanLedger(app.state.config.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
        untrusted.register(today, (current_event,), at=current_clock)
        manifest.write_text("{")
        bad_seal = client.get(url).json()
        assert bad_seal["native_plan"]["status"] == "CANNOT_CONFIRM"
        assert bad_seal["native_plan"]["recorded_attempt_count"] is None
        assert bad_seal["native_plan"]["owner_release_sha256"] is None
        assert bad_seal["latest_completed_native_plan_status"] == "CANNOT_CONFIRM"


def test_live_a_names_use_observation_day_master_only_for_missing_display_fields(app_and_owner, monkeypatch):
    from v4_core.runner import zsxq_owner_export

    client, state = app_and_owner
    stage = "STAGE_0930_0935"
    state.active_stages.add(stage)
    source = {part: _identity(digest) for part, digest in zip(("artifact", "manifest", "receipt"), "789")}
    material = {
        "status": "PARTIAL",
        "owner_rows": [
            {"symbol": "002843.SZ", "rank": 1, "stage_score": 94.2, "owner_selection_status": "WATCH_ONLY"},
            {"symbol": "600156.SH", "name": "原件名称", "rank": 2, "stage_score": 85.0,
             "owner_selection_status": "WATCH_ONLY"},
            {"symbol": "600479.SH", "rank": 3, "stage_score": 81.0, "owner_selection_status": "WATCH_ONLY"},
        ],
        "owner_selection": {**source, "manifest_canonical_sha256": "8" * 64,
                            "receipt_canonical_sha256": "9" * 64, "cannot_confirm": []},
        "source": {**source, "row_count": 20, "cutoff_at": f"{DAY}T09:35:00+08:00"},
        "cannot_confirm": [],
    }
    monkeypatch.setattr(owner, "_materialize_market", lambda *args: material)
    proofs = []

    def master(_publications, day, asof, *, exact_observation_day):
        proofs.append((day, asof.isoformat(), exact_observation_day))
        return {"002843.SZ": "泰嘉股份", "600156.SH": "不得覆盖原件名称"}, {"available_at": f"{DAY}T08:50:02+08:00"}

    monkeypatch.setattr(zsxq_owner_export, "_stock_master_at", master)
    response = client.get(f"/api/v4/workbench/stage?date=20261207&stage={stage}&market=A").json()
    hour, minute = owner._STAGE_STARTS[stage]
    assert proofs == [(DAY, f"{DAY}T{hour:02d}:{minute:02d}:00+08:00", True)]
    rows = response["rows"]
    assert [(row["name"], row["rank"], row["stage_score"], row["trade_status"]) for row in rows] == [
        ("泰嘉股份", 1, 94.2, "WATCH_ONLY"), ("原件名称", 2, 85.0, "WATCH_ONLY"), (None, 3, 81.0, "WATCH_ONLY"),
    ]
    assert rows[0]["display_name"] == rows[0]["stock_name"] == "泰嘉股份"
    assert rows[0]["news_missing_reason"] == "STAGE_NEWS_SOURCE_OR_NAME_UNVERIFIED"
    assert response["markets"]["A"]["rows"] == response["items"] == response["unified_rows"] == rows
    assert response["owner_live_sources"]["markets"]["A"]["security_name"]["available_at"] == f"{DAY}T08:50:02+08:00"
