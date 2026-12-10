import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from v4_core.runner import native_capture


def test_sealed_sdk_result_records_the_waited_os_status(tmp_path, monkeypatch):
    sandbox = tmp_path / "sandbox-stub"
    sandbox.write_text("#!/bin/sh\nshift 2\nexec \"$@\"\n")
    sandbox.chmod(0o700)
    worker = tmp_path / "worker.py"
    worker.write_text(
        "from pathlib import Path\n"
        "import json, os, sys\n"
        "with (Path(sys.argv[3]) / 'reply.json').open('w') as stream:\n"
        f"    json.dump({{'schema': {native_capture._FUTU_WORKER_WIRE!r}, 'request_sha256': sys.argv[4], "
        "'release_manifest_sha256': sys.argv[5], 'pid': os.getpid(), 'sdk_close_returned': True, "
        "'result': [{}, {}, []], 'production_allowed': False, 'buy_gate_updated': False, "
        "'orders_sent': False}, stream)\n"
    )
    # The supported runner constructs the production sandbox profile. This stub
    # launches an offline fixture child and supplies a protocol reply with its PID.
    config = SimpleNamespace(data_dir=tmp_path / "data", logs_dir=tmp_path / "logs")
    (config.data_dir / "futu_stage_acquisition").mkdir(parents=True)
    config.logs_dir.mkdir()
    monkeypatch.setattr(native_capture, "_stage_worker_binding",
        lambda _cfg, _req: (tmp_path, worker, Path(sys.executable), sandbox, tmp_path, (), (), "a" * 64))
    monkeypatch.setattr(native_capture, "_build_stage_worker_entry", lambda *_: worker)
    value, process = native_capture._sealed_stage_pull(config, {"day": "2026-12-10"}, 5)
    assert value == [{}, {}, []]
    assert process["mode"] == "SEALED_SUBPROCESS" and process["reaped"] is True
    assert process["pid"] > 0 and process["process_exit_code"] == 0


def test_reaped_timeout_keeps_the_real_kill_status(tmp_path):
    with pytest.raises(native_capture._SnapshotBudgetExhausted) as raised:
        native_capture._wait_stage_child(
            [sys.executable, "-c", "import time; time.sleep(5)"], b"",
            cwd=tmp_path, env={}, budget=0.2,
        )
    error = raised.value
    assert error.worker_reaped is True and error.worker_still_running is False
    assert error.worker_exit_code == -signal.SIGKILL
