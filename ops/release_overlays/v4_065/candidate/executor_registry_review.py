"""Review and close-stage executor handlers.

The facade rebinds these functions into its historical class interface.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime
from infrastructure.market_time import SHANGHAI
from pathlib import Path
from typing import Any, Mapping

from contracts.runtime_tasks import A_DAILY_PANEL_SLOTS, DispatchRequest, WorkloadDefinition
from ops.daily_materialize import resolve_selector_panel

_HK_CLOSE_RETRY_INTERVAL_SECONDS = 120
_HK_CLOSE_MAX_WAIT_SECONDS = 1200
_HK_CLOSE_CUTOFF_ERROR_PREFIX = "final close cutoff not reached:"
_NATURAL_DISPATCH_CONTEXT_ENV = "V4_NATURAL_DISPATCH_CONTEXT_JSON"


def _stable_claim(path: Path) -> tuple[dict[str, Any], str]:
    """Read one existing dispatch claim without following or creating paths."""
    before = path.lstat()
    if not path.is_file() or path.is_symlink() or before.st_size > 64 * 1024:
        raise ValueError("NATURAL_CLAIM_PATH_INVALID")
    raw = path.read_bytes()
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ):
        raise ValueError("NATURAL_CLAIM_CHANGED_DURING_READ")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("NATURAL_CLAIM_OBJECT_REQUIRED")
    return value, hashlib.sha256(raw).hexdigest()


def _natural_dispatch_context(request: DispatchRequest) -> tuple[dict[str, Any] | None, str | None]:
    """Bind the A child to the dispatcher claims already held for this run.

    The persistent scheduler requires this binding for a supervised A child.
    Manual and replay callers retain their existing receipt provenance rules.
    """
    try:
        mode = getattr(request.mode, "value", request.mode)
        if mode != "LIVE":
            return None, "DISPATCH_MODE_NOT_LIVE"
        root_text = str(os.environ.get("V4_DISPATCH_LEDGER_ROOT") or "")
        if not root_text:
            return None, "DISPATCH_LEDGER_ROOT_MISSING"
        root_input = Path(root_text)
        root = root_input.resolve(strict=True)
        if not root_input.is_absolute() or root != root_input or not root.is_dir():
            return None, "DISPATCH_LEDGER_ROOT_INVALID"
        date = str(request.business_date)
        target = str(request.target_date)
        slot = str(request.slot)
        base = Path("live") / date / slot
        dispatch, dispatch_sha = _stable_claim(
            root / "claims" / base / "dispatch.claim.json"
        )
        workload, workload_sha = _stable_claim(
            root / "workloads" / base / "research_panel_daily_a.workload-claim.json"
        )
        run_id = dispatch.get("run_id")
        pid = dispatch.get("pid")
        identity = (date, target, slot, "LIVE", run_id)
        expected = ("business_date", "target_date", "slot", "mode", "run_id")
        if (dispatch.get("schema_version") != "v3_5.dispatch_claim.v1"
                or workload.get("schema_version") != "v3_5.workload_claim.v1"
                or any(dispatch.get(field) != value for field, value in zip(expected, identity))
                or any(workload.get(field) != value for field, value in zip(expected, identity))
                or workload.get("workload_id") != "research_panel_daily_a"
                or type(pid) is not int or pid <= 0 or pid != os.getpid()
                or type(workload.get("pid")) is not int or workload["pid"] != pid
                or not isinstance(run_id, str)
                or len(run_id) != 32
                or any(ch not in "0123456789abcdef" for ch in run_id)):
            return None, "DISPATCH_CLAIM_IDENTITY_CONFLICT"
        return ({
            "schema": "v4.natural_dispatch_context.v1",
            "mode": "LIVE",
            "business_date": date,
            "target_date": target,
            "slot": slot,
            "run_id": run_id,
            "workload_id": "research_panel_daily_a",
            "dispatcher_pid": pid,
            "dispatch_claim_sha256": dispatch_sha,
            "workload_claim_sha256": workload_sha,
            "dispatch_claim_created_at": dispatch.get("created_at"),
            "workload_claim_created_at": workload.get("created_at"),
        }, None)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
        return None, str(error)[:256]


def _verified_natural_receipt(
    receipt: Any, dispatch: dict[str, Any] | None, date: str, *, audited_status: str | None = None,
) -> bool:
    """Require the raw provider and exact finished QFQ in this dispatch."""
    if not isinstance(receipt, dict) or dispatch is None:
        return False
    sync = receipt.get("sync")
    formula = receipt.get("formula")
    if not isinstance(sync, dict) or not isinstance(formula, dict):
        return False
    provider = sync.get("provider_invocation")
    qfq = formula.get("natural_execution")
    authority = formula.get("authority")
    if not isinstance(provider, dict) or not isinstance(qfq, dict) or not isinstance(authority, dict):
        return False
    producer = provider.get("producer_process")
    partial = provider.get("schema") == "v4.natural_source_provider_partial_invocation.v1"
    owner = qfq.get("claim_owner")
    provider_run_id = provider.get("provider_run_id")
    generation = authority.get("generation_id")
    input_sha = authority.get("source_sha256")
    if not (
        str(receipt.get("target_date")) == date
        and sync.get("target_date") in {date, int(date)}
        and sync.get("natural_dispatch_context") == dispatch
        and (partial or provider.get("schema") == "v4.natural_source_provider_invocation.v1")
        and provider.get("provider_task_name") == "tdxpy_daily_vipdoc_sync_v1"
        and provider.get("status") == ("FAILED" if partial else "PASS")
        and type(provider.get("exit_code")) is int and provider.get("exit_code") == (2 if partial else 0)
        and provider.get("target_date") == date
        and isinstance(provider_run_id, str)
        and re.fullmatch(rf"{date}-[0-9a-f]{{16}}-[0-9]+", provider_run_id)
        and provider.get("dispatch") == dispatch
        and provider.get("parent_dispatcher_pid") == dispatch.get("dispatcher_pid")
        and isinstance(producer, dict)
        and type(producer.get("pid")) is int and producer.get("pid") > 0
        and isinstance(producer.get("started"), str) and bool(producer.get("started"))
        and qfq.get("already_current") is False
        and qfq.get("dispatch") == dispatch
        and qfq.get("provider_invocation") == provider
        and qfq.get("target_date") == date
        and qfq.get("generation_id") == generation
        and qfq.get("input_sha256") == input_sha
        and isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{64}", generation)
        and isinstance(input_sha, str) and re.fullmatch(r"[0-9a-f]{64}", input_sha)
    ):
        return False
    refs = (qfq.get("candidate_receipt"), qfq.get("ready_receipt"))
    try:
        from ops.qfq_directory_contract import validate_qfq_generation_directory
        return_root, run_dir = validate_qfq_generation_directory(
            qfq.get("return_root"), qfq.get("run_dir"), generation)
    except (OSError, TypeError, ValueError):
        return False
    if (qfq.get("return_root") != str(return_root)
            or qfq.get("run_dir") != str(run_dir)
            or not isinstance(refs[0], dict) or not isinstance(refs[1], dict)
            or refs[0].get("path") != str(run_dir / "candidate_receipt.json")
            or refs[1].get("path") != str(run_dir / "stage_status.json")):
        return False
    if qfq.get("schema") == "v4.qfq_natural_physical_execution.v1":
        return _verified_physical_qfq(receipt, qfq, date, authority, audited_status, provider if partial else None)
    return bool(
        not partial
        and receipt.get("status") == "READY"
        and qfq.get("schema") == "v4.qfq_natural_execution.v2"
        and qfq.get("status") == "CLAIM_FINISHED_READY"
        and type(qfq.get("attempt")) is int and qfq.get("attempt") > 0
        and isinstance(qfq.get("task_key"), str)
        and re.fullmatch(r"[0-9a-f]{64}", qfq.get("task_key", ""))
        and isinstance(qfq.get("claim_token_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", qfq.get("claim_token_sha256", ""))
        and owner == producer
        and isinstance(qfq.get("registry_row_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", qfq.get("registry_row_sha256", ""))
        and len(refs) == 2
        and all(isinstance(ref, dict) and isinstance(ref.get("path"), str)
                and isinstance(ref.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", ref.get("sha256", "")) for ref in refs)
    )


def _verified_physical_qfq(receipt, qfq, date, authority, audited_status, partial_provider):
    from ops.macos_research_panel_daily_common import SnapshotGateError
    from ops.research_a_daily_physical import accepted_partial_provider, pair_reference, physical_mode, ready_receipts
    from ops.research_storage_retention import RetentionError

    try:
        if (not physical_mode() or qfq.get("status") != "PAIRED_OWNER_READY"
                or receipt.get("status") not in {"READY", "PARTIAL", "PARTIAL_WITH_ROWS"}
                or Path(qfq["return_root"]) != Path(os.environ["V4_RESEARCH_PANEL_A_RETURN_ROOT"]).resolve()):
            return False
        if partial_provider is not None:
            if (audited_status != "PARTIAL_WITH_ROWS" or receipt.get("status") not in {"PARTIAL", "PARTIAL_WITH_ROWS"}
                    or receipt["sync"]["authority"]["run_id"] != partial_provider.get("provider_run_id")
                    or accepted_partial_provider(receipt["sync"], int(date), os.environ["V4_RESEARCH_PANEL_RECEIPT_ROOT"])
                       != partial_provider.get("accepted_partial")):
                return False
        data = Path(os.environ["V4_RESEARCH_PANEL_A_DATA_ROOT"]).resolve()
        paths = {role: receipt[role] for role in ("selector", "backtest")}
        refs = ready_receipts(qfq["return_root"], qfq["run_dir"], authority["generation_id"],
                              int(date), authority["source_sha256"], paths)
        return (all(qfq.get(key) == value for key, value in refs.items())
                and qfq.get("pair") == pair_reference(data, int(date), authority, paths))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, SnapshotGateError, RetentionError):
        return False


def _dated_source_receipt_ref(root: str, date: str, expected: dict[str, Any] | None) -> dict[str, str] | None:
    """Bind the exact saved A receipt bytes included by this dispatch result."""
    try:
        path = Path(root) / ("a-" + date + ".json")
        before = path.lstat()
        if path.is_symlink() or not path.is_file() or before.st_size > 8 * 1024 * 1024:
            return None
        raw = path.read_bytes()
        after = path.lstat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
        ):
            return None
        if not isinstance(expected, dict) or json.loads(raw) != expected:
            return None
        return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


_HK_CHILD_BINDING_ENV = (
    "V4_RESEARCH_PANEL_HK_CHILD_APP_ROOT",
    "V4_RESEARCH_PANEL_HK_CHILD_RELEASE_MANIFEST_PATH",
    "V4_RESEARCH_PANEL_HK_CHILD_RELEASE_MANIFEST_SHA256",
    "V4_RESEARCH_PANEL_HK_CHILD_RELEASE_ID",
    "V4_RESEARCH_PANEL_HK_CHILD_MODULE_SHA256",
)


def _resolve_hk_child_binding(environ: Mapping[str, str]) -> dict[str, str] | None:
    """Validate the optional HK-only child app and its exact release identity."""
    values = {key: str(environ.get(key) or "").strip() for key in _HK_CHILD_BINDING_ENV}
    if not any(values.values()):
        return None
    if not all(values.values()):
        raise ValueError("HK_CHILD_BINDING_INCOMPLETE")

    app_root_raw = values[_HK_CHILD_BINDING_ENV[0]]
    manifest_path_raw = values[_HK_CHILD_BINDING_ENV[1]]
    manifest_sha_expected = values[_HK_CHILD_BINDING_ENV[2]]
    release_id = values[_HK_CHILD_BINDING_ENV[3]]
    module_sha_expected = values[_HK_CHILD_BINDING_ENV[4]]
    if not all(
        len(value) == 64 and all(char in "0123456789abcdef" for char in value)
        for value in (manifest_sha_expected, module_sha_expected)
    ):
        raise ValueError("HK_CHILD_BINDING_SHA_PIN_INVALID")

    try:
        app_root_input = Path(app_root_raw)
        manifest_path_input = Path(manifest_path_raw)
        if not app_root_input.is_absolute() or not manifest_path_input.is_absolute():
            raise ValueError("HK_CHILD_BINDING_PATH_NOT_ABSOLUTE")
        app_root = app_root_input.resolve(strict=True)
        manifest_path = manifest_path_input.resolve(strict=True)
        if (
            app_root != app_root_input
            or manifest_path != manifest_path_input
            or not app_root.is_dir()
            or not manifest_path.is_file()
            or manifest_path.parent != app_root.parent
        ):
            raise ValueError("HK_CHILD_BINDING_PATH_INVALID")
        manifest_bytes = manifest_path.read_bytes()
        manifest_sha_actual = hashlib.sha256(manifest_bytes).hexdigest()
        if manifest_sha_actual != manifest_sha_expected:
            raise ValueError("HK_CHILD_BINDING_MANIFEST_SHA_MISMATCH")
        manifest = json.loads(manifest_bytes)
    except (OSError, UnicodeError, TypeError, ValueError) as error:
        if isinstance(error, ValueError) and str(error).startswith("HK_CHILD_BINDING_"):
            raise
        raise ValueError("HK_CHILD_BINDING_MANIFEST_UNREADABLE") from None

    if not isinstance(manifest, dict):
        raise ValueError("HK_CHILD_BINDING_MANIFEST_INVALID")
    candidate = manifest.get("candidate")
    if (
        manifest.get("schema_version") != "v4.release_candidate.v1"
        or not isinstance(candidate, dict)
        or candidate.get("app_root") != str(app_root)
        or candidate.get("release_id") != release_id
    ):
        raise ValueError("HK_CHILD_BINDING_MANIFEST_IDENTITY_MISMATCH")

    module_path_input = app_root / "ops" / "macos_research_panel_daily.py"
    try:
        module_path = module_path_input.resolve(strict=True)
        module_sha_actual = hashlib.sha256(module_path.read_bytes()).hexdigest()
    except OSError:
        raise ValueError("HK_CHILD_BINDING_PANEL_MODULE_UNAVAILABLE") from None
    if (
        module_path != module_path_input
        or not module_path.is_file()
        or module_sha_actual != module_sha_expected
    ):
        raise ValueError("HK_CHILD_BINDING_PANEL_MODULE_SHA_MISMATCH")
    inventory = manifest.get("application_inventory")
    entries = inventory.get("entries") if isinstance(inventory, dict) else None
    matching_entries = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("path") == "ops/macos_research_panel_daily.py"
        and entry.get("kind") == "file"
    ] if isinstance(entries, list) else []
    if len(matching_entries) != 1 or matching_entries[0].get("sha256") != module_sha_expected:
        raise ValueError("HK_CHILD_BINDING_MANIFEST_MODULE_MISMATCH")

    return {
        "app_root": str(app_root),
        "release_manifest_path": str(manifest_path),
        "release_manifest_sha256": manifest_sha_actual,
        "release_id": release_id,
        "module_path": str(module_path),
        "module_sha256": module_sha_actual,
    }


def _hk_child_environment(
    binding: Mapping[str, str], *, environ: Mapping[str, str]
) -> dict[str, str]:
    """Replace stale owner identity and module roots in the HK child only."""
    child_env = {str(key): str(value) for key, value in environ.items()}
    for key in tuple(child_env):
        if key.startswith("V4_MANAGER_") or key.startswith("V4_RELEASE_"):
            child_env.pop(key, None)
    for key in (
        "V4_APP_ROOT",
        "V4_UPSTREAM_FINGERPRINT",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONUSERBASE",
        "V4_HK_CAPTURE_PATH",
        "V4_HK_CAPTURE_RUN_ID",
        *_HK_CHILD_BINDING_ENV,
    ):
        child_env.pop(key, None)

    app_root = Path(binding["app_root"])
    pythonpath = [app_root]
    for relative in ("upstreams", "upstreams/v3_shared_data"):
        candidate_path = app_root / relative
        if candidate_path.is_dir() and not candidate_path.is_symlink():
            pythonpath.append(candidate_path)
    child_env.update(
        {
            "PYTHONPATH": os.pathsep.join(str(path) for path in pythonpath),
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "V4_APP_ROOT": binding["app_root"],
            "V4_RELEASE_ID": binding["release_id"],
            "V4_RELEASE_MANIFEST_PATH": binding["release_manifest_path"],
            "V4_RELEASE_MANIFEST_SHA256": binding["release_manifest_sha256"],
            "RESEARCH_ONLY": "true",
            "PRODUCTION_ALLOWED": "false",
            "BUY_GATE_UPDATED": "false",
            "ORDERS_SENT": "false",
        }
    )
    return child_env



def _daily_materialize(self, request: DispatchRequest) -> dict[str, Any]:
    """Run the single 21:40 owner with explicit business/target dates."""
    module = "ops.daily_materialize"
    arguments = [
        "--data-root", str(self.data_root),
        "--business-date", request.business_date,
        "--target-date", request.target_date,
    ]
    if self.shared_data_root is not None:
        arguments.extend(["--shared-data-root", str(self.shared_data_root)])
    if self.selector_data_root is not None:
        arguments.extend(["--selector-data-root", str(self.selector_data_root)])
    if self.stage_selection_root is not None:
        arguments.extend(["--stage-selection-root", str(self.stage_selection_root)])
    result = self._run(module, arguments)
    result["modules"] = [module]
    return result

def _decoded_stdout(result: dict[str, Any]) -> dict[str, Any]:
    payload = result.get("_authoritative_payload")
    if isinstance(payload, dict):
        decoded = dict(payload)
        lane = decoded.get("lane")
        if lane in {"A", "HK"} and "lanes" not in decoded:
            return {
                "overall_status": decoded.get("status") or "CANNOT_CONFIRM",
                "lanes": {lane: decoded},
            }
        return decoded
    from .executor_registry import _decode_authoritative_payload as decoder

    decoded, _error = decoder(result)
    if decoded is None:
        return {}
    lane = decoded.get("lane")
    if lane in {"A", "HK"} and "lanes" not in decoded:
        return {
            "overall_status": decoded.get("status") or "CANNOT_CONFIRM",
            "lanes": {lane: decoded},
        }
    return decoded

def _safe_lane_status(payload: dict[str, Any]) -> str:
    """Reduce an evidence adapter result without converting gaps to READY."""
    statuses: list[str] = []
    lanes = payload.get("lanes")
    if isinstance(lanes, dict):
        statuses.extend(
            str(item.get("status") or "CANNOT_CONFIRM").upper()
            for item in lanes.values()
            if isinstance(item, dict)
        )
    direct = str(payload.get("status") or payload.get("overall_status") or "").upper()
    if direct:
        statuses.append(direct)
    if any(item in {"CANNOT_CONFIRM", "FAILED", "REJECTED", "FAIL"} for item in statuses):
        return "CANNOT_CONFIRM"
    if any(item in {"PARTIAL", "PARTIAL_WITH_ROWS", "EVIDENCE_GAP"} for item in statuses):
        return "PARTIAL"
    # An empty or malformed publisher envelope is not evidence of a ready
    # lane.  Keep it retryable/fail-closed rather than allowing a missing
    # producer receipt to become a successful scheduler ledger entry.
    return "CANNOT_CONFIRM"

def _research_panel_runtime_evidence(
    self, request: DispatchRequest
) -> dict[str, Any]:
    """Publish A/H panel receipts after their independent daily producers.

        This workload only publishes lineage metadata.  It never invokes the
        A/H producer and never turns a missing receipt into a successful lane.
        """
    from .executor_registry import WorkloadExecutionError

    # The fixed registry binds this handler into its facade namespace.
    # Keep the publisher dependencies local to the handler.
    from ops.publish_research_panel_runtime_receipt import _canonical_sha
    from ops.research_panel_runtime_cas import accepted_lane_statuses, lane_supersedes

    module = "ops.publish_research_panel_runtime_receipt"
    selector_root = self.selector_data_root or self.data_root / "selector"
    producer_root = Path(
        os.environ.get(
            "V4_RESEARCH_PANEL_RECEIPT_ROOT",
            str(self.data_root.parent / "research_panel_daily" / "receipts"),
        )
    )
    selector_pointer = Path(
        os.environ.get(
            "V4_SELECTOR_POINTER",
            str(selector_root / "data_layer_interface_current" / "CURRENT_SELECTOR_READY_PANEL.txt"),
        )
    )
    backtest_pointer = Path(
        os.environ.get(
            "V4_BACKTEST_POINTER",
            str(selector_root / "backtest_panel_interface_current" / "CURRENT_BACKTEST_BASE_PANEL.txt"),
        )
    )
    close_path = Path(
        os.environ.get(
            "V4_CLOSE_REVIEW_PATH",
            str(self.data_root / "close_reviews" / f"{request.business_date}.json"),
        )
    )
    close_receipt = Path(
        os.environ.get(
            "V4_CLOSE_REVIEW_RECEIPT",
            str(self.data_root / "receipts" / "close_reviews" / f"{request.business_date}.json"),
        )
    )
    supersedes_map = lane_supersedes(self.data_root, request.business_date, _canonical_sha)
    cli_args = [
        "--date", request.business_date,
        "--data-root", str(self.data_root),
        "--producer-receipt-root", str(producer_root),
        "--selector-pointer", str(selector_pointer),
        "--backtest-pointer", str(backtest_pointer),
        "--close-review-path", str(close_path),
        "--close-review-receipt", str(close_receipt),
    ]
    if supersedes_map:
        cli_args.extend(["--supersedes-sha256", json.dumps(supersedes_map, sort_keys=True)])
    result = self._run(module, cli_args)
    payload = self._decoded_stdout(result)
    lanes = accepted_lane_statuses(payload, request.business_date)
    accepted = result["status"] == "SUCCEEDED" and lanes is not None
    a_status, hk_status = lanes or ("CANNOT_CONFIRM", "CANNOT_CONFIRM")
    lane_status = ("PARTIAL" if "PARTIAL" in lanes else "READY") if accepted else "CANNOT_CONFIRM"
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
        raise WorkloadExecutionError(result)
    result["status"] = "SUCCEEDED"
    return result

def _completion_binding(request, context, receipt, ref, envelope, started_ns):
    """Bind the raw QFQ owner manifest and locally observed completion to this claim."""
    from .executor_registry import shanghai_now
    from ops.run_v4_macos_scheduler_due import _slot_retry_deadline
    from ops.research_a_daily_physical import ready_receipts

    date = request.business_date
    try:
        qfq = receipt["formula"]["natural_execution"]
        paths = {role: receipt[role] for role in ("selector", "backtest")}
        refs = ready_receipts(qfq["return_root"], qfq["run_dir"], qfq["generation_id"],
                              int(date), qfq["input_sha256"], paths)
        manifest = refs["candidate_receipt"]["sha256"]
        if any(qfq[key] != value for key, value in refs.items()):
            return None
        lane = envelope["lanes"]["A"]
        if (envelope.get("target_date") != date or lane.get("target_date") != date
                or lane.get("sha256") != receipt["sha256"]
                or envelope.get("status") != receipt["status"]
                or envelope.get("overall_status") != receipt["status"]
                or lane.get("status") != receipt["status"]
                or request.target_date != date or _natural_dispatch_context(request)[0] != context):
            return None
        path = Path(ref["path"])
        stamp = path.stat().st_mtime_ns
        if _dated_source_receipt_ref(str(path.parent), date, receipt) != ref:
            return None
        now = shanghai_now()
        finished = time.time_ns()
        if (not started_ns <= stamp <= finished or now.strftime("%Y%m%d") != date
                or now.strftime("%H%M") < request.slot or now.hour >= 17
                or now > _slot_retry_deadline(date, request.slot)):
            return None
        for obj in (receipt, envelope, lane, qfq, receipt["formula"]["authority"], receipt["sync"]):
            if any(obj.get(k, context[k]) != context[k] for k in
                   ("dispatch_claim_sha256", "workload_claim_sha256")):
                return None
            if (str(obj.get("asof_trade_date", date)) != date
                    or obj.get("source_manifest_sha256", manifest) != manifest
                    or obj.get("run_id", context["run_id"]) != context["run_id"]
                    or obj.get("batch_id", context["run_id"]) != context["run_id"]
                    or obj.get("slot", request.slot) != request.slot):
                return None
            if "data_available_at" in obj:
                raw = obj["data_available_at"]
                if not raw.endswith("+08:00") or not started_ns/1e9 <= datetime.fromisoformat(raw).timestamp() <= finished/1e9:
                    return None
        return dict(asof_trade_date=date, data_available_at=datetime.fromtimestamp(finished/1e9, SHANGHAI).isoformat(),
                    source_manifest_sha256=manifest, **{k: context[k] for k in
                    ("slot", "run_id", "dispatch_claim_sha256", "workload_claim_sha256")})
    except (KeyError, ValueError, TypeError, AttributeError, OSError, RuntimeError, OverflowError):
        return None


def _research_panel_daily(
    self, request: DispatchRequest, *, lane: str
) -> dict[str, Any]:
    """Run the existing dated A/H producer with its exact plist arguments.

        The formal V4 research-panel LaunchAgent already proves this entry
        point and its authority-chain arguments.  The unified scheduler only
        reuses that command for one explicit lane at its canonical post-close
        slot; it does not create a second collector or infer missing inputs.
        Missing bindings are a typed configuration gap and remain retryable.
        """
    from .executor_registry import WorkloadExecutionError

    module = "ops.macos_research_panel_daily"
    hk_child_binding = None
    if lane == "HK":
        from infrastructure.scheduling import executor_registry_review as binding_helpers
        try:
            hk_child_binding = binding_helpers._resolve_hk_child_binding(os.environ)
        except ValueError as error:
            failure = self._failure_result(
                "research_panel_daily_hk", [module], str(error)
            )
            failure.update(
                status="FAILED", failure_class="INVALID_INPUT", reason=str(error)
            )
            raise WorkloadExecutionError(failure)
    names = (
        "V4_RESEARCH_PANEL_RECEIPT_ROOT",
        "V4_RESEARCH_PANEL_A_TDX_ROOT",
        "V4_RESEARCH_PANEL_HK_TDX_ROOT",
        "V4_RESEARCH_PANEL_A_SYNC_SCRIPT",
        "V4_RESEARCH_PANEL_A_FORMULA_SCRIPT",
        "V4_RESEARCH_PANEL_A_SEED_PANEL",
        "V4_RESEARCH_PANEL_A_DATA_ROOT",
        "V4_RESEARCH_PANEL_A_SELECTOR_POINTER",
        "V4_RESEARCH_PANEL_A_BACKTEST_POINTER",
        "V4_RESEARCH_PANEL_A_SELECTOR_SEED",
        "V4_RESEARCH_PANEL_A_BACKTEST_SEED",
        "V4_RESEARCH_PANEL_A_CONTRACT_CSV",
        "V4_RESEARCH_PANEL_A_CANONICAL_FORMULA",
        "V4_RESEARCH_PANEL_A_RETURN_ROOT",
        "V4_RESEARCH_PANEL_HK_UPDATER_SCRIPT",
        "V4_RESEARCH_PANEL_HK_ASSET_ROOT",
    )
    missing = [name for name in names if not str(os.environ.get(name) or "").strip()]
    if missing:
        failure = self._failure_result(
            "research_panel_daily_a" if lane == "A" else "research_panel_daily_hk",
            [module],
            "research panel producer bindings missing: " + ",".join(missing),
        )
        failure["failure_class"] = "CONFIGURATION_MISSING"
        raise WorkloadExecutionError(failure)
    env = {name: str(os.environ[name]) for name in names}
    arguments = [
        "--date", request.business_date,
        "--lane", lane,
        "--receipt-root", env["V4_RESEARCH_PANEL_RECEIPT_ROOT"],
        "--a-tdx-root", env["V4_RESEARCH_PANEL_A_TDX_ROOT"],
        "--hk-tdx-root", env["V4_RESEARCH_PANEL_HK_TDX_ROOT"],
        "--a-minimum-rows", "5000",
        "--a-sync-script", env["V4_RESEARCH_PANEL_A_SYNC_SCRIPT"],
        "--a-formula-script", env["V4_RESEARCH_PANEL_A_FORMULA_SCRIPT"],
        "--a-seed-panel", env["V4_RESEARCH_PANEL_A_SEED_PANEL"],
        "--a-data-root", env["V4_RESEARCH_PANEL_A_DATA_ROOT"],
        "--a-selector-pointer", env["V4_RESEARCH_PANEL_A_SELECTOR_POINTER"],
        "--a-backtest-pointer", env["V4_RESEARCH_PANEL_A_BACKTEST_POINTER"],
        "--a-selector-seed", env["V4_RESEARCH_PANEL_A_SELECTOR_SEED"],
        "--a-backtest-seed", env["V4_RESEARCH_PANEL_A_BACKTEST_SEED"],
        "--a-contract-csv", env["V4_RESEARCH_PANEL_A_CONTRACT_CSV"],
        "--a-canonical-formula", env["V4_RESEARCH_PANEL_A_CANONICAL_FORMULA"],
        "--a-return-root", env["V4_RESEARCH_PANEL_A_RETURN_ROOT"],
        "--hk-updater-script", env["V4_RESEARCH_PANEL_HK_UPDATER_SCRIPT"],
        "--hk-python-executable", str(self.hk_0_2_python_executable),
        "--hk-asset-root", env["V4_RESEARCH_PANEL_HK_ASSET_ROOT"],
    ]
    dispatch_context = None
    dispatch_context_error = None
    if lane == "A":
        dispatch_context, dispatch_context_error = _natural_dispatch_context(request)
        supervised = (request.mode.value == "LIVE" and request.slot in A_DAILY_PANEL_SLOTS
                      and os.environ.get("V4_DAEMON_MODE") == "persistent-minute")
        if supervised and dispatch_context is None:
            reason = "A_DAILY_SUPERVISED_DISPATCH_CONTEXT_UNVERIFIED"
            failure = self._failure_result("research_panel_daily_a", [module], reason)
            failure.update(reason=reason, failure_class="INVALID_INPUT",
                           natural_dispatch_provenance_error=dispatch_context_error)
            raise WorkloadExecutionError(failure)
    started_ns = time.time_ns()
    if lane == "HK" and hk_child_binding is not None:
        result = self._run(
            module,
            arguments,
            cwd=Path(hk_child_binding["app_root"]),
            env=binding_helpers._hk_child_environment(
                hk_child_binding, environ=os.environ
            ),
        )
    elif lane == "A" and dispatch_context is not None:
        child_env = dict(os.environ)
        child_env[_NATURAL_DISPATCH_CONTEXT_ENV] = json.dumps(
            dispatch_context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        result = self._run(module, arguments, env=child_env)
    else:
        result = self._run(module, arguments)
    payload = self._decoded_stdout(result)
    if lane == "A":
        if dispatch_context is not None:
            payload["natural_dispatch_context"] = dispatch_context
        else:
            payload["natural_dispatch_provenance_error"] = dispatch_context_error
    lanes = payload.get("lanes")
    lane_payload = lanes.get(lane) if isinstance(lanes, dict) else None
    lane_status = (
        str(lane_payload.get("status") or "CANNOT_CONFIRM").upper()
        if isinstance(lane_payload, dict)
        else "CANNOT_CONFIRM"
    )
    source_reason = (
        lane_payload.get("reason") if isinstance(lane_payload, dict) else None
    )
    source_authority_status = (
        lane_payload.get("authority_status") if isinstance(lane_payload, dict) else None
    )
    a_authority_rebuild = (
        lane == "A"
        and lane_status in {"PARTIAL", "PARTIAL_WITH_ROWS"}
        and (
            str(source_reason or "").upper() == "A_SYNC_AUTHORITY_REBUILD_REQUIRED"
            or str(source_authority_status or "").upper() == "REBUILD_REQUIRED"
        )
    )
    if isinstance(source_reason, str) and source_reason:
        result["reason"] = source_reason
    if isinstance(source_authority_status, str) and source_authority_status:
        result["authority_status"] = source_authority_status
    partial_a = lane == "A" and lane_status in {"PARTIAL", "PARTIAL_WITH_ROWS"}
    receipt: dict[str, Any] | None = None
    receipt_valid = False
    from ops.research_a_daily_physical import physical_mode
    physical_a = lane == "A" and request.mode.value == "LIVE" and physical_mode()
    physical_receipt = {}
    if lane_status == "READY" or partial_a:
        from .executor_registry import _read_exact_dated_receipt as receipt_reader
        if physical_a:
            receipt, receipt_error = receipt_reader(module, arguments, receipt_reference=physical_receipt)
        else:
            receipt, receipt_error = receipt_reader(module, arguments)

        if lane == "A":
            receipt_validator = getattr(
                __import__(
                    "ops.macos_research_panel_daily_receipts",
                    fromlist=("validate_a_receipt",),
                ),
                "validate_a_receipt",
            )
            expected_receipt_status = "READY" if lane_status == "READY" else "PARTIAL_WITH_ROWS"
            receipt_valid = (
                receipt_validator(
                    receipt,
                    request.business_date,
                    selector_pointer=env["V4_RESEARCH_PANEL_A_SELECTOR_POINTER"],
                    backtest_pointer=env["V4_RESEARCH_PANEL_A_BACKTEST_POINTER"],
                )
                == expected_receipt_status
            )
        else:
            receipt_valid = isinstance(receipt, dict) and receipt.get("status") == "READY"
        if not receipt_valid:
            lane_status = "CANNOT_CONFIRM"
            result["source_receipt_error"] = receipt_error or "EXACT_DATED_RECEIPT_STATUS_MISMATCH"
        elif partial_a and isinstance(receipt, dict):
            lane_status = "PARTIAL_WITH_ROWS"
            result.update(
                {
                    "status": "PARTIAL" if request.mode.value == "LIVE" and request.slot in A_DAILY_PANEL_SLOTS else "SUCCEEDED",
                    "row_count": receipt.get("row_count"),
                    "coverage_rate": receipt.get("coverage_rate"),
                    "accepted_target_date_file_count": receipt.get("accepted_target_date_file_count"),
                    "accepted_count": receipt.get("accepted_count"),
                    "quarantine_count": receipt.get("quarantine_count"),
                    "target_count": receipt.get("target_count"),
                    "reconciliation": receipt.get("reconciliation"),
                    "authority_status": "REBUILD_REQUIRED",
                    "reason": result.get("reason") or receipt.get("reason") or "A_SYNC_AUTHORITY_REBUILD_REQUIRED",
                    "cannot_confirm": receipt.get("cannot_confirm"),
                }
            )
    dated_source_receipt = None
    if lane == "A" and receipt_valid:
        if physical_a:
            dated_source_receipt = physical_receipt or None
        else:
            dated_source_receipt = _dated_source_receipt_ref(
                env["V4_RESEARCH_PANEL_RECEIPT_ROOT"], request.business_date, receipt
            )
    if lane == "A":
        try:
            natural_proof_valid = receipt_valid and _verified_natural_receipt(
                receipt, dispatch_context, request.business_date, audited_status=lane_status
            ) and dated_source_receipt is not None
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            natural_proof_valid = False
        # These explicit booleans are derived from the raw provider invocation
        # and terminal QFQ evidence, never from absence of a reuse flag.
        result.update(
            provider_invoked=bool(natural_proof_valid),
            source_recomputed=bool(natural_proof_valid),
            migration_reuse=False,
        )
        if request.mode.value == "LIVE" and request.slot in A_DAILY_PANEL_SLOTS:
            binding = (_completion_binding(request, dispatch_context, receipt, dated_source_receipt,
                                           payload, started_ns) if natural_proof_valid else None)
            if not binding or result.get("exit_code") != 0 or partial_a or result["status"] != "SUCCEEDED":
                partial = bool(binding and partial_a and result.get("exit_code") == 0)
                raise WorkloadExecutionError(dict(
                    status="PARTIAL" if partial else "FAILED", workload_id="research_panel_daily_a",
                    modules=[module], lane="A", exit_code=result.get("exit_code"), stderr=result.get("stderr"),
                    reason="A_DAILY_PARTIAL" if partial else "A_DAILY_EXIT_OR_PROOF_INVALID",
                    failure_class="UPSTREAM_NOT_READY", provider_invoked=bool(binding),
                    source_recomputed=bool(binding), migration_reuse=False,
                    diagnostic_sha256=(dated_source_receipt or {}).get("sha256"), **(binding or {})))
            result.update(binding)
        if dated_source_receipt is not None:
            result["dated_source_receipt"] = dated_source_receipt
        if not natural_proof_valid:
            result["natural_source_proof_error"] = (
                dispatch_context_error or "PROVIDER_OR_FINISHED_QFQ_PROOF_MISSING"
            )
    result.update(
        {
            "lane": lane,
            "lane_status": lane_status,
            "target_date": request.business_date,
            "modules": [module],
            "source_result": payload,
        }
    )
    accepted_partial_a = lane == "A" and lane_status == "PARTIAL_WITH_ROWS"
    if result["status"] != "SUCCEEDED" or (lane_status != "READY" and not accepted_partial_a):
        failure = {
            "status": "FAILED",
            "workload_id": "research_panel_daily_a" if lane == "A" else "research_panel_daily_hk",
            "failure_class": "CONTRACT" if a_authority_rebuild else "UPSTREAM_NOT_READY",
        }
        if a_authority_rebuild:
            if isinstance(source_reason, str) and source_reason:
                failure["reason"] = source_reason
        else:
            failure["reason"] = "RESEARCH_PANEL_DAILY_LANE_NOT_READY"
        result.update(failure)
        raise WorkloadExecutionError(result)
    return result

def _wechat_preselection_sync(self, request: DispatchRequest) -> dict[str, Any]:
    """Sync the exact pair; missing source is CANNOT_CONFIRM + retryable."""
    from .executor_registry import WorkloadExecutionError

    module = "ops.wechat_preselection_sync"
    # The canonical future producer boundary is the V4 input lane.  The
    # historical 20260821 pair under ``preselection_pools`` was a one-time
    # canary/evidence source and is never a natural-production fallback.
    configured_root = self.preselection_input_root
    if configured_root is None:
        configured_root = os.environ.get("V4_WECHAT_INPUT_ROOT")
    input_root = Path(
        configured_root
        if configured_root is not None
        else self.data_root / "preselection_inputs"
    )
    canonical_input_root = self.data_root / "preselection_inputs"
    try:
        input_root.resolve().relative_to(canonical_input_root.resolve())
    except (OSError, ValueError) as error:
        failure = self._failure_result(
            "wechat_preselection_sync",
            [module],
            "WeChat input root must remain under data_root/preselection_inputs; historical preselection_pools is evidence-only",
        )
        failure["failure_class"] = "CONTRACT"
        raise WorkloadExecutionError(
            failure
        ) from error
    receipt = self.data_root / "receipts" / "wechat_preselection" / f"{request.target_date}.json"
    result = self._run(
        module,
        [
            "--effective-date", request.target_date,
            "--input-root", str(input_root),
            "--data-root", str(self.data_root),
            "--receipt", str(receipt),
        ],
    )
    payload = self._decoded_stdout(result)
    status = str(payload.get("status") or "").upper()
    result.update(
        {
            "lane_status": status or "CANNOT_CONFIRM",
            "target_date": request.target_date,
            "modules": [module],
            "source_result": payload,
        }
    )
    # This is a consumer-side sync of an already verified exact pair.  It
    # is successful only when the child exits 0 and reports READY.  A
    # missing/partial pair is a retryable upstream gap, not a terminal
    # CANNOT_CONFIRM success that would block later catch-up.
    if result["status"] != "SUCCEEDED" or status != "READY":
        result.update(
            {
                "status": "FAILED",
                "workload_id": "wechat_preselection_sync",
                "failure_class": "UPSTREAM_NOT_READY",
                "reason": "WECHAT_EXACT_DATE_INPUT_NOT_READY",
            }
        )
        raise WorkloadExecutionError(result)
    result["status"] = "SUCCEEDED"
    return result

def _review_core_pool_pipeline(self, request: DispatchRequest) -> dict[str, Any]:
    """Run the verified natural Review Core adapter at the 21:15 slot."""
    from .executor_registry import WorkloadExecutionError

    module = "ops.run_review_core_natural_pool_pipeline"
    package_root = Path(
        os.environ.get("V4_REVIEW_CORE_PACKAGE_ROOT", str(self.data_root / "review_core"))
    )
    shared_package_root = Path(
        os.environ.get(
            "V4_REVIEW_CORE_SHARED_PACKAGE_ROOT",
            str(self.shared_package_root or self.data_root / "shared_package"),
        )
    )
    shared_store_root = Path(
        os.environ.get(
            "V4_REVIEW_CORE_SHARED_STORE_ROOT",
            str(self.shared_data_root or self.data_root / "shared_store"),
        )
    )
    runtime_root = Path(os.environ.get("V4_REVIEW_CORE_RUNTIME_ROOT", str(self.data_root)))
    calendar_path = Path(
        os.environ.get(
            "V4_REVIEW_CORE_CALENDAR_PATH",
            str((self.repo_root or Path(__file__).resolve().parents[2]) / "contracts" / "market_calendar_2026.json"),
        )
    )
    hk_root = Path(
        os.environ.get("V4_REVIEW_CORE_HK_ROOT", str(self.hk_universe_root or self.data_root / "hk"))
    )
    close_root = Path(os.environ.get("V4_REVIEW_CORE_CLOSE_ROOT", str(self.data_root / "close_reviews")))
    fupan_root = Path(
        os.environ.get("V4_REVIEW_CORE_FUPAN_STORE_ROOT", str(self.data_root / "fupan_store"))
    )
    stage7_root = Path(
        os.environ.get("V4_REVIEW_CORE_STAGE7_STORE_ROOT", str(self.data_root / "stage7_store"))
    )
    bundle_root = Path(
        os.environ.get("V4_REVIEW_CORE_BUNDLE_ROOT", str(self.data_root / "review_bundle"))
    )
    result = self._run(
        module,
        [
            "--trade-date", request.business_date,
            "--target-date", request.target_date,
            "--calendar-path", str(calendar_path),
            "--review-core-package-root", str(package_root),
            "--shared-package-root", str(shared_package_root),
            "--shared-store-root", str(shared_store_root),
            "--runtime-root", str(runtime_root),
            "--hk-root", str(hk_root),
            "--close-root", str(close_root),
            "--fupan-store-root", str(fupan_root),
            "--stage7-store-root", str(stage7_root),
            "--bundle-root", str(bundle_root),
        ],
    )
    payload = self._decoded_stdout(result)
    pipeline_status = str(payload.get("status") or payload.get("overall_status") or "CANNOT_CONFIRM").upper()
    result.update(
        {
            "pipeline_status": pipeline_status,
            "target_date": request.target_date,
            "modules": [module],
            "source_result": payload,
        }
    )
    # ReviewCore is the independent 21:15 owner.  PARTIAL, EVIDENCE_GAP,
    # and CANNOT_CONFIRM are preserved as evidence but remain retryable;
    # only an exit-0 READY envelope may close this scheduler slot.
    if result["status"] != "SUCCEEDED" or pipeline_status != "READY":
        result.update(
            {
                "status": "FAILED",
                "workload_id": "review_core_pool_pipeline",
                "failure_class": "UPSTREAM_NOT_READY",
                "reason": "REVIEW_CORE_POOL_PIPELINE_NOT_READY",
            }
        )
        raise WorkloadExecutionError(result)
    result["status"] = "SUCCEEDED"
    return result

def _run_stage_center_milestone(
    self, workload: WorkloadDefinition, request: DispatchRequest
) -> dict[str, Any]:
    from .executor_registry import MILESTONE_BY_WORKLOAD, WorkloadExecutionError

    if self.stage_selection_root is None:
        raise WorkloadExecutionError(
            self._failure_result(
                workload.workload_id,
                ["ops.run_stage_center_milestone"],
                "stage selection root not configured",
            )
        )
    node, stage_id, _market = MILESTONE_BY_WORKLOAD[workload.workload_id]
    result = self._run(
        "ops.run_stage_center_milestone",
        [
            "--node", node,
            "--data-root", str(self.data_root),
            "--date", request.business_date,
            "--stage-id", stage_id,
            "--selection-root", str(self.stage_selection_root),
        ],
    )
    result["modules"] = ["ops.run_stage_center_milestone"]
    # The existing 15:55 manager PyTDX owner is independent of the Stage
    # readback. Attempt it after the fupan node returns, even when the Stage
    # reader reports a failure; never turn either result green using the other.
    if (workload.workload_id == "fupan_review_start" and request.slot == "1555"
            and str(getattr(request.mode, "value", request.mode)) == "LIVE"):
        stage_status = result.get("status")
        stage_exit_code = result.get("exit_code")
        result["stage_readback_status"] = stage_status
        result["stage_readback_exit_code"] = stage_exit_code
        try:
            from infrastructure.scheduling.executor_registry_research import (
                _manager_close_recapture_after_stage_workbench,
            )
            recapture = _manager_close_recapture_after_stage_workbench(
                self, request, stage_result=result
            )
        except WorkloadExecutionError as error:
            recapture = dict(error.result)
            recapture["workload_id"] = "manager_close_recapture"
            result["manager_close_recapture"] = recapture
            result["manager_close_recapture_status"] = recapture.get("status", "FAILED")
            result["modules"] = [
                "ops.run_stage_center_milestone",
                "ops.materialize_manager_close_discovery",
            ]
            if stage_status == "SUCCEEDED":
                result.update({
                    "status": "FAILED",
                    "exit_code": recapture.get("exit_code", 2),
                    "failure_class": recapture.get("failure_class", "UPSTREAM_NOT_READY"),
                    "reason": "MANAGER_PYTDX_RECAPTURE_FAILED",
                })
            return result
        result["manager_close_recapture"] = recapture
        result["manager_close_recapture_status"] = recapture.get("status")
        result["modules"] = [
            "ops.run_stage_center_milestone",
            "ops.materialize_manager_close_discovery",
        ]
    return result

def _run_close_review_node(
    self, workload: WorkloadDefinition, request: DispatchRequest
) -> dict[str, Any]:
    from .executor_registry import CLOSE_NODE_BY_WORKLOAD

    node = CLOSE_NODE_BY_WORKLOAD[workload.workload_id]
    arguments = [
        "--node", node,
        "--data-root", str(self.data_root),
        "--business-date", request.business_date,
    ]
    if self.selector_data_root is not None:
        arguments.extend(["--selector-data-root", str(self.selector_data_root)])
    result = self._run("ops.run_v4_close_review_slot", arguments)
    result["modules"] = ["ops.run_v4_close_review_slot"]
    return result

def _a_share_close_review(
    self, request: DispatchRequest
) -> dict[str, Any]:
    from .executor_registry import WorkloadExecutionError

    if self.selector_data_root is None:
        raise WorkloadExecutionError(
            self._failure_result(
                "a_share_close_review",
                ["ops.build_a_share_close_review"],
                "selector data root not configured",
            )
        )
    try:
        panel = resolve_selector_panel(
            self.selector_data_root, request.business_date
        )
    except FileNotFoundError as error:
        result = self._failure_result(
            "a_share_close_review",
            ["ops.build_a_share_close_review"],
            f"selector panel unresolved: {error}",
        )
        # The same exact-date selector may arrive after the close slot.  This
        # is a missing dependency, not a terminal model/contract failure.
        result.update(failure_class="INPUT_MISSING", reason="A_CLOSE_SELECTOR_PANEL_UNAVAILABLE")
        raise WorkloadExecutionError(result) from error
    pointer_dir = self.data_root / ".dispatcher_tmp"
    pointer_dir.mkdir(parents=True, exist_ok=True)
    pointer = pointer_dir / "selector_panel_pointer.txt"
    pointer.write_text(str(panel), encoding="utf-8")
    return self._run(
        "ops.build_a_share_close_review",
        [
            "--data-root", str(self.data_root),
            "--date", request.business_date,
            "--panel-pointer", str(pointer),
        ],
    )


def _hk_connect_close_review(
    self, request: DispatchRequest
) -> dict[str, Any]:
    from .executor_registry import WorkloadExecutionError

    collector_module = "ops.collect_hkconnect_close_snapshot"
    builder_module = "ops.build_close_review"
    modules = [collector_module, builder_module]
    if self.stage_selection_root is None:
        raise WorkloadExecutionError(
            self._failure_result(
                "hk_connect_close_review",
                modules,
                "stage selection root not configured",
            )
        )
    elapsed_wait = 0
    attempts = 0
    while True:
        attempts += 1
        collector = self._run(
            collector_module,
            [
                "--data-root", str(self.data_root),
                "--date", request.business_date,
            ],
        )
        collector["attempts"] = attempts
        collector["slept_seconds"] = elapsed_wait
        if collector["status"] == "SUCCEEDED":
            break

        combined_output = "\n".join(
            str(collector.get(field) or "") for field in ("stdout", "stderr")
        )
        retryable = collector["status"] == "TIMEOUT" or (
            collector["status"] == "FAILED"
            and _HK_CLOSE_CUTOFF_ERROR_PREFIX in combined_output
        )
        if not retryable or elapsed_wait >= _HK_CLOSE_MAX_WAIT_SECONDS:
            collector["workload_id"] = "hk_connect_close_review"
            collector["modules"] = modules
            raise WorkloadExecutionError(collector)

        sleep_seconds = min(
            _HK_CLOSE_RETRY_INTERVAL_SECONDS,
            _HK_CLOSE_MAX_WAIT_SECONDS - elapsed_wait,
        )
        self._sleeper(sleep_seconds)
        elapsed_wait += sleep_seconds

    builder_arguments = [
        "--data-root", str(self.data_root),
        "--date", request.business_date,
        "--stage-selection-root", str(self.stage_selection_root),
    ]
    builder = self._run(builder_module, builder_arguments)
    builder["workload_id"] = "hk_connect_close_review"
    builder["modules"] = modules
    builder["attempts"] = attempts
    builder["slept_seconds"] = elapsed_wait
    if builder["status"] != "SUCCEEDED":
        raise WorkloadExecutionError(builder)
    return builder
