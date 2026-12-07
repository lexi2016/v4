"""Materialize one graph-backed hourly research slot from a frozen input."""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import platform
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import contracts.research as research_contract_module
import domains.research as research_domain_module
import domains.research_hourly as research_hourly_module
import infrastructure.interprocess_lock as interprocess_lock_module
import infrastructure.owned_io as owned_io_module
import infrastructure.owned_path as owned_path_module
import infrastructure.data_store as data_store_module
import infrastructure.market_time as market_time_module
import infrastructure.research_store as research_store_module
import infrastructure.research_source_evidence as research_source_evidence_module
import infrastructure.trading_safety as trading_safety_module
import ops.collect_hourly_research_input as collector_module
import ops.research_shared_bundle as research_shared_bundle_module
import domains.research_source_validation as research_source_validation_module
from contracts.runtime_tasks import DispatchMode, DispatchRequest
from domains.research import build_research_archive
from infrastructure.data_store import NativeDataStore, _sha256
from infrastructure.owned_path import resolve_owned_path
from infrastructure.owned_io import SafeRoot
from infrastructure.research_store import HourlyResearchStore, ResearchArchiveStore
from infrastructure.research_source_evidence import read_zsxq_slot_evidence
from domains.research_source_validation import (
    MORNING_AGGREGATE_TIME_BASIS,
    collector_source_cutoff,
    runner_manual_empty_time_shape,
    runner_source_cutoff,
    runner_timestamp,
    strict_source_receipt_time,
    validate_hourly_stage_source,
    validate_runner_point_in_time_source,
)


def _research_transformer_identity_manifest() -> dict[str, Any]:
    components: dict[str, str] = {}
    for module in (
        research_contract_module,
        research_domain_module,
        research_hourly_module,
        data_store_module,
        owned_path_module,
        owned_io_module,
        interprocess_lock_module,
        market_time_module,
        trading_safety_module,
        collector_module,
        research_source_evidence_module,
        research_source_validation_module,
        research_store_module,
    ):
        source_file = inspect.getsourcefile(module)
        if source_file is None:
            raise ValueError("hourly research transformer source is unavailable")
        components[module.__name__] = hashlib.sha256(
            Path(source_file).read_bytes()
        ).hexdigest()
    components["ops.run_hourly_research"] = hashlib.sha256(
        Path(__file__).read_bytes()
    ).hexdigest()
    shared_bundle = research_shared_bundle_module.build_research_shared_bundle()
    if re.fullmatch(r"[0-9a-f]{64}", str(shared_bundle.get("bundle_sha256") or "")) is None:
        raise ValueError("hourly research shared bundle identity is invalid")
    return {
        "schema_version": "v3_5.research_transformer_identity.v2",
        "python_implementation": platform.python_implementation(),
        "python_version": platform.python_version(),
        "components": components,
        "shared_bundle_sha256": shared_bundle["bundle_sha256"],
        "shared_bundle_manifest_sha256": shared_bundle["manifest_sha256"],
    }


def _research_transformer_identity_sha256() -> str:
    identity = _research_transformer_identity_manifest()
    encoded = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _default_source(data_root: Path, business_date: str, slot: str) -> Path:
    return resolve_owned_path(
        data_root,
        f"research/incoming/{business_date}/{slot}.json",
    )


