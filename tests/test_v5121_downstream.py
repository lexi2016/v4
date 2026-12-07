"""Retained V5-121 deterministic regressions. Security quote values here are synthetic."""

import csv
import json
from datetime import date, datetime, timedelta
from urllib.error import HTTPError

import pytest

from ops.v5_research import V5_INTRADAY_EVENT_SENTINEL as sentinel
from ops.v5_research import v5_battle_card as battle
from ops.v5_research.v5_event_calendar import BJT, calendar_windows

TARGET = date(2026, 12, 8)
BASE = "2026-12-07"
ASOF = "2026-12-07T20:00:00+08:00"
OFFICIAL = "https://www.cninfo.com.cn/disclosure"
FAKE_DIGEST = "0123456789abcdef" * 4
V4_PIN = {"verified": True, "source": "V4_LOCAL_AUTHORITY", "asof": BASE, "basis": "QFQ_FIXTURE_BASIS",
          "source_locator": "/fixture/research/reader_manifest.json", "source_sha256": FAKE_DIGEST}


def event(kind, **fields):
    return {"type": kind, "visible_at_bjt": ASOF, "url": OFFICIAL, "summary": kind, "verified": True,
            "source_locator": OFFICIAL, "source_sha256": FAKE_DIGEST, **fields}


def candidate(code, hard=None, risks=None, **fields):
    return {"ts_code": code, "name": "研究样本", "hard_catalysts": hard or [], "risks": risks or [],
            "risk_coverage": "COMPLETE", **fields}


def quote(code, **fields):
    return {"ts_code": code, "asof": BASE, "basis": "QFQ_FIXTURE_BASIS", "verified": True, "ret_20d": 3,
            "dist_ma60_pct": 2, "close_vs_ma20": 0, "turnover_5d": 2, "mv_yi": 60, **fields}


def input_card(candidates, quotes, **fields):
    return {"target_date": TARGET.isoformat(), "quote_date": BASE, "research_as_of_bjt": ASOF,
            "trading_days": [BASE, TARGET.isoformat()], "candidates": candidates, "quotes": quotes,
            "quote_authority": V4_PIN, **fields}


@pytest.mark.parametrize(("code", "hard", "ret", "dist", "expected"), [
    ("688059.SH", "TRADING_RESUMPTION", 25, 5, "REALIZATION_WARNING"),
    ("688062.SH", "CLINICAL_MILESTONE", 3, 2, "IGNITION_SIGNAL"),
    ("002713.SZ", "MAJOR_CONTRACT", 24.99, 25, "REALIZATION_WARNING"),
    ("002713.SZ", "MAJOR_CONTRACT", 24.99, 24.99, "IGNITION_SIGNAL"),
])
def test_boundary_regression_examples_are_synthetic(code, hard, ret, dist, expected):
    payload = input_card([candidate(code, [event(hard)])], [quote(code, ret_20d=ret, dist_ma60_pct=dist)])
    assert battle.build_card(payload)[0]["label"] == expected


@pytest.mark.parametrize(("position", "topic", "ret", "expected"), [
    (True, True, 1, "RED_REDUCTION"), (True, False, 35, "RED_REDUCTION"),
    (False, True, 24.99, "YELLOW_REDUCTION"), (False, True, 25, "WATCH"),
    (False, False, 3, "WATCH"), (False, True, None, "CANNOT_CONFIRM"),
])
def test_603232_dynamic_reduction(position, topic, ret, expected):
    code = "603232.SH"
    risk = event("REDUCTION_PLAN", pct=1, unimplemented=True)
    payload = input_card([candidate(code, risks=[risk], position_pool=position, topic_pool=topic)], [quote(code, ret_20d=ret)])
    assert battle.build_card(payload)[0]["label"] == expected


@pytest.mark.parametrize(("risk", "expected"), [
    (event("UNLOCK", pct=5, explicit_no_reduce=False), "ABSOLUTE_RED"),
    (event("UNLOCK", pct=5), "CANNOT_CONFIRM"),
    (event("UNLOCK", pct=4.99), "IGNITION_SIGNAL"),
    (event("UNLOCK", pct=5, explicit_no_reduce=True), "UNLOCK_SPILLOVER_WATCH"),
    (event("INVESTIGATION"), "ABSOLUTE_RED"),
    (event("DEBT_DEFAULT"), "ABSOLUTE_RED"),
    (event("MAJOR_REGULATORY_INQUIRY"), "ABSOLUTE_RED"),
    (event("DELISTING"), "ABSOLUTE_RED"),
    (event("UNLOCK", pct=None), "CANNOT_CONFIRM"),
    (event("REDUCTION_PLAN", pct=1), "CANNOT_CONFIRM"),
    (event("REDUCTION_PLAN", pct=0.99, unimplemented=True), "IGNITION_SIGNAL"),
    (event("REDUCTION_PLAN", pct=1, unimplemented=False), "IGNITION_SIGNAL"),
])
def test_risk_precedence_and_boundaries(risk, expected):
    code = "688062.SH"
    payload = input_card([candidate(code, [event("LICENSE_OUT")], [risk])], [quote(code)])
    assert battle.build_card(payload)[0]["label"] == expected


