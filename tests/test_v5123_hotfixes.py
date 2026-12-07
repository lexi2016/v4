"""Narrow regressions for the V5-123 patch; source data is synthetic and offline."""
from datetime import date, datetime
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from ops.v5_research import v5_battle_card as card, v5_preopen_scan as scan
from ops.v5_research import v5_xiaoniu_observation as observations
from ops.v5_research.v5119 import filings
from test_v5121_downstream import FAKE_DIGEST, V4_PIN, candidate, event, input_card, quote

T = date(2026, 12, 7)
KNOWN = "002713.SZ"
POOL_EXTERNAL = "603838.SH"
SECOND_EXTERNAL = "603273.SH"
CNINFO = "https://static.cninfo.com.cn"
BODY_TITLE = "关于签署日常经营重大合同的公告"
EARLY = "2026-12-07T09:14:59+08:00"
EDGE = "2026-12-07T09:15:00+08:00"
PRIOR_EVENING = "2026-12-06T18:00:11+08:00"
DIGEST = sha256(b"test receipt").hexdigest()


@pytest.mark.parametrize(("code", "kind"), [
    ("688062.SH", "CLINICAL_MILESTONE"), (KNOWN, "MAJOR_CONTRACT"),
])
def test_optional_position_fields_dont_block_verified_ignition(code, kind):
    row = quote(code)
    for key in ("mv_yi", "turnover_5d", "close_vs_ma20"):
        row.pop(key)
    rendered, = card.build_card(input_card([candidate(code, [event(kind)])], [row]))
    assert (rendered["label"], rendered["status"], rendered["position_status"]) == (
        "IGNITION_SIGNAL", "PARTIAL_V4_PROJECTION", "READY",
    )
    assert rendered["mv_yi"] is None


@pytest.mark.parametrize(("ret", "dist", "expected"), [
    (2, None, "CANNOT_CONFIRM"), (None, 30, "CANNOT_CONFIRM"),
    (0, 25, "REALIZATION_WARNING"), (24.999, 24.999, "IGNITION_SIGNAL"),
])
def test_warning_gate_requires_both_metrics_when_based_on_price(ret, dist, expected):
    row = quote(KNOWN) | {"mv_yi": None, "ret_20d": ret, "dist_ma60_pct": dist}
    rendered, = card.build_card(input_card([candidate(KNOWN, [event("MAJOR_CONTRACT")])], [row]))
    assert rendered["label"] == expected


@pytest.mark.parametrize(("dist", "expected"), [
    (None, "CANNOT_CONFIRM"), (24.99, "YELLOW_REDUCTION"), (25, "WATCH"),
])
def test_yellow_requires_two_verified_position_metrics_but_not_market_cap(dist, expected):
    item = candidate(KNOWN, risks=[event("LARGE_REDUCTION", pct=1, unimplemented=True)], topic_pool=True)
    price = quote(KNOWN) | {"mv_yi": None, "dist_ma60_pct": dist}
    rendered, = card.build_card(input_card([item], [price]))
    assert rendered["label"] == expected


def test_optional_fields_do_not_remove_risk_coverage_gate():
    item = candidate(KNOWN, [event("MAJOR_CONTRACT")]) | {"risk_coverage": "PARTIAL"}
    out, = card.build_card(input_card([item], [quote(KNOWN) | {"mv_yi": None}]))
    assert out["label"] == "CANNOT_CONFIRM"


def test_fallback_quote_requires_visible_reason_and_bound_earlier_session():
    day = "2026-12-04"
    fields = {"trading_days": [day, "2026-12-07", "2026-12-08"], "quote_date": day,
              "quote_authority": V4_PIN | {"asof": day}}
    payload = input_card([candidate(KNOWN, [event("MAJOR_CONTRACT")])], [quote(KNOWN) | {"asof": day}], **fields)
    with pytest.raises(ValueError, match="calendar"):
        card.build_card(payload)
    payload["quote_fallback_reason"] = "12/07 权威日线未就绪"
    result, = card.build_card(payload)
    assert result["label"] == "IGNITION_SIGNAL"
    assert result["quote_asof"] == day and result["quote_fallback_reason"] == payload["quote_fallback_reason"]


