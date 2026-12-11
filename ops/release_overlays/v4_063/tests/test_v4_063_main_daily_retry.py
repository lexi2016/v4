from datetime import datetime
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pytest

from contracts.runtime_tasks import A_DAILY_PANEL_SLOTS, DispatchMode, DispatchRequest
from infrastructure.scheduling import executor_registry
from infrastructure.scheduling.execution_ledger import ExecutionLedger
from ops import run_v4_macos_scheduler as scheduler
from ops.macos_research_panel_daily_gate import run_lanes
from ops.run_scheduled_slot import _catalog_for_slot
from ops.run_v4_macos_scheduler_daemon import SlotProcessLanes

DAY = "20261211"


def time_at(slot):
    return datetime.strptime(DAY + slot, "%Y%m%d%H%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))


def request_at(slot):
    return DispatchRequest(DAY, DAY, DAY, slot, DispatchMode.LIVE)


@pytest.mark.parametrize("slot", ("1540", "1610", "1630"))
def test_exact_failure_remains_retryable_and_tampered_receipt_is_rejected(tmp_path, monkeypatch, slot):
    def not_ready(_date):
        raise ValueError("OFFICIAL_DAILY_SOURCE_NOT_READY")

    run_lanes(target_date=DAY, receipt_root=tmp_path, a_runner=not_ready, hk_runner=not_ready, lane="A")
    for key, path in {"V4_RESEARCH_PANEL_RECEIPT_ROOT": tmp_path,
                      "V4_RESEARCH_PANEL_A_SELECTOR_POINTER": tmp_path / "selector",
                      "V4_RESEARCH_PANEL_A_BACKTEST_POINTER": tmp_path / "backtest"}.items():
        monkeypatch.setenv(key, str(path))
    monkeypatch.setattr(executor_registry, "shanghai_now", lambda: time_at(slot))
    registry = object.__new__(executor_registry.FixedExecutorRegistry)
    registry._active_workload_id = None
    registry._check_a_daily_physical_space = lambda: None
    invoked = []
    registry._research_panel_daily = lambda request, *, lane: invoked.append((request.slot, lane)) or {"status": "SUCCEEDED"}
    assert registry._run_a_daily_source(request_at(slot))["status"] == "SUCCEEDED"
    receipt = tmp_path / f"a-{DAY}.json"
    payload = json.loads(receipt.read_bytes())
    receipt.write_text(json.dumps({**payload, "target_date": "20261210"}))
    with pytest.raises(executor_registry.WorkloadExecutionError) as refused:
        registry._run_a_daily_source(request_at(slot))
    assert refused.value.result["stderr"] == "A_DAILY_RETRY_REQUIRES_EXACT_DATED_FAILED_RECEIPT"
    assert invoked == [(slot, "A")]


def test_1630_admission_preserves_1640_and_a_long_lane(tmp_path, monkeypatch):
    from ops import run_scheduled_slot
    from infrastructure.scheduling.catalog import load_workload_catalog

    main_root = Path(os.environ["V4_063_MAIN_BASELINE"])
    catalog = load_workload_catalog(main_root / "contracts/runtime_workloads.json")
    monkeypatch.setattr(run_scheduled_slot, "load_workload_catalog", lambda: catalog)
    assert _catalog_for_slot("1640") == catalog
    base_rows = {item.workload_id: item for item in catalog.workloads}
    extended_rows = {item.workload_id: item for item in _catalog_for_slot("1630").workloads}
    assert set(extended_rows) == set(base_rows)
    assert set(extended_rows.pop("research_panel_daily_a").slots) == set(A_DAILY_PANEL_SLOTS)
    base_rows.pop("research_panel_daily_a")
    assert extended_rows == base_rows
    assert scheduler.resolve_due_slot(ledger_root=tmp_path, now=time_at("1630"))["slot"] == "1630"
    assert SlotProcessLanes.lane("1630") == SlotProcessLanes.lane("1640") == "A_LONG"
    assert SlotProcessLanes.lane("1608") == "DEFAULT"


def test_actual_a_child_binding_and_inherited_seatbelt(tmp_path, monkeypatch):
    denied_probe = os.environ.get("V4_063_DENIED_PROBE")
    main_root = os.environ.get("V4_063_MAIN_BASELINE")
    if not denied_probe or not main_root:
        pytest.skip("requires the dedicated V4-063 Seatbelt profile")
    fixture_ops = tmp_path / "ops"
    fixture_ops.mkdir()
    (fixture_ops / "__init__.py").touch()
    (fixture_ops / "macos_research_panel_daily.py").write_text(
        "from pathlib import Path\nimport json, os, socket, sys\n"
        "context = json.loads(os.environ['V4_NATURAL_DISPATCH_CONTEXT_JSON'])\n"
        "assert context['dispatcher_pid'] == os.getppid() and context['slot'] == '1630'\n"
        "assert sys.executable == os.environ['V4_063_EFFECTIVE_PYTHON']\n"
        "assert sys.argv[sys.argv.index('--date') + 1] == context['business_date']\n"
        "calls = [lambda: socket.create_connection(('127.0.0.1', 1), timeout=1), "
        "lambda: Path(os.environ['V4_063_DENIED_PROBE']).write_text('unexpected')]\n"
        "for call in calls:\n"
        "    try: call()\n"
        "    except PermissionError: pass\n"
        "    else: sys.exit(91)\n"
        "print(json.dumps(dict(lanes={'A': {'status': 'FAILED'}}, boundary='INHERITED')))\n"
        "sys.exit(7)\n"
    )
    for suffix in ("RECEIPT_ROOT", "A_TDX_ROOT", "HK_TDX_ROOT", "A_SYNC_SCRIPT",
                   "A_FORMULA_SCRIPT", "A_SEED_PANEL", "A_DATA_ROOT", "A_SELECTOR_POINTER",
                   "A_BACKTEST_POINTER", "A_SELECTOR_SEED", "A_BACKTEST_SEED",
                   "A_CONTRACT_CSV", "A_CANONICAL_FORMULA", "A_RETURN_ROOT",
                   "HK_UPDATER_SCRIPT", "HK_ASSET_ROOT"):
        monkeypatch.setenv(f"V4_RESEARCH_PANEL_{suffix}", str(tmp_path))
    monkeypatch.setenv("V4_DAEMON_MODE", "persistent-minute")
    monkeypatch.setenv("V4_063_EFFECTIVE_PYTHON", sys.executable)
    ledger = ExecutionLedger(tmp_path / "ledger")
    monkeypatch.setenv("V4_DISPATCH_LEDGER_ROOT", str(ledger.root))
    registry = executor_registry.FixedExecutorRegistry(tmp_path, repo_root=tmp_path)
    request = request_at("1630")

    with pytest.raises(executor_registry.WorkloadExecutionError) as unbound:
        registry._research_panel_daily(request, lane="A")
    assert unbound.value.result["reason"] == "A_DAILY_SUPERVISED_DISPATCH_CONTEXT_UNVERIFIED"

    from infrastructure.scheduling.catalog import load_workload_catalog
    catalog = load_workload_catalog(Path(main_root) / "contracts/runtime_workloads.json")
    workload = next(row for row in catalog.workloads if row.workload_id == "research_panel_daily_a")
    dispatch = ledger.try_claim_dispatch(request)
    assert dispatch.acquired
    assert ledger.try_claim_workload(request, workload, run_id=dispatch.run_id).acquired
    with pytest.raises(executor_registry.WorkloadExecutionError) as child:
        registry._research_panel_daily(request, lane="A")
    assert child.value.result["exit_code"] == 7
    assert child.value.result["source_result"]["boundary"] == "INHERITED"
    claim = ledger.root / dispatch.relative_path
    original = json.loads(claim.read_bytes())
    claim.write_text(json.dumps({**original, "pid": os.getpid() + 1}))
    with pytest.raises(executor_registry.WorkloadExecutionError) as mismatched:
        registry._research_panel_daily(request, lane="A")
    assert mismatched.value.result["natural_dispatch_provenance_error"] == "DISPATCH_CLAIM_IDENTITY_CONFLICT"


@pytest.mark.parametrize("slot", ("1540", "1610", "1630"))
def test_real_os_per_slot_exit_observation(tmp_path, slot):
    fixture_ops = tmp_path / "ops"
    fixture_ops.mkdir()
    (fixture_ops / "__init__.py").touch()
    (fixture_ops / "run_v4_macos_scheduler.py").write_text(
        "import json, os, sys\n"
        "slot = sys.argv[sys.argv.index('--slot') + 1]\n"
        "date = sys.argv[sys.argv.index('--date') + 1]\n"
        "os.fstat(int(os.environ['V4_SCHEDULER_LANE_FD']))\n"
        "assert os.environ['V4_SCHEDULER_LANE_NAME'] == 'A_LONG'\n"
        "code = 1 if slot == '1540' else 0\n"
        "print(json.dumps(dict(status='FAILED' if code else 'SUCCEEDED', "
        "slot=slot, business_date=date, run_id='a' * 32)))\n"
        "sys.exit(code)\n"
    )
    ledger_root = tmp_path / "ledger"
    lanes = SlotProcessLanes(["--ledger-root", str(ledger_root)], release_id="fixture", clock=lambda: time_at(slot))
    lanes.app_root = tmp_path
    lanes.enqueue(DAY, slot, time_at(slot))
    lanes.pulse(time_at(slot))
    job = lanes.active["A_LONG"]
    process = job["child"]
    process.wait(timeout=5)
    lanes.pulse(time_at(slot), dispatch=False)
    records = [json.loads(path.read_bytes()) for path in
               (ledger_root / "scheduler_observations" / "live" / DAY / slot).glob("*.observation.json")]
    finished = [row for row in records if row["status"] == "FINISHED"]
    assert len(finished) == 1
    assert finished[0]["pid"] == process.pid
    assert finished[0]["return_code"] == (1 if slot == "1540" else 0)
    assert finished[0]["run_id"] == "a" * 32
