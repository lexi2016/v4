"""ACT032E exact-date provenance, close and official disclosure regressions."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from test_v4_native_capture import DAY, FakeFutu, Frame, NOW, cfg, member
from v4_core.api.app import create_app
from v4_core.contracts.workflows import SAFE
from v4_core.runner.hkex_capture import ROLE, capture_hkex, validate_hkex_documents
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, collect_native_inputs, replay_native_inputs
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner


def _staged(cfg, values):
    folder = cfg.data_dir / "native_inputs" / DAY / "staged"
    folder.mkdir(parents=True, exist_ok=True)
    sources = {}
    for role, value in values.items():
        raw = json_bytes(value)
        digest = sha256(raw).hexdigest()
        path = folder / f"{digest}.json"
        path.write_bytes(raw)
        sources[role] = {"path": path.name, "sha256": digest}
    index = json_bytes({"schema": STAGING_SCHEMA, "trade_date": DAY, "capture_owner": "upstream-test",
                        "capture_mode": REAL_CAPTURE, "sources": sources, **SAFE})
    digest = sha256(index).hexdigest()
    (folder / f"{digest}.json").write_bytes(index)
    return digest


def _capture(cfg, role, source):
    return collect_native_inputs(cfg, DAY, staged_pin=_staged(cfg, {role: source}), admit=True, clock=lambda: NOW)


def test_exact_date_replay_uses_new_execution_clock_for_historic_admission(cfg):
    tomorrow = NOW + timedelta(days=1)
    acquired = collect_native_inputs(cfg, DAY, staged_pin=_staged(cfg, {"stocks/exact": member()}),
                                     admit=True, clock=lambda: tomorrow)
    assert acquired["admission"]["exported_at"] == tomorrow.isoformat()
    replay = replay_native_inputs(cfg, DAY, executed_at=tomorrow, roles=frozenset({"stocks/exact", "pool/d1"}))
    assert replay["execution_mode"] == "BACKFILL" and replay["executed_at"] == tomorrow.isoformat()
    assert replay["evidence_asof"] == f"{DAY}T23:59:59.999999+08:00"
    assert replay["missing_roles"] == ["pool/d1"]
    assert replay["role_states"]["stocks/exact"]["status"] == "PARTIAL"
    stock = WorkflowOwner(cfg).publications.read(DAY, "stocks", "exact")
    assert stock["executed_at"] == tomorrow.isoformat() and stock["execution_mode"] == "BACKFILL"
    assert stock["payload"]["rows"][0]["quote_retrieved_at"] == member()["observed_at"]


def _official_source():
    row = {"DATE_TIME": "30/11/2026 20:10", "STOCK_CODE": "07688<br/>00700",
           "STOCK_NAME": "甲公司<br/>乙公司", "FILE_TYPE": "PDF", "TITLE": "正式公告",
           "NEWS_ID": "1241", "FILE_LINK": "/listedco/listconews/sehk/2026/1130/2026113001601_c.pdf"}
    later = {**row, "DATE_TIME": "30/11/2026 21:16", "NEWS_ID": "1242"}
    unsafe = {**row, "NEWS_ID": "1243", "FILE_LINK": "http://127.0.0.1:8873/invalid.pdf"}
    rows = [row, later, unsafe]
    return json_bytes({"result": json.dumps(rows), "hasNextRow": False, "recordCnt": 3, "loadedRecord": 3})


def test_hkex_source_dates_redirect_scope_and_cross_stock_binding(cfg):
    downloads = []
    pdf = b"%PDF- official test bytes"

    def fetch(url, maximum):
        if "titleSearchServlet" in url:
            return _official_source()
        downloads.append(url)
        return pdf

    raw, summary = capture_hkex(DAY, issuers=("07688",), max_documents=4, clock=lambda: NOW, fetch=fetch,
                                extract=lambda data: "交易所公告全文，含发行人证据。")
    assert len(downloads) == 1 and downloads[0].startswith("https://www.hkexnews.hk/")
    assert summary["cannot_confirm"] == {"HKEX_DIRECTORY_ROW_UNVERIFIED": 1}
    source = json.loads(raw)
    _capture(cfg, ROLE, source)
    replay = replay_native_inputs(cfg, DAY, executed_at=NOW, roles=frozenset({ROLE}))
    assert replay["role_states"][ROLE]["status"] == "PARTIAL"
    client = TestClient(create_app(config=cfg))
    stock = client.get("/api/v4/workflows/stock/07688.HK", params={"date": DAY}).json()
    listed = stock["official_announcements"]
    assert listed["count"] == 1 and "body_text" not in listed["items"][0]
    assert listed["items"][0]["document_sha256"] == sha256(pdf).hexdigest()
    assert listed["items"][0]["stock_symbols"] == ["00700.HK", "07688.HK"]
    endpoint = "/api/v4/workflows/announcements/1241"
    pin = {"date": DAY, "product_sha256": listed["product_sha256"], "publication_id": stock["publication_id"]}
    body = client.get(endpoint, params={**pin, "symbol": "07688.HK"}).json()
    assert body["status"] == "READY" and body["body"] == source["documents"][0]["body_text"]
    assert client.get(endpoint, params={**pin, "symbol": "00005.HK"}).json()["status"] == "CANNOT_CONFIRM"
    assert client.get(endpoint, params={**pin, "product_sha256": "0" * 64}).json()["status"] == "CANNOT_CONFIRM"
    workbench = client.get("/api/v4/manager-workbench/announcement-flash", params={"target_date": DAY}).json()
    disclosure = workbench["data"]
    assert disclosure["state"] == "PARTIAL" and disclosure["stocks"] == []
    assert disclosure["counts"]["model_succeeded"] is None
    article = disclosure["daily_delivery"]["articles"][0]
    assert article["article_id"] == "1241" and article["state"] == "NOT_ASSESSED"
    assert article["published_at"] == source["documents"][0]["published_at"]
    assert article["source_sha256"] == sha256(pdf).hexdigest()
    source["documents"][0]["body_text"] += " unbound bytes"
    with pytest.raises(ValueError, match="HKEX_BODY_ROW_BINDING_INVALID"):
        validate_hkex_documents(DAY, source)


@pytest.mark.parametrize("quota", [0, 1])
def test_futu_close_history_is_exact_date_unadjusted_quoted_scope_only(cfg, monkeypatch, quota):
    monkeypatch.setitem(sys.modules, "futu", SimpleNamespace(
        AuType=SimpleNamespace(NONE="NONE"), KLType=SimpleNamespace(K_DAY="K_DAY"),
        KL_FIELD=SimpleNamespace(DATE_TIME=1, CLOSE=2, LAST_CLOSE=3, TRADE_VAL=4),
    ))

    class DailyClose(FakeFutu):
        called = []

        def get_history_kl_quota(self, get_detail):
            assert not get_detail
            return 0, (10, quota, [])

        def request_history_kline(self, ticker, **args):
            self.called.append(ticker)
            assert args == {"start": DAY, "end": DAY, "ktype": "K_DAY", "autype": "NONE",
                            "fields": [1, 2, 3, 4], "max_count": 1}
            return 0, Frame([{"code": ticker, "time_key": f"{DAY} 00:00:00", "close": 500,
                              "last_close": 20, "turnover": 700}]), None

    provider = DailyClose("stale")
    result = collect_native_inputs(cfg, DAY, futu=True, futu_history=True, admit=True, materialize=True,
                                   clock=lambda: NOW, open_quote=lambda: provider)
    assert provider.called == ([provider.codes[0]] if quota else [])
    evidence = result["sources"]["review/close"]
    assert evidence["daily_close_attested_count"] == quota
    assert evidence["source_timestamp"] == f"{DAY}T16:01:00+08:00"
    record = WorkflowOwner(cfg).publications.read(DAY, "review", "close")
    close = record["payload"]["market_reviews"]["HK"]["model_selection_review"]
    assert close["close_quote_evidence"]["ranking_evidence_scope"] == "POST_CLOSE_FUTU_SNAPSHOT"
    assert close["close_quote_evidence"]["daily_close_attested_count"] == quota
    if quota:
        assert evidence["coverage_status"] == "READY"
        assert close["close_top20"][0]["daily_close_attestation"]["autype"] == "NONE"
        assert close["close_top20"][0]["code"] == provider.codes[0]
        assert close["close_top20"][0]["update_time"] is None
    else:
        assert close["close_top20"] is None


def test_hk_close_readback_uses_its_own_time_in_combined_a_and_hk_capture(cfg):
    acquired = collect_native_inputs(cfg, DAY, futu=True, admit=True,
                                     clock=lambda: NOW, open_quote=FakeFutu)
    owner = WorkflowOwner(cfg)
    role = "review/close"
    body, _ = owner._source(DAY, role, owner._manifest(DAY)[role], NOW)
    hk = body["hk_close_observation"]
    hk["quote_source_timestamp"] = body["source_timestamp"]
    hk["quote_observed_at"] = body["observed_at"]
    body["source_timestamp"] = f"{DAY}T16:10:24+08:00"
    body["observed_at"] = (NOW + timedelta(minutes=1)).isoformat()
    projection = owner._direct_evidence(DAY, "review", "close", body)
    readback = projection["market_reviews"]["HK"]["model_selection_review"]["close_quote_evidence"]
    assert readback["source_timestamp"] == f"{DAY}T16:01:00+08:00"
    assert readback["observed_at"] == NOW.isoformat()


def _source(role, when, payload):
    return {"trade_date": DAY, "role": role, "source_timestamp": when,
            "capture_mode": REAL_CAPTURE, "observed_at": NOW.isoformat(), **payload, **SAFE}


def _research_row(when):
    return {"source_type": "zsxq", "source_name": "知识星球", "title": "卡莱特 301391.SZ 审核",
            "raw_text": "卡莱特 301391.SZ 产品订单可核对，关注经营数据。", "url": "https://example.com/evidence",
            "published_at": "2026-11-29T18:00:00+08:00", "crawl_time": when}


def test_opening_research_pool_uses_verified_original_cutoff_despite_late_execution(cfg):
    role, pool_role = "research/0830", "pool/d1"
    prior = "2026-11-29T18:00:20+08:00"
    research = _source(role, prior, {"status": "PARTIAL_WITH_ROWS", "source_rows": [_research_row(prior)],
                                     "stock_master": {"301391.SZ": {"name": "卡莱特"}}})
    binding = {"market": "A", "prior_session": "2026-11-27", "target_date": DAY, "sessions": [
        {"trade_date": "2026-11-27", "is_session": True}, {"trade_date": "2026-11-28", "is_session": False},
        {"trade_date": "2026-11-29", "is_session": False}, {"trade_date": DAY, "is_session": True},
    ]}
    pool = _source(pool_role, f"{DAY}T09:00:00+08:00", {"a_session_binding": binding})
    pin = _staged(cfg, {pool_role: pool, role: research})
    out = collect_native_inputs(cfg, DAY, staged_pin=pin, admit=True, materialize=True, clock=lambda: NOW)
    assert out["role_states"][pool_role]["status"] == "PARTIAL"
    published = WorkflowOwner(cfg).publications.read(DAY, "pool", "d1")
    lane = published["payload"]["pools"]["a_share_research_recommendation_pool"]
    assert [row["symbol"] for row in lane["rows"]] == ["301391.SZ"]
    assert lane["source_publication_ids"] and published["execution_mode"] == "BACKFILL"
    response = TestClient(create_app(config=cfg)).get("/api/v4/preselection-pools", params={"date": DAY}).json()
    assert response["status"] == response["data_status"] == "PARTIAL_WITH_ROWS"
    assert len(response["cannot_confirm"]) == 7 and response["rejected_pools"] == {}
    assert [row["canonical_symbol"] for row in response["a_all_pool_rows"]] == ["301391.SZ"]


def test_hourly_replay_cannot_leak_row_observed_after_claimed_source_time(cfg):
    role = "research/0830"
    source = _source(role, f"{DAY}T08:24:00+08:00", {"status": "PARTIAL_WITH_ROWS",
                     "source_rows": [_research_row(f"{DAY}T08:30:01+08:00")], "stock_master": {}})
    _capture(cfg, role, source)
    out = replay_native_inputs(cfg, DAY, executed_at=NOW, roles=frozenset({role}))
    assert out["role_states"][role] == {"status": "CANNOT_CONFIRM", "reason": "NATIVE_HOURLY_RAW_AFTER_CUTOFF"}


def test_derived_review_and_manager_use_exact_native_stage_before_their_cutoff(cfg):
    slots = {"STAGE_0925": ("09:25", "00001.HK"), "STAGE_0935_0940": ("09:40", "00002.HK")}
    sources = {}
    for stage, (when, code) in slots.items():
        role = f"stage/{stage}"
        instant = f"{DAY}T{when}:00+08:00"
        sources[role] = _source(role, instant, {"markets": {"HK": {
            "cutoff_at": instant, "status": "PARTIAL", "gaps": ["ONLY_SAMPLE"],
            "candidate_rows": [{"symbol": code, "market": "HK", "available_at": instant,
                                "last_price": 10.1, "pct_chg": 2.7}]}}})
    pin = _staged(cfg, sources)
    replay = collect_native_inputs(cfg, DAY, staged_pin=pin, admit=True, materialize=True, clock=lambda: NOW)
    assert replay["role_states"]["review/0935"]["status"] == "PARTIAL"
    assert replay["role_states"]["review/0935"]["source_binding"]["slot"] == "STAGE_0925"
    assert replay["role_states"]["manager/0940"]["source_binding"]["slot"] == "STAGE_0935_0940"
    owner = WorkflowOwner(cfg)
    manager = owner.publications.read(DAY, "manager", "0940")
    assert manager["payload"]["lanes"]["us_mapping"]["status"] == "CANNOT_CONFIRM"
    review = owner.publications.read(DAY, "review", "0935")
    assert review["payload"]["market_evidence"]["HK"]["rows"][0]["symbol"] == "00001.HK"
    assert review["payload"]["cannot_confirm"] == ["INTRADAY_OUTCOME_EVIDENCE_UNAVAILABLE"]
    assert review["execution_mode"] == "BACKFILL"