def provider_row(code, number, title=BODY_TITLE):
    return {
        "announcementId": str(number), "secCode": code.split(".")[0], "secName": f"样例{number}",
        "announcementTitle": title,
        "announcementTime": int(datetime.fromisoformat("2026-12-07T00:00:00+08:00").timestamp() * 1000),
        "adjunctUrl": f"finalpage/2026-12-07/{number}.PDF",
    }


def clock_for(raw, code, stamp):
    aid = raw["announcementId"]
    return {
        "ts_code": code, "public_at": stamp, "time_precision": "EASTMONEY_CATALOG_SECOND",
        "clock_url": f"https://data.eastmoney.com/notices/detail/{code.split('.')[0]}/{aid}.html",
        "queue_date": T.isoformat(), "cninfo_id": aid,
        "cninfo_url": f"{CNINFO}/{raw['adjunctUrl']}", "title": raw["announcementTitle"],
        "public_clock_raw_sha256": DIGEST,
    }


def page_bytes(rows, total, more=False):
    return json.dumps({"announcements": rows, "totalRecordNum": total, "hasMore": more}).encode()


def directory():
    return {code: {(f"ORG_{code}", "测试证券")} for code in (KNOWN, POOL_EXTERNAL, SECOND_EXTERNAL)}, DIGEST


def test_market_expansion_checks_cutoff_exact_issuer_and_body_before_admission(monkeypatch):
    monkeypatch.setattr(filings, "PublicPacer", lambda: Mock(wait=Mock(return_value=True)))
    raw = [provider_row(KNOWN, 100001), provider_row(POOL_EXTERNAL, 100002),
           provider_row(SECOND_EXTERNAL, 100003), provider_row(SECOND_EXTERNAL, 100004),
           provider_row(SECOND_EXTERNAL, 100005, "关于筹划取得标的控制权事项的公告"),
           provider_row(POOL_EXTERNAL, 100006)]
    witnesses = {"clocks": [
        clock_for(raw[1], POOL_EXTERNAL, PRIOR_EVENING), clock_for(raw[2], SECOND_EXTERNAL, EDGE),
        clock_for(raw[3], SECOND_EXTERNAL, EARLY), clock_for(raw[5], POOL_EXTERNAL, EARLY),
    ]}
    listing = list(reversed(raw))
    pages = Mock(side_effect=[page_bytes(listing[:4], 6, True), page_bytes(listing[4:], 6)])
    body = Mock(side_effect=[
        (BODY_TITLE + "\n公司签署日常经营重大合同。有关后续合同终止条款详见附件。", {"status": "BODY_CHECKED", "pdf_sha256": DIGEST}),
        ("仅有预案和意向，当前未能签署任何重大合同。", {"status": "BODY_CHECKED", "pdf_sha256": DIGEST}),
        (BODY_TITLE, {"status": "PDF_ERROR"}),
    ])
    result = scan.run_market_increment(
        T, [KNOWN], clock_witnesses=witnesses, clocks_sha256=DIGEST,
        read_page=pages, read_directory=directory, body_extract=body,
    )
    extracted, = result["rows"]
    assert result["status"] == "COMPLETE"
    assert result["provider_query_dates"] == f"{T}~{T}"
    assert result["feed_title_count"] == 6
    assert [call.args for call in pages.call_args_list] == [(T, T, 1), (T, T, 2)]
    assert extracted["ts_code"] == POOL_EXTERNAL and extracted["risk_coverage"] == "PARTIAL"
    filing, = extracted["evidence_events"]
    assert filing["public_at_bjt"] == PRIOR_EVENING and filing["body_sha256"] == DIGEST
    assert filing["hard_catalyst"] == ["MAJOR_CONTRACT"]
    assert result["outcomes"] == {
        "IN_EXISTING_POOL": 1, "NON_HARD_TITLE": 1, "AFTER_CUTOFF": 1,
        "BODY_DID_NOT_VERIFY_HARD_EVENT": 1, "PDF_ERROR": 1,
    }


