"""infrastructure.scheduling.executor_registry: research_jobs (review candidate, not deployment)."""
from __future__ import annotations
import json
import re

from infrastructure.owned_path import resolve_owned_path
from infrastructure.zsxq_pdf_ingestion import pdf_hourly_source_admissible

from ._namespace import read_global as _v4_global


def _zsxq_pdf_post_success(self, request, result):
    """Attach bounded PDF progress after the existing research chain succeeds."""
    if result.get("status") != "SUCCEEDED":
        return result
    progress = {
        "schema_version": "v4.zsxq_pdf_continuation.v1",
        "status": "CANNOT_CONFIRM",
        "processed_document_count": 0,
        "queued_document_count": 0,
        "done_total": 0,
        "partial_total": 0,
        "failed_total": 0,
        "pending_total": 0,
        "time_budget_seconds": 180,
        "max_documents": 0,
        "mode": "ENQUEUE_ONLY_BACKGROUND_DRAIN",
        "late_processing": True,
        "pit_status": "NON_PIT_CURRENT_KNOWLEDGE_SUPPLEMENT",
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    result["pdf_ingestion"] = progress

    def fail(stage, code):
        progress.update(failure_stage=stage, error_code=code)
        return result

    date = str(request.business_date)
    slot = str(request.slot)
    if not re.fullmatch(r"[0-9]{8}", date) or not re.fullmatch(r"0830|(?:0[9]|1[0-9]|2[0-3])00", slot):
        return fail("SOURCE_BINDING", "PDF_SOURCE_WINDOW_INVALID")
    status_relative = (
        f"research_module/runtime_outputs/zsxq_hourly/{date}/{slot}/"
        f"v35_zsxq_hourly_status_{date}_{slot}.json"
    )
    try:
        status_path = resolve_owned_path(self.data_root, status_relative)
    except OSError:
        return fail("SOURCE_READ", "PDF_SOURCE_STATUS_UNREADABLE")
    except ValueError:
        return fail("SOURCE_READ", "PDF_SOURCE_STATUS_PATH_UNSAFE")
    try:
        source_status = json.loads(status_path.read_text(encoding="utf-8"))
    except OSError:
        return fail("SOURCE_READ", "PDF_SOURCE_STATUS_UNREADABLE")
    except (UnicodeError, ValueError):
        return fail("SOURCE_READ", "PDF_SOURCE_STATUS_JSON_INVALID")
    if not isinstance(source_status, dict):
        return fail("SOURCE_READ", "PDF_SOURCE_STATUS_JSON_INVALID")
    source_run_id = source_status.get("latest_run_id")
    if (
        source_status.get("trade_date") != date
        or str(source_status.get("slot")) != slot
        or not isinstance(source_run_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", source_run_id)
    ):
        return fail("SOURCE_BINDING", "PDF_SOURCE_STATUS_IDENTITY_MISMATCH")
    if not pdf_hourly_source_admissible(source_status):
        return fail("SOURCE_BINDING", "PDF_SOURCE_STATUS_NOT_ADMISSIBLE")
    progress.update(source_run_id=source_run_id, source_status=source_status["status"])
    try:
        pdf_result = self._run(
            "ops.run_zsxq_hourly_delta",
            [
                "--data-root", str(self.data_root),
                "--date", date,
                "--slot", slot,
                "--source-run-id", source_run_id,
                "--pdf-only",
                "--pdf-enqueue-only",
                "--pdf-limit", "1",
                "--pdf-time-budget-seconds", "180",
            ],
            timeout_seconds=290,
        )
    except OSError:
        return fail("LAUNCH", "PDF_ENQUEUE_LAUNCH_FAILED")
    except (TypeError, ValueError, RuntimeError):
        return fail("LAUNCH", "PDF_ENQUEUE_LAUNCH_CONTRACT_INVALID")
    if not isinstance(pdf_result, dict):
        return fail("RECEIPT", "PDF_ENQUEUE_RECEIPT_INVALID")
    progress["runner_status"] = pdf_result.get("status")
    if progress["runner_status"] == "TIMEOUT":
        return fail("ENQUEUE", "PDF_ENQUEUE_TIMEOUT")
    try:
        payload = json.loads(str(pdf_result.get("stdout") or ""))
    except (ValueError, TypeError):
        return fail("RECEIPT", "PDF_ENQUEUE_RECEIPT_INVALID")
    if not isinstance(payload, dict):
        return fail("RECEIPT", "PDF_ENQUEUE_RECEIPT_INVALID")
    reasons = payload.get("cannot_confirm")
    code = payload.get("error_code") or (reasons[0] if isinstance(reasons, list) and reasons else None)
    if not code:
        typed = re.fullmatch(r"ZsxqPdfError: ([A-Z0-9_]{1,80})", str(payload.get("reason") or ""))
        code = typed.group(1) if typed else None
    if progress["runner_status"] != "SUCCEEDED" or payload.get("status") == "CANNOT_CONFIRM":
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,80}", code):
            code = "PDF_ENQUEUE_FAILED"
        return fail("ENQUEUE", code)
    if payload.get("status") not in ("READY", "READY_EMPTY", "PARTIAL", "PENDING", "FAILED"):
        return fail("RECEIPT", "PDF_ENQUEUE_RECEIPT_INVALID")
    progress.update(
        schema_version=payload.get("schema_version") or progress["schema_version"],
        status=payload.get("status", "CANNOT_CONFIRM"),
        processed_document_count=payload.get("processed_document_count", 0),
        queued_document_count=payload.get("pdf_reference_count", 0),
        done_total=payload.get("done_total", 0),
        partial_total=payload.get("partial_total", 0),
        failed_total=payload.get("failed_total", 0),
        pending_total=payload.get("pending_total", 0),
        source_coverage=payload.get("source_coverage"),
        engine_binding=payload.get("engine_binding"),
        cannot_confirm=reasons if isinstance(reasons, list) else [],
        deterministic_circuit_open_document_count=payload.get("deterministic_circuit_open_document_count", 0),
    )
    return result


def _refresh_opening_research_pool(self, request, result):
    """Publish available morning research before the 09:15 candidate snapshot."""
    if (request.slot not in {"0830", "0900"}
            or str(getattr(request.mode, "value", request.mode)) != "LIVE"
            or result.get("status") != "SUCCEEDED"):
        return result
    refresh = self._research_preselection_refresh(request)
    result = dict(result)
    result["preselection_refresh"] = refresh
    if refresh.get("status") != "SUCCEEDED":
        result.update(status="FAILED", failure_class="UPSTREAM_NOT_READY",
                      reason="MORNING_RESEARCH_PRESELECTION_REFRESH_FAILED")
    return result


def _FixedExecutorRegistry__hourly_research_body(_v4_scope, /, self, request):
    from infrastructure.scheduling.manager_close_executor import (
        _manager_close_1530, _manager_universe_dependency)
    if request.slot == "1530":
        if _v4_global(_v4_scope, 'str')(_v4_global(_v4_scope, 'getattr')(request.mode, "value", request.mode)) != "LIVE":
            raise _v4_global(_v4_scope, 'WorkloadExecutionError')({"status": "FAILED", "workload_id": "hourly_research",
                "failure_class": "INVALID_INPUT", "reason": "CAPTURE_LIVE_ONLY", "exit_code": 2,
                "production_allowed": False, "buy_gate_updated": False, "orders_sent": False})
        return _manager_close_1530(self, request)
    dependency = None
    if (request.slot == "1500" and _v4_global(_v4_scope, 'str')(_v4_global(_v4_scope, 'getattr')(request.mode, "value", request.mode)) == "LIVE"
            and not _v4_global(_v4_scope, 'any')(_v4_global(_v4_scope, 'getattr')(self, k, None) for k in
                        ("repair_date", "repair_slot", "repair_expected_old_input_sha256"))):
        dependency = _manager_universe_dependency(self, request)
    try:
        result = self._hourly_research_materials(request)
    except _v4_global(_v4_scope, 'WorkloadExecutionError') as exc:
        if dependency is not None: exc.result["manager_close_dependency"] = dependency
        raise
    if dependency is not None: result["manager_close_dependency"] = dependency
    result = _refresh_opening_research_pool(self, request, result)
    if _v4_global(_v4_scope, 'int')(request.slot) >= 900:
        result = _zsxq_pdf_post_success(self, request, result)
    return result


def _FixedExecutorRegistry__zsxq_0830_body(_v4_scope, /, self, request):
    modules = [
        "ops.run_zsxq_hourly_delta",
        "ops.collect_hourly_research_input",
        "ops.run_hourly_research",
    ]
    fetched = self._run(
        modules[0],
        [
            "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
            "--date", request.business_date,
            "--slot", request.slot,
        ],
    )
    if fetched["status"] == "SUCCEEDED":
        try:
            decoded = _v4_global(_v4_scope, 'json').loads(_v4_global(_v4_scope, 'str')(fetched.get("stdout") or "{}"))
        except _v4_global(_v4_scope, 'json').JSONDecodeError:
            decoded = {}
        if decoded.get("status") not in {"READY", "READY_EMPTY"}:
            fetched["status"] = "FAILED"
            fetched["reason"] = "ZSXQ 08:30 did not produce a verified status"
    if fetched["status"] != "SUCCEEDED":
        fetched["workload_id"] = "zsxq_0830"
        fetched["modules"] = modules
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(fetched)
    collected = self._run(
        modules[1],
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
        workload_id="zsxq_0830",
        modules=modules,
        collector_payload=collected_payload,
    )
    if collector_failure is not None:
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(collector_failure)
    if collected["status"] != "SUCCEEDED":
        collected["workload_id"] = "zsxq_0830"
        collected["modules"] = modules
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(collected)
    result = self._run(
        modules[2],
        [
            "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
            "--date", request.business_date,
            "--target-date", request.business_date,
            "--slot", request.slot,
            "--mode", request.mode.value,
        ],
    )
    result["modules"] = modules
    result = _refresh_opening_research_pool(self, request, result)
    return _zsxq_pdf_post_success(self, request, result)


def _FixedExecutorRegistry__morning_news_0830_body(_v4_scope, /, self, request):
    module = "scripts.run_scheduled_morning_news"
    modules = [module]
    if self.shared_data_root is None or self.shared_package_root is None:
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(
            self._failure_result(
                "morning_news_0830",
                modules,
                "shared data root and shared package root are required",
            )
        )
    entry = self.shared_package_root / "scripts" / "run_scheduled_morning_news.py"
    if not entry.is_file():
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(
            self._failure_result(
                "morning_news_0830",
                modules,
                "fixed shared morning-news entry is missing",
            )
        )
    environment = _v4_global(_v4_scope, 'os').environ.copy()
    environment["V3_SHARED_DATA_STORE_ROOT"] = _v4_global(_v4_scope, 'str')(self.shared_data_root)
    result = self._run(
        module,
        ["--trade-date", request.business_date],
        cwd=self.shared_package_root,
        env=environment,
    )
    result["modules"] = modules
    return result


def _FixedExecutorRegistry__safe_lane_status_body(_v4_scope, /, payload):
    """Reduce an evidence adapter result without converting gaps to READY."""
    statuses: list[str] = []
    lanes = payload.get("lanes")
    if _v4_global(_v4_scope, 'isinstance')(lanes, _v4_global(_v4_scope, 'dict')):
        statuses.extend(
            _v4_global(_v4_scope, 'str')(item.get("status") or "CANNOT_CONFIRM").upper()
            for item in lanes.values()
            if _v4_global(_v4_scope, 'isinstance')(item, _v4_global(_v4_scope, 'dict'))
        )
    direct = _v4_global(_v4_scope, 'str')(payload.get("status") or payload.get("overall_status") or "").upper()
    if direct:
        statuses.append(direct)
    if _v4_global(_v4_scope, 'any')(item in {"CANNOT_CONFIRM", "FAILED", "REJECTED", "FAIL"} for item in statuses):
        return "CANNOT_CONFIRM"
    if _v4_global(_v4_scope, 'any')(item in {"PARTIAL", "PARTIAL_WITH_ROWS", "EVIDENCE_GAP"} for item in statuses):
        return "PARTIAL"
    # An empty or malformed publisher envelope is not evidence of a ready
    # lane.  Keep it retryable/fail-closed rather than allowing a missing
    # producer receipt to become a successful scheduler ledger entry.
    return "CANNOT_CONFIRM"


def _FixedExecutorRegistry__run_close_review_node_body(_v4_scope, /, self, workload, request):
    node = _v4_global(_v4_scope, 'CLOSE_NODE_BY_WORKLOAD')[workload.workload_id]
    arguments = [
        "--node", node,
        "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
        "--business-date", request.business_date,
    ]
    if self.selector_data_root is not None:
        arguments.extend(["--selector-data-root", _v4_global(_v4_scope, 'str')(self.selector_data_root)])
    result = self._run("ops.run_v35_close_review_slot", arguments)
    result["modules"] = ["ops.run_v35_close_review_slot"]
    return result


def _FixedExecutorRegistry__failure_result_body(_v4_scope, /, self, workload_id, modules, message):
    return {
        "status": "FAILED",
        "workload_id": workload_id,
        "modules": modules,
        "exit_code": 1,
        "stdout": "",
        "stderr": message,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
