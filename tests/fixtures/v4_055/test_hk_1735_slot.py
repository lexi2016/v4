"""Verify that 17:35 reports the waited slot PID and return code separately from SDK."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import signal
import sys

import pytest

from ops.release_overlays.v4_055 import hk_1735_slot as slot


START = datetime.fromisoformat("2026-12-11T17:35:05+08:00")


@pytest.mark.parametrize(("business_status", "child_exit", "receipt_status"), [
    ("READY", 0, "READY"), ("NOOP", 0, "NOOP"), ("NOT_READY", 3, "NOT_READY"),
    ("FAILED", 2, "FAILED"), ("READY", 2, "FAILED"), ("NOOP", 3, "FAILED"),
])
def test_waited_process_and_status_are_independent(tmp_path, business_status, child_exit, receipt_status):
    expected = {"status": business_status, "business_date": "2026-12-11", "slot": "1735"}
    receipt = slot.supervise([sys.executable, "-B", "-c", f"print({json.dumps(expected)!r}); raise SystemExit({child_exit})"],
        env={}, cwd=tmp_path, started=START, timeout=4)
    assert receipt["status"] == receipt_status
    assert receipt["slot_os_pid"] > 0 and receipt["slot_os_pid"] != os.getpid()
    assert receipt["slot_os_exit_code"] == child_exit
    assert receipt["futu_sdk_process_exit_code"] is None


def test_timed_out_child_is_reaped_real_negative_exit(tmp_path):
    result = slot.supervise([sys.executable, "-B", "-c", "import time; time.sleep(5)"],
        env={}, cwd=tmp_path, started=START, timeout=0.2)
    assert result["timed_out"] and result["status"] == "FAILED"
    assert result["slot_os_exit_code"] == -signal.SIGKILL
    assert result["child_result"]["reason"] == "SLOT_CHILD_TIMEOUT"
    assert result["futu_sdk_process_exit_code"] is None


def test_outside_natural_minute_does_not_observe():
    assert slot._slot_due(START)
    assert not slot._slot_due(datetime.fromisoformat("2026-12-11T17:34:59+08:00"))
    assert not slot._slot_due(datetime.fromisoformat("2026-12-11T17:36:00+08:00"))
