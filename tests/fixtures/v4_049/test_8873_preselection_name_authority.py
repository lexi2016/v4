"""Run against the pinned deployed 8873 source or its isolated patch."""
from copy import deepcopy
from datetime import datetime
import hashlib
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest


DAY = "20261210"
A_CODE = "300015.SZ"
HK_ROW = {"market": "HK", "symbol": "HK.00700", "stock_name": "腾讯控股"}
A_ROW = {
    "market": "A", "symbol": "A.300015", "ts_code": A_CODE,
    "target_date": DAY, "name": "300015.SZ", "stock_name": None,
    "display_name": "300015（选）",
}


@pytest.fixture
def service(monkeypatch, tmp_path):
    from domains._preselection_parts import source_validation
    from stage_center.consumer import StageSelectionConsumer
    from upstreams.v3_shared_data.shared_data import a_share_security_master

    file_path = Path(os.environ["V49_TEST_PRESELECTION_SOURCE"])
    spec = importlib.util.spec_from_file_location("v49_test_preselection", file_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    reads = []

    def forbidden_history(*args, **kwargs):
        reads.append((args, kwargs))
        pytest.fail("preselection display reached the forbidden selector history lookup")

    monkeypatch.setattr(module, "_load_a_name_map", forbidden_history, raising=False)
    monkeypatch.setenv("V4_MANAGER_SECURITY_MASTER_ROOT", str(tmp_path))
    monkeypatch.setenv("V4_A_SHARE_HISTORY_DATA_ROOT", str(tmp_path / "unapproved-history"))
    monkeypatch.setattr(StageSelectionConsumer, "_load_a_name_authority", lambda self, day: {})
    monkeypatch.setattr(
        source_validation, "_display_name_date_role",
        lambda day, **_: (day, "EXACT_TARGET_DATE_OBSERVATION",
                          datetime(2026, 12, 11, 10, tzinfo=ZoneInfo("Asia/Shanghai"))),
    )
    return module, reads, a_share_security_master


def result_for(rows):
    return {"rows": rows, "pools": [{
        "pool_id": "test_pool", "producer_id": "v3_shared_v192_consumer_v1",
        "rows": rows,
    }]}


# The adapter exercises both real service projection entry points, including the
# legacy SHA recovery/merged-pool renderer; only the source stores are replaced.
def project(module, monkeypatch, tmp_path, rows, *, merged):
    response = result_for(deepcopy(rows))
    if not merged:
        monkeypatch.setattr(module, "preselection", lambda *a, **k: response)
        reader = module.PreselectionPoolService(SimpleNamespace(root=tmp_path),
            configured_pool_source=False, resolved_pool_source=tmp_path)
        return reader.read(DAY, 200)

    domain = module.preselection_domain
    monkeypatch.setattr(domain, "_complete_independent_pool_set", lambda pools, day: pools)
    monkeypatch.setattr(domain, "_project_independent_pools", lambda pools, day: {
        "rows": [row for pool in pools for row in pool["rows"]],
        "unified_rows": [row for pool in pools for row in pool["rows"]], "pools": pools,
    })
    monkeypatch.setattr(module, "filter_pool_rows", lambda pools: (pools, []))
    return module._preselection_response_from_pools(response["pools"], trade_date=DAY,
        limit=200, offset=0, apply_review_sources=False, name_pool_root=tmp_path)


@pytest.mark.parametrize("rows", [[A_ROW], [HK_ROW], []], ids=["all-null", "hk-only", "empty"])
def test_normal_read_no_history_and_no_false_verification(service, monkeypatch, tmp_path, rows):
    module, reads, names = service
    observed_days = []

    def missing_name(root, day):
        observed_days.append(day)
        raise names.DisplayNameObservationMissing("no signed display for test target")

    monkeypatch.setattr(names, "load_current_display_names", missing_name)
    results = [project(module, monkeypatch, tmp_path, rows, merged=False) for _ in range(3)]
    assert not reads
    assert observed_days == [DAY] * 3
    for result in results:
        assert result["display_name_authority"]["current_error"] == "no signed display for test target"
        assert result["display_name_authority"]["selector_certified"] is False
        assert result["display_name_authority"]["applied_codes"] == []
        if rows and rows[0]["market"] == "A":
            row = result["rows"][0]
            assert row["stock_name"] is None
            assert row["display_name"] == "300015（选）"
            assert "display_identity" not in row


@pytest.mark.parametrize("merged", [False, True], ids=["normal", "legacy-recovery-renderer"])
@pytest.mark.parametrize("mode", ["valid", "future", "malformed"])
def test_exact_authority_keeps_date_provenance_or_gap(service, monkeypatch, tmp_path, merged, mode):
    module, reads, names = service
    trace_sha = hashlib.sha256(b"isolated fixture").hexdigest()

    def authority(root, day):
        assert day == DAY
        if mode == "malformed":
            raise ValueError("signed name observation rejected")
        return {"300015": {
            "ts_code": A_CODE, "name": "爱尔眼科",
            "observed_at": "2026-12-10T16:00:00+08:00",
            "available_at": "2026-12-12T16:01:00+08:00" if mode == "future" else "2026-12-10T16:01:00+08:00",
            "evidence_sha256": trace_sha,
        }}, {"run_id": "isolated-fixture", "observation_date": DAY}

    monkeypatch.setattr(names, "load_current_display_names", authority)
    result = project(module, monkeypatch, tmp_path, [A_ROW], merged=merged)
    row = result["rows"][0]
    assert not reads
    if mode == "valid":
        assert (row["name"], row["stock_name"], row["display_name"]) == (
            "爱尔眼科", "爱尔眼科", "爱尔眼科（选）",
        )
        assert row["display_identity"] == {
            "ts_code": A_CODE, "source_kind": "DISPLAY_NAME_ONLY",
            "observation_date": DAY, "target_date": DAY,
            "date_role": "EXACT_TARGET_DATE_OBSERVATION",
            "observed_at": "2026-12-10T16:00:00+08:00",
            "available_at": "2026-12-10T16:01:00+08:00",
            "run_id": "isolated-fixture", "evidence_sha256": trace_sha,
            "raw_ts_code": A_CODE, "selector_certified": False, "pit_certified": False,
        }
    else:
        assert row["display_name"] == A_ROW["display_name"]
        assert "display_identity" not in row
        assert result["display_name_authority"]["applied_codes"] == []


@pytest.mark.parametrize("merged", [False, True], ids=["normal", "legacy-recovery-renderer"])
def test_old_index_entry_is_not_used_for_requested_date(service, monkeypatch, tmp_path, merged):
    import json

    module, reads, names = service
    registry = tmp_path / "assets" / "a_share_display_names"
    registry.mkdir(parents=True)
    (registry / "latest.json").write_text(json.dumps({
        "schema_version": names.DISPLAY_SCHEMA,
        "entries": {"20261208": {"run_id": "retired", "run_relative": "must-not-read"}},
    }), encoding="utf-8")
    result = project(module, monkeypatch, tmp_path, [A_ROW], merged=merged)
    assert not reads
    assert result["display_name_authority"]["current_error"] == f"display-name observation missing: {DAY}"
    assert result["display_name_authority"]["applied_codes"] == []
    assert result["rows"][0]["stock_name"] is None
    assert "display_identity" not in result["rows"][0]