def test_declared_loss_overrides_price_even_if_position_missing():
    code = "002713.SZ"
    review = event("RESTRUCTURING_APPROVAL", is_acquisition=True, acquisition_quality="LOSS")
    payload = input_card([candidate(code, [review])], [])
    assert battle.build_card(payload)[0]["label"] == "REALIZATION_WARNING"


def test_unvetted_acquisition_late_announcement_and_non_authoritative_quote_are_blocked():
    a, b, c = "688059.SH", "688062.SH", "002713.SZ"
    payload = input_card([
        candidate(a, [event("RESTRUCTURING_APPROVAL", is_acquisition=True)]),
        candidate(b, [event("PRODUCT_APPROVAL", visible_at_bjt="2026-12-08T09:15:00+08:00")]),
        candidate(c, [event("MAJOR_CONTRACT")]),
    ], [quote(a), quote(b), quote(c, basis="UNVERIFIED_NATIVE")], research_as_of_bjt="2026-12-08T09:16:00+08:00")
    assert all(row["label"] == "CANNOT_CONFIRM" for row in battle.build_card(payload))


@pytest.mark.parametrize("gap", ["risk_coverage", "unverified_event", "arbitrary_basis", "foreign_pin", "unbound_quote", "bad_event_url"])
def test_reviewer_provenance_repro_cannot_emit_green(gap):
    code = "688062.SH"
    notice = event("CLINICAL_MILESTONE")
    item = candidate(code, [notice])
    price = quote(code)
    authority = V4_PIN.copy()
    if gap == "risk_coverage":
        item.pop("risk_coverage")
    elif gap == "unverified_event":
        notice.pop("verified")
    elif gap == "arbitrary_basis":
        price["basis"] = authority["basis"] = "RANDOM"
    elif gap == "foreign_pin":
        price["source_sha256"] = "abc123ef" * 8
    elif gap == "unbound_quote":
        price.pop("verified")
    elif gap == "bad_event_url":
        notice["url"] = "https://example.test/rumor"
    result = battle.build_card(input_card([item], [price], quote_authority=authority))[0]
    assert result["label"] == "CANNOT_CONFIRM"


def test_missing_projected_quotes_are_not_described_as_observed_in_markdown():
    code = "688062.SH"
    payload = input_card([candidate(code, [event("CLINICAL_MILESTONE")])], [])
    markdown = battle.markdown(battle.build_card(payload), payload)
    assert "未取得同日权威行情" in markdown
    assert "日线截至" not in markdown


def test_cutoff_and_date_only_evidence_resolve_conservatively():
    code = "688062.SH"
    keyword = event("CLINICAL_MILESTONE", visible_at_bjt="2026-12-08T09:14:59+08:00")
    payload = input_card([candidate(code, [keyword])], [quote(code)], research_as_of_bjt="2026-12-08T10:00:00+08:00")
    assert battle.build_card(payload)[0]["label"] == "IGNITION_SIGNAL"
    keyword["visible_at_bjt"] = "2026-12-08"
    assert battle.build_card(payload)[0]["label"] == "CANNOT_CONFIRM"


def test_opening_warning_t1_and_explicit_advance_window():
    a, b, c = "688059.SH", "688062.SH", "002713.SZ"
    def item(key, epoch, subjects):
        return {"event_id": key, "name": key, "start_date": epoch, "beneficiaries": subjects,
                "visible_at_bjt": ASOF, "url": OFFICIAL, "verified": True,
                "source_locator": OFFICIAL, "source_sha256": FAKE_DIGEST}
    payload = input_card([candidate(a, [event("RESUMPTION")]), candidate(b), candidate(c)],
                         [quote(a), quote(b, ret_20d=14.99), quote(c, ret_20d=15)], events=[
                             item("E0", "2026-12-08", []), item("E1", "2026-12-09", [a]),
                             item("E2", "2026-12-10", [b, c]), item("E10", "2026-12-18", []),
                             item("E11", "2026-12-19", []),
                         ], preview_window_start="2026-12-10", preview_window_end="2026-12-18")
    rows = battle.build_card(payload)
    shares = {x["ts_code"]: x for x in rows if x["record_type"] == "SECURITY"}
    calendar = {x["event_ids"][0]: x for x in rows if x["record_type"] == "CALENDAR_EVENT"}
    assert shares[a]["label"] == "OPENING_REALIZATION_WARNING"
    assert shares[b]["label"] == "ADVANCE_WATCH_WINDOW"
    assert shares[c]["label"] == "WATCH"
    assert list(calendar) == ["E0", "E1", "E2", "E10"]
    assert calendar["E2"]["eligible_beneficiaries"] == [b]
    assert calendar_windows(TARGET)[1].isoformat() == "2026-12-11"



