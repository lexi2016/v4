"""Frozen-contract probes for native acquisition, publication and assembled HTTP."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, STAGE_CLOCKS, WORKFLOWS, ZONE
from v4_core.runner.workflow_owner import WorkflowOwner


def seed_workflows(home: Path, date: str, *, materialize: bool = True) -> dict:
    day = trade_date(date)
    cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
    folder = cfg.data_dir / "native_inputs" / day
    folder.mkdir(parents=True)
    bindings = {}

    def source(role, time, payload):
        path = f"{role.replace('/', '-')}.json"
        raw = json.dumps({"trade_date": day, "role": role, "observed_at": f"{day}T{time}+08:00",
                          **payload, **SAFE}, ensure_ascii=False).encode()
        (folder / path).write_bytes(raw)
        bindings[role] = {"path": path, "sha256": sha256(raw).hexdigest()}

    hk = {"market": "HK", "symbol": "07688.HK", "name": "拓璞数控", "current_change_pct": 2.024,
          "last_price": 13.61, "support_primary_price": 13.21, "pressure_price": 15.38,
          "invalidation_price": 13.21, "next_validation_time": "09:40:05", "recommendation_status": "WATCH_ONLY"}
    cal = {"market": "A", "symbol": "301391.SZ", "name": "卡莱特", "current_change_pct": 4.7808,
           "last_price": 79.34, "support_primary_price": 75.72, "pressure_price": 79.34, "invalidation_price": 75.72,
           "next_validation_time": "09:40:05", "recommendation_status": "WATCH_ONLY"}
    bj = {"market": "A", "symbol": "920298.BJ", "current_change_pct": 6.5266, "name": "920298.BJ", "last_price": 103.97,
          "support_primary_price": 97.6, "pressure_price": 103.97, "invalidation_price": 97.6,
          "next_validation_time": "09:40:05", "recommendation_status": "CANNOT_CONFIRM"}
    for stage, clock in STAGE_CLOCKS.items():
        if stage == "STAGE_0945_1030":
            source(f"observation/{stage}", "10:34:30", {"markets": {
                "A": {"rows": [cal], "cutoff_at": f"{day}T10:34:00+08:00", "status": "PARTIAL"}}})
            continue
        cutoff_at = f"{day}T{clock}:00+08:00"
        markets = {"A": {"rows": [bj, cal], "cutoff_at": cutoff_at, "status": "PARTIAL"},
                   "HK": {"rows": [hk], "cutoff_at": cutoff_at, "status": "READY"}}
        source(f"stage/{stage}", f"{clock}:01", {"markets": markets})
    source("pool/d1", "09:22:00", {"pools": {
        "a_share_main_pool": [cal], "a_share_research_recommendation_pool": [cal, bj], "hk_connect_pool": [hk]}})
    article = {"title": "盘前：卡莱特的行业调研", "url": "https://example.test/articles/1",
               "published_at": f"{day}T07:16:38+08:00", "body_text": "卡莱特发布行业调研信息。",
               "body_status": "ARTICLE_BODY_READ", "category": "盘前"}
    source("preopen/0700", "07:00:00", {"materials": [], "announcements": [], "morning_news": [], "us_market": []})
    for slot in ("0900", "1000"):
        clock = f"{slot[:2]}:{slot[2:]}:00"
        source(f"research/{slot}", clock, {"slot": slot, "status": "PARTIAL_WITH_ROWS",
            "source_rows": [{"source_type": "zsxq", "source_name": "知识星球", "title": article["title"],
                             "raw_text": article["body_text"], "url": article["url"],
                             "published_at": article["published_at"], "crawl_time": f"{day}T{clock}+08:00"}],
            "stock_master": {"301391.SZ": {"name": "卡莱特"}}, "morning_news": [article],
            "machine_cards": [{"card_id": "native-1", "document_id": "native-1", "title": "证据卡",
                               "summary": "同一发布中的机器证据卡"}]})
    source("manager/0940", "09:40:02", {"lanes": {"us_mapping": {"rows": [hk]}}})
    for clock in ("0925", "0935", "1000", "1130", "1400", "1500"):
        source(f"review/{clock}", f"{clock[:2]}:{clock[2:]}:00", {"review": {
            "trade_date": day, "status": "READY", "coverage_rate": 0.75, "summary": "只读阶段证据"}})
    source("review/close", "21:15:00", {"replay_rows": [
        {"trade_date": day, "ts_code": "301391.SZ", "name": "卡莱特", "pct_chg": 4.7808,
         "sector_name": "显示设备", "amount": 240_000_000},
        {"trade_date": day, "ts_code": "920298.BJ", "name": None, "pct_chg": 6.5266,
         "sector_name": "显示设备", "amount": 130_000_000},
    ]})
    source("stocks/exact", "15:40:00", {"rows": [
        {**cal, "f10": {"name": "卡莱特", "source_date": day}, "score": 7.2, "bars": [],
         "cutoff_at": f"{day}T15:00:00+08:00", "tracking_clues": ["复核公告日期"]},
        {**hk, "f10": {"name": "拓璞数控", "source_date": day}, "score": None}]})
    (folder / "manifest.json").write_text(json.dumps({
        "schema": "v4.native_workflow_inputs.v1", "trade_date": day, "sources": bindings, **SAFE,
    }), encoding="utf-8")
    if not materialize:
        return bindings
    return WorkflowOwner(cfg).run_date(day, asof=datetime.fromisoformat(f"{day}T21:16:00+08:00"))


def test_native_assembled_workflows_and_aliases(tmp_path):
    day = "2026-11-30"
    result = seed_workflows(tmp_path, day)
    assert result["cannot_confirm"] == {}
    assert result["status"] == "READY"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    client = TestClient(create_app(config=cfg))
    for url in ("/v45/selection/", "/v45/research/", "/v45/review/"):
        assert client.get(url).status_code == 200
        assert "text/html" in client.get(url).headers["content-type"]
    stage = client.get("/api/v4/workbench/stage", params={"date": day, "stage": "STAGE_0935_0940"}).json()
    rows = {row["symbol"]: row for row in stage["unified_rows"]}
    assert rows["920298.BJ"]["name"] is None and rows["920298.BJ"]["recommendation_status"] == "CANNOT_CONFIRM"
    assert rows["301391.SZ"]["name"] == "卡莱特" and rows["301391.SZ"]["current_change_pct"] == 4.7808
    assert rows["07688.HK"]["last_price"] == 13.61 and rows["07688.HK"]["support_primary_price"] == 13.21
    assert rows["07688.HK"]["recommendation_status"] == "WATCH_ONLY"
    assert stage["publication_id"] and stage["source_verified"]
    assert rows["301391.SZ"]["data_cutoff"] == f"{day}T09:40:00+08:00"
    foreign = client.get("/api/v4/workbench/stage", params={"date": day, "stage": "STAGE_0940_0945"}).json()
    assert foreign["publication_id"] == stage["publication_id"] and foreign["selected_hk_rows"] == 1
    late = client.get("/api/v4/workbench/stage", params={"date": day, "stage": "STAGE_0945_1030"}).json()
    assert late["status"] == "CANNOT_CONFIRM" and late["late_observation"]["execution_mode"] == "BACKFILL"
    assert late["late_observation"]["status"] == "OBSERVATION_UNVERIFIED"
    for workflow in WORKFLOWS:
        payload = client.get(f"/api/v4/workflows/{workflow}", params={
            "date": "20261130", "symbol": "301391.SZ", "stage": "STAGE_0935_0940",
        }).json()
        assert payload["trade_date"] == "20261130" and payload["publication_id"] == stage["publication_id"]
        assert not payload["production_allowed"] and not payload["orders_sent"]
    stock = client.get("/api/v4/workflows/stock/301391.SZ", params={"date": day, "stage": "STAGE_0935_0940"}).json()
    assert stock["f10"]["name"] == "卡莱特" and stock["stage_selection"]["last_price"] == 79.34
    f10 = client.get(f"/api/v4/research/workbench/days/{day}/f10/301391.SZ").json()
    assert f10["status"] == "READY" and f10["publication_id"] == stage["publication_id"]
    score = client.get(f"/api/v4/research/workbench/days/{day}/single-research/301391.SZ").json()
    assert score["status"] == "MATERIALIZED" and score["row"]["score"]["score"] == 7.2
    pool = client.get("/api/v4/preselection-pools", params={"date": day, "limit": 1}).json()
    assert pool["a_all_pool_row_count"] == 2 and pool["pagination"]["arrays"]["a_all_pool_rows"]["has_more"]
    assert pool["market_totals"] == {"A": 2, "HK": 1}
    lane = client.get("/api/v4/research/lane", params={"date": day}).json()
    assert lane["hourly_research"]["slot_count"] == 2
    assert lane["zsxq_hourly"]["topic_count"] == lane["research_event_count"] == 1
    cards = client.get("/api/v4/research/machine-cards", params={"research_date": day}).json()
    assert cards["publication_id"] == lane["publication_id"] and cards["items"][0]["card_id"] == "native-1"
    reviews = [client.get("/api/v4/review", params={"date": value}).json() for value in (day, "20261130")]
    assert reviews[0] == reviews[1]
    assert len(reviews[0]["intraday_research"]["slots"]) == 6
    assert reviews[0]["market_reviews"]["A"]["replay_model"]["universe_scope"] == "FORMAL_POOL_PROXY"
    manager = client.get("/api/v4/manager-workbench/days/20261130").json()
    run = manager["run_id"]
    assert manager["lanes"]["oversold"]["count"] is None
    reopened = client.get("/api/v4/manager-workbench/days/20261130", params={"run_id": run}).json()
    assert reopened["run_id"] == run and reopened["lanes"]["us_mapping"]["count"] == 1


def test_missing_owner_and_untrusted_path_fail_closed(tmp_path):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    day = "2026-11-30"
    when = datetime(2026, 11, 30, 11, 0, tzinfo=ZONE)
    owner = WorkflowOwner(cfg)
    assert owner.run_date(day, asof=when)["status"] == "CANNOT_CONFIRM"
    client = TestClient(create_app(config=cfg))
    missing = client.get("/api/v4/research/preopen-slot", params={"date": day})
    assert missing.status_code == 200 and missing.json()["execution_ref"] is None
    assert missing.json()["status"] == "CANNOT_CONFIRM"
    assert client.get("/api/v4/workflows/stock/301391.SZ", params={"date": day}).json()["score"] is None
    assert client.get("/api/v4/workflows/stock/301391.SZ", params={"date": day, "publication_id": "a" * 64}).status_code == 404


def test_raw_stage_rank_and_native_schedule_boundaries(tmp_path):
    day = "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    seed_workflows(tmp_path, day)
    folder = cfg.data_dir / "native_inputs" / day
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    role = "stage/STAGE_0935_0940"
    entry = manifest["sources"][role]
    path = folder / entry["path"]
    source = json.loads(path.read_bytes())
    group = source["markets"]["A"]
    rows = group.pop("rows")
    group["candidate_rows"] = [
        {**row, "available_at": f"{day}T09:39:59+08:00", "prev_close_price": row["last_price"] * 0.96}
        for row in rows
    ]
    source["markets"].pop("HK")  # A sole available partition is valid with an HK gap.
    path.write_text(json.dumps(source), encoding="utf-8")
    entry["sha256"] = sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    owner = WorkflowOwner(cfg)

    result = owner.run_date(day, asof=datetime(2026, 11, 30, 21, 17, tzinfo=ZONE), mode="BACKFILL")
    assert result["cannot_confirm"] == {}
    product = owner.publications.read(day, "stage", "STAGE_0935_0940")
    assert product is not None
    raw = product["payload"]["markets"]["A"]
    assert raw["data_origin"] == "NATIVE_RAW_RANKED" and raw["source_rows"] == 2
    assert all(row["stage_score"] is not None for row in raw["rows"])
    app = TestClient(create_app(config=cfg))
    stage = app.get("/api/v4/workbench/stage", params={"date": day, "stage": "STAGE_0935_0940"}).json()
    assert stage["status"] == "PARTIAL_WITH_ROWS" and stage["selected_hk_rows"] is None


def test_native_publication_mode_keeps_natural_and_backfill_distinct(tmp_path):
    day = "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    index = WorkflowOwner(cfg).publications
    data = {"rows": []}
    payload = {"input_sha256": "c" * 64, "observed_at": f"{day}T09:00:00+08:00"}
    backfill = index.publish(day, "stocks", "exact", data, **payload, mode="BACKFILL", run_id="backfill")
    natural = index.publish(day, "stocks", "exact", data, **payload, mode="NATURAL", run_id="natural")
    assert backfill["publication_id"] != natural["publication_id"]
    assert index.read(day, "stocks", "exact")["execution_mode"] == "NATURAL"
    assert index.read(day, "stocks", "exact", publication_id=backfill["publication_id"])["execution_mode"] == "BACKFILL"


def test_native_prior_research_generates_unique_d1_recommendations(tmp_path):
    prior, day = "2026-11-27", "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    seed_workflows(tmp_path, prior)
    folder = cfg.data_dir / "native_inputs" / day
    folder.mkdir()
    raw = json.dumps({"trade_date": day, "role": "pool/d1", "observed_at": f"{day}T09:24:00+08:00",
                      "a_session_binding": {"market": "A", "prior_session": prior, "target_date": day,
                        "sessions": [{"trade_date": value, "is_session": flag} for value, flag in (
                            (prior, True), ("2026-11-28", False), ("2026-11-29", False), (day, True))]},
                      **SAFE}).encode()
    (folder / "pool.json").write_bytes(raw)
    (folder / "manifest.json").write_text(json.dumps({
        "schema": "v4.native_workflow_inputs.v1", "trade_date": day,
        "sources": {"pool/d1": {"path": "pool.json", "sha256": sha256(raw).hexdigest()}}, **SAFE,
    }), encoding="utf-8")
    owner = WorkflowOwner(cfg)
    done = owner.run_date(day, asof=datetime(2026, 11, 30, 9, 25, tzinfo=ZONE))
    assert done["status"] == "READY", done["cannot_confirm"]
    result = TestClient(create_app(config=cfg)).get("/api/v4/preselection-pools", params={"date": day}).json()
    recommendation = result["pools"][0]
    assert recommendation["pool_id"] == "a_share_research_recommendation_pool"
    row = recommendation["rows"][0]
    assert row["stock_name"] == "卡莱特" and row["article_count"] == 1
    assert row["signal_date"] == prior and row["target_date"] == day


def _mock_launchd_origin(monkeypatch):
    from v4_core.runner import cli

    monkeypatch.setattr(cli.os, "getppid", lambda: 1)
    monkeypatch.setenv("V4_NATURAL_SCHEDULER_LABEL", cli.NATURAL_SCHEDULER_LABEL)
    monkeypatch.setenv("XPC_SERVICE_NAME", cli.NATURAL_SCHEDULER_LABEL)
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", "a" * 40)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", "b" * 64)


def test_native_scheduled_close_writes_slot6_reference_without_dated_inputs(tmp_path, monkeypatch):
    from v4_core.runner.cli import run_scheduled_window
    from v4_core.storage.db import V4Store

    day = "2026-11-30"
    seed_workflows(tmp_path, day, materialize=False)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    _mock_launchd_origin(monkeypatch)
    result = run_scheduled_window(cfg, datetime(2026, 11, 30, 21, 15, 20, tzinfo=ZONE), _scheduled_cli=True)
    assert result["dated_inputs_sha256"] is None
    assert result["schedule_status"] == "PARTIAL"
    phase = result["workload"]
    assert phase["execution_ref"].startswith(f"v4core://{day}/slot_6_review_and_maint/")
    detail = phase["detail"]
    assert detail["execution_mode"] == "NATURAL"
    assert detail["market_status"] == {"A": "PARTIAL_REVIEW", "HK": "CANNOT_CONFIRM"}
    assert "NATIVE_REVIEW_HK_NOT_READY" in detail["cannot_confirm"]
    product = WorkflowOwner(cfg).publications.read(day, "review", "close")
    assert product["publication_id"] == detail["review_publication_id"]
    assert product["run_id"] == detail["review_run_id"] == phase["run_id"] == result["lease_token"]
    records = V4Store(cfg.db_path).get_slot_executions(day)
    assert len(records) == 1 and records[0]["execution_ref"] == phase["execution_ref"]


def test_native_scheduled_close_cannot_reuse_later_backfill(tmp_path, monkeypatch):
    from v4_core.runner.cli import run_scheduled_window
    from v4_core.storage.db import V4Store

    day = "2026-11-30"
    seed_workflows(tmp_path, day, materialize=False)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    owner.run_date(day, asof=datetime(2026, 11, 30, 21, 16, tzinfo=ZONE), mode="BACKFILL")
    backfill = owner.publications.read(day, "review", "close")
    assert backfill["execution_mode"] == "BACKFILL"

    _mock_launchd_origin(monkeypatch)
    result = run_scheduled_window(cfg, datetime(2026, 11, 30, 21, 15, 20, tzinfo=ZONE), _scheduled_cli=True)
    assert result["schedule_status"] == "CANNOT_CONFIRM"
    assert V4Store(cfg.db_path).get_slot_executions(day) == []
    assert owner.publications.read(day, "review", "close") == backfill


def test_native_added_hour_uses_only_its_exact_publication(tmp_path, monkeypatch):
    from v4_core.runner.cli import DAILY_WINDOWS, NATIVE_WORKFLOW_WINDOWS, run_scheduled_window

    day = "2026-11-30"
    seed_workflows(tmp_path, day, materialize=False)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    folder = cfg.data_dir / "native_inputs" / day
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    source = json.loads((folder / "research-0900.json").read_bytes())
    published_at = f"{day}T19:59:00+08:00"
    source["source_rows"][0].update(crawl_time=published_at, published_at=published_at)
    source.update(role="research/2000", slot="2000", observed_at=f"{day}T20:00:00+08:00")
    raw = json.dumps(source).encode()
    (folder / "research-2000.json").write_bytes(raw)
    manifest["sources"]["research/2000"] = {"path": "research-2000.json", "sha256": sha256(raw).hexdigest()}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert all(NATIVE_WORKFLOW_WINDOWS[key] == phase for key, phase in DAILY_WINDOWS.items())
    assert {(7, 0), (8, 0), (8, 30), (15, 30), (16, 0), (17, 0), (18, 0), (20, 0), (21, 0)} <= NATIVE_WORKFLOW_WINDOWS.keys()

    _mock_launchd_origin(monkeypatch)
    exact = run_scheduled_window(cfg, datetime(2026, 11, 30, 20, 0, 20, tzinfo=ZONE), _scheduled_cli=True)
    assert exact["window"] == "20:00" and exact["schedule_status"] == "DONE"
    assert [(entry["kind"], entry["slot"]) for entry in exact["workload"]["publications"]] == [("research", "2000")]
    product = WorkflowOwner(cfg).publications.read(day, "research", "2000")
    assert product["execution_mode"] == "NATURAL"
    missing = run_scheduled_window(cfg, datetime(2026, 11, 30, 21, 0, 20, tzinfo=ZONE), _scheduled_cli=True)
    assert missing["window"] == "21:00" and missing["schedule_status"] == "CANNOT_CONFIRM"
    assert missing["workload"]["publications"] == []
