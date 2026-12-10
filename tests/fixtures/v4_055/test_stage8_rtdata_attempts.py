"""Fixed-batch SDK fault injection through the Stage8 acquisition owner."""
from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys

import pytest


CODES = tuple(f"HK.{x:05d}" for x in range(1, 101))


def run_case(case, raw_root):
    from stage_center.hk_stage8.rtdata import _fetch_hk_stage8_rtdata

    class Clock:
        elapsed = 0.0

        def __call__(self):
            return self.elapsed

    clock = Clock()

    class QuoteContext:
        def __init__(self):
            self.calls = []
            self.third = 0
            self.closed = False
            self.subscribed = set()

        def query_subscription(self, is_all_conn=False):
            assert is_all_conn is False
            return 0, {"total_used": len(self.subscribed), "own_used": len(self.subscribed),
                       "remain": 100 - len(self.subscribed), "sub_list": {"RT_DATA": sorted(self.subscribed)}}

        def subscribe(self, codes, categories, subscribe_push):
            assert categories == ["RT_DATA"] and subscribe_push is False
            self.calls.append(tuple(codes))
            if codes[0] == CODES[60]:
                self.third += 1
                if case == "near_deadline":
                    clock.elapsed = 31.0
                    return -1, "SDK failure with 19 seconds left"
                if case == "timeout":
                    clock.elapsed = 100.0
                    return -1, "SDK call ran past the acquisition deadline"
                if case == "permanent" or case == "third" and self.third == 1:
                    return -1, "原始订阅额度不足（85/100）"
            self.subscribed.update(codes)
            return 0, None

        def get_rt_data(self, code):
            row = {"code": code, "time": "2026-12-10 15:54:00", "volume": 10, "turnover": 40, "cur_price": 10.0}
            return 0, [dict(row), row] if case == "duplicate" else [row]

        def unsubscribe(self, codes, categories):
            assert categories == ["RT_DATA"] and set(codes) <= self.subscribed
            self.subscribed.difference_update(codes)
            return 0, None

        def close(self):
            self.closed = True

    class SDK:
        RET_OK = 0

        class SubType:
            RT_DATA = "RT_DATA"

    context = QuoteContext()
    result = _fetch_hk_stage8_rtdata(CODES, futu_module=SDK, quote_context_factory=lambda **_: context,
                                   clock=clock, deadline=50.0)
    assert context.closed
    lengths = list(map(len, context.calls))
    first_pass = [30, 30, 30] if case in {"timeout", "near_deadline"} else [30, 30, 30, 10]
    assert lengths == first_pass + ([30] if case in {"third", "permanent"} else [])
    third = [row for row in result["provider_diagnostics"]
             if row.get("batch") == 3 and row["operation"] == "subscribe"]
    assert all(row["codes"] == list(CODES[60:90]) for row in third)
    if case in {"third", "permanent"}:
        assert [row["return_code"] for row in third] == (["-1", "0"] if case == "third" else ["-1", "-1"])
        assert third[0]["message"] == "原始订阅额度不足（85/100）"
    if case in {"third", "duplicate"}:
        assert len(result["rows"]) == 100
        assert result["errors"] == result["missing_codes"] == ()
    elif case in {"timeout", "near_deadline"}:
        assert result["missing_codes"] == CODES[60:]
        assert "HK_STAGE8_RTDATA_ACQUISITION_DEADLINE" in result["errors"]
    else:
        assert result["missing_codes"] == CODES[60:90]
        assert "HK_STAGE8_RTDATA_SUBSCRIBE_FAILED:batch=3" in result["errors"]
    if case == "duplicate":
        assert len(result["raw_rows"]) == 200
        assert result["duplicate_rows"] == 100
        verify_persisted_capture(result, raw_root)
    diagnostics = result["provider_diagnostics"]
    if any(row["operation"] == "query_subscription" for row in diagnostics):
        assert any(row.get("server_quota_release_verified") is True for row in diagnostics)
    else:
        assert any(row.get("status") == "DEFERRED_TO_CONTEXT_CLOSE" for row in diagnostics)
        assert all(row.get("server_quota_release_verified") is not True for row in diagnostics)