def test_calendar_unattested_entry_neither_overrides_hard_event_nor_forms_preview():
    a, b = "688059.SH", "688062.SH"
    hypothetical = [{"event_id": "FAKE", "name": "待证大会", "start_date": TARGET.isoformat(),
                     "beneficiaries": [a], "visible_at_bjt": ASOF, "url": OFFICIAL},
                    {"event_id": "NO_HASH", "name": "缺出处哈希的预告", "start_date": "2026-12-11",
                     "beneficiaries": [b], "visible_at_bjt": ASOF, "url": OFFICIAL,
                     "verified": True, "source_locator": OFFICIAL}]
    payload = input_card([candidate(a, [event("RESUMPTION")]), candidate(b)],
                         [quote(a), quote(b)], events=hypothetical)
    rows = battle.build_card(payload)
    assert [x["label"] for x in rows if x["record_type"] == "SECURITY"] == ["IGNITION_SIGNAL", "WATCH"]
    assert all(x["label"] == "CANNOT_CONFIRM_EVENT_SOURCE" for x in rows if x["record_type"] == "CALENDAR_EVENT")


def test_cli_quotes_all_statuses_and_rejects_csv_formula_text(tmp_path):
    c = candidate("688059.SH", [event("RESUMPTION")], name="=formula")
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps(input_card([c], [quote("688059.SH", ret_20d=-25)])))
    assert battle.main(["--input", str(input_path), "--output-dir", str(tmp_path)]) == 0
    with (tmp_path / "V5_121_1208_PREMARKET_BATTLE_CARD.csv").open() as stream:
        row = next(csv.DictReader(stream))
    assert row["name"] == "'=formula"
    assert row["ret_20d"] == "-25"
    assert row["orders_sent"] == "false"
    assert (tmp_path / "V5_121_1208_PREMARKET_BATTLE_CARD.md").is_file()


def ts(hour=10, minute=2):
    return datetime(2026, 12, 8, hour, minute, tzinfo=BJT)


def flash(title, summary="", minute=2):
    return sentinel.Flash("CLS", "1", "https://www.cls.cn/detail/1", ts(minute=minute), title, summary)


@pytest.mark.parametrize(("message", "expected"), [
    ("中共中央政治局召开会议 审议通过关于经济工作的决定", "POLICY"),
    ("央行宣布下调存款准备金率", "POLICY"),
    ("GTC大会现场发布全新计算架构", "INDUSTRY_OR_ISSUER"),
    ("英伟达向 SEC 提交 NT 10-Q", "INDUSTRY_OR_ISSUER"),
    ("LG新能源宣布全球停产", "INDUSTRY_OR_ISSUER"),
    ("LG新能源宣布暂停全球所有工厂生产", "INDUSTRY_OR_ISSUER"),
    ("政治局会议今日召开", "POLICY"),
    ("行业论坛正式发布会议日程", None),
    ("地方企业发布办法，央行行长同日参加访谈", None),
    ("某券商宣布全面停产研判，英伟达股价受关注", None),
    ("英伟达合作方宣布全面停产", None),
    ("英伟达供应商确认停止生产", None),
    ("英伟达方面向 SEC 提交 NT 10-Q", "INDUSTRY_OR_ISSUER"),
    ("英伟达未提交NT 10-Q", None),
    ("COMEX黄金期货日内涨幅扩大至2.0%", "COMMODITY_MOVE"),
    ("NYMEX原油期货日内跌幅达2.01%", "COMMODITY_MOVE"),
    ("央行行长接受采访讨论历年政策", None),
    ("传闻LG新能源宣布全球停产", None),
    ("英伟达将于周三召开大会发布新品", None),
    ("COMEX黄金期货日内涨幅1.99%", None),
    ("黄金板块日内上涨3%", None),
    ("铜矿欲涨价约2%", None),
])
def test_only_affirmative_typed_triggers(message, expected):
    trigger = sentinel.classify_flash(flash(message))
    assert (trigger.kind if trigger else None) == expected
    if "跌幅" in message:
        assert trigger.percent == -2.01


