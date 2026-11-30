"""Read-only presentation regressions against the sealed D27 R21 sources."""
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from v4_core.decoupled.manager_history import ManagerHistory, create_manager_app, display_stock_name


@pytest.fixture
def frozen_root(monkeypatch):
    value = os.environ.get("V4_R21_OVERLAY_ROOT")
    if value is None:
        pytest.skip("V4_R21_OVERLAY_ROOT must point to the frozen isolated r21 inputs")
    root = Path(value).resolve(strict=True)
    monkeypatch.syspath_prepend(str(root))
    return root


def test_d27_hk_gap_card_uses_verified_counts_and_preserves_original_diagnostics():
    from v4_core.read_models.review_evidence import display_stage_gaps, summarize_hk_review

    codes = [f"HK.{n:05d}" for n in range(3500, 3525)]
    missing = "futu 只返回 75/100 只标的分钟线，缺少：" + ",".join(codes)
    names = ("STAGE_0930_0935", "STAGE_0935_0940", "STAGE_0940_0945",
             "STAGE_0945_1030", "STAGE_1300_1315", "STAGE_1445_1500")
    before = {
        "close_top20": [{"rank": n} for n in range(1, 21)],
        "observed_stage_union": {"selected_count": 25, "hit_count": 9, "formal_eligible": False},
        "cannot_confirm": ["HK_CLOSE_PIT_SOURCE_MISSING"],
        "stage_input_evidence": {
            "STAGE_0925": {"status": "READY", "cannot_confirm": []},
            **{name: {"status": "PARTIAL", "cannot_confirm": [missing, "HK_STAGE_ORDERBOOK_INCOMPLETE"]}
               for name in names},
        },
    }
    after = summarize_hk_review(before)
    changed = {key for key, value in after.items() if key not in before or value != before[key]}
    assert changed == {"stage_input_evidence", "cannot_confirm"}
    assert len(after["close_top20"]) == 20
    assert after["observed_stage_union"]["selected_count"] == 25
    assert after["observed_stage_union"]["hit_count"] == 9
    assert after["observed_stage_union"]["formal_eligible"] is False
    assert after["cannot_confirm"][:len(before["cannot_confirm"])] == before["cannot_confirm"]
    stages = before["stage_input_evidence"]
    compacted = []
    for name, source in stages.items():
        item = after["stage_input_evidence"][name]
        if item == source:
            continue
        assert item["cannot_confirm_raw"] == source["cannot_confirm"]
        assert item["cannot_confirm"] == ["分钟线 75/100，缺 25 只", "盘口缺证"]
        assert all(item[key] == value for key, value in source.items() if key != "cannot_confirm")
        full_minute_source = source["cannot_confirm"][0].replace(",", ", ")
        assert any(name in reason and full_minute_source in reason for reason in after["cannot_confirm"])
        assert any(name in reason and "HK_STAGE_ORDERBOOK_INCOMPLETE" in reason for reason in after["cannot_confirm"])
        compacted.append(name)
    assert len(compacted) == 6
    assert before["stage_input_evidence"]["STAGE_0925"] == after["stage_input_evidence"]["STAGE_0925"]
    malformed = {"k": {"cannot_confirm": ["futu 只返回 75/100 只标的分钟线，缺少：HK.03523"]}}
    assert display_stage_gaps(malformed) == (malformed, [])


def test_d27_manager_display_name_is_a_string_in_list_diagnostics_and_detail(frozen_root):
    root = frozen_root / "home/data/r21_pre_d30/manager"
    manifest_hash = "7d8377756faf893239977a822143160065252d4302a4f25ff8e439f6d292d621"
    reader = ManagerHistory(root, manifest_hash)
    version, _ = reader.resolve("20261127", None, None)
    raw = reader.member(version["us_mapping_focus"])
    original = next(row for row in raw["stocks"] if row["symbol"] == "HK.00345")
    source = original["name"]["name_source"]
    assert original["name"]["name"] == "VITASOY INT'L"
    client = TestClient(create_manager_app(reader))
    route = "/api/v4/manager-workbench/days/20261127/recommendations/US_MAPPING"
    focus = client.get(route).json()["data"]
    diagnoses = client.get(route, params={"view": "diagnostics", "symbol": "HK.00345"}).json()["data"]
    for listing in (focus, diagnoses):
        row = next(row for row in listing["stocks"] if row["symbol"] == "HK.00345")
        assert row["name"] == "VITASOY INT'L" and row["name_source"] == source
    assert focus["pagination"]["total"] == len(raw["stocks"])
    normal = next(row for row in raw["stocks"] if row["symbol"] == "HK.02655")
    assert next(row for row in focus["stocks"] if row["symbol"] == "HK.02655") == normal
    detail = client.get("/api/v4/manager-workbench/stocks/HK.00345", params={
        "date": "20261127", "run_id": focus["snapshot"]["run_id"],
    })
    assert detail.status_code == 200 and detail.json()["data"]["stock"]["name"] == "VITASOY INT'L"
    assert detail.json()["data"]["stock"]["name_source"] == source
    assert original["name"]["name_source"] == source
    distinct = {**original, "name_source": {"source": "preserve"}}
    display = display_stock_name(distinct)
    assert display["name_source"] == distinct["name_source"] and display["saved_name_source"] == source
    explicit_null = {**original, "name_source": None}
    assert display_stock_name(explicit_null)["name_source"] is None
    conflict = {**distinct, "saved_name_source": {"source": "another-one"}}
    assert display_stock_name(conflict) is conflict
