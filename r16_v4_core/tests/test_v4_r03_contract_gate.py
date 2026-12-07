import os
import sys
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from launch import check_18874_contract as gate


DAY, NEXT = "2026-12-07", "2026-12-08"
SHA = "a" * 64


def test_r03_gate_is_isolated_and_expectation_count_is_frozen():
    paths, _ = gate.endpoint_plan(DAY, NEXT)
    assert len(paths) == len(set(paths)) == 78  # The signed dynamic manager pin is probe 79.
    assert "/api/v4/runtime-graph/status?date=20261207" in paths
    assert "/preview/research-lane.html" in paths
    policy = gate.LocalRedirects()
    allowed = policy.redirect_request(Request(gate.BASE + "/research-panel/"), None, 307, "", {},
                                      gate.BASE + "/research-panel/workbench.html")
    assert allowed.full_url == gate.BASE + "/research-panel/workbench.html"
    for target in ("http://127.0.0.1:8873/", "https://example.com/", "http://127.0.0.1:18874@example.com/"):
        with pytest.raises(HTTPError, match="REDIRECT_OUTSIDE_ISOLATED_18874"):
            policy.redirect_request(Request(gate.BASE + "/"), None, 302, "", {}, target)


def test_signed_empty_pool_counts_but_unsigned_partial_or_other_day_does_not():
    groups = [{"pool_id": pool, "market": "A", "status": "READY_EMPTY", "pool_size": 0, "rows": [],
               "source_binding": {"signal_date": DAY, "source_sha256": SHA, "manifest_sha256": SHA,
                                  "receipt_sha256": SHA}} for pool in gate.SUBPOOLS]
    data = {**gate.SAFETY, "trade_date": NEXT, "publication_id": SHA, "pools": groups}
    assert gate.pools_check(data, DAY, NEXT)["pass"] is True
    groups[-1]["status"] = "EMPTY_VERIFIED"
    assert gate.pools_check(data, DAY, NEXT)["pass"] is True
    groups[0]["status"] = "PARTIAL_WITH_ROWS"
    groups[0]["pool_size"] = 48
    groups[1]["source_binding"]["receipt_sha256"] = None
    groups[2]["source_binding"]["signal_date"] = "2026-12-06"
    groups[3]["rows"] = [{"symbol": "600000.SH"}]
    result = gate.pools_check(data, DAY, NEXT)
    assert result["pass"] is False and result["verified_pools"] == 2


def test_eight_exact_slots_require_intact_bindings_and_the_requested_date():
    entries = [{"slot": slot, "status": "READY", "exact_rows": 14, "artifact_sha256": SHA,
                "receipt_sha256": SHA, "source_input_sha256": SHA} for slot in gate.SLOTS]
    data = {**gate.SAFETY, "archive_date": "20261207", "publication_id": SHA, "slot_matrix": entries}
    assert gate.research_check(data, DAY)["pass"] is True
    assert gate.research_check(data, NEXT)["pass"] is False
    entries[-1]["receipt_sha256"] = "placeholder"
    assert gate.research_check(data, DAY)["pass"] is False


def test_scheduled_gate_skips_another_date_without_contacting_any_service(monkeypatch, capsys):
    def must_not_call(*_args, **_kwargs):
        pytest.fail("out-of-window gate attempted an HTTP read")

    monkeypatch.setattr(gate, "run", must_not_call)
    monkeypatch.setattr("sys.argv", ["gate", "--date", "2001-01-02", "--next-session", "2001-01-03",
                                     "--window", "16:05"])
    assert gate.main() == 0
    assert "OUTSIDE_EXACT_CONTRACT_WINDOW" in capsys.readouterr().out


def test_early_gate_retains_observed_failures_without_calling_later_deliverables_due():
    checks = {key: {"pass": False} for key in ("research_day_8_slots", "announcement_200", "six_source_pools")}
    checks["http_79"] = {"pass": False, "publication_pin_available": False,
                         "count": 78, "status_counts": {"200": 78}, "errors": 0}
    assert gate.apply_window_expectations(checks, "16:05") == "PENDING_NOT_DUE"
    assert all(check["pass"] is False for check in checks.values())
    assert gate.apply_window_expectations(checks, "19:15") == "CANNOT_CONFIRM"
    assert checks["six_source_pools"]["window_state"] == "PENDING_NOT_DUE"
    assert gate.apply_window_expectations(checks, "21:30") == "CANNOT_CONFIRM"
    assert all(check["window_state"] == "CANNOT_CONFIRM" for check in checks.values())
    checks["http_79"]["status_counts"] = {"200": 77, "404": 1}
    assert gate.apply_window_expectations(checks, "16:05") == "CANNOT_CONFIRM"


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin runtime contract")
def test_rss_reads_resident_bytes_without_starting_a_child(monkeypatch):
    def must_not_exec(*_args, **_kwargs):
        pytest.fail("the macOS RSS read attempted to run ps")

    monkeypatch.setattr(gate.subprocess, "check_output", must_not_exec)
    runtime = {**gate.SAFETY, "production_switch": "NO_GO", "status": "VERIFIED",
               "serving_role": "LIVE_READONLY_18874", "pid": os.getpid(), "release_manifest_sha256": SHA}
    assert gate.rss_mib(runtime) > 0
