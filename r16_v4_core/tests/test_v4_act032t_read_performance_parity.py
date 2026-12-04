from hashlib import sha256

import pytest

from v4_core.composite_manifest import PublicationUnavailable
from v4_core.publications import NativePublications, _canonical_record_hashes
from v4_core.read_models.report_roles import project_report_roles, report_subject_count
from v4_core.runner.state import json_bytes


def test_publication_hashes_match_both_original_canonical_forms():
    identity = "f" * 64
    for payload in ({}, {"before": ["沪深", {"publication_id": identity}], "后": True}):
        record = {**payload, "publication_id": identity}
        assert _canonical_record_hashes(record) == (
            sha256(json_bytes(payload)).hexdigest(),
            sha256(json_bytes(record)).hexdigest(),
        )


@pytest.mark.parametrize("damage", ["content", "whitespace", "deleted", "duplicate_key"])
def test_pinned_record_rechecks_changed_raw_bytes(tmp_path, damage):
    day = "2026-12-03"
    store = NativePublications(tmp_path / "data", tmp_path / "logs")
    record = store.publish(
        day, "review", "close", {"label": "收盘复盘", "evidence": [1, 2]},
        input_sha256="a" * 64, observed_at=f"{day}T18:00:00+08:00", mode="NATURAL", run_id="proof",
    )
    root, records = store.snapshot_records(day)
    assert records == [record]
    path = store.root / "publications" / day / "review" / "close" / (record["publication_id"] + ".json")
    original = path.read_bytes()
    if damage == "content":
        path.write_bytes(json_bytes({**record, "payload": {"label": "changed"}}))
    elif damage == "whitespace":
        path.write_bytes(original.rstrip() + b" \n")
    elif damage == "duplicate_key":
        path.write_bytes(b'{"slot": "close", ' + original[1:])
    else:
        path.unlink()
    with pytest.raises(PublicationUnavailable, match="NATIVE_COMPOSITE_PRODUCT_INVALID"):
        store.snapshot_records(day, publication_id=root.publication_id)

    path.write_bytes(original)
    assert store.snapshot_records(day, publication_id=root.publication_id)[1] == [record]


def test_review_subject_count_matches_full_projection_with_duplicate_rows():
    lane = {
        "stock_research_daily": [
            {"stock_code": "000001"}, {"stock_code": "000001"}, {"stock_code": "600000"},
            {"stock_code": "600001"}, {"stock_code": "600002"},
        ],
        "stock_research_timeline": [
            {"stock_code": "000001", "stock_name": "平安银行", "title": "【研究报告】浦发银行(600000)点评", "source_type": "research_report"},
            {"stock_code": "600000", "stock_name": "浦发银行", "title": "【研究报告】浦发银行(600000)点评", "source_type": "research_report"},
            {"stock_code": "000001", "stock_name": "平安银行", "title": "平安银行新闻", "source_type": "news"},
            {"stock_code": "600001", "stock_name": "只在正文", "title": "【研究报告】浦发银行(600000)点评", "source_type": "research_report"},
        ],
        "zsxq_hourly": {"items": [{"code": "002500", "title": "社区讨论"}]},
    }
    projected = project_report_roles(lane)
    expected = sum(row["report_subject_eligible"] is True for row in projected["stock_research_daily"])
    assert expected == 3
    assert report_subject_count(lane) == expected
    assert all("report_subject_eligible" not in row for row in lane["stock_research_daily"])


@pytest.mark.parametrize("supplied_binding", ["matching_object", "non_object"])
def test_research_day_refuses_untrusted_hourly_archive_binding(tmp_path, supplied_binding):
    from fastapi.testclient import TestClient

    from v4_core.api.app import create_app
    from v4_core.config import V4Config

    day = "2026-12-03"
    cfg = V4Config.from_env(tmp_path, api_port=18875, enable_native_workflows=True)
    store = NativePublications(cfg.data_dir, cfg.logs_dir)
    invalid = store.publish(
        day, "research", "day", {"status": "READY", "unvalidated_field": "should remain hidden"},
        input_sha256="a" * 64, observed_at=f"{day}T18:00:00+08:00", mode="NATURAL", run_id="invalid-day-dto",
    )
    binding = (
        {"slot": "day", "payload_sha256": invalid["publication_id"]}
        if supplied_binding == "matching_object" else "not a reader-generated binding"
    )
    store.publish(
        day, "research", "1800", {"daily_archive_binding": binding},
        input_sha256="b" * 64, observed_at=f"{day}T18:00:00+08:00", mode="NATURAL", run_id="hourly",
    )
    pin = store.manifests.active().publication_id

    with TestClient(create_app(config=cfg), raise_server_exceptions=False) as client:
        response = client.get("/api/v4/research/day", params={
            "archive_date": "20261203", "publication_id": pin,
        })
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "NOT_MATERIALIZED"
    assert payload["cannot_confirm"] == ["BOUND_RESEARCH_DAY_ARCHIVE_INVALID"]
    assert payload["source_publication_id"] == invalid["publication_id"]
    assert payload["resolved_date"] is None
    assert "unvalidated_field" not in payload
