"""ACT032E exact-date provenance, close and official disclosure regressions."""
from datetime import datetime, timedelta
from hashlib import sha256
import json

from fastapi.testclient import TestClient
import pytest

from test_v4_native_capture import DAY, NOW, cfg, futu_close_member, member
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


@pytest.mark.parametrize("attested", [False, True])
def test_existing_hk_close_history_attestation_replays_offline(cfg, attested):
    source = futu_close_member("stale", attested=attested)
    role = "review/close"
    _capture(cfg, role, source)
    result = replay_native_inputs(cfg, DAY, executed_at=NOW, roles=frozenset({role}))
    assert result["sources"][role]["source_timestamp"] == f"{DAY}T16:01:00+08:00"
    record = WorkflowOwner(cfg).publications.read(DAY, "review", "close")
    close = record["payload"]["market_reviews"]["HK"]["model_selection_review"]
    assert close["close_quote_evidence"]["ranking_evidence_scope"] == "POST_CLOSE_FUTU_SNAPSHOT"
    assert close["close_quote_evidence"]["daily_close_attested_count"] == int(attested)
    if attested:
        assert close["close_quote_evidence"]["coverage_status"] == "READY"
        first = close["close_top20"][0]
        assert first["daily_close_attestation"]["autype"] == "NONE"
        assert first["code"] == "HK.00001" and first["update_time"] is None
    else:
        assert close["close_top20"] is None


def test_hk_close_readback_uses_its_own_time_in_combined_a_and_hk_capture(cfg):
    _capture(cfg, "review/close", futu_close_member())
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


def test_ff301_screen_joins_both_same_day_exchange_publications(cfg):
    pdf = b"%PDF- official fixture"
    raw, _ = capture_hkex(DAY, issuers=("07688",), max_documents=4, clock=lambda: NOW,
        fetch=lambda url, maximum: _official_source() if "titleSearchServlet" in url else pdf,
        extract=lambda data: "FF301 股份發行人的證券變動月報表")
    source = json.loads(raw)
    source["documents"][0]["title"] = "截至2026年11月的證券變動月報表"
    _capture(cfg, "announcements/exact", source)
    role = "announcements/connect-membership"
    stamp = NOW.isoformat()
    szse = "https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=SGT_GGTBDQD&TABKEY=tab1&PAGENO=1"
    sse = ("https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L&isPagination=true"
           "&pageHelp.pageSize=100&pageHelp.pageNo=1&pageHelp.beginPage=1&pageHelp.cacheSize=1&pageHelp.endPage=1&keyword=")
    authorities = {
        name: {"effective_date": DAY, "record_count": 1, "members": [code],
               "source_pages": [{"url": url, "rows": 1, "sha256": "1" * 64}]}
        for name, code, url in (("SZSE", "00700.HK", szse), ("SSE", "00005.HK", sse))
    }
    common = {"trade_date": DAY, "role": role, "schema": "v4.hk_connect_membership_snapshot.v1",
              "capture_mode": REAL_CAPTURE, "observed_at": stamp, "source_timestamp": stamp, **SAFE}
    with pytest.raises(ValueError, match="HK_CONNECT_MEMBERSHIP_COMPLETE_LIST_UNBOUND"):
        _capture(cfg, role, {**common, "providers": {"SZSE": {**authorities["SZSE"], "record_count": 2}}})
    _capture(cfg, role, {**common, "providers": authorities})
    for lane in ("announcements/exact", role):
        out = replay_native_inputs(cfg, DAY, executed_at=NOW, roles=frozenset({lane}))
        assert out["role_states"][lane]["status"] in {"READY", "PARTIAL"}

    client = TestClient(create_app(cfg))
    data = client.get("/api/v4/manager-workbench/announcement-flash", params={"target_date": DAY}).json()["data"]
    item = data["daily_delivery"]["articles"][0]
    assert item["state"] == "NOT_SELECTED" and item["disposition"] == "RULE_ARCHIVED"
    assert item["membership_by_symbol"] == {"00700.HK": "IN", "07688.HK": "OUT"}
    assert data["membership"]["status"] == "VERIFIED" and data["membership"]["member_count"] == 2
    assert data["classification_counts"] == {"SELECTED": 0, "CONDITIONAL_WATCH": 0, "NOT_SELECTED": 1, "NOT_ASSESSED": 0}
    assert data["counts"]["model_succeeded"] is None


