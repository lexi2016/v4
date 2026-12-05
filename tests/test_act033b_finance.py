from __future__ import annotations

import json
import os
import subprocess
import sys
from threading import Event
from time import monotonic

import pytest

from contracts.runtime_tasks import DispatchMode, DispatchRequest
from infrastructure.data_store import _sha256
from infrastructure.owned_io import SafeRoot
from infrastructure.research_peripheral_store import ResearchPeripheralStore
from infrastructure.scheduling._executor_registry_parts import research_materials
from infrastructure.scheduling.executor_registry import FixedExecutorRegistry, _default_runner
from ops import materialize_research_peripherals as peripherals


_TRADE_DATE = "20261204"
_CHILD = "ops.materialize_research_peripherals"


def test_hourly_publishes_while_owner_child_stalls_then_reaps_it(tmp_path):
    requests = []
    source_store = ResearchPeripheralStore(tmp_path)
    before_cutoff = peripherals.build_external_finance_payload(
        _TRADE_DATE, fetched_at="2026-12-04T09:50:00+08:00", subscriptions=(),
    )
    source_store.publish(before_cutoff)
    after_cutoff = peripherals.build_ai_news_payload(
        _TRADE_DATE, fetched_at="2026-12-04T10:02:00+08:00", page_html="",
    )
    source_store.publish(after_cutoff)
    child_started = Event()
    child_pid_path = tmp_path / "owner-child.pid"

    def runner(command, *, cwd, timeout_seconds, env):
        module = command[2]
        requests.append(module)
        if module == _CHILD:
            assert "--owner-refresh" in command
            assert timeout_seconds == 9
            child_started.set()
            return _default_runner(
                [sys.executable, "-B", "-c",
                 "import os,sys,time; from pathlib import Path; "
                 "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)",
                 str(child_pid_path)],
                cwd=cwd, timeout_seconds=timeout_seconds, env=env,
            )
        if module == "ops.collect_hourly_research_input":
            assert child_started.wait(1.0)
            assert not research_materials._peripheral_refresh.done()
            payload = {"status": "READY_WITH_RESEARCH_POOL", "row_count": 1}
        elif module == "ops.run_hourly_research":
            assert not research_materials._peripheral_refresh.done()
            payload = {"status": "READY"}
        else:
            assert module == "ops.run_zsxq_hourly_delta"
            payload = {"status": "READY"}
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    request = DispatchRequest(_TRADE_DATE, _TRADE_DATE, _TRADE_DATE, "1000", DispatchMode.LIVE)
    registry = FixedExecutorRegistry(tmp_path, runner=runner)
    started = monotonic()
    result = registry._hourly_research_materials(request)
    main_wall_seconds = monotonic() - started
    owner_future = research_materials._peripheral_refresh
    assert main_wall_seconds < 2
    assert result["status"] == "SUCCEEDED"
    assert result["peripheral_refresh"]["status"] == "STARTED"
    repeat = research_materials._start_peripheral_refresh(registry, request)
    assert repeat["status"] == "ALREADY_RUNNING"
    assert requests.count(_CHILD) == 1
    assert "ops.run_hourly_research" in requests
    sources = {source["source"]: source for source in result["degraded_inputs"]["sources"]}
    assert sources["external_finance"]["payload_sha256"] == _sha256(before_cutoff)
    assert sources["ai_news"] == {
        "source": "ai_news", "status": "CANNOT_CONFIRM", "item_count": 0,
        "cannot_confirm": ["PERIPHERAL_RECEIPT_OUTSIDE_SLOT_CUTOFF"],
    }
    assert owner_future.result(timeout=10)["status"] == "TIMEOUT"
    owner_wall_seconds = monotonic() - started
    child_pid = int(child_pid_path.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)
    print(json.dumps({
        "case": "hourly_publish_while_owner_stalled",
        "main_return_seconds": round(main_wall_seconds, 6),
        "owner_timeout_and_reap_seconds": round(owner_wall_seconds, 6),
        "owner_process_reaped": True,
        "verified_payload_sha256": sources["external_finance"]["payload_sha256"],
        "receipt_after_cutoff_excluded": True,
        "parallel_owner_calls": requests.count(_CHILD),
    }))


def test_peripheral_scheduler_does_not_start_live_refresh_in_replay(tmp_path):
    request = DispatchRequest(_TRADE_DATE, _TRADE_DATE, _TRADE_DATE, "1000", DispatchMode.REPLAY)
    registry = FixedExecutorRegistry(tmp_path)
    assert research_materials._start_peripheral_refresh(registry, request) == {"status": "NOT_STARTED_NONLIVE"}


def test_owner_cli_cannot_start_second_publisher(tmp_path, capsys, monkeypatch):
    def fail_if_fetching(*args, **kwargs):
        pytest.fail("the competing owner reached the publisher")

    monkeypatch.setattr(peripherals, "materialize_external_finance", fail_if_fetching)
    with SafeRoot(tmp_path).kernel_lock("research/peripherals/.scheduled-refresh.lock", timeout=0):
        exit_code = peripherals.main([
            "--data-root", str(tmp_path), "--trade-date", _TRADE_DATE,
            "--source", "both", "--reuse-existing", "--owner-refresh",
        ])
    assert exit_code == 3
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "PERIPHERAL_OWNER_REFRESH_ALREADY_RUNNING"
    assert receipt["production_allowed"] is False
    assert receipt["buy_gate_updated"] is False
    assert receipt["orders_sent"] is False