@pytest.mark.parametrize(("pages", "expected"), [
    ([
        (1, True, 100002),
    ], "RESPONSE_PAGINATION_MISMATCH"),
    ([
        (2, True, 100002), (3, False, 100003),
    ], "RESPONSE_TOTAL_CHANGED"),
    ([
        (2, True, 100002), (2, False, 100002),
    ], "DUPLICATE_PAGE_ID"),
    ([
        (2, True, 100002), (2, False, 100003),
    ], "RESPONSE_ORDER_CHANGED"),
])
def test_title_stream_incomplete_or_unstable_pages_fail_closed(monkeypatch, pages, expected):
    monkeypatch.setattr(filings, "PublicPacer", lambda: Mock(wait=Mock(return_value=True)))
    source = Mock(side_effect=[page_bytes([provider_row(POOL_EXTERNAL, k)], n, more) for n, more, k in pages])
    no_body = Mock(side_effect=AssertionError("unstable title stream must not admit a PDF"))
    result = scan.run_market_increment(T, [KNOWN], read_page=source, read_directory=directory, body_extract=no_body)
    assert result["status"] == expected
    assert not result["rows"] and not no_body.called


def test_market_body_budget_never_turns_title_into_catalyst(monkeypatch):
    monkeypatch.setattr(filings, "PublicPacer", lambda: Mock(wait=Mock(return_value=True)))
    raw = provider_row(POOL_EXTERNAL, 100002)
    evidence = {"clocks": [clock_for(raw, POOL_EXTERNAL, EARLY)]}
    body = Mock(side_effect=AssertionError("no PDF budget"))
    result = scan.run_market_increment(
        T, [KNOWN], clock_witnesses=evidence, clocks_sha256=DIGEST,
        read_page=lambda *_: page_bytes([raw], 1), read_directory=directory, body_budget=0, body_extract=body,
    )
    assert result["body_requests"] == 0 and result["outcomes"]["BODY_DEFERRED"] == 1
    assert not result["rows"] and not body.called


def topic(number, title="", body="", **fields):
    key = str(number)
    url = f"https://wx.zsxq.com/group/{observations.GROUP}/topic/{key}"
    return {
        "title": title, "body": body, "topic_id": key, "visible_at_bjt": "2026-12-07T20:00:00+08:00",
        "url": url, "source_locator": url, "source_sha256": FAKE_DIGEST, "verified": True,
    } | fields


def test_xiaoniu_only_explicit_issuer_refs_dedup_topics_and_prune_future_versions():
    blue, shen, qi = "000711.SZ", "000555.SZ", "603610.SH"
    code_names = {blue: "京蓝科技", shen: "神州信息", qi: "麒盛科技", "603611.SH": "华南科技", "002153.SZ": "神州"}
    securities = [{"ts_code": code, "name": name} for code, name in code_names.items()]
    repeated = topic(101001, "京蓝科技；神州信息", "再次讨论京蓝科技已经签订单（卖方观点）。")
    payload = input_card(
        [], [quote(blue), quote(shen)],
        xiaoniu_security_master=securities,
        xiaoniu_topics=[
            repeated, repeated, topic(101002, "(SZ000711)、603610.SH"), topic(101003, "脑机接口，没有证券名"),
            topic(101004, "麒盛科技", visible_at_bjt="2026-12-08T09:15:00+08:00"),
            topic(101005, "麒盛科技", visible_at_bjt="2026-12-07"),
            topic(101006, "华南科技", verified=False),
            topic(101007, "华南科技", url="https://example.test/not-xiaoniu"),
            topic(101008, "华南科技"), topic(101008, "发送了不一致修订"),
            topic(101009, "有 603611 元预算"),
        ],
    )
    rows = card.build_card(payload)
    assert [(r["ts_code"], r["mention_count"]) for r in rows] == [(blue, 2), (shen, 1), (qi, 1)]
    assert all(r["label"] == "SELLSIDE_LOCATOR_ONLY" and r["record_type"] == "XIAONIU_DIRECT_WATCH" for r in rows)
    assert rows[0]["ret_20d"] == 3 and rows[0]["dist_ma60_pct"] == 2
    assert "没有证券名" not in card.markdown(rows, payload)
    assert "小牛直接点名观察栏" in card.markdown(rows, payload)
    assert "来源类型未逐条核实" in card.markdown(rows, payload)
