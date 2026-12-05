"""infrastructure.scheduling.executor_registry: research_materials (review candidate, not deployment)."""
from __future__ import annotations

import subprocess
import sys
from threading import Lock, Thread
from uuid import uuid4
from typing import Any

from domains.research_source_validation import collector_source_cutoff, strict_source_receipt_time
from infrastructure.data_store import _sha256
from ops._materialize_research_peripherals_parts.cli import OWNER_REFRESH_TIMEOUT_SECONDS

from ._namespace import read_global as _v4_global


_PERIPHERAL_MODULE = "ops.materialize_research_peripherals"
_PERIPHERAL_SOURCE_TIMEOUT_SECONDS = 2
_PERIPHERAL_REFRESH_LOCK = Lock()
_peripheral_process: subprocess.Popen | None = None


def _snapshot_peripheral_receipts(scope, data_root, trade_date, slot):
    cutoff = collector_source_cutoff(trade_date, slot)
    store = _v4_global(scope, "ResearchPeripheralStore")(data_root)
    sources = []
    for source in sorted(_v4_global(scope, "_PERIPHERAL_SOURCES")):
        descriptor = {"source": source, "status": "CANNOT_CONFIRM", "item_count": 0}
        try:
            # The normal Reader checks the dated payload, manifest and receipt digest together.
            payload = store.read_exact(trade_date, source)
        except (OSError, ValueError):
            descriptor["cannot_confirm"] = ["PERIPHERAL_RECEIPT_UNVERIFIED"]
        else:
            if payload is None:
                descriptor["cannot_confirm"] = ["PERIPHERAL_RECEIPT_ABSENT"]
            else:
                fetched_at = strict_source_receipt_time(payload.get("fetched_at"))
                if fetched_at is None or fetched_at.strftime("%Y%m%d") != trade_date or fetched_at > cutoff:
                    descriptor["cannot_confirm"] = ["PERIPHERAL_RECEIPT_OUTSIDE_SLOT_CUTOFF"]
                else:
                    descriptor.update(
                        status=payload["status"],
                        item_count=payload["item_count"],
                        cannot_confirm=payload["cannot_confirm"],
                        fetched_at=payload["fetched_at"],
                        payload_sha256=_sha256(payload),
                    )
        sources.append(descriptor)
    return {
        "module": _PERIPHERAL_MODULE,
        "reason": "PERIPHERAL_RECEIPTS_AT_DISPATCH",
        "cutoff": cutoff.isoformat(),
        "gaps": sorted({gap for source in sources for gap in source["cannot_confirm"]}),
        "sources": sources,
    }


