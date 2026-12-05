from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from contracts.runtime_tasks import DispatchMode, DispatchRequest
from infrastructure.research_peripheral_store import ResearchPeripheralStore
from infrastructure.scheduling.catalog import load_workload_catalog
from infrastructure.scheduling.dispatcher import dispatch_due
from infrastructure.scheduling.executor_registry import (
    FixedExecutorRegistry,
    WorkloadExecutionError,
)


CATALOG_PATH = Path(__file__).resolve().parents[1] / "contracts" / "runtime_workloads.json"
HOURLY_SLOTS = tuple(f"{hour:02d}00" for hour in range(7, 24))


def _request(slot: str, date: str = "20260815") -> DispatchRequest:
    return DispatchRequest(
        scheduled_date=date,
        business_date=date,
        target_date=date,
        slot=slot,
        mode=DispatchMode.LIVE,
    )


def _runner(calls: list[list[str]], *, collect_status: str = "READY_WITH_RESEARCH_POOL"):
    def run(
        command: list[str], *, cwd: Path | None, timeout_seconds: int, env: dict[str, str] | None
    ) -> subprocess.CompletedProcess[str]:
        del cwd, timeout_seconds, env
        calls.append(command)
        module = command[2]
        if module == "ops.run_zsxq_hourly_delta":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps({"status": "READY", "topic_count": 75}),
                stderr="",
            )
        if module == "ops.collect_hourly_research_input":
            return subprocess.CompletedProcess(
                command,
                0 if collect_status == "READY_WITH_RESEARCH_POOL" else 1,
                stdout=json.dumps(
                    {
                        "status": collect_status,
                        "row_count": 257 if collect_status == "READY_WITH_RESEARCH_POOL" else 0,
                    }
                ),
                stderr="",
            )
        if module == "ops.run_hourly_research":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "status": "READY",
                        "row_count": 257,
                        "source_slot": "0830",
                        "research_date": "20260815",
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"status": "READY"}),
            stderr="",
        )

    return run


def test_hourly_catalog_has_natural_day_every_hour_and_weekend_dry_run_selection():
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")

    assert hourly.slots == HOURLY_SLOTS
    assert hourly.run_policy.value == "NATURAL_DAY"
    for slot in HOURLY_SLOTS:
        receipt = dispatch_due(
            _request(slot, date="20260816"),
            catalog,
            lambda *_args: pytest.fail("dry-run must not execute a workload"),
            dry_run=True,
        )
        assert receipt.status == "DRY_RUN_SELECTED"
        assert "hourly_research" in receipt.selected_workload_ids


def test_hourly_research_refreshes_paginated_zsxq_before_building_the_slot():
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    calls: list[list[str]] = []
    registry = FixedExecutorRegistry(
        data_root=Path("/tmp/v35-hourly-research-test-data"),
        repo_root=Path("/tmp/v35-hourly-research-test-repo"),
        runner=_runner(calls),
    )

    result = registry(hourly, _request("1800"), None)

    assert result["status"] == "SUCCEEDED"
    assert result["workload_id"] == "hourly_research"
    assert result["modules"] == [
        "ops.run_zsxq_hourly_delta",
        "ops.collect_hourly_research_input",
        "ops.run_hourly_research",
    ]
    assert [command[2] for command in calls if command[2] != "ops.materialize_research_peripherals"] == result["modules"]
    foreground = next(command for command in calls if command[2] == "ops.run_hourly_research")
    assert foreground[foreground.index("--slot") + 1] == "1800"


def test_hourly_research_runs_bounded_pdf_continuation_after_success_without_changing_main_status(tmp_path):
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    data_root = tmp_path / "data"
    status_path = (
        data_root
        / "research_module/runtime_outputs/zsxq_hourly/20260815/1800/"
        "v35_zsxq_hourly_status_20260815_1800.json"
    )
    status_path.parent.mkdir(parents=True)
    status_path.write_text(
        json.dumps({
            "trade_date": "20260815",
            "slot": "1800",
            "latest_run_id": "20260815_180000_123456789",
            "fetch_ok": True,
            "status": "READY",
        }),
        encoding="utf-8",
    )
    calls: list[tuple[list[str], int]] = []

    def runner(command, *, cwd, timeout_seconds, env):
        del cwd, env
        calls.append((command, timeout_seconds))
        module = command[2]
        if module == "ops.run_zsxq_hourly_delta":
            payload = {"status": "PARTIAL", "processed_document_count": 1, "pending_total": 2} if "--pdf-only" in command else {"status": "READY"}
        elif module == "ops.collect_hourly_research_input":
            payload = {"status": "READY_WITH_RESEARCH_POOL", "row_count": 12}
        elif module == "ops.run_hourly_research":
            payload = {"status": "READY", "row_count": 12}
        else:
            payload = {"status": "READY"}
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    registry = FixedExecutorRegistry(
        data_root=data_root,
        repo_root=Path("/tmp/v35-hourly-research-test-repo"),
        runner=runner,
    )

    result = registry(hourly, _request("1800"), None)

    assert result["status"] == "SUCCEEDED"
    assert result["exit_code"] == 0
    assert result["pdf_ingestion"]["status"] == "PARTIAL"
    assert result["pdf_ingestion"]["processed_document_count"] == 1
    pdf_call, timeout_seconds = calls[-1]
    assert pdf_call[2] == "ops.run_zsxq_hourly_delta"
    assert "--pdf-only" in pdf_call
    assert pdf_call[pdf_call.index("--source-run-id") + 1] == "20260815_180000_123456789"
    assert pdf_call[pdf_call.index("--pdf-limit") + 1] == "1"
    assert pdf_call[pdf_call.index("--pdf-time-budget-seconds") + 1] == "180"
    assert timeout_seconds == 290


