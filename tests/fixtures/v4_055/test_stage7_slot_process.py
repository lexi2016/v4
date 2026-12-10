"""Exercise waited Stage Center process exit codes independently of native/SKD scope."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sys

import pytest

from ops.release_overlays.v4_055 import stage7_slot_supervisor as slot


START = datetime.fromisoformat("2026-12-11T15:00:00+08:00")


@pytest.mark.parametrize(("child_exit", "status", "compact", "mode", "expected"), [
    (0, "NODES_COMPLETE", False, "NATURAL", 0),
    (3, "CANNOT_CONFIRM", False, "NATURAL", 3),
    (3, "CANNOT_CONFIRM", True, None, 3),
    (2, "CANNOT_CONFIRM", False, "RECOVERY", None),
])
def test_stage_slot_exit_is_literal_only_for_exact_stage(tmp_path, child_exit, status, compact, mode, expected):
    node = ({"stage_id": slot.NODE} if compact else {"node_id": slot.NODE, "dispatch_mode": mode})
    child = {"trade_date": "20261211", "status": status, "nodes": [node], "output_truncated": compact,
             "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
    program = f"import sys; assert sys.argv[1:] == ['--node', '{slot.NODE}']; print({json.dumps(child)!r}); raise SystemExit({child_exit})"
    receipt, stdout, stderr = slot.wait_stage7([sys.executable, "-B", "-c", program],
                                             env={}, cwd=tmp_path, started=START)
    assert receipt["slot_os_exit_code"] == expected
    assert receipt["stage_owner_process_pid"] != os.getpid()
    assert receipt["stage_owner_process_exit_code"] == child_exit
    assert receipt["stage_owner_result_status"] == status
    assert receipt["futu_sdk_process_exit_code"] is None
    assert stdout.strip() and not stderr


def test_stage_checker_executes_in_real_child_without_claiming_natural_scope(tmp_path):
    app = os.environ.get("V4_STAGE_SCHEDULER_APP")
    if not app:
        pytest.skip("requires a sealed Stage scheduler application")
    app = Path(app).resolve(strict=True)
    command = [sys.executable, "-B", str(app / "ops/run_stage_center_nodes.py"),
               "--config", str(app / "stage_center_tick_config.json"), "--check"]
    report, stdout, stderr = slot.wait_stage7(command, env=dict(os.environ), cwd=app, started=START)
    assert report["stage_owner_process_exit_code"] == 0, (stdout, stderr)
    assert report["stage_owner_result_status"] == "CHECK_OK"
    assert report["slot_os_exit_code"] is None


def test_stage7_process_wrapper_runs_only_the_existing_1500_minute():
    assert slot._stage7_window(START)
    assert not slot._stage7_window(datetime.fromisoformat("2026-12-11T14:59:59+08:00"))
    assert not slot._stage7_window(datetime.fromisoformat("2026-12-11T15:01:00+08:00"))