def verify_persisted_capture(result, raw_root):
    """Exercise the real snapshot reader, capture writer and independent re-aggregation."""
    import json
    from stage_center.hk_stage8.snapshot import _snapshot_codes_sha, _snapshot_path, _snapshot_rows_sha
    from stage_center.hk_stage8.rtdata import _persist_stage8_rtdata_capture
    from ops.verify_stage_execution import _stage8_sources

    day, stage = "20261210", "STAGE_1545_1555"
    pool_sha = "a" * 64
    rows = [{"code": code, "prev_close_price": 9.0, "last_price": 10.0,
             "turnover": 30_000_000.0, "volume_ratio": 1.5,
             "update_time": "2026-12-10 15:50:01"} for code in CODES]
    snapshot_sha = _snapshot_rows_sha(rows)
    snapshot = {"schema_version": "stage_center.hk_active_snapshot.v2", "trade_date": day,
                "stage_id": stage, "market": "HK_CONNECT", "source_role": "FUTU_HKCONNECT_FULL_SCAN",
                "pool_artifact_sha256": pool_sha, "codes": list(CODES), "codes_sha256": _snapshot_codes_sha(CODES),
                "requested_rows": 100, "returned_rows": 100, "full_coverage": True,
                "rows": rows, "snapshot_sha256": snapshot_sha, "temporal_cutoff_safe": True,
                "provider_started_at": "2026-12-10T15:50:00+08:00",
                "provider_finished_at": "2026-12-10T15:50:05+08:00",
                "captured_at": "2026-12-10T15:50:05+08:00", "cutoff_at": "2026-12-10T15:55:00",
                "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
    snapshot_path = _snapshot_path(raw_root, day, stage)
    snapshot_path.parent.mkdir(parents=True)
    snapshot_path.write_text(json.dumps(snapshot))
    os.environ["V4_RELEASE_ID"] = "v4-stage-fixture"
    os.environ["V4_RELEASE_MANIFEST_SHA256"] = "b" * 64
    capture = _persist_stage8_rtdata_capture(raw_root, trade_date=day, stage_id=stage, codes=CODES,
        fetched=result, provider_started_at="2026-12-10T15:55:05+08:00",
        provider_finished_at="2026-12-10T15:55:10+08:00")
    payload = json.loads(Path(capture[0].split("=", 1)[1]).read_bytes())
    assert payload["stage_release_manifest_sha256"] == "b" * 64
    assert len(payload["rows"]) == 100 and len(payload["raw_rows"]) == 200
    per_code = [f"stage8_rtdata_raw_row_sha256={row['code']}:{_snapshot_rows_sha([row])}" for row in result["rows"]]
    evidence = (*capture, f"active_snapshot_sha256={snapshot_sha}", *per_code)
    desc, aggregate = _stage8_sources(evidence, raw_root, day, stage, CODES, pool_sha)
    assert len(desc) == 2 and len(aggregate) == 100 and {row["volume"] for row in aggregate} == {10}
    assert any("stage8_rtdata_stage_release_manifest_sha256=" + "b" * 64 in part["evidence_entries"]
               for part in desc)


@pytest.mark.parametrize("case", ["third", "duplicate", "timeout", "permanent", "near_deadline"])
def test_stage8_rtdata_attempts(case, tmp_path):
    configured = os.environ.get("V4_STAGE_SCHEDULER_APP")
    if not configured:
        pytest.skip("requires a sealed Stage scheduler application to replay")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), case, str(tmp_path)]
    env = dict(os.environ, PYTHONPATH=str(Path(configured).resolve(strict=True)), PYTHONDONTWRITEBYTECODE="1")
    completed = subprocess.run(command, check=False, capture_output=True, text=True, env=env, timeout=50)
    assert completed.returncode == 0, completed.stderr


if __name__ == "__main__":
    run_case(sys.argv[1], Path(sys.argv[2]))