def _publish_exact_peripherals(data_root: Path, trade_date: str) -> None:
    store = ResearchPeripheralStore(data_root)
    common = {
        "schema_version": "v3_5.research_peripheral.v1",
        "trade_date": trade_date,
        "status": "CANNOT_CONFIRM",
        "fetched_at": "2026-08-15T12:00:00+08:00",
        "raw_item_count": 0,
        "item_count": 0,
        "overview": [],
        "details": [],
        "items": [],
        "cannot_confirm": ["UPSTREAM_TEMPORARILY_UNAVAILABLE"],
        "write_policy": "read_only",
        "recommendation_status": "RESEARCH_ONLY",
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    store.publish(
        {
            **common,
            "source": "external_finance",
            "source_url": "https://news.google.com/rss/search",
        }
    )
    store.publish(
        {
            **common,
            "source": "ai_news",
            "source_url": "https://aihot.example.test/",
        }
    )


def test_hourly_research_reuses_verified_exact_date_peripherals_after_refresh_timeout(tmp_path):
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    data_root = tmp_path / "data"
    _publish_exact_peripherals(data_root, "20260815")
    calls: list[list[str]] = []

    def runner(command, *, cwd, timeout_seconds, env):
        del cwd, env
        calls.append(command)
        if command[2] == "ops.materialize_research_peripherals":
            raise subprocess.TimeoutExpired(command, timeout_seconds)
        return _runner([])(command, cwd=None, timeout_seconds=timeout_seconds, env=None)

    registry = FixedExecutorRegistry(
        data_root=data_root,
        repo_root=tmp_path / "repo",
        runner=runner,
    )

    result = registry(hourly, _request("1800"), None)

    assert result["status"] == "SUCCEEDED"
    assert result["degraded_inputs"]["reason"] == "PERIPHERAL_RECEIPTS_AT_DISPATCH"
    sources = result["degraded_inputs"]["sources"]
    assert {source["source"] for source in sources} == {"ai_news", "external_finance"}
    assert all(source["fetched_at"] == "2026-08-15T12:00:00+08:00" for source in sources)
    assert all(len(source["payload_sha256"]) == 64 for source in sources)
    assert [command[2] for command in calls if command[2] != "ops.materialize_research_peripherals"] == [
        "ops.run_zsxq_hourly_delta",
        "ops.collect_hourly_research_input",
        "ops.run_hourly_research",
    ]


def test_hourly_research_reports_absent_peripherals_when_owner_times_out(tmp_path):
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")

    def runner(command, *, cwd, timeout_seconds, env):
        if command[2] == "ops.materialize_research_peripherals":
            raise subprocess.TimeoutExpired(command, timeout_seconds)
        return _runner([])(command, cwd=cwd, timeout_seconds=timeout_seconds, env=env)

    registry = FixedExecutorRegistry(
        data_root=tmp_path / "data",
        repo_root=tmp_path / "repo",
        runner=runner,
    )

    result = registry(hourly, _request("1800"), None)
    assert result["status"] == "SUCCEEDED"
    sources = result["degraded_inputs"]["sources"]
    assert len(sources) == 2
    assert all(source["status"] == "CANNOT_CONFIRM" for source in sources)
    assert all(source["cannot_confirm"] == ["PERIPHERAL_RECEIPT_ABSENT"] for source in sources)


def test_hourly_research_fails_closed_when_same_day_source_is_missing():
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    calls: list[list[str]] = []
    registry = FixedExecutorRegistry(
        data_root=Path("/tmp/v35-hourly-research-test-data"),
        repo_root=Path("/tmp/v35-hourly-research-test-repo"),
        runner=_runner(calls, collect_status="FAILED"),
    )

    with pytest.raises(WorkloadExecutionError):
        registry(hourly, _request("1800"), None)

    assert [command[2] for command in calls if command[2] != "ops.materialize_research_peripherals"] == [
        "ops.run_zsxq_hourly_delta",
        "ops.collect_hourly_research_input",
    ]


def test_hourly_research_records_verified_artifact_but_requires_zsxq_refresh_retry(tmp_path):
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    calls: list[list[str]] = []

    def runner(command, *, cwd, timeout_seconds, env):
        del cwd, timeout_seconds, env
        calls.append(command)
        module = command[2]
        if module == "ops.run_zsxq_hourly_delta":
            return subprocess.CompletedProcess(
                command,
                1,
                stdout=json.dumps(
                    {
                        "status": "CANNOT_CONFIRM",
                        "reason": "MCP transport: lookup mcp.zsxq.com: no such host",
                    }
                ),
                stderr="",
            )
        if module == "ops.collect_hourly_research_input":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "status": "READY_WITH_RESEARCH_POOL",
                        "row_count": 575,
                        "source_path": "research/incoming/20260815/0900.json",
                    }
                ),
                stderr="",
            )
        if module == "ops.run_hourly_research":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "status": "SUCCEEDED",
                        "runtime_status": "READY_WITH_RESEARCH_POOL",
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"status": "READY"}),
            stderr="",
        )

    registry = FixedExecutorRegistry(
        data_root=tmp_path / "data",
        repo_root=tmp_path / "repo",
        runner=runner,
    )

    with pytest.raises(WorkloadExecutionError) as error:
        registry(hourly, _request("0900"), None)

    result = error.value.result
    assert result["status"] == "FAILED"
    assert result["reason"] == "RESEARCH_SOURCE_REFRESH_RETRY_REQUIRED"
    assert result["retryable_sources"] == ["zsxq"]
    assert result["hourly_artifact_status"] == "SUCCEEDED"
    assert result["zsxq_degraded_input"] == {
        "reason": "ZSXQ_REFRESH_FAILED_REUSED_VERIFIED_SAME_DAY_INPUT",
        "refresh_exit_code": 1,
        "fallback_row_count": 575,
        "fallback_source_path": "research/incoming/20260815/0900.json",
    }
    assert [command[2] for command in calls if command[2] != "ops.materialize_research_peripherals"] == [
        "ops.run_zsxq_hourly_delta",
        "ops.collect_hourly_research_input",
        "ops.run_hourly_research",
    ]


