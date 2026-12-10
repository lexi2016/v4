"""Exercise one existing acquisition owner under verified quota and release responses."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


CODES = tuple(f"HK.{index:05d}" for index in range(1, 101))


def replay(case, root):
    from stage_center.hk_stage8.rtdata import _fetch_hk_stage8_rtdata, _persist_stage8_rtdata_capture

    class QuoteContext:
        def __init__(self):
            self.own = {CODES[0]} if case == "preexisting_owner" else set()
            self.original = self.own.copy()
            self.limit = 15 if case == "dynamic_remainder" else 30
            self.subscribe_batches = []
            self.unsubscribe_batches = []
            self.now = 0.0
            self.closed = False

        def clock(self):
            return self.now

        def query_subscription(self, is_all_conn=True):
            assert not is_all_conn
            self.now += 0.01
            if case == "late_quota":
                self.now = 61.0
            if case == "invalid_quota":
                return 0, {"remain": True, "total_used": 70, "own_used": 0, "sub_list": {}}
            if case == "unknown_after_timeout" and self.subscribe_batches:
                return -1, "gateway observation unavailable after negative ACK"
            return 0, {"total_used": 100 - self.limit + len(self.own), "remain": self.limit - len(self.own),
                       "own_used": len(self.own), "sub_list": {"RT_DATA": sorted(self.own)}}

        def subscribe(self, codes, categories, subscribe_push):
            self.now += 0.01
            assert categories == ["RT_DATA"] and subscribe_push is False
            self.subscribe_batches.append(tuple(codes))
            if len(self.own | set(codes)) > self.limit:
                return -1, "insufficient quota"
            self.own.update(codes)
            if case in {"ambiguous_ack", "unknown_after_timeout"} and len(self.subscribe_batches) == 1:
                return -1, "SDK ACK timed out, server applied request"
            return 0, None

        def get_rt_data(self, code):
            self.now += 0.01
            assert code in self.own
            return 0, [{"code": code, "time": "15:55:00", "volume": 1}]

        def unsubscribe(self, codes, categories):
            self.now += 0.01
            assert categories == ["RT_DATA"] and set(codes) <= (self.own - self.original)
            self.unsubscribe_batches.append(tuple(codes))
            if case == "mandatory_min_age":
                return -1, "minimum 60 seconds before unsubscribe"
            if case != "ack_without_release":
                self.own.difference_update(codes)
            return 0, None

        def close(self):
            self.closed = True

    context = QuoteContext()
    fetched = _fetch_hk_stage8_rtdata(CODES, quote_context_factory=lambda **kwargs: context,
                                     futu_module=SimpleNamespace(RET_OK=0), clock=context.clock, deadline=60)
    assert context.closed
    assert all(1 <= len(batch) <= 30 for batch in context.subscribe_batches)
    expected_unsubs = [] if case == "unknown_after_timeout" else context.subscribe_batches
    assert context.unsubscribe_batches == expected_unsubs
    assert context.original.isdisjoint({code for batch in context.unsubscribe_batches for code in batch})
    refs = _persist_stage8_rtdata_capture(root, trade_date="20261210", stage_id="STAGE_1545_1555", codes=CODES,
        fetched=fetched, provider_started_at="2026-12-10T15:55:01+08:00",
        provider_finished_at="2026-12-10T15:55:05+08:00")
    raw = json.loads(Path(refs[0].split("=", 1)[1]).read_bytes())
    quota = [row for row in raw["provider_diagnostics"] if row["operation"] == "query_subscription"]
    cleanup = [row for row in raw["provider_diagnostics"] if row["operation"] == "unsubscribe"]
    assert quota
    if case == "unknown_after_timeout":
        assert raw["missing_codes"] == list(CODES) and fetched["completed_code_count"] == 0
        uncertain = [row for row in raw["provider_diagnostics"] if row.get("status") == "SUBSCRIPTION_OWNERSHIP_UNKNOWN"]
        assert len(uncertain) == 1 and uncertain[0]["possibly_subscribed_codes"] == list(CODES[:30])
        return
    if case in {"late_quota", "invalid_quota"}:
        assert not cleanup and not context.subscribe_batches
        assert raw["missing_codes"] == list(CODES) and fetched["completed_code_count"] == 0
        assert raw["errors"] == ["HK_STAGE8_RTDATA_ACQUISITION_DEADLINE" if case == "late_quota"
                                 else "HK_STAGE8_RTDATA_QUOTA_UNVERIFIED"]
        return
    assert cleanup
    if case in {"mandatory_min_age", "ack_without_release"}:
        assert [len(batch) for batch in context.subscribe_batches] == [30]
        assert raw["missing_codes"] == list(CODES[30:])
        assert raw["errors"] and any("QUOTA" in error for error in raw["errors"])
        assert not cleanup[0]["server_quota_release_verified"]
        assert fetched["completed_code_count"] == 30
        if case == "mandatory_min_age":
            assert cleanup[0]["provider_minimum_subscription_age_seconds"] == 60
            assert cleanup[0]["return_code"] == "-1"
    else:
        assert fetched["completed_code_count"] == 100 and not raw["missing_codes"] and not raw["errors"]
        expected_batches = {"preexisting_owner": [29, 29, 1, 29, 1, 10],
                            "dynamic_remainder": [15, 15, 15, 15, 15, 15, 10]}
        assert [len(batch) for batch in context.subscribe_batches] == expected_batches.get(case, [30, 30, 30, 10])
        assert all(item["server_quota_release_verified"] for item in cleanup)
        if case == "ambiguous_ack":
            observed = [row for row in raw["provider_diagnostics"] if row.get("operation") == "subscribe"]
            assert observed[0]["return_code"] == "-1"
            assert observed[0]["gateway_confirmed_after_negative_ack"] == list(CODES[:30])


@pytest.mark.parametrize("case", ["release", "mandatory_min_age", "ack_without_release", "preexisting_owner",
                                  "dynamic_remainder", "late_quota", "invalid_quota", "ambiguous_ack", "unknown_after_timeout"])
def test_stage8_batches_use_observed_gateway_quota_and_only_retire_owned(tmp_path, case):
    app = os.environ.get("V4_V056_STAGE_REPLAY_APP")
    if not app:
        pytest.skip("requires the sealed Stage application")
    result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), case, str(tmp_path)],
        env=dict(os.environ, PYTHONPATH=str(Path(app).resolve(strict=True))), cwd=app,
        text=True, capture_output=True, timeout=25)
    assert result.returncode == 0, (result.stdout, result.stderr)


if __name__ == "__main__":
    replay(sys.argv[1], Path(sys.argv[2]))
