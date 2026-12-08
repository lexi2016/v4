"""Offline tests for V4-037 Track 5: 6 sub-pools coverage summary & HKEX disclosure screen V2."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from v4_core.api.routes_stage import build_stage_router
from v4_core.publication_index import PublicationIndex
from v4_core.read_models.manager_evidence import screen_disclosures
from v4_core.runner.cache_lanes import STAGE7_POOL
from v4_core.storage.db import V4Store


def _doc(event_id: str, title: str, symbol: str, body: str = "港交所官方披露正文核验") -> dict:
    return {
        "event_id": event_id,
        "title": title,
        "body_text": body,
        "stock_symbols": [symbol],
        "published_at": "2026-12-07T18:00:00+08:00",
        "document_sha256": "a" * 64,
        "body_sha256": "b" * 64,
        "source_url": f"https://www.hkexnews.hk/{event_id}.pdf",
    }


def test_six_subpools_coverage_summary_surfaces_stage7_and_gaps(tmp_path):
    day = "2026-12-08"
    observed = "2026-12-07T21:15:00+08:00"
    index = PublicationIndex(tmp_path / "data", tmp_path / "logs")
    groups = {
        "a_share_main_pool": {"market": "A", "rows": [{"symbol": "600000.SH", "name": "浦发银行"}], "status": "READY"},
        "a_share_fupan_observation_pool": {"market": "A", "rows": [{"symbol": "000001.SZ", "name": "平安银行"}], "status": "READY"},
        STAGE7_POOL: {"market": "A", "rows": [{"symbol": "300750.SZ", "name": "宁德时代"}], "status": "READY"},
        "a_share_research_recommendation_pool": {"market": "A", "rows": [{"symbol": "600519.SH", "name": "贵州茅台"}], "status": "READY"},
        "hk_connect_pool": {"market": "HK_CONNECT", "rows": [{"symbol": "HK.00700", "name": "腾讯控股"}], "status": "READY"},
    }
    index.native.publish(
        day, "pool", "d1",
        {
            "pools": groups,
            "cannot_confirm": ["wechat_materials:NATIVE_WECHAT_SAME_DAY_UPSTREAM_UNMATERIALIZED"],
            "target_date": day,
            "prepared_evidence_asof": observed,
        },
        input_sha256="b" * 64, observed_at=observed, mode="PREPARED_D1", run_id="six-subpools",
    )
    app = FastAPI()
    app.include_router(build_stage_router(V4Store(tmp_path / "v4.db"), index, native=True, default_ui_compat=True))
    client = TestClient(app)
    resp = client.get("/api/v4/preselection-pools", params={"date": "20261208", "limit": 200})
    assert resp.status_code == 200
    payload = resp.json()
    summary = payload["subpool_coverage_summary"]
    assert set(summary.keys()) == {
        "a_share_main_pool",
        "a_share_fupan_observation_pool",
        STAGE7_POOL,
        "a_share_research_recommendation_pool",
        "hk_connect_pool",
        "wechat_materials",
    }
    assert summary[STAGE7_POOL]["status"] == "READY"
    assert summary[STAGE7_POOL]["row_count"] == 1
    assert summary["wechat_materials"]["status"] == "CANNOT_CONFIRM"
    assert summary["wechat_materials"]["row_count"] is None
    assert summary["wechat_materials"]["reason"] == "NATIVE_WECHAT_SAME_DAY_UPSTREAM_UNMATERIALIZED"

    # Case B: when Stage7 is absent, it must still surface in subpool_coverage_summary as CANNOT_CONFIRM
    groups_no_stage7 = {k: v for k, v in groups.items() if k != STAGE7_POOL}
    index.native.publish(
        "2026-12-09", "pool", "d1",
        {
            "pools": groups_no_stage7,
            "cannot_confirm": [f"{STAGE7_POOL}:NATIVE_D1_STAGE7_REPLAY_UNMATERIALIZED"],
            "target_date": "2026-12-09",
            "prepared_evidence_asof": "2026-12-08T21:15:00+08:00",
        },
        input_sha256="c" * 64, observed_at="2026-12-08T21:15:00+08:00", mode="PREPARED_D1", run_id="six-subpools-b",
    )
    resp_b = client.get("/api/v4/preselection-pools", params={"date": "20261209", "limit": 200})
    assert resp_b.status_code == 200
    summary_b = resp_b.json()["subpool_coverage_summary"]
    assert summary_b[STAGE7_POOL]["status"] == "CANNOT_CONFIRM"
    assert summary_b[STAGE7_POOL]["row_count"] is None
    assert summary_b[STAGE7_POOL]["reason"] == "NATIVE_D1_STAGE7_REPLAY_UNMATERIALIZED"


def test_screen_disclosures_v2_classifies_routine_catalyst_and_eligibility():
    day = "2026-12-07"
    docs = [
        _doc("d1", "翌日披露報表 (新秀麗 - 2026年12月7日之股份購回)", "01910.HK"),
        _doc("d2", "董事名單及其角色及職能", "01823.HK"),
        _doc("d3", "股東特別大會通告", "06888.HK"),
        _doc("d4", "內幕消息有關俄羅斯採礦牌照之法律訴訟最新情況之補充公佈", "01142.HK"),
        _doc("d5", "自願公告 - 與呼吸樹（北京）健康科技有限公司達成戰略合作", "02192.HK"),
        _doc("d6", "補充公告 - 二零二六年供應協議之額外詳情", "00771.HK"),
    ]
    disclosure = {"trade_date": day, "observed_at": f"{day}T21:00:00+08:00", "payload": {"documents": docs}}
    authority = {
        "trade_date": day,
        "observed_at": f"{day}T18:00:00+08:00",
        "input_sha256": "e" * 64,
        "publication_id": "f" * 64,
        "payload": {
            "membership_effective_date": day,
            "observed_at": f"{day}T18:00:00+08:00",
            "providers": {
                "SSE": {"effective_date": day, "record_count": 1, "source_pages": 1, "members": ["01910.HK", "02192.HK"]},
                "SZSE": {"effective_date": day, "record_count": 1, "source_pages": 1, "members": ["01910.HK", "02192.HK"]},
            },
        },
    }
    out_with_auth = screen_disclosures(disclosure, None, authority)
    assert out_with_auth["rule_version"] == "HKEX_FORMAL_DISCLOSURE_SCREEN_V2"
    assert out_with_auth["RESEARCH_ONLY"] is True and out_with_auth["orders_sent"] is False
    by_id = {row["article_id"]: row for row in out_with_auth["articles"]}
    assert by_id["d1"]["state"] == "NOT_SELECTED" and by_id["d1"]["eligibility_status"] == "ELIGIBLE_CONFIRMED"
    assert by_id["d2"]["state"] == "NOT_SELECTED" and by_id["d2"]["eligibility_status"] == "INELIGIBLE_CONFIRMED"
    assert by_id["d3"]["state"] == "NOT_SELECTED"
    assert by_id["d4"]["state"] == "CONDITIONAL_WATCH" and by_id["d4"]["disposition"] == "CATALYST_WATCH"
    assert by_id["d5"]["state"] == "CONDITIONAL_WATCH" and by_id["d5"]["eligibility_status"] == "ELIGIBLE_CONFIRMED"
    assert by_id["d6"]["state"] == "NOT_ASSESSED"

    out_no_auth = screen_disclosures(disclosure, None, None)
    assert all(row["eligibility_status"] == "ELIGIBILITY_UNCONFIRMED_NO_MONTHLY_AUTHORITY" for row in out_no_auth["articles"])
