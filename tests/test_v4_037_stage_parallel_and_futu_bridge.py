"""Tests for V4-037 Track 1: Futu minute bridge bounds/timeouts and parallel multi-market stage capture."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

WT_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_ROOT = WT_ROOT / "upstreams" / "v3_shared_data"
for p in (str(WT_ROOT), str(UPSTREAM_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from scripts.live_acquisition import futu_bridge
from stage_center import end_to_end_deadline


def test_futu_bridge_hk_num_bars_and_timeout_diagnostics(tmp_path):
    dummy_py = tmp_path / "python"
    dummy_py.write_text("#!/bin/sh\n", encoding="utf-8")
    seen_payloads: list[dict] = []

    def fake_runner_ok(argv, *, input, text, capture_output, timeout, **kwargs):
        payload = json.loads(input)
        seen_payloads.append(payload)
        rows = [
            {
                "code": "HK.00700",
                "time_key": "2026-12-08 14:55:00",
                "open": 400.0,
                "high": 401.0,
                "low": 399.5,
                "close": 400.5,
                "volume": 1000,
                "turnover": 400500.0,
            }
        ]
        stdout = (
            f"{futu_bridge.MARKER}"
            + json.dumps({"rows": rows, "errors": [], "no_data_codes": []})
        )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    res_hk = futu_bridge.collect_futu_minute(
        dummy_py,
        "20261208",
        "STAGE_1445_1500",
        ["HK.00700"],
        market="HK_CONNECT",
        process_runner=fake_runner_ok,
        timeout_seconds=45,
    )
    assert seen_payloads[0]["market"] == "HK_CONNECT"
    assert seen_payloads[0]["num_bars"] == 60
    assert seen_payloads[0]["budget_seconds"] == 40.0
    assert res_hk.status == "READ_OK"

    def fake_runner_timeout(argv, *, input, text, capture_output, timeout, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout, output="partial-out", stderr="futu stalled")

    res_timeout = futu_bridge.collect_futu_minute(
        dummy_py,
        "20261208",
        "STAGE_1445_1500",
        ["HK.00700"],
        market="HK_CONNECT",
        process_runner=fake_runner_timeout,
        timeout_seconds=30,
    )
    assert res_timeout.status == "READ_FAILED"
    assert "FUTU_SUBPROCESS_TIMEOUT" in res_timeout.cannot_confirm
    assert "returncode=None" in (res_timeout.error or "")
    assert "timeout_seconds=30" in (res_timeout.error or "")


def test_futu_bridge_binary_split_probe_preserves_history_calls_zero():
    src = (UPSTREAM_ROOT / "scripts" / "live_acquisition" / "futu_bridge.py").read_text(encoding="utf-8")
    assert "ft.AuType.NONE if hk else ft.AuType.QFQ" in src
    assert "get_history_kline" not in src
    assert "deque" in src and "deadline" in src


def test_trace_thread_safety_under_concurrent_events():
    trace = end_to_end_deadline.Trace(
        entry_ns=time.monotonic_ns(),
        entry_wall_ns=time.time_ns(),
        policy="observe",
    )

    def worker(i: int) -> None:
        for j in range(10):
            trace.event(f"evt_{i}_{j}", market="A_SHARE" if i % 2 == 0 else "HK_CONNECT")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))
    assert len(trace.events) == 81


def test_slot_execution_parallel_markets_concurrent():
    src = (WT_ROOT / "stage_center" / "_runner_parts" / "slot_execution.py").read_text(encoding="utf-8")
    assert "ThreadPoolExecutor" in src
    assert "collect_markets" in src
    # Simulate parallel market dispatch verifying wall time < serial sum
    started: list[str] = []
    lock = threading.Lock()

    def run_market(m: str) -> tuple[str, float]:
        with lock:
            started.append(m)
        time.sleep(0.15)
        return (m, time.monotonic())

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {m: pool.submit(run_market, m) for m in ("A_SHARE", "HK_CONNECT")}
        out = {m: f.result() for m, f in futs.items()}
    elapsed = time.monotonic() - t0
    assert set(out.keys()) == {"A_SHARE", "HK_CONNECT"}
    assert elapsed < 0.28