def test_newest_cross_feed_dedup_retained_across_restart_and_403(tmp_path):
    asof = ts()
    old = ts(minute=1)
    text = "中国人民银行宣布下调存款准备金率"
    def fetch(url):
        if url == sentinel.ENDPOINTS["CLS"]:
            payload = {"props": {"initialState": {"roll_data": [{"id": 1, "ctime": int(old.timestamp()), "title": text, "is_ad": 0, "ad": {"url": ""}}]}}}
            return "__NEXT_DATA__ = " + json.dumps(payload)
        if url == sentinel.ENDPOINTS["EASTMONEY"]:
            payload = {"rc": 1, "LivesList": [{"id": 2, "showtime": asof.strftime("%Y-%m-%d %H:%M:%S"),
                       "url_w": "https://finance.eastmoney.com/a/2.html", "title": text}]}
            return "var ajaxResult=" + json.dumps(payload)
        raise HTTPError(url, 403, "Forbidden", {}, None)
    db = tmp_path / "ledger.sqlite"
    first = sentinel.poll_once(db, asof, {TARGET}, fetch)
    second = sentinel.poll_once(db, asof + timedelta(seconds=120), {TARGET}, fetch)
    assert first["status"] == "POLL_SOURCE_GAP"
    assert first["sources"]["WALLSTREETCN"]["http_status"] == 403
    assert len(first["alerts"]) == 1 and first["alerts"][0]["source"] == "CLS" and not first["alerts"][0]["orders_sent"]
    assert not second["alerts"]


def test_market_session_lunch_and_nontrading_day_skip_all_http(tmp_path):
    def no_fetch(url):
        pytest.fail(url)
    assert sentinel.POLL_SECONDS == 120
    assert sentinel.poll_once(tmp_path / "ledger.sqlite", ts(hour=12), {TARGET}, no_fetch)["status"] == "OUTSIDE_TRADING_SESSION"
    assert sentinel.poll_once(tmp_path / "ledger.sqlite", ts(), set(), no_fetch)["status"] == "OUTSIDE_TRADING_SESSION"
    assert not (tmp_path / "ledger.sqlite").exists()


def test_time_guard_never_uses_stale_future_or_mismatched_host(tmp_path):
    clock = ts()
    data = {"code": 20000, "data": {"items": [{"id": 1, "title": "中国人民银行宣布下调存款准备金率",
        "display_time": int((clock + timedelta(seconds=1)).timestamp())}, {"id": 2, "title": "中国人民银行宣布下调存款准备金率",
        "display_time": int((clock - timedelta(minutes=20)).timestamp())}, {"id": 3,
        "uri": "https://example.org/path", "title": "中国人民银行宣布下调存款准备金率", "display_time": int(clock.timestamp())}]}}
    def fetch(url):
        if url == sentinel.ENDPOINTS["WALLSTREETCN"]:
            return json.dumps(data)
        return "invalid"
    result = sentinel.poll_once(tmp_path / "ledger.sqlite", clock, {TARGET}, fetch)
    assert result["sources"]["WALLSTREETCN"]["rejected"] == 2
    assert result["sources"]["WALLSTREETCN"]["status"] == "STALE_OR_QUIET_HAS_REJECTED"
    assert result["alerts"] == []


def test_overnight_starts_at_0830_and_binds_same_contract_settlement():
    row = {"instrument": "COMEX_GC", "latest_price": 102, "reference_price": 100, "contract": "GCZ26",
           "reference_contract": "GCZ26", "reference_kind": "PRIOR_OFFICIAL_SETTLEMENT", "currency": "USD",
           "session_date": "2026-12-08", "reference_asof_bjt": "2026-12-07T02:30:00+08:00",
           "observed_at_bjt": "2026-12-08T08:20:00+08:00", "published_at_bjt": "2026-12-08T08:21:00+08:00",
           "url": "https://www.cmegroup.com/markets/metals/precious/gold.html"}
    previous = sentinel.overnight_commodity_report(TARGET, ts(hour=8, minute=29), [row])
    assert all(x["status"] == "AWAITING_0830" for x in previous)
    report = sentinel.overnight_commodity_report(TARGET, ts(hour=8, minute=30), [row])
    assert [x["label"] for x in report].count("OVERNIGHT_MOVE") == 1
    assert report[0]["pct"] == 2
    row["reference_contract"] = "GCJ27"
    assert sentinel.overnight_commodity_report(TARGET, ts(hour=8, minute=30), [row])[0]["status"] == "SOURCE_OR_SESSION_MISMATCH"
