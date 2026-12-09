"""infrastructure.scheduling.executor_registry: panel_evidence (review candidate, not deployment)."""
from __future__ import annotations
from ._namespace import read_global as _v4_global
from ops.publish_research_panel_runtime_receipt import _canonical_sha
from ops.research_panel_runtime_cas import accepted_lane_statuses, lane_supersedes


def _FixedExecutorRegistry__research_panel_runtime_evidence_body(_v4_scope, /, self, request):
    """Publish A/H panel receipts after their independent daily producers.

        This workload only publishes lineage metadata.  It never invokes the
        A/H producer and never turns a missing receipt into a successful lane.
        """
    module = "ops.publish_research_panel_runtime_receipt"
    selector_root = self.selector_data_root or self.data_root / "selector"
    producer_root = _v4_global(_v4_scope, 'Path')(
        _v4_global(_v4_scope, 'os').environ.get(
            "V35_RESEARCH_PANEL_RECEIPT_ROOT",
            _v4_global(_v4_scope, 'str')(self.data_root.parent / "research_panel_daily" / "receipts"),
        )
    )
    a_producer_root = _v4_global(_v4_scope, 'str')(_v4_global(_v4_scope, 'os').environ.get("V35_RESEARCH_PANEL_A_RECEIPT_ROOT") or "").strip()
    selector_pointer = _v4_global(_v4_scope, 'Path')(
        _v4_global(_v4_scope, 'os').environ.get(
            "V35_SELECTOR_POINTER",
            _v4_global(_v4_scope, 'str')(selector_root / "data_layer_interface_current" / "CURRENT_SELECTOR_READY_PANEL.txt"),
        )
    )
    backtest_pointer = _v4_global(_v4_scope, 'Path')(
        _v4_global(_v4_scope, 'os').environ.get(
            "V35_BACKTEST_POINTER",
            _v4_global(_v4_scope, 'str')(selector_root / "backtest_panel_interface_current" / "CURRENT_BACKTEST_BASE_PANEL.txt"),
        )
    )
    close_path = _v4_global(_v4_scope, 'Path')(
        _v4_global(_v4_scope, 'os').environ.get(
            "V35_CLOSE_REVIEW_PATH",
            _v4_global(_v4_scope, 'str')(self.data_root / "close_reviews" / f"{request.business_date}.json"),
        )
    )
    close_receipt = _v4_global(_v4_scope, 'Path')(
        _v4_global(_v4_scope, 'os').environ.get(
            "V35_CLOSE_REVIEW_RECEIPT",
            _v4_global(_v4_scope, 'str')(self.data_root / "receipts" / "close_reviews" / f"{request.business_date}.json"),
        )
    )
    generation_pointer = _v4_global(_v4_scope, 'str')(
        _v4_global(_v4_scope, 'os').environ.get("V35_RESEARCH_PANEL_A_FORMULA_GENERATION_POINTER") or ""
    ).strip()
    supersedes = lane_supersedes(self.data_root, request.business_date, _canonical_sha)
    result = self._run(
        module,
        [
            "--date", request.business_date,
            "--data-root", _v4_global(_v4_scope, 'str')(self.data_root),
            "--producer-receipt-root", _v4_global(_v4_scope, 'str')(producer_root),
            *( ["--a-producer-receipt-root", a_producer_root] if a_producer_root else [] ),
            "--selector-pointer", _v4_global(_v4_scope, 'str')(selector_pointer),
            "--backtest-pointer", _v4_global(_v4_scope, 'str')(backtest_pointer),
            "--close-review-path", _v4_global(_v4_scope, 'str')(close_path),
            "--close-review-receipt", _v4_global(_v4_scope, 'str')(close_receipt),
            *(["--formula-generation-pointer", generation_pointer] if generation_pointer else []),
            *(["--supersedes-sha256", _v4_global(_v4_scope, 'json').dumps(supersedes, sort_keys=True)] if supersedes else []),
        ],
    )
    payload = self._decoded_stdout(result)
    statuses = accepted_lane_statuses(payload, request.business_date)
    accepted = result["status"] == "SUCCEEDED" and statuses is not None
    a_status, hk_status = statuses or ("CANNOT_CONFIRM", "CANNOT_CONFIRM")
    lane_status = ("PARTIAL" if "PARTIAL" in statuses else "READY") if accepted else "CANNOT_CONFIRM"
    result.update(
        {
            "lane_status": lane_status,
            "evidence_status": lane_status,
            "modules": [module],
            "source_result": payload,
            "a_lane_status": a_status,
            "hk_lane_status": hk_status,
        }
    )
    if not accepted:
        result.update(
            {
                "status": "FAILED",
                "workload_id": "research_panel_runtime_evidence",
                "failure_class": "UPSTREAM_NOT_READY",
                "reason": "RESEARCH_PANEL_RUNTIME_EVIDENCE_NOT_READY",
            }
        )
        raise _v4_global(_v4_scope, 'WorkloadExecutionError')(result)
    result["status"] = "SUCCEEDED"
    return result
