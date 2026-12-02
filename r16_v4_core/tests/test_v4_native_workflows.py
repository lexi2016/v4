"""Frozen-contract probes for native acquisition, publication and assembled HTTP."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, STAGE_CLOCKS, WORKFLOWS, ZONE
from v4_core.read_models.review_evidence import bind_hk_close_observation
from v4_core.runner.workflow_owner import WorkflowOwner
from v4_core.strategies.manager_oversold import PRICE40_RULES_VERSION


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
    for path in ("/api/v4/stage-center/selection", "/api/v4/manager/stage-selection"):
        for same_day in (day, "20261130"):
            alias = client.get(path, params={"date": same_day, "stage": "STAGE_0935_0940"})
            assert alias.status_code == 200 and alias.json() == stage
    ledger = client.get("/api/v4/research/selection", params={"target_trade_date": day})
    assert ledger.status_code == 410
    assert ledger.json()["detail"]["target_trade_date"] == "20261130"
    assert ledger.json()["detail"]["code"] == "NATIVE_SELECTION_PRODUCT_RETIRED"
    assert rows["920298.BJ"]["name"] is None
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
    assert lane["machine_cards"][0]["card_id"] == "native-1"
    assert cards["publication_id"] == lane["publication_id"] and cards["status"] == "CANNOT_CONFIRM"
    assert cards["items"] == [] and cards["matched_count"] == 1
    assert cards["unresolved_document_ids"] == ["native-1"]
    reviews = [client.get("/api/v4/review", params={"date": value}).json() for value in (day, "20261130")]
    assert reviews[0] == reviews[1]
    intraday = reviews[0]["intraday_research"]
    clocks = ["09:25", "09:35", "10:00", "11:30", "14:00", "15:00"]
    assert intraday["slots"] == [] and intraday["missing_slots"] == clocks
    assert [row["slot"] for row in intraday["read_diagnostics"]] == clocks
    assert all(row["status"] == "CANNOT_CONFIRM" and row["up_rate"] is None and row["coverage_rate"] is None
               and row["stage_evidence"]["status"] == "READY" and row["stage_evidence"]["trade_date"] == day
               and row["stage_evidence"]["reported_coverage_rate"] == 0.75
               and row["stage_evidence"]["summary"] == "只读阶段证据" for row in intraday["read_diagnostics"])
    assert reviews[0]["market_reviews"]["A"]["replay_model"]["universe_scope"] == "FORMAL_POOL_PROXY"
    for same_day in (day, "20261130"):
        alias = client.get(f"/api/v4/manager-workbench/reviews/{same_day}").json()
        assert alias["publication_id"] == reviews[0]["publication_id"] and alias["data"] == reviews[0]
    manager = client.get("/api/v4/manager-workbench/days/20261130").json()
    run = manager["run_id"]
    assert manager["lanes"]["oversold"]["count"] is None
    reopened = client.get("/api/v4/manager-workbench/days/20261130", params={"run_id": run}).json()
    assert reopened["run_id"] == run and reopened["lanes"]["us_mapping"]["count"] == 1


def _write_payload(root, path, value):
    payload = json.dumps(value).encode()
    (root / path).write_bytes(payload)
    return {"path": path, "sha256": sha256(payload).hexdigest()}


def test_dated_collector_ingress_verifies_bytes_and_preserves_missing_preopen_source(tmp_path, capture_home):
    day = "2026-11-30"
    cfg = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    root = owner.inputs / day
    (root / "inbox/payloads").mkdir(parents=True)
    asof = datetime.fromisoformat(f"{day}T07:04:01+08:00")
    assert owner.run_date(day, asof=asof)["status"] == "CANNOT_CONFIRM"

    payload = json.dumps({"trade_date": day, "role": "preopen/0700",
                          "observed_at": f"{day}T07:00:02+08:00", "morning_news": [], **SAFE}).encode()
    digest = sha256(payload).hexdigest()
    source = f"inbox/payloads/{digest}.json"
    external = tmp_path / "prohibited-collector"
    external.write_bytes(payload)
    (root / source).symlink_to(external)
    drop = json.dumps({"schema": "v4.native_workflow_input_drop.v1", "trade_date": day,
                       "capture_owner": "isolated-test-collector", "exported_at": f"{day}T07:00:03+08:00",
                       "sources": {"preopen/0700": {"path": source, "sha256": digest}}, **SAFE}).encode()
    drop_sha = sha256(drop).hexdigest()
    (root / f"inbox/{drop_sha}.json").write_bytes(drop)
    with pytest.raises(ValueError, match="PATH_UNAVAILABLE"):
        owner.admit_input_drop(day, drop_sha, asof=asof)
    (root / source).unlink()
    (root / source).write_bytes(b"{}")
    with pytest.raises(ValueError, match="INPUT_BINDING_INVALID"):
        owner.admit_input_drop(day, drop_sha, asof=asof)
    (root / source).write_bytes(payload)
    assert not (root / "manifest.json").exists()
    result = owner.admit_input_drop(day, drop_sha, asof=asof)
    assert result["status"] == "ADMITTED" and result["sha256"] == drop_sha
    assert owner.admit_input_drop(day, drop_sha, asof=asof) == result
    stored = owner.run_date(day, asof=asof)
    assert [item["kind"] for item in stored["publications"]] == ["preopen"]
    lane = TestClient(create_app(config=cfg)).get("/api/v4/research/preopen-slot", params={"date": day})
    assert lane.status_code == 200 and lane.json()["status"] == "CANNOT_CONFIRM"
    assert lane.json()["sources"]["morning_news"] == [] and lane.json()["sources"]["us_market"] is None
    assert "PREOPEN_US_MARKET_EVIDENCE_UNAVAILABLE" in lane.json()["cannot_confirm"]


def test_hk_close_joins_natural_stage_and_leaves_model_without_pit_unknown(tmp_path):
    day = "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    root = owner.inputs / day
    root.mkdir(parents=True)
    bindings = {}
    for stage_id, clock in list(STAGE_CLOCKS.items())[:7]:
        seen = f"{day}T{clock}:00+08:00"
        role = f"stage/{stage_id}"
        bindings[role] = _write_payload(root, f"{stage_id}.json", {
            "trade_date": day, "role": role, "observed_at": seen, **SAFE,
            "markets": {"HK": {"candidate_rows": [{"symbol": "HK.00021", "name": "收盘样本", "available_at": seen}],
                               "cutoff_at": seen, "status": "READY"}},
        })
    close = _write_payload(root, "close_snapshot.json", {
        "trade_date": day, "status": "READY", "same_date_row_count": 21, "rows": [
            {"trade_date": day, "code": f"HK.{i:05d}", "close": 100 + i, "pre_close": 100, "amount": i}
            for i in range(1, 22)
        ], **SAFE,
    })
    receipt = _write_payload(root, "close_receipt.json", {"trade_date": day, "source_sha256": close["sha256"]})
    model = _write_payload(root, "model.json", {
        "trade_date": day, "target_date": day, "signal_date": "2026-11-27", "market": "HK",
        "status": "STRICT_0_2_READY", "pool_id": "hkconnect_d1_top100", "source_row_count": 100,
        "rows": [{"trade_date": day, "code": f"HK.{i:05d}", "market": "HK", "rank": i} for i in range(1, 101)],
        **SAFE,
    })
    bindings["review/close"] = _write_payload(root, "hk_review.json", {
        "trade_date": day, "role": "review/close", "observed_at": f"{day}T21:15:00+08:00",
        "hk_close_inputs": {"close_snapshot": close, "close_snapshot_receipt": receipt, "model_pool": model}, **SAFE,
    })
    _write_payload(root, "manifest.json", {
        "schema": "v4.native_workflow_inputs.v1", "trade_date": day, "sources": bindings, **SAFE,
    })
    for i, clock in enumerate(list(STAGE_CLOCKS.values())[:7]):
        moment = datetime.fromisoformat(f"{day}T{clock}:00+08:00")
        result = owner.run_date(day, asof=moment, mode="NATURAL", run_id=f"stage-{i}", scheduled_for=moment)
        assert [item["kind"] for item in result["publications"]] == ["stage"]
    assert owner.run_date(day, asof=datetime.fromisoformat(f"{day}T21:16:00+08:00"))["cannot_confirm"] == {}
    client = TestClient(create_app(config=cfg))
    iso = client.get("/api/v4/review", params={"date": day}).json()
    compact = client.get("/api/v4/review", params={"date": "20261130"}).json()
    assert iso == compact
    hk = iso["market_reviews"]["HK"]["model_selection_review"]
    assert hk["stage_union"] == {"evidence_status": "READY", "selected_count": 1, "hit_count": 1}
    assert len(hk["stage_rows"]) == 7 and hk["row_counts"]["close_top20"] == 20
    assert hk["stage_input_evidence"]["STAGE_0935_0940"]["row_count"] == 1
    assert hk["stages"]["STAGE_0935_0940"]["evidence_status"] == "READY"
    assert hk["models"]["0.2_prob_active"]["hit_count"] is None
    assert hk["top20_attribution"][0]["model_0_2_hit"] is None
    assert hk["top20_attribution"][0]["stage_union_hit"] is True


def test_hk_top20_observation_attributes_exact_membership_and_retains_unknowns():
    day = "2026-11-30"
    top = [{"code": f"HK.{i:05d}", "rank": i, "name": f"Stock {i}", "pct_chg_close": 21 - i}
           for i in range(1, 21)]
    report = {"close_top20": top, "stage_union": {"evidence_status": "CANNOT_CONFIRM"}}
    stages = set(tuple(STAGE_CLOCKS)[:-1])
    incomplete_stages = {}
    model_gaps = []

    def read(trade_day, kind, role):
        assert trade_day == day
        if kind == "pool":
            assert role == "d1"
            group = {
                "status": "READY",
                "cannot_confirm": model_gaps,
                "source_binding": {"role": "HK_CONNECT_D1_TOP100_0_2", "source_sha256": "a" * 64,
                                   "receipt_sha256": "b" * 64, "signal_date": "2026-11-27"},
                "rows": [{"symbol": f"{i:05d}.HK", "target_date": day} for i in (1, 2, *range(21, 119))],
            }
            return {"payload": {"pools": {"hk_connect_pool": group}}, "publication_id": "pool",
                    "execution_mode": "NATURAL"}
        if role in stages:
            completeness, gaps = incomplete_stages.get(role, ("READY", []))
            group = {"data_origin": "NATIVE_RAW_RANKED", "cutoff_at": f"{day}T{STAGE_CLOCKS[role]}:00+08:00",
                     "data_completeness": completeness, "gaps": gaps,
                     "rows": [{"symbol": "00001.HK", "rank": 1}, {"symbol": "00003.HK", "rank": 2}]}
            return {"payload": {"markets": {"HK": group}}, "publication_id": role, "input_sha256": "c" * 64,
                    "execution_mode": "BACKFILL", "run_id": role}

    index = SimpleNamespace(native=SimpleNamespace(read=read))
    complete = bind_hk_close_observation(report, index, day)
    rows = complete["top20_attribution"]
    assert len(rows) == 20
    assert rows[0] == {**top[0], "model_0_2_hit": True, "stage_union_hit": True, "classification": "shared"}
    assert [row["classification"] for row in rows[:4]] == ["shared", "model_only", "stage_only", "neither"]
    assert complete["attribution_evidence_status"] == "PARTIAL_RESEARCH_ONLY"
    assert complete["stage_union"] == report["stage_union"]

    first_stage = next(iter(STAGE_CLOCKS))
    for completeness in ("PARTIAL", "READY"):
        incomplete_stages[first_stage] = (completeness, ["OBSERVATION_ONLY"])
        partial = bind_hk_close_observation(report, index, day)
        assert len(partial["observed_stage_union"]["stage_ids"]) == len(stages)
        rows = partial["top20_attribution"]
        assert rows[0]["classification"] == "shared"
        assert rows[1]["model_0_2_hit"] is True
        assert rows[1]["stage_union_hit"] is None and rows[1]["classification"] is None

    stages.remove(first_stage)
    model_gaps.append("MODEL_SOURCE_NOT_COMPLETE")
    rows = bind_hk_close_observation(report, index, day)["top20_attribution"]
    assert rows[0]["model_0_2_hit"] is None and rows[0]["stage_union_hit"] is True
    assert rows[1]["stage_union_hit"] is None and rows[1]["classification"] is None


def test_manager_oversold_raw_production_and_historical_reopen(tmp_path):
    day = "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    bindings = seed_workflows(tmp_path, day, materialize=False)
    root = owner.inputs / day
    prev = date(2026, 11, 27)
    history = sorted((prev - timedelta(days=delta)).strftime("%Y%m%d") for delta in range(1, 61))
    units = {"price_unit": "HKD", "volume_unit": "SHARES", "adjustment": "RAW"}
    seen = f"{day}T09:39:00+08:00"
    record = {"market": "HK_CONNECT", "symbol": "HK.07688", "target_date": "20261130",
              "name": "拓璞数控", "source_sha256": "a" * 64, "owner": "isolated-fixture", "available_at": seen,
              "membership": {"verification": "VERIFIED", "sha256": "b" * 64, "owner": "isolated-fixture",
                             "effective_from": "20261101", "effective_through": "20261130",
                             "available_at": seen, "eligible": True},
              "calendar": {"verification": "VERIFIED", "sha256": "c" * 64, "target_date": "20261130",
                           "previous_session": "20261127", "expected_high_sessions60": history,
                           "expected_volume_sessions5": history[-5:]},
              "previous_bar": {**units, "session": "20261127", "available_at": seen, "close": 60, "volume": 150},
              "high_history60": [{**units, "session": key, "high": 100} for key in history],
              "volume_history5": [{**units, "session": key, "volume": 100} for key in history[-5:]], **units}
    bindings["manager/0940"] = _write_payload(root, "manager-raw.json", {
        "trade_date": day, "role": "manager/0940", "observed_at": f"{day}T09:40:01+08:00", **SAFE,
        "us_mapping_inputs": {"context": {"market": "A_SHARE"}, "batch": {"records": []}},
        "oversold_inputs": {
            "context": {"target_date": "20261130", "market": "HK_CONNECT", "phase": "INTRADAY",
                        "trigger": "SCHEDULED", "cutoff": seen, "source_sessions": {}, "scope_refs": {},
                        "rules_version": PRICE40_RULES_VERSION},
            "batch": {"records": [record], "coverage": {"scope_count": 1, "observed_count": 1}},
        },
    })
    _write_payload(root, "manifest.json", {
        "schema": "v4.native_workflow_inputs.v1", "trade_date": day, "sources": bindings, **SAFE,
    })
    result = owner.run_date(day, asof=datetime.fromisoformat(f"{day}T09:41:00+08:00"))
    assert result["cannot_confirm"] == {}
    client = TestClient(create_app(config=cfg))
    data = client.get(f"/api/v4/manager-workbench/days/{day}").json()
    assert data["status"] == "PARTIAL"
    assert data["lanes"]["oversold"]["count"] == 1
    assert data["lanes"]["oversold"]["rows"][0]["metrics"]["volume_ratio"] == "1.5"
    assert data["lanes"]["oversold"]["rows"][0]["recommendation_status"] == "WATCH_ONLY"
    assert data["lanes"]["us_mapping"]["cannot_confirm"] == ["MWB_MARKET"]
    assert data["lanes"]["us_mapping"]["count"] is None
    assert data["lanes"]["hk_core"]["publication_id"] == data["stage_publication_id"]
    assert data["lanes"]["announcement"]["count"] is None
    reopened = client.get("/api/v4/manager-workbench/days/20261130", params={"run_id": data["run_id"]}).json()
    assert reopened == data


@pytest.mark.parametrize(("scope_count", "expected_status", "expected_count"), [
    (100, "PARTIAL", None),
    (0, "READY_EMPTY", 0),
])
def test_manager_oversold_empty_requires_complete_authority_coverage(
    tmp_path, scope_count, expected_status, expected_count,
):
    day = "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    root = owner.inputs / day
    root.mkdir(parents=True)
    seen = f"{day}T09:25:00+08:00"
    role = "manager/0925"
    binding = _write_payload(root, "manager-coverage.json", {
        "trade_date": day, "role": role, "observed_at": seen, **SAFE,
        "oversold_inputs": {
            "context": {"target_date": "20261130", "market": "HK_CONNECT", "phase": "PREOPEN",
                        "trigger": "SCHEDULED", "cutoff": seen, "source_sessions": {}, "scope_refs": {},
                        "rules_version": PRICE40_RULES_VERSION},
            "batch": {"records": [], "coverage": {"scope_count": scope_count, "observed_count": 0}},
        },
    })
    _write_payload(root, "manifest.json", {
        "schema": "v4.native_workflow_inputs.v1", "trade_date": day, "sources": {role: binding}, **SAFE,
    })
    assert owner.run_date(day, asof=datetime.fromisoformat(seen))["cannot_confirm"] == {}
    response = TestClient(create_app(config=cfg)).get(f"/api/v4/manager-workbench/days/{day}")
    assert response.status_code == 200
    lane = response.json()["lanes"]["oversold"]
    assert lane["status"] == expected_status and lane["count"] == expected_count
    assert lane["rows"] == [] and lane["coverage"]["observed_count"] == 0
    assert ("OVERSOLD_AUTHORITY_COVERAGE_PARTIAL" in lane["cannot_confirm"]) == (scope_count > 0)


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


def test_native_pool_cursor_contract_on_empty_partial_and_final_pages(tmp_path):
    day = "2026-11-30"
    assert seed_workflows(tmp_path, day)["status"] == "READY"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    client = TestClient(create_app(config=cfg))
    for date, offset, next_offset, visible in (
        (day, 0, 2, 2), (day, 2, None, 2), (day, 4, None, 0), ("2026-12-01", 0, None, 0)
    ):
        response = client.get("/api/v4/preselection-pools", params={"date": date, "offset": offset, "limit": 2})
        assert response.status_code == 200
        payload = response.json()
        cursor = payload["pagination"]
        assert cursor["next_offset"] == next_offset and cursor["returned_rows"] == visible
        for page in [cursor, *cursor["arrays"].values(), *cursor["pools"].values()]:
            follows = page["offset"] + page["returned_rows"] < page["total_rows"]
            assert page["has_more"] == follows
            assert page["next_offset"] == (offset + 2 if follows else None)
            assert page["complete"] is not follows


def test_route_a_query_selectors_are_declared_and_fail_closed(tmp_path):
    day = "2026-11-30"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    client = TestClient(create_app(config=cfg))
    base = "/api/v4/research/workbench/days/{source_date}"
    paths = client.get("/openapi.json").json()["paths"]
    selectors = {
        f"{base}/charts": {"revision"}, f"{base}/context": {"revision"},
        f"{base}/observations": {"revision", "observation_date"}, f"{base}/projections": {"revision"},
        f"{base}/single-research/{{symbol}}/assets/{{kind}}": {"panel_revision", "revision", "sha256"},
        f"{base}/skill-r2/assets/{{symbol}}/{{kind}}": {"revision", "sha256"},
        f"{base}/v192-assets/{{symbol}}": {"model_sha256", "revision"},
        f"{base}/v192-assets/{{symbol}}/{{kind}}": {"model_sha256", "revision", "sha256"},
        "/api/v4/research/zero-to-history-high-position": {"asof", "ts_code"},
    }
    for path, names in selectors.items():
        parameters = {(p["in"], p["name"]) for p in paths[path]["get"]["parameters"]}
        assert all(("query", name) in parameters for name in names)
    old = client.get(f"/api/v4/research/workbench/days/{day}/charts", params={"revision": "missing"})
    assert old.status_code == 404 and old.json()["detail"]["status"] == "CANNOT_CONFIRM"
    for path in (
        f"/api/v4/research/workbench/days/{day}/single-research/920298.BJ/assets/chart",
        f"/api/v4/research/workbench/days/{day}/skill-r2/assets/920298.BJ/chart",
        f"/api/v4/research/workbench/days/{day}/v192-assets/920298.BJ/chart",
    ):
        result = client.get(path, params={"revision": "missing", "sha256": "0" * 64}).json()
        assert result["status"] == "CANNOT_CONFIRM" and result["sha256"] is None
    unknown = client.get("/api/v4/research/zero-to-history-high-position",
                         params={"asof": day, "ts_code": "920298.BJ"}).json()
    assert unknown["status"] == "CANNOT_CONFIRM" and unknown["symbol"] == "920298.BJ" and not unknown["rows"]


def test_manager_mature_ui_reads_native_versions_without_relabeling(tmp_path):
    day = "2026-11-30"
    assert seed_workflows(tmp_path, day)["status"] == "READY"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    client = TestClient(create_app(config=cfg))
    path = f"/api/v4/manager-workbench/days/{day}/recommendations/US_MAPPING"
    ready = client.get(path).json()
    assert ready["schema_version"] == "v4.manager_workbench.v1"
    snapshot = ready["data"]["snapshot"]
    assert snapshot["context"]["target_date"] == "20261130" and not ready["production_allowed"]
    assert any(lane["lane"] == "OVERSOLD" and lane["state"] == "INPUT_MISSING" for lane in snapshot["lanes"])
    assert ready["data"]["stocks"][0]["symbol"] == "HK.07688"
    original = client.get(path, params={"run_id": snapshot["run_id"]}).json()
    assert original["data"]["snapshot"]["run_id"] == snapshot["run_id"]
    unavailable = client.get(path, params={"run_id": "missing"}).json()
    assert unavailable["state"] == "CANNOT_CONFIRM" and unavailable["data"]["snapshot"] is None


def _replace_fixture_source(cfg, day, role, update):
    folder = cfg.data_dir / "native_inputs" / day
    manifest = folder / "manifest.json"
    bindings = json.loads(manifest.read_bytes())
    binding = bindings["sources"][role]
    source = folder / binding["path"]
    payload = json.loads(source.read_bytes())
    update(payload)
    raw = json.dumps(payload, ensure_ascii=False).encode()
    source.write_bytes(raw)
    binding["sha256"] = sha256(raw).hexdigest()
    manifest.write_text(json.dumps(bindings), encoding="utf-8")


def test_stage_name_uses_verified_same_day_f10_when_stage_name_is_missing(tmp_path):
    day = "2026-11-30"
    seed_workflows(tmp_path, day, materialize=False)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    _replace_fixture_source(cfg, day, "stocks/exact", lambda payload: payload["rows"].append(
        {"market": "A", "symbol": "920298.BJ", "name": None,
         "f10": {"name": "北交所样本", "source_date": day}},
    ))
    owner = WorkflowOwner(cfg)
    assert owner.run_date(day, asof=datetime.fromisoformat(f"{day}T21:16:00+08:00"))["status"] == "READY"

    client = TestClient(create_app(config=cfg))
    stage = client.get("/api/v4/workbench/stage", params={"date": day, "stage": "STAGE_0935_0940"}).json()
    row = next(row for row in stage["unified_rows"] if row["symbol"] == "920298.BJ")
    assert row["name"] == "北交所样本" and row["recommendation_status"] == "CANNOT_CONFIRM"


def test_native_pool_keeps_valid_a_rows_when_a_sibling_has_hk_symbol(tmp_path):
    day = "2026-11-30"
    seed_workflows(tmp_path, day, materialize=False)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    lane = "a_share_research_recommendation_pool"
    _replace_fixture_source(cfg, day, "pool/d1", lambda payload: payload["pools"][lane].append(
        {"trade_date": day, "market": "A", "symbol": "HK.07688", "name": "港股样本"},
    ))
    result = WorkflowOwner(cfg).run_date(day, asof=datetime.fromisoformat(f"{day}T21:16:00+08:00"))
    assert any(r["kind"] == "pool" and r["slot"] == "d1" for r in result["publications"])
    client = TestClient(create_app(config=cfg))
    pool = client.get("/api/v4/preselection-pools", params={"date": "20261130"}).json()
    assert pool["data_status"] == "PARTIAL_WITH_ROWS" and lane not in {p["pool_id"] for p in pool["pools"]}
    assert {row["canonical_symbol"] for row in pool["a_all_pool_rows"]} == {"301391.SZ"}
    assert pool["a_all_pool_rows"][0]["source_launch"]["publication_id"]
    assert pool["rejected_pools"][lane] == "INVALID_A_SYMBOL"
    assert f"{lane}:INVALID_A_SYMBOL" in pool["cannot_confirm"]


def test_mature_manager_queries_preserve_plan_and_row_bindings(tmp_path):
    from v4_core.storage.db import V4Store

    day, compact = "2026-11-30", "20261130"
    seed_workflows(tmp_path, day, materialize=False)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    row_id = "saved-us-row"
    _replace_fixture_source(cfg, day, "manager/0940", lambda payload: payload["lanes"]["us_mapping"]["rows"][0].update(
        row_id=row_id,
    ))
    assert WorkflowOwner(cfg).run_date(day, asof=datetime.fromisoformat(f"{day}T21:16:00+08:00"))["status"] == "READY"
    client = TestClient(create_app(config=cfg))
    base = "/api/v4/manager-workbench"

    def mature_read(path, **query):
        response = client.get(f"{base}{path}", params=query)
        assert response.status_code == 200
        envelope = response.json()
        assert envelope["schema_version"] == "v4.manager_workbench.v1"
        assert isinstance(envelope["state"], str) and "data" in envelope
        assert envelope["RESEARCH_ONLY"] is True
        assert all(envelope[key] is False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))
        return envelope

    plan = mature_read(f"/days/{compact}/recommendations/US_MAPPING")["data"]
    run_id = plan["snapshot"]["run_id"]
    shown = plan["stocks"][0]
    assert shown["symbol"] == "HK.07688" and shown["row_id"] == row_id
    detail = mature_read("/stocks/HK.07688", date=compact, run_id=run_id, lane="US_MAPPING", row_id=row_id)
    assert detail["state"] == "READY" and detail["data"]["plan_run_id"] == run_id
    assert detail["data"]["stock"]["symbol"] == shown["symbol"] and detail["data"]["stock"]["row_id"] == row_id
    assert detail["data"]["recommendation_lane"] == "US_MAPPING"
    wrong = mature_read("/stocks/HK.07688", date=compact, run_id=run_id, lane="US_MAPPING", row_id="wrong")
    assert wrong["state"] == "CANNOT_CONFIRM" and wrong["data"] is None

    history = mature_read("/history", date=compact)
    assert history["data"]["date"] == compact and run_id in {row["run_id"] for row in history["data"]["versions"]}

    review = mature_read(f"/reviews/{compact}", plan_run_id=run_id)
    assert review["state"] == "CANNOT_CONFIRM" and review["data"]["top20_rows"] is None
    assert review["data"]["target_date"] == compact and review["data"]["plan_run_id"] == run_id

    store = V4Store(cfg.db_path)
    store.save_review_record(day, "GENERATED", {"target_date": day, "plan_run_id": "other", "top20_rows": []},
                             plan_run_id=run_id)
    assert mature_read(f"/reviews/{compact}", plan_run_id=run_id)["state"] == "CANNOT_CONFIRM"
    store.save_review_record(day, "GENERATED", {"target_date": day, "plan_run_id": run_id, "top20_rows": []},
                             plan_run_id=run_id)
    uncommitted = mature_read(f"/reviews/{compact}", plan_run_id=run_id)
    assert uncommitted["state"] == "CANNOT_CONFIRM" and uncommitted["data"]["top20_rows"] is None
    native = client.app.state.publication_index.native
    native.publish(day, "review", "close", {"target_date": day, "plan_run_id": run_id, "top20_rows": [],
                   "status": "GENERATED", **SAFE}, input_sha256="c" * 64,
                   observed_at=f"{day}T21:17:00+08:00", mode="BACKFILL", run_id="review-test")
    ready = mature_read(f"/reviews/{compact}", plan_run_id=run_id)
    assert ready["state"] == "GENERATED" and ready["data"]["top20_rows"] == []
    assert ready["data"]["target_date"] == compact and ready["data"]["plan_run_id"] == run_id
    assert mature_read(f"/reviews/{compact}", plan_run_id="other")["data"] is None
    native.publish(day, "review", "close", {"target_date": day, "plan_run_id": run_id, "top20_rows": [None],
                   "status": "GENERATED", **SAFE}, input_sha256="d" * 64,
                   observed_at=f"{day}T21:18:00+08:00", mode="BACKFILL", run_id="review-malformed")
    invalid = mature_read(f"/reviews/{compact}", plan_run_id=run_id)
    assert invalid["state"] == "CANNOT_CONFIRM" and invalid["data"]["top20_rows"] is None
    assert invalid["data"]["gaps"] == [{"code": "MANAGER_BOUND_REVIEW_CONTRACT_INVALID"}]


def test_stock_f10_and_scores_enforce_native_publication_revision(tmp_path):
    day = "2026-11-30"
    assert seed_workflows(tmp_path, day)["status"] == "READY"
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    client = TestClient(create_app(config=cfg))
    base = f"/api/v4/research/workbench/days/{day}"
    for path, payload_key in (("/f10/301391.SZ", "f10"), ("/single-research/301391.SZ", "row")):
        current = client.get(base + path).json()
        assert current["revision"] == current["publication_id"] and current[payload_key]
        assert client.get(base + path, params={"revision": current["publication_id"]}).json() == current
        mismatch = client.get(base + path, params={"revision": "0" * 64})
        assert mismatch.status_code == 404 and mismatch.json()["detail"]["status"] == "CANNOT_CONFIRM"
        assert payload_key not in mismatch.json()["detail"]
    missing = client.get(base + "/single-research/920298.BJ").json()
    assert missing["status"] == "CANNOT_CONFIRM" and missing["row"] is None