def test_disclosure_screen_accepts_the_prepared_prior_session_and_preserves_bodies():
    from v4_core.read_models.manager_evidence import screen_disclosures

    day, prior = "2026-12-07", "2026-12-04"
    observed = f"{prior}T21:04:06+08:00"
    symbol = "07688.HK"
    document = {"event_id": "official", "title": "盈利预告", "body_text": "正文核验材料",
                "stock_symbols": [symbol], "published_at": f"{day}T12:00:00+08:00",
                "document_sha256": "a" * 64, "body_sha256": "b" * 64,
                "source_url": "https://www.hkexnews.hk/test.pdf"}
    disclosure = {"trade_date": day, "observed_at": f"{day}T18:00:00+08:00", "payload": {"documents": [document]}}
    calendar_pin = "c" * 64
    binding = {"role": "HK_CONNECT_D1_TOP100_0_2", "signal_date": prior, "calendar_sha256": calendar_pin}
    pool = {"status": "READY", "cannot_confirm": [], "source_binding": binding,
            "rows": [{"target_date": "20261207", "symbol": symbol}]}
    payload = {"target_date": day, "prepared_evidence_asof": observed,
               "calendar_sha256": calendar_pin, "pools": {"hk_connect_pool": pool}}
    publication = {"trade_date": day, "execution_mode": "PREPARED_D1", "observed_at": observed,
                   "publication_id": "d" * 64, "payload": payload}
    output = screen_disclosures(disclosure, publication)
    item, = output["articles"]
    assert item["article_id"] == document["event_id"] and item["body_sha256"] == document["body_sha256"]
    assert item["state"] == "NOT_ASSESSED" and item["membership_by_symbol"] == {symbol: "IN"}
    assert output["membership_evidence"]["status"] == "CANNOT_CONFIRM"

    for bad in ({**publication, "observed_at": prior}, {**publication, "execution_mode": "BACKFILL"},
                {**publication, "payload": dict(payload, target_date="2026-12-08")},
                {**publication, "payload": dict(payload, calendar_sha256="e" * 64)},
                {**publication, "payload": dict(payload, prepared_evidence_asof=f"{day}T22:00:00+08:00")}):
        item, = screen_disclosures(disclosure, bad)["articles"]
        assert item["body_sha256"] == document["body_sha256"]
        assert item["membership_by_symbol"] == {symbol: "UNKNOWN"}


def test_bound_manager_review_preserves_saved_decisions_and_partial_coverage():
    from v4_core.read_models.manager_evidence import manager_close_review

    cutoff = f"{DAY}T09:40:00+08:00"
    rows = [{"rank": n, "code": f"HK.{n:05d}", "trade_date": DAY, "pct_chg_close": 20 - n}
            for n in range(1, 21)]
    plan = {"run_id": "fixture", "date": DAY.replace("-", ""), "phase": "INTRADAY", "cutoff_at": cutoff,
            "execution_mode": "BACKFILL", "plan_input_sha256": "a" * 64, "lanes": {
                "announcement": {"status": "READY", "rows": [{"symbol": "00001.HK", "decision": "SELECTED"}]},
                "us_mapping": {"status": "CANNOT_CONFIRM", "rows": []},
                "hk_core": {"status": "PARTIAL", "rows": [{"symbol": "00002.HK", "recommendation_status": "WATCH_ONLY"}]},
                "oversold": {"status": "READY", "rows": [{"symbol": "00003.HK", "decision": "CONDITIONAL_WATCH"}]},
            }}
    close = {"trade_date": DAY, "kind": "review", "slot": "close", "execution_mode": "BACKFILL",
             "publication_id": "b" * 64, "input_sha256": "c" * 64}
    model = {"close_top20": rows, "close_quote_evidence": {"coverage_status": "READY",
                                                         "source_timestamp": f"{DAY}T16:08:10+08:00"}}
    result = manager_close_review(DAY, plan, close, model)
    assert result["strict_coverage"] == {"covered": 1, "denominator": 20, "ratio": 0.05, "status": "SAVED_DECISIONS_LOWER_BOUND"}
    assert result["extended_coverage"]["ratio"] == 0.10 and result["status"] == "PARTIAL"
    assert result["top20_rows"][1]["stock_decision"] == "OBSERVATION_ONLY"
    assert result["top20_rows"][1]["extended_hit"] is None
    assert manager_close_review(DAY, {**plan, "phase": "NEXT_DAY"}, close, model) is None
    assert manager_close_review(DAY, {**plan, "cutoff_at": f"{DAY}T16:30:00+08:00"}, close, model) is None
    assert manager_close_review(DAY, plan, close, {**model, "close_top20": rows[:-1]}) is None