def test_hourly_research_refresh_failure_stays_closed_without_verified_same_day_rows(
    tmp_path,
):
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    calls: list[list[str]] = []

    def runner(command, *, cwd, timeout_seconds, env):
        del cwd, timeout_seconds, env
        calls.append(command)
        module = command[2]
        if module == "ops.run_zsxq_hourly_delta":
            return subprocess.CompletedProcess(
                command,
                1,
                stdout=json.dumps({"status": "CANNOT_CONFIRM", "reason": "DNS failure"}),
                stderr="",
            )
        if module == "ops.collect_hourly_research_input":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps({"status": "READY_EMPTY", "row_count": 0}),
                stderr="",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"status": "READY"}),
            stderr="",
        )

    registry = FixedExecutorRegistry(
        data_root=tmp_path / "data",
        repo_root=tmp_path / "repo",
        runner=runner,
    )

    with pytest.raises(WorkloadExecutionError) as caught:
        registry(hourly, _request("0900"), None)

    assert caught.value.result["reason"] == "ZSXQ_REFRESH_FAILED_NO_VERIFIED_SAME_DAY_INPUT"
    assert [command[2] for command in calls if command[2] != "ops.materialize_research_peripherals"] == [
        "ops.run_zsxq_hourly_delta",
        "ops.collect_hourly_research_input",
    ]


def test_hourly_research_passes_versioned_recovery_input_to_the_transformer(tmp_path):
    catalog = load_workload_catalog(CATALOG_PATH)
    hourly = next(row for row in catalog.workloads if row.workload_id == "hourly_research")
    calls: list[list[str]] = []

    def runner(command, *, cwd, timeout_seconds, env):
        del cwd, timeout_seconds, env
        calls.append(command)
        module = command[2]
        if module == "ops.collect_hourly_research_input":
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "status": "READY_WITH_RESEARCH_POOL",
                        "row_count": 575,
                        "source_path": "research/incoming/20260815/1000.recovery-abcd.json",
                        "recovery": True,
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"status": "READY"}),
            stderr="",
        )

    data_root = tmp_path / "data"
    registry = FixedExecutorRegistry(
        data_root=data_root,
        repo_root=tmp_path / "repo",
        runner=runner,
    )

    result = registry(hourly, _request("1000"), None)

    assert result["status"] == "SUCCEEDED"
    run_command = next(command for command in calls if command[2] == "ops.run_hourly_research")
    assert run_command[run_command.index("--source") + 1] == str(
        data_root / "research/incoming/20260815/1000.recovery-abcd.json"
    )


def test_independent_0830_registration_remains_retired_and_non_dispatchable():
    catalog = load_workload_catalog(CATALOG_PATH)
    registration = next(
        row
        for row in catalog.task_registrations
        if row.legacy_task_id == "OpeningAdvisorV3_0830_ZsxqResearch"
    )

    assert registration.status == "RETIRED_BY_EXACT_CATALOG_OWNER"
    assert registration.enabled is False
    assert registration.execution_allowed is False