def _start_peripheral_refresh(scope, executor, request):
    global _peripheral_process
    if request.mode.value != "LIVE":
        return {"status": "NOT_STARTED_NONLIVE"}
    if executor._runner is not _v4_global(scope, "_default_runner"):
        # Injected runners must never bypass the caller's I/O boundary.
        return {"status": "NOT_STARTED_CUSTOM_RUNNER"}
    with _PERIPHERAL_REFRESH_LOCK:
        evidence = {"module": _PERIPHERAL_MODULE}
        if _peripheral_process is not None and _peripheral_process.poll() is None:
            return {**evidence, "status": "ALREADY_RUNNING"}
        attempt_id = uuid4().hex
        receipt_path = f"research/peripherals/owner_attempts/{request.business_date}/{attempt_id}.json"
        try:
            _peripheral_process = subprocess.Popen(
                [
                    sys.executable, "-m", _PERIPHERAL_MODULE,
                    "--data-root", str(executor.data_root.absolute()),
                    "--trade-date", request.business_date,
                    "--source", "both", "--reuse-existing",
                    "--supervise-owner-attempt", attempt_id,
                    "--timeout", str(_PERIPHERAL_SOURCE_TIMEOUT_SECONDS),
                ],
                cwd=executor.repo_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as error:
            return {**evidence, "status": "OWNER_START_FAILED", "error_type": type(error).__name__}
        # Long-lived dispatchers reap children. A one-shot caller can exit
        # immediately. Its independent supervisor still owns the refresh.
        Thread(target=_peripheral_process.wait, name="research-peripheral-reap", daemon=True).start()
        return {
            **evidence,
            "status": "STARTED",
            "supervisor_pid": _peripheral_process.pid,
            "attempt_id": attempt_id,
            "receipt_path": receipt_path,
            "child_timeout_seconds": OWNER_REFRESH_TIMEOUT_SECONDS,
        }


def _FixedExecutorRegistry__hourly_research_materials_body(_v4_scope, /, self, request):
    refresh_zsxq = _v4_global(_v4_scope, 'int')(request.slot) >= 900
    zsxq_refresh_failure: dict[str, Any] | None = None
    modules = [
        *(["ops.run_zsxq_hourly_delta"] if refresh_zsxq else []),
        "ops.collect_hourly_research_input",
        "ops.run_hourly_research",
    ]
    degraded_inputs = _snapshot_peripheral_receipts(_v4_scope, self.data_root, request.business_date, request.slot)
    peripheral_refresh = _start_peripheral_refresh(_v4_scope, self, request)
    if refresh_zsxq:
        zsxq = self._run(
            modules[0],
            [
                "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
                "--date", request.business_date,
                "--slot", request.slot,
            ],
        )
        if zsxq["status"] == "SUCCEEDED":
            try:
                decoded = _v4_global(_v4_scope, 'json').loads(_v4_global(_v4_scope, 'str')(zsxq.get("stdout") or "{}"))
            except _v4_global(_v4_scope, 'json').JSONDecodeError:
                decoded = {}
            if decoded.get("status") not in {"READY", "READY_EMPTY"}:
                zsxq["status"] = "FAILED"
                zsxq["reason"] = "paginated ZSXQ delta did not verify"
        if zsxq["status"] != "SUCCEEDED":
            zsxq_refresh_failure = _v4_global(_v4_scope, 'dict')(zsxq)
    collected = self._run(
        "ops.collect_hourly_research_input",
        [
            "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
            "--date", request.business_date,
            "--slot", request.slot,
        ],
    )
    try:
        collected_payload = _v4_global(_v4_scope, 'json').loads(_v4_global(_v4_scope, 'str')(collected.get("stdout") or "{}"))
    except _v4_global(_v4_scope, 'json').JSONDecodeError:
        collected_payload = {}
    collector_failure = _v4_global(_v4_scope, '_collector_not_materialized_result')(
        collected,
        workload_id="hourly_research",
        modules=modules,
        collector_payload=collected_payload,
    )
    if collector_failure is not None and zsxq_refresh_failure is None:
        collector_failure["degraded_inputs"] = degraded_inputs
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(collector_failure)
    if collected["status"] != "SUCCEEDED":
        collected["degraded_inputs"] = degraded_inputs
        collected["workload_id"] = "hourly_research"
        collected["modules"] = modules
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(collected)
    zsxq_degraded_input: dict[str, Any] | None = None
    if zsxq_refresh_failure is not None:
        fallback_row_count = collected_payload.get("row_count")
        verified_same_day_rows = (
            collected_payload.get("status") == "READY_WITH_RESEARCH_POOL"
            and _v4_global(_v4_scope, 'type')(fallback_row_count) is _v4_global(_v4_scope, 'int')
            and fallback_row_count > 0
        )
        if not verified_same_day_rows:
            failure = _v4_global(_v4_scope, 'dict')(zsxq_refresh_failure)
            failure.update(
                {
                    "workload_id": "hourly_research",
                    "modules": modules,
                    "reason": "ZSXQ_REFRESH_FAILED_NO_VERIFIED_SAME_DAY_INPUT",
                }
            )
            raise _v4_global(_v4_scope, 'WorkloadExecutionError')(failure)
        zsxq_degraded_input = {
            "reason": "ZSXQ_REFRESH_FAILED_REUSED_VERIFIED_SAME_DAY_INPUT",
            "refresh_exit_code": _v4_global(_v4_scope, 'int')(zsxq_refresh_failure.get("exit_code") or 0),
            "fallback_row_count": fallback_row_count,
            "fallback_source_path": _v4_global(_v4_scope, 'str')(
                collected_payload.get("source_path") or ""
            ),
        }
    if collector_failure is not None:
        collector_failure["degraded_inputs"] = degraded_inputs
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(collector_failure)
    run_arguments = [
            "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
            "--date", request.business_date,
            "--target-date", request.business_date,
            "--slot", request.slot,
            "--mode", request.mode.value,
    ]
    if collected_payload.get("recovery") is True:
        recovery_relative = _v4_global(_v4_scope, 'str')(collected_payload.get("source_path") or "")
        recovery_path = _v4_global(_v4_scope, 'resolve_owned_path')(self.data_root, recovery_relative)
        run_arguments.extend(["--source", _v4_global(_v4_scope, 'str')(recovery_path)])
    result = self._run(
        "ops.run_hourly_research",
        run_arguments,
    )
    if result.get("status") != "SUCCEEDED":
        detail = str(result.get("stderr") or "")
        if "ValueError:" in detail:
            result["failure_class"] = "INVALID_INPUT"
            result["failure_code"] = ("HOURLY_SOURCE_PIT_INVALID"
                if "point-in-time safe" in detail or "HOURLY_SOURCE_PIT" in detail or "HOURLY_SOURCE_MANIFEST_PIT_MISMATCH" in detail
                else "HOURLY_SOURCE_PROVENANCE_INVALID")
    result["modules"] = modules
    result["degraded_inputs"] = degraded_inputs
    result["peripheral_refresh"] = peripheral_refresh
    if zsxq_degraded_input is not None:
        result["zsxq_degraded_input"] = zsxq_degraded_input
    if result.get("status") == "SUCCEEDED" and zsxq_degraded_input is not None:
        result.update(
            {
                "status": "FAILED",
                "workload_id": "hourly_research",
                "reason": "RESEARCH_SOURCE_REFRESH_RETRY_REQUIRED",
                "retryable_sources": ["zsxq"],
                "hourly_artifact_status": "SUCCEEDED",
            }
        )
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(result)
    return result
