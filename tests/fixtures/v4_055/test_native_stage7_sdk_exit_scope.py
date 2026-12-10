"""Native Futu child OS exits must never populate a whole-slot OS exit."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_native_stage7_exit_scope_from_real_reaped_process(tmp_path):
    app = os.environ.get("V4_NATIVE_REPLAY_APP")
    if not app:
        pytest.skip("requires the sealed native application and Stage7 exit overlay")
    program = """
from datetime import datetime
import signal
import sys
from pathlib import Path
from v4_core.runner.native_capture import (_SnapshotBudgetExhausted, _stage7_process_exit_evidence,
                                           _wait_stage_child)
work = Path(sys.argv[1])
try:
    _wait_stage_child([sys.executable, '-c', 'import time; time.sleep(5)'], b'', cwd=work, env={}, budget=0.2)
except _SnapshotBudgetExhausted as e:
    process = {'mode': 'SEALED_SUBPROCESS', 'pid': e.worker_pid, 'reaped': e.worker_reaped,
               'process_exit_code': e.worker_exit_code}
    scopes = _stage7_process_exit_evidence(process)
    assert scopes['futu_sdk_process_exit_code'] == -signal.SIGKILL
    assert scopes['futu_sdk_process_pid'] == e.worker_pid
    assert scopes['slot_os_exit_code'] is None
    assert scopes['slot_os_exit_scope'] == 'CANNOT_CONFIRM_NATIVE_SLOT_IN_PROCESS'
else:
    raise AssertionError('a real kill and wait are required')
assert _stage7_process_exit_evidence({'process_exit_code': 0})['futu_sdk_process_exit_code'] is None
"""
    env = dict(os.environ, PYTHONPATH=str(Path(app).resolve(strict=True)), PYTHONDONTWRITEBYTECODE="1")
    run = subprocess.run([sys.executable, "-B", "-c", program, str(tmp_path)], env=env, check=False,
                         capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
