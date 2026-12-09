"""Freeze the real shared 17:30 workload's cutoff, cap and receipt disposition."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ops import run_v4_macos_scheduler_due as due
from ops import run_v4_macos_scheduler_daemon as daemon


DAY = "20261210"
ZONE = ZoneInfo("Asia/Shanghai")
SLOT = "1730"
WORKLOAD = "research_panel_runtime_evidence"


def at(hm):
    return datetime.fromisoformat(f"2026-12-10T{hm}").replace(tzinfo=ZONE)


def receipts(make, *finishes, kind="NETWORK"):
    root = make / "receipts" / "live" / DAY / SLOT
    root.mkdir(parents=True, exist_ok=True)
    for number, finish in enumerate(finishes):
        (root / f"{number}.dispatch-receipt.json").write_text(json.dumps({
            "status": "FAILED",
            "finished_at": at(finish).isoformat(),
            "failure_class": kind,
            "release_id": "previous-release",
            "upstream_fingerprint": "previous-source",
        }))
    return root


def selected(tmp_path, at_time):
    return due.resolve_due_slot(
        ledger_root=tmp_path, now=at(at_time), release_id="current-release",
        upstream_fingerprint="different-source",
        excluded_slots=frozenset(due.ALL_SLOTS) - {SLOT},
    )


def test_bound_to_only_the_1730_authority():
    assert due._slot_retry_deadline(DAY, SLOT) == at("17:44:59.999999")
    assert due._slot_retry_deadline(DAY, "1720") == at("23:59:59.999999")
    assert not due._fixed_slot_catchup_allowed(SLOT, at("17:45:00"))


def test_initial_and_two_retries_keep_backoff(tmp_path):
    assert selected(tmp_path, "17:30:00")["slot"] == SLOT
    receipts(tmp_path, "17:30:01", "17:35:02")
    assert selected(tmp_path, "17:40:01")["slot"] != SLOT
    third = selected(tmp_path, "17:40:02")
    assert third["slot"] == SLOT
    assert third["research_panel_runtime_evidence_retry"] == {
        "status": "WITHIN_RETRY_BUDGET", "workload_id": WORKLOAD, "slot": SLOT,
        "counted_attempts": 2, "max_attempts": 3, "retry_backoff_seconds": 300,
        "deadline_exclusive": at("17:45:00").isoformat(),
    }


def test_third_durable_failure_closes_typed_network_regardless_of_identity(tmp_path):
    receipts(tmp_path, "17:30:00", "17:35:00", "17:40:00")
    # Even a caller's generic override cannot grow the fixed contract.
    assert due._slot_blocks_retry(tmp_path, DAY, SLOT, moment=at("17:44:59"),
                                   max_failed_attempts=99, retry_backoff_seconds=0,
                                   upstream_fingerprint="new", release_id="new")
    result = selected(tmp_path, "17:44:59")
    assert result["slot"] != SLOT
    assert result["research_panel_runtime_evidence_retry"]["status"] == "RETRY_LIMIT_REACHED"
    assert result["research_panel_runtime_evidence_retry"]["counted_attempts"] == 3


def test_cutoff_stops_unattempted_and_retry_paths(tmp_path):
    assert selected(tmp_path, "17:44:59")["slot"] == SLOT
    for moment in ("17:45:00", "17:50:00", "21:30:00"):
        result = selected(tmp_path, moment)
        assert result["slot"] != SLOT
        assert result["research_panel_runtime_evidence_retry"]["status"] == "RETRY_DEADLINE_REACHED"
        assert result["research_panel_runtime_evidence_retry"]["counted_attempts"] == 0


def test_changed_failure_episode_does_not_reset_total_and_completion_only_is_ignored(tmp_path):
    root = receipts(tmp_path, "17:30:00", "17:35:00")
    (root / "3.dispatch-receipt.json").write_text(json.dumps({
        "status": "FAILED", "finished_at": at("17:40:00").isoformat(), "failure_class": "INPUT_MISSING",
    }))
    (root / "aux.dispatch-receipt.json").write_text(json.dumps({"completion_only": True, "status": "SUCCESS"}))
    got = selected(tmp_path, "17:44:59")["research_panel_runtime_evidence_retry"]
    assert got["status"] == "RETRY_LIMIT_REACHED"
    assert got["counted_attempts"] == 3


def test_damaged_receipt_remains_visible_and_fail_closed(tmp_path):
    root = receipts(tmp_path)
    (root / "bad.dispatch-receipt.json").write_text("invalid")
    result = selected(tmp_path, "17:36:00")
    assert result["slot"] != SLOT
    assert result["research_panel_runtime_evidence_retry"]["status"] == "CANNOT_CONFIRM"
    assert result["research_panel_runtime_evidence_retry"]["reason"] == "DISPATCH_RECEIPT_UNREADABLE"


def test_confirmed_primary_quarantines_overridden_retry(tmp_path):
    root = receipts(tmp_path)
    (root / "ok.dispatch-receipt.json").write_text(json.dumps({"status": "SUCCESS"}))
    result = selected(tmp_path, "17:36:00")
    assert result["slot"] != SLOT
    assert result["research_panel_runtime_evidence_retry"]["status"] == "DISPATCH_RECEIPT_FINAL"


def test_daemon_cycle_payload_retains_visible_disposition():
    output = daemon._dispatch_cycle_message(
        "20261210-1745", {"slot": "1740", "research_panel_runtime_evidence_retry": {
            "status": "RETRY_DEADLINE_REACHED", "workload_id": WORKLOAD,
        }}, 1, 2,
    )
    assert output["slot"] == "1740"
    assert output["research_panel_runtime_evidence_retry"]["status"] == "RETRY_DEADLINE_REACHED"
    assert output["production_allowed"] is output["buy_gate_updated"] is output["orders_sent"] is False


def test_start_reservations_bound_children_even_without_dispatch_receipts(tmp_path, monkeypatch):
    from infrastructure.scheduling.execution_ledger import ExecutionLedger

    clock = at("17:30:00")
    starts = []
    monkeypatch.setattr(daemon, "_scheduler_child_invocation", lambda *_: (["fixture-child"], {}))

    class FastFailedChild:
        pid = 1234

        def poll(self):
            return 2

        def wait(self, timeout):
            return 2

    def start(*_args, **_kwargs):
        path = tmp_path / "scheduler_observations" / "live" / DAY / SLOT
        reservations = [
            json.loads(p.read_bytes()) for p in path.glob("*.observation.json")
            if json.loads(p.read_bytes())["status"] == "START_AUTHORIZED"
        ]
        assert len(reservations) == len(starts) + 1
        starts.append(clock)
        return FastFailedChild()

    for time in ("17:30:00", "17:34:59", "17:35:00", "17:40:00", "17:44:59"):
        clock = at(time)
        runner = daemon.SlotProcessLanes(["--ledger-root", str(tmp_path)], release_id="unit",
                                        clock=lambda: clock, popen_factory=start)
        runner.enqueue(DAY, SLOT, clock)
        runner.pulse(clock)
        runner.pulse(clock)
    assert starts == [at("17:30:00"), at("17:35:00"), at("17:40:00")]
    result = selected(tmp_path, "17:44:59")
    assert result["research_panel_runtime_evidence_retry"]["status"] == "RETRY_LIMIT_REACHED"
    assert not (ExecutionLedger(tmp_path).root / "receipts").exists()


def test_start_reservation_cannot_cross_cutoff_during_durable_write(tmp_path, monkeypatch):
    from infrastructure.scheduling.execution_ledger import ExecutionLedger

    clock = at("17:44:59.999000")
    starts = []
    write = ExecutionLedger.write_scheduler_observation
    monkeypatch.setattr(daemon, "_scheduler_child_invocation", lambda *_: (["fixture-child"], {}))

    def advance(self, business_date, slot, payload):
        nonlocal clock
        result = write(self, business_date, slot, payload)
        if payload["status"] == "START_AUTHORIZED":
            clock = at("17:45:00")
        return result

    monkeypatch.setattr(ExecutionLedger, "write_scheduler_observation", advance)
    runner = daemon.SlotProcessLanes(["--ledger-root", str(tmp_path)], release_id="unit",
                                    clock=lambda: clock, popen_factory=lambda *_a, **_k: starts.append(clock))
    runner.enqueue(DAY, SLOT, clock)
    runner.pulse(clock)
    assert not starts
    output = selected(tmp_path, "17:45:00")["research_panel_runtime_evidence_retry"]
    assert output["status"] == "RETRY_DEADLINE_REACHED"
    assert output["counted_attempts"] == 1
