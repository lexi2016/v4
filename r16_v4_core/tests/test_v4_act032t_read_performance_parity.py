from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys

import pytest

from v4_core.composite_manifest import PublicationUnavailable
from v4_core.publications import NativePublications, _canonical_record_hashes
from v4_core.read_models.report_roles import project_report_roles, report_subject_count
from v4_core.runner.state import json_bytes


def _in_fresh_v4_python(script):
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-c", script], env=env,
                          capture_output=True, text=True, timeout=30)


def test_read_only_api_imports_do_not_load_workflow_or_analytics_runtimes():
    result = _in_fresh_v4_python("""
import sys
from v4_core.api.app import create_app
from v4_core.read_models import workbench_native
unexpected = {'pandas', 'numpy', 'pyarrow', 'v4_core.runner.cli',
              'v4_core.runner.workflow_owner', 'v4_core.runner.native_workbench'}
assert not (loaded := unexpected & sys.modules.keys()), sorted(loaded)
assert callable(create_app)
assert callable(workbench_native.native_daily_chart)
""")
    assert result.returncode == 0, result.stderr


def test_public_runner_and_strategy_exports_resolve_to_original_objects():
    result = _in_fresh_v4_python("""
import sys
import v4_core.runner as runner
import v4_core.strategies as strategies
assert 'v4_core.runner.cli' not in sys.modules
assert 'v4_core.strategies.workbench_score' not in sys.modules
from v4_core.runner import generate_single_plist, main
from v4_core.runner.cli import generate_single_plist as owner_plist, main as owner_main
from v4_core.strategies import RULE_VERSION, score_symbol_from_bars
from v4_core.strategies.workbench_score import RULE_VERSION as owner_rule, score_symbol_from_bars as owner_score
assert generate_single_plist is owner_plist and main is owner_main
assert RULE_VERSION == owner_rule and score_symbol_from_bars is owner_score
assert 'generate_single_plist' in runner.__all__ and 'score_symbol_from_bars' in strategies.__all__
""")
    assert result.returncode == 0, result.stderr


def test_bounded_research_response_keeps_starlette_bytes_and_headers(monkeypatch):
    import json

    from starlette.responses import JSONResponse
    from v4_core.api.routes_research import _ResearchJSONResponse

    payload = {"原文": [{"🔎": "换行\n", "negative_zero": -0.0, "small": 3e-8, "large": 2e30}],
               "values": [True, False, None], "evidence": {"_sa_retained_for_filter": "内层"}}
    expected = JSONResponse(payload, status_code=201, headers={"X-Exact-Read": "bound"})
    expected_body = expected.body

    def forbidden_whole_encode(*args, **kwargs):
        raise AssertionError("cannot encode the entire archive as one string")

    monkeypatch.setattr(json, "dumps", forbidden_whole_encode)
    response = _ResearchJSONResponse(payload, status_code=201, headers={"X-Exact-Read": "bound"})
    assert response.body == expected_body
    assert response.raw_headers == expected.raw_headers
    assert response.status_code == expected.status_code
    with pytest.raises(ValueError, match="Out of range float values"):
        _ResearchJSONResponse({"invalid": float("nan")})


def test_publication_hashes_match_both_original_canonical_forms():
    identity = "f" * 64
    for payload in ({}, {"before": ["沪深", {"publication_id": identity}], "后": True}):
        record = {**payload, "publication_id": identity}
        assert _canonical_record_hashes(record) == (
            sha256(json_bytes(payload)).hexdigest(),
            sha256(json_bytes(record)).hexdigest(),
        )


def test_native_record_verification_hashes_without_whole_object_string(monkeypatch):
    import json

    identity = "f" * 64
    payload = {
        "abc": (True, None, -0.0, 1e-10, 1e25),
        "原文": [{"publication_id": "嵌套键须保留", "quoted": "\u0000\n\t"}],
        "unknown": {"b": "尾部", "a": "始端"},
    }
    cases = [{"publication_id": identity}, {**payload, "publication_id": identity}]
    expected = [(sha256(json_bytes({key: item for key, item in record.items() if key != "publication_id"})).hexdigest(),
                 sha256(json_bytes(record)).hexdigest()) for record in cases]

    def forbid_full_encode(*args, **kwargs):
        raise AssertionError("full object encoding allocates a temporary archive string")

    monkeypatch.setattr(json, "dumps", forbid_full_encode)
    assert [_canonical_record_hashes(record) for record in cases] == expected
    with pytest.raises(ValueError, match="Out of range float values"):
        _canonical_record_hashes({"publication_id": identity, "payload": float("inf")})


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