def _publish_runtime_evidence(
    *,
    data_root: Path,
    business_date: str,
    slot: str,
    mode: str,
    source_sha256: str,
    source_pit_cutoff: str,
    expected_pit_cutoff: str,
    publication: dict[str, Any] | None,
    empty_result: bool = False,
    ready_empty_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    store = NativeDataStore(data_root)
    ready_empty = publication is not None and empty_result
    artifact_status = (
        "NOT_MATERIALIZED"
        if publication is None
        else "READY_EMPTY"
        if ready_empty
        else "READY_WITH_RESEARCH_POOL"
    )
    artifact_relative = f"hourly_research/{business_date}/{slot}/summary.json"
    summary = {
        "schema_version": "v3_5.hourly_research_summary.v1",
        "status": artifact_status,
        "business_date": business_date,
        "trade_date": business_date,
        "slot": slot,
        "mode": mode,
        "source_sha256": source_sha256,
        "source_pit_cutoff": source_pit_cutoff,
        "expected_pit_cutoff": expected_pit_cutoff,
        "payload_path": str((publication or {}).get("payload_path") or ""),
        "payload_sha256": str((publication or {}).get("payload_sha256") or ""),
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    if ready_empty and ready_empty_evidence is not None:
        summary["ready_empty_evidence_v1"] = dict(ready_empty_evidence)
        summary["capture_origin"] = "ORIGINAL_SLOT"
        summary["execution_origin"] = "MANUAL_RECOVERY"
        summary["materialized_at"] = ready_empty_evidence.get("materialized_at")
        summary["available_at"] = ready_empty_evidence.get("available_at")
        summary["natural_execution_verified"] = False
    store._write(artifact_relative, summary)
    event = {
        "schema_version": "v3_5.research_event.v1",
        "status": "READY" if publication is not None else "NOT_MATERIALIZED",
        "trade_date": business_date,
        "slot": slot,
        "event_id": f"research:{business_date}:{slot}:{source_sha256[:12]}",
        "event_reason": "hourly_research_generation_completed",
        "artifact_path": artifact_relative,
        "source_sha256": source_sha256,
        "source_pit_cutoff": source_pit_cutoff,
        "expected_pit_cutoff": expected_pit_cutoff,
        "write_policy": "read_only",
        "recommendation_status": "RESEARCH_ONLY",
        "default_status": "RESEARCH_ONLY",
        "buy_gate_effect": "none",
        "live_order_effect": "none",
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    event["hourly_artifact_status"] = artifact_status
    if ready_empty and ready_empty_evidence is not None:
        event["ready_empty_evidence_v1"] = dict(ready_empty_evidence)
        event["capture_origin"] = "ORIGINAL_SLOT"
        event["execution_origin"] = "MANUAL_RECOVERY"
        event["materialized_at"] = ready_empty_evidence.get("materialized_at")
        event["available_at"] = ready_empty_evidence.get("available_at")
        event["natural_execution_verified"] = False
    if mode == "LIVE":
        event_relative = (
            "research_module/runtime_outputs/events/latest_research_event.json"
        )
        event_path = resolve_owned_path(data_root, event_relative)
        existing: dict[str, Any] = {}
        if event_path.is_file():
            try:
                loaded = json.loads(event_path.read_text(encoding="utf-8-sig"))
                existing = dict(loaded) if isinstance(loaded, dict) else {}
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                existing = {}
        existing_key = (str(existing.get("trade_date") or ""), str(existing.get("slot") or ""))
        if existing_key <= (business_date, slot):
            store._write(event_relative, event)
    for node_id in (
        "hourly_research_delta",
        "v3_hourly_research_delta_0730_1530",
    ):
        store._write(
            f"runtime_graph/evidence/node_action_status/{business_date}/{node_id}.json",
            {
                "schema_version": "v3_5.runtime_graph_node_receipt.v1",
                "node_id": node_id,
                "status": "READY" if publication is not None else "NOT_MATERIALIZED",
                "effective_status": artifact_status,
                "business_date": business_date,
                "trade_date": business_date,
                "slot": slot,
                "artifact_path": artifact_relative,
                "source_sha256": source_sha256,
                "source_pit_cutoff": source_pit_cutoff,
                "expected_pit_cutoff": expected_pit_cutoff,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            },
        )
    return {
        "runtime_status": summary["status"],
        "runtime_artifact_path": artifact_relative,
        "runtime_event_id": event["event_id"],
    }


def _timestamp(value: Any, field: str) -> datetime:
    return runner_timestamp(value, field)


def _validate_point_in_time_source(
    source: dict[str, Any],
    *,
    business_date: str,
    slot: str,
    allow_late_observation_times: bool = False,
    allow_manual_materialization: bool = False,
) -> None:
    return validate_runner_point_in_time_source(
        source,
        business_date=business_date,
        slot=slot,
        allow_late_observation_times=allow_late_observation_times,
        allow_manual_materialization=allow_manual_materialization,
    )


def _verified_manual_empty_source(
    *, data_root: Path, source: Path | None, source_path: Path,
    source_payload: dict[str, Any], business_date: str, slot: str,
) -> bool:
    """Verify one explicit same-slot manual admission of READY_EMPTY evidence."""
    if source is not None or slot != "1700":
        return False
    expected_input = resolve_owned_path(
        data_root, f"research/incoming/{business_date}/{slot}.json"
    )
    try:
        if source_path.resolve() != expected_input.resolve():
            return False
    except OSError:
        return False
    manifest = source_payload.get("source_manifest")
    if not isinstance(manifest, dict):
        return False
    expected_receipt = (
        f"research_module/runtime_outputs/zsxq_hourly/{business_date}/{slot}/"
        f"v35_zsxq_hourly_status_{business_date}_{slot}.json"
    )
    if (
        manifest.get("trade_date") != business_date
        or manifest.get("hourly_slot") != slot
        or manifest.get("materialization_origin") != "MANUAL_RECOVERY"
        or manifest.get("capture_origin") != "ORIGINAL_SLOT"
        or manifest.get("original_time_capture") is not True
        or manifest.get("natural_execution_verified") is not False
        or manifest.get("source_receipts") != [expected_receipt]
        or not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get("source_receipt_sha256") or ""))
    ):
        return False
    evidence = read_zsxq_slot_evidence(data_root, business_date, slot)
    if evidence is None:
        return False
    status, status_path = evidence.status, evidence.status_path
    if status.get("status") != "READY_EMPTY":
        return False
    if (
        evidence.status_sha256 != manifest.get("source_receipt_sha256")
        or manifest.get("fetched_at") != status.get("fetched_at")
        or manifest.get("source_cutoff") != status.get("source_cutoff")
        or manifest.get("pit_cutoff") != collector_source_cutoff(business_date, slot).isoformat(timespec="seconds")
        or manifest.get("source_cutoff") != manifest.get("pit_cutoff")
    ):
        return False
    source_proof = manifest.get("ready_empty_source_proof")
    if not isinstance(source_proof, dict):
        return False
    expected_proof = {
        "schema_version": "v3_5.zsxq_ready_empty.v1",
        "trade_date": business_date,
        "slot": slot,
        "status": "READY_EMPTY",
        "source_receipt_path": expected_receipt,
        "source_receipt_sha256": evidence.status_sha256,
        "summary_sha256": evidence.summary_sha256,
        "fetch_result_sha256": evidence.fetch_result_sha256,
        "fetch_ok": True,
        "fetch_success": True,
        "page_count": status.get("page_count"),
        "topic_count": 0,
        "effective_topic_count": 0,
        "fetched_at": status.get("fetched_at"),
        "source_cutoff": status.get("source_cutoff"),
        "capture_origin": "ORIGINAL_SLOT",
        "materialization_origin": "MANUAL_RECOVERY",
        "materialized_at": manifest.get("materialized_at"),
        "available_at": manifest.get("available_at"),
        "natural_execution_verified": False,
    }
    if source_proof != expected_proof:
        return False
    fetched_at = strict_source_receipt_time(status.get("fetched_at"))
    materialized_at = strict_source_receipt_time(manifest.get("materialized_at"))
    if (
        fetched_at is None
        or fetched_at.strftime("%Y%m%d") != business_date
        or fetched_at > collector_source_cutoff(business_date, slot)
        or materialized_at is None
        or materialized_at.strftime("%Y%m%d") != business_date
        or materialized_at < collector_source_cutoff(business_date, slot)
        or manifest.get("available_at") != manifest.get("materialized_at")
        or manifest.get("generated_at") != manifest.get("materialized_at")
        or manifest.get("published_at") != manifest.get("materialized_at")
    ):
        return False
    empty_fields = (
        "raw_items", "research_items", "stock_research_timeline",
        "stock_research_daily",
    )
    hourly = source_payload.get("hourly_research")
    return (
        all(source_payload.get(field) == [] for field in empty_fields)
        and isinstance(hourly, dict)
        and hourly.get("trade_date") == business_date
        and hourly.get("latest_slot") == slot
        and hourly.get("status") == "READY_EMPTY"
        and hourly.get("row_count") == 0
    )


def run_hourly_research_file(
    *,
    data_root: Path,
    source: Path | None,
    business_date: str,
    target_date: str,
    slot: str,
    mode: str,
    expected_source_sha256: str | None = None,
) -> dict[str, Any]:
    normalized_mode = DispatchMode(str(mode).upper())
    request = DispatchRequest(
        scheduled_date=business_date,
        business_date=business_date,
        target_date=target_date,
        slot=slot,
        mode=normalized_mode,
    )
    if request.target_date != request.business_date:
        raise ValueError(
            "hourly research target_date must equal business_date"
        )
    data_root = Path(data_root)
    source_path = (
        _default_source(data_root, request.business_date, request.slot)
        if source is None
        else Path(source)
    )
    with source_path.open("rb") as handle:
        raw = handle.read()
        source_mtime = os.fstat(handle.fileno()).st_mtime
    source_sha = hashlib.sha256(raw).hexdigest()
    if expected_source_sha256 is not None and (
        re.fullmatch(r"[0-9a-f]{64}", expected_source_sha256) is None
        or source_sha != expected_source_sha256
    ):
        raise ValueError("HOURLY_SOURCE_SHA_MISMATCH")
    source_payload = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(source_payload, dict):
        raise ValueError("hourly research source must be an object")
    stage_cutoff = runner_source_cutoff(request.business_date, request.slot)
    source_manifest = source_payload.get("source_manifest")
    morning_ready_at = None
    if (isinstance(source_manifest, dict)
            and source_manifest.get("publication_time_basis") == MORNING_AGGREGATE_TIME_BASIS):
        actual_mtime = datetime.fromtimestamp(source_mtime, tz=stage_cutoff.tzinfo)
        physical_deadline = stage_cutoff.replace(hour=9, minute=15, second=0, microsecond=0)
        if actual_mtime.date() != physical_deadline.date() or actual_mtime >= physical_deadline:
            raise ValueError("MORNING_AGGREGATE_PHYSICAL_PUBLICATION_OUTSIDE_STAGE_WINDOW")
        declared = strict_source_receipt_time(source_manifest.get("available_at"))
        if declared is not None:
            morning_ready_at = max(declared, actual_mtime)
    source_pit_cutoff = (
        str(source_manifest.get("pit_cutoff") or "")
        if isinstance(source_manifest, dict)
        else ""
    )
    source_identity = (
        f"research/incoming/{request.business_date}/{request.slot}.json"
        if source is None
        else "EXTERNAL_READ_ONLY"
    )
    recovery_match = re.fullmatch(
        rf"{re.escape(request.slot)}\.recovery-([0-9a-f]{{16}})\.json",
        source_path.name,
    )
    expected_recovery_parent = resolve_owned_path(
        data_root, f"research/incoming/{request.business_date}"
    )
    recovery_gaps = source_payload.get("cannot_confirm")
    verified_late_recovery = (
        source is not None
        and recovery_match is not None
        and source_sha.startswith(recovery_match.group(1))
        and source_path.resolve().parent == expected_recovery_parent.resolve()
        and isinstance(recovery_gaps, list)
        and any(
            isinstance(gap, dict)
            and gap.get("reason") == "ZSXQ_RECOVERY_FETCHED_AFTER_SLOT"
            for gap in recovery_gaps
        )
    )
    verified_manual_empty = _verified_manual_empty_source(
        data_root=data_root,
        source=source,
        source_path=source_path,
        source_payload=source_payload,
        business_date=request.business_date,
        slot=request.slot,
    )
    # Validate the actual recovery clock separately from its receipt proof.
    # This lets an unauthenticated empty candidate reach the existing
    # NOT_MATERIALIZED guard instead of being misreported as a PIT-time error.
    # Only verified_manual_empty can authorize publication below.
    manual_empty_time_shape = (
        source is None
        and runner_manual_empty_time_shape(
            source_payload,
            business_date=request.business_date,
            slot=request.slot,
            mode=request.mode.value,
        )
    )
    manual_empty_time_allowed = verified_manual_empty or manual_empty_time_shape
    _validate_point_in_time_source(
        source_payload,
        business_date=request.business_date,
        slot=request.slot,
        allow_late_observation_times=verified_late_recovery,
        allow_manual_materialization=manual_empty_time_allowed,
    )
    validate_hourly_stage_source(
        source_payload, trade_date=request.business_date, slot=request.slot,
        cutoff=stage_cutoff,
        allow_late_observations=verified_late_recovery,
        allow_manual_materialization=manual_empty_time_allowed,
        validating_logical_archive_slot=True,
    )
    store = HourlyResearchStore(data_root)
    transformer_identity_sha = _research_transformer_identity_sha256()
    has_rows = bool(source_payload.get("stock_research_timeline")) and bool(
        source_payload.get("stock_research_daily")
    )
    # A completed collector with no research rows is an upstream evidence
    # boundary, not a successful empty hourly artifact.  Keep compatibility
    # with older hand-built inputs that only carry the canonical timeline and
    # daily collections, while rejecting the current collector's explicit
    # empty raw/normalized collections before touching the formal store.
    raw_items = source_payload.get("raw_items")
    research_items = source_payload.get("research_items")
    if isinstance(raw_items, list) and isinstance(research_items, list):
        has_rows = has_rows and bool(raw_items) and bool(research_items)
    if not has_rows and not verified_manual_empty:
        return {
            "schema_version": "v3_5.hourly_research_run.v1",
            "status": "NOT_MATERIALIZED",
            "failure_class": "UPSTREAM_NOT_READY",
            "reason": "HOURLY_RESEARCH_INPUT_NOT_MATERIALIZED",
            "hourly_artifact_status": "NOT_MATERIALIZED",
            "business_date": request.business_date,
            "target_date": request.target_date,
            "slot": request.slot,
            "mode": request.mode.value,
            "source_path": source_identity,
            "external_source_sha256": source_sha,
            "source_pit_cutoff": source_pit_cutoff,
            "expected_pit_cutoff": stage_cutoff.isoformat(timespec="seconds"),
            "external_source_read_only": True,
            "row_count": 0,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
    # Preserve the exact already-read source bytes; do not change source,
    # archive, receipt or phase6 identity. A previous import may gain this
    # missing witness on retry without replacing any published artifact.
    source_relative = f"research/hourly/source/{source_sha}.json"
    source_io = SafeRoot(data_root)
    if len(raw) > 64 * 1024 * 1024:
        raise ValueError("HOURLY_SOURCE_WITNESS_TOO_LARGE")
    try:
        prior_source = source_io.read_bytes(source_relative)
    except FileNotFoundError:
        try:
            source_io.write_bytes(source_relative, raw, require_absent=True)
        except FileExistsError:
            if source_io.read_bytes(source_relative) != raw:
                raise ValueError("HOURLY_SOURCE_WITNESS_SHA_CONFLICT")
    else:
        if prior_source != raw:
            raise ValueError("HOURLY_SOURCE_WITNESS_SHA_CONFLICT")
    publication = None
    archive_payload: dict[str, Any] | None = None
    should_materialize = has_rows or verified_manual_empty
    if should_materialize:
        publication = store.reuse_matching_source(
            request.business_date,
            request.slot,
            mode=request.mode.value,
            source_input_sha256=source_sha,
            transformer_identity_sha256=transformer_identity_sha,
        )
    if should_materialize and publication is None:
        archive_payload = build_research_archive(
            source_payload,
            source_input_sha256=source_sha,
        )
        if archive_payload["archive_date"] != request.business_date:
            raise ValueError("hourly research source date mismatch")
        # Normal publication is delegated to HourlyResearchStore.publish(),
        # which has the narrow payload-without-receipt recovery path.  Reading
        # first would classify that recoverable interrupted state as a
        # manifest/receipt tamper and prevent the second attempt from
        # reaching the store's idempotent repair logic.  A verified late
        # recovery still requires a complete prior artifact because replace()
        # must CAS against its exact SHA.
        existing_payload = (
            store.read_exact(
                request.business_date,
                request.slot,
                mode=request.mode.value,
            )
            if verified_late_recovery
            else None
        )
        if existing_payload is not None and verified_late_recovery:
            publication = store.replace(
                archive_payload,
                slot=request.slot,
                mode=request.mode.value,
                expected_sha256=_sha256(existing_payload),
                reason="VERIFIED_LATE_SOURCE_RECOVERY",
                transformer_identity_sha256=transformer_identity_sha,
            )
        else:
            publication = store.publish(
                archive_payload,
                slot=request.slot,
                mode=request.mode.value,
                transformer_identity_sha256=transformer_identity_sha,
            )
    exact_archive_publication = None
    if (
        has_rows
        and request.mode is DispatchMode.LIVE
        and request.slot == "2100"
    ):
        if archive_payload is None:
            archive_payload = store.read_exact(
                request.business_date,
                request.slot,
                mode=request.mode.value,
            )
        if archive_payload is None:
            raise ValueError("verified LIVE 2100 archive is missing")
        exact_archive_publication = ResearchArchiveStore(data_root).publish(
            archive_payload,
            mode="LIVE",
        )
    ready_empty_evidence = None
    if verified_manual_empty:
        if archive_payload is None:
            archive_payload = store.read_exact(
                request.business_date,
                request.slot,
                mode=request.mode.value,
            )
        if not isinstance(archive_payload, dict):
            raise ValueError("verified READY_EMPTY hourly archive is missing")
        ready_empty_evidence = archive_payload.get("ready_empty_evidence_v1")
        if not isinstance(ready_empty_evidence, dict):
            raise ValueError("verified READY_EMPTY hourly archive evidence is missing")
    runtime_evidence = _publish_runtime_evidence(
        data_root=data_root,
        business_date=request.business_date,
        slot=request.slot,
        mode=request.mode.value,
        source_sha256=source_sha,
        source_pit_cutoff=source_pit_cutoff,
        expected_pit_cutoff=stage_cutoff.isoformat(timespec="seconds"),
        publication=publication,
        empty_result=verified_manual_empty,
        ready_empty_evidence=ready_empty_evidence,
    )
    return {
        "schema_version": "v3_5.hourly_research_run.v1",
        "status": "SUCCEEDED",
        "business_date": request.business_date,
        "target_date": request.target_date,
        "slot": request.slot,
        "mode": request.mode.value,
        "source_path": source_identity,
        "external_source_sha256": source_sha,
        "source_pit_cutoff": source_pit_cutoff,
        "expected_pit_cutoff": stage_cutoff.isoformat(timespec="seconds"),
        "external_source_read_only": True,
        "capture_origin": "ORIGINAL_SLOT",
        "execution_origin": "MANUAL_RECOVERY" if verified_manual_empty else "ORIGINAL_SLOT",
        "materialized_at": (
            str((source_payload.get("source_manifest") or {}).get("materialized_at") or "")
            if verified_manual_empty
            else ""
        ),
        "available_at": (
            morning_ready_at.isoformat(timespec="microseconds") if morning_ready_at is not None
            else str((source_payload.get("source_manifest") or {}).get("available_at") or "")
            if verified_manual_empty else ""
        ),
        **({"availability_time_basis": "MAX_AGGREGATE_INPUT_MTIME_AND_DECLARED_CLOCK"}
           if morning_ready_at is not None else {}),
        "natural_execution_verified": False,
        "hourly_artifact_status": runtime_evidence["runtime_status"],
        **(
            {
                "article_count": 0,
                "stock_pool_count": 0,
                "ready_empty_evidence_v1": ready_empty_evidence,
                "source_receipt_sha256": ready_empty_evidence["source_receipt_sha256"],
                "summary_sha256": ready_empty_evidence["summary_sha256"],
                "fetch_result_sha256": ready_empty_evidence["fetch_result_sha256"],
                "source_receipt_path": ready_empty_evidence["source_receipt_path"],
                "source_cutoff": ready_empty_evidence["source_cutoff"],
                "fetched_at": ready_empty_evidence["fetched_at"],
            }
            if ready_empty_evidence is not None
            else {}
        ),
        **(publication or {
            "payload_path": "",
            "receipt_path": "",
            "payload_sha256": "",
            "latest_updated": False,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }),
        **(
            {
                "exact_archive_path": exact_archive_publication["payload_path"],
                "exact_archive_receipt_path": exact_archive_publication[
                    "receipt_path"
                ],
                "exact_archive_payload_sha256": exact_archive_publication[
                    "payload_sha256"
                ],
                "exact_archive_latest_updated": exact_archive_publication[
                    "latest_updated"
                ],
            }
            if exact_archive_publication is not None
            else {}
        ),
        **runtime_evidence,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Materialize one V3.5 hourly research slot"
    )
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--target-date", required=True)
    parser.add_argument("--slot", required=True)
    parser.add_argument(
        "--mode",
        required=True,
        type=str.upper,
        choices=tuple(item.value for item in DispatchMode),
    )
    parser.add_argument("--source", type=Path)
    parser.add_argument("--expected-source-sha256", help="Optional approved raw-byte SHA; checked before writing")
    args = parser.parse_args()
    try:
        result = run_hourly_research_file(
            data_root=args.data_root,
            source=args.source,
            business_date=args.date,
            target_date=args.target_date,
            slot=args.slot,
            mode=args.mode,
            expected_source_sha256=args.expected_source_sha256,
        )
    except FileNotFoundError:
        result = {
            "schema_version": "v3_5.hourly_research_run.v1",
            "status": "NOT_MATERIALIZED",
            "business_date": args.date,
            "target_date": args.target_date,
            "slot": args.slot,
            "mode": args.mode,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("status") in {"SUCCEEDED", "ALREADY_EXISTS"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
