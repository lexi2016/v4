"""Evaluate the scheduled business lanes without running auxiliary owners."""
from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
from typing import Any, Callable

from v4_core.config import V4Config
from v4_core.contracts.workflows import timestamp
from v4_core.runner.a_daily_authority import publish_a_daily
from v4_core.runner.cache_lanes import publish_stage7, read_hk_cache, read_stage7, write_hk_cache
from v4_core.runner.evidence import DatedInputs, EvidenceError, SAFETY_FLAGS, aware_time, iso_date, mapping, require, symbol
from v4_core.runner.main_windows import materialize_stage_window
from v4_core.runner.live_research_owner import owner_roots, preopen_sources
from v4_core.runner.review_inputs import compose_review_core, lane_or_gap
from v4_core.runner.schedule import MAIN_STAGES, folded_readbacks
from v4_core.runner.state import WriterLease
from v4_core.storage.db import V4Store


_MAIN_STAGE_CLOCKS = {stage.stage_id: f"{h:02d}:{m:02d}" for (h, m), stage in MAIN_STAGES.items()}
_INTRADAY_SLOT = "slot_3_intraday_stage"


def _stage_writeback_guard(cfg, day, slot, clock, prior, provenance):
    """Protect the shared slot-3 projection from out-of-order stage publication."""
    detail = prior["detail"] if prior else {}
    prior_stage = (detail.get("stage_id") or detail.get("stage")) if isinstance(detail, dict) else None
    prior_clock = _MAIN_STAGE_CLOCKS.get(prior_stage) if isinstance(prior_stage, str) else None
    saved_clock = prior["schedule_time"] if prior else None
    known_clocks = [value for value in (prior_clock, saved_clock) if value in _MAIN_STAGE_CLOCKS.values()]
    if any(value > clock for value in known_clocks):
        return "PRESERVED_NEWER_STAGE"
    if slot != _INTRADAY_SLOT:
        return None
    repairing = (provenance or {}).get("execution_mode") in {"BACKFILL", "RECOVERY"}
    if prior and repairing and prior_clock is None:
        return "PRESERVED_UNVERIFIED_STAGE_ORDER"

    journal_dir = cfg.logs_dir / "daily_windows"
    for stage, later in _MAIN_STAGE_CLOCKS.items():
        if later <= clock:
            continue
        path = journal_dir / f"{day}_{later.replace(':', '')}.jsonl"
        try:
            if path.resolve() != path:
                return "PRESERVED_UNVERIFIED_STAGE_ORDER"
            with path.open("rb") as handle:
                raw = handle.read(2 * 1024**2 + 1)
            if len(raw) > 2 * 1024**2:
                return "PRESERVED_UNVERIFIED_STAGE_ORDER"
            records = [json.loads(line) for line in raw.splitlines()]
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return "PRESERVED_UNVERIFIED_STAGE_ORDER"
        for record in records:
            if not isinstance(record, dict):
                return "PRESERVED_UNVERIFIED_STAGE_ORDER"
            if (record.get("execution_mode") != "NATURAL" or record.get("trade_date") != day
                    or record.get("slot_id") != slot or record.get("window") != later
                    or record.get("schedule_status") not in {"DONE", "PARTIAL", "CANNOT_CONFIRM"}):
                continue
            workload = record.get("workload")
            if not isinstance(workload, dict):
                continue
            bound = workload.get("detail")
            run = workload.get("run_id")
            if (isinstance(bound, dict) and bound.get("stage_id") == stage and isinstance(run, str) and run
                    and workload.get("trade_date") == day and workload.get("schedule_time") == later
                    and workload.get("slot_id") == slot
                    and workload.get("execution_ref") == f"v4core://{day}/{slot}/{run}"):
                return "PRESERVED_NEWER_STAGE"
    return None


def _gap(reason: str) -> dict[str, Any]:
    return {"status": "CANNOT_CONFIRM", "reason": reason, **SAFETY_FLAGS}


def _bind_factors(inputs: DatedInputs, store: V4Store) -> tuple[dict[str, Any], dict[str, dict[str, float]]]:
    entry = inputs.entry("a_daily")
    evidence = inputs.file(entry.get("factors"))
    rows = evidence.json()
    require(isinstance(rows, list) and rows, "A_VERIFIED_FACTORS_UNAVAILABLE")
    references = store.get_a_daily_reference_inputs(inputs.trade_date)
    expected = {(row["symbol"], inputs.trade_date) for row in references}
    allowed = expected | {(row["symbol"], row["prior_date"]) for row in references if row["prior_date"]}
    checked: dict[tuple[str, str], dict] = {}
    for value in rows:
        row = mapping(value, "A_VERIFIED_FACTOR_INVALID")
        code = symbol(row.get("symbol"), "A")
        factor = row.get("adj_factor")
        day = iso_date(row.get("trade_date"))
        key = (code, day)
        require(row.get("market") == "A" and key in allowed and key not in checked
                and type(factor) in {int, float} and math.isfinite(factor) and factor > 0,
                "A_VERIFIED_FACTOR_IDENTITY_MISMATCH")
        checked[key] = {"market": "A", "symbol": code, "trade_date": day, "adj_factor": factor}
    require(expected <= checked.keys(), "A_VERIFIED_FACTORS_SYMBOL_MISMATCH")
    store.upsert_adj_factors(list(checked.values()))
    bound: dict[str, dict[str, float]] = {}
    for (code, day), row in checked.items():
        bound.setdefault(code, {})[day] = row["adj_factor"]
    return evidence.identity(), bound


def _qualified_asof(entry: dict, day: str, asof: datetime, lane: str) -> None:
    observed = aware_time(entry.get("observed_at"))
    require(observed.date().isoformat() == day and observed <= asof,
            f"{lane}_EVIDENCE_AFTER_READBACK:{observed.isoformat()}")


def _known_count(payload):
    return len(payload) if isinstance(payload, list) else None


def _record_native_close_review(cfg, index, outcome, start, observed, slot, lease, provenance):
    """Write one execution reference for a close publication selected in this dispatch."""
    day = start.date().isoformat()
    reference = next((record for record in outcome["publications"]
                      if record["kind"] == "review" and record["slot"] == "close"), None)
    if reference is None:
        return None
    selected = index.read(day, "review", "close", publication_id=reference["publication_id"])
    if (selected is None or selected["execution_mode"] != provenance["execution_mode"]
            or not start <= timestamp(selected["observed_at"], day) <= observed):
        return None

    product = selected["payload"]
    def section_status(section):
        if (isinstance(section, dict) and section.get("trade_date") in {day, day.replace("-", "")}
                and isinstance(status := section.get("status"), str)):
            return status
        return "CANNOT_CONFIRM"

    markets = product.get("market_reviews")
    markets = markets if isinstance(markets, dict) else {}
    market_state = {market: section_status(markets.get(market)) for market in ("A", "HK")}
    research_state = section_status(product.get("research_review"))
    ready = {"READY", "GENERATED", "DONE"}
    states = [*market_state.values(), research_state]
    complete = product.get("status") in ready and all(state in ready for state in states)
    gaps = product.get("cannot_confirm")
    gaps = gaps if isinstance(gaps, list) else []
    coverage_gaps = [f"NATIVE_REVIEW_{market}_NOT_READY" for market, state in market_state.items()
                     if state not in ready]
    if research_state not in ready:
        coverage_gaps.append("NATIVE_RESEARCH_REVIEW_NOT_READY")
    detail = {
        "trade_date": day, "review_publication_id": selected["publication_id"],
        "review_run_id": selected["run_id"], "input_sha256": selected["input_sha256"],
        "publication_status": product.get("status", "CANNOT_CONFIRM"), "market_status": market_state,
        "research_status": research_state, "cannot_confirm": [*gaps, *coverage_gaps],
        **provenance, **SAFETY_FLAGS,
    }
    partial = any(state in ready or state.startswith(("PARTIAL", "MODEL_REVIEW_")) for state in states)
    status = "DONE" if complete else "PARTIAL" if partial else "CANNOT_CONFIRM"
    workload = V4Store(cfg.db_path).record_slot_execution(
        day, slot, "Review Core复盘池链与维护", start.strftime("%H:%M"), status, lease.owner["token"], detail,
    )
    return status, workload, {"native_publications": outcome}


def _native_window(cfg, start, observed, slot, lease, provenance):
    from v4_core.runner.workflow_owner import WorkflowOwner

    owner = WorkflowOwner(cfg)
    day = start.date().isoformat()
    mode = (provenance or {}).get("execution_mode")
    if mode not in {"NATURAL", "BACKFILL", "RECOVERY"}:
        return None, None
    outcome = owner.run_date(day, asof=observed, mode=mode, run_id=lease.owner["token"], scheduled_for=start,
                             derive_missing=True)
    if slot == "slot_6_review_and_maint" and (start.hour, start.minute) == (21, 15):
        review = _record_native_close_review(cfg, owner.publications, outcome, start, observed, slot, lease, provenance)
        if review:
            return review, outcome
    main = MAIN_STAGES.get((start.hour, start.minute))
    if main:
        record = owner.publications.read(day, "stage", main.stage_id)
        if record:
            detail = {
                "trade_date": day, "stage_id": main.stage_id, "publication_id": record["publication_id"],
                "input_sha256": record["input_sha256"], "markets": {market: {
                    "status": group["data_completeness"], "owner_row_count": len(group["rows"]),
                    "cannot_confirm": group["gaps"],
                } for market, group in record["payload"]["markets"].items()}, **(provenance or {}), **SAFETY_FLAGS,
            }
            expected = {"HK"} if main.stage_id == "STAGE_1545_1555" else {"A", "HK"}
            complete = expected <= detail["markets"].keys() and all(
                group["status"] in {"READY", "READY_EMPTY"} and not group["cannot_confirm"]
                for group in detail["markets"].values()
            )
            if record["execution_mode"] != mode or record["run_id"] != lease.owner["token"]:
                detail["referenced_execution_mode"] = record["execution_mode"]
                detail["natural_verified"] = False
                complete = False
            status = "DONE" if complete else "PARTIAL"
            store = V4Store(cfg.db_path)
            old = next((row for row in store.get_slot_executions(day) if row["slot_id"] == slot), None)
            clock = start.strftime("%H:%M")
            preserved = _stage_writeback_guard(cfg, day, slot, clock, old, provenance)
            workload = {"trade_date": day, "slot_id": slot, "schedule_time": clock, "status": status,
                        "run_id": lease.owner["token"], "detail": detail, "slot_writeback": preserved} if preserved else (
                store.record_slot_execution(day, slot, f"Native stage {main.stage_id}", clock,
                                            status, lease.owner["token"], detail)
            )
            return (status, workload, {"native_publications": outcome}), outcome
    return None, outcome


def dispatch_window(
    cfg: V4Config, start: datetime, observed: datetime, phase: str, slot: str, lease: WriterLease,
    *, inputs: DatedInputs | None, inputs_gap: str, run_slot: Callable[..., dict],
    hk_bars_json: Path | None, run_a_pipeline: Callable[[dict[str, dict[str, float]]], dict],
    wait_for_observation: Callable[[dict], dict] | None = None,
    stage_owner_root: Path | None = None,
    receipt_provenance: dict[str, str] | None = None,
    preopen_owner_root: Path | None = None,
    a_daily_evidence_asof: datetime | None = None,
) -> tuple[str, dict, dict]:
    day = start.date().isoformat()
    native_outcome = None
    if cfg.native_workflows:
        native_result, native_outcome = _native_window(cfg, start, observed, slot, lease, receipt_provenance)
        if native_result:
            return native_result
        stage_owner_root = None
        preopen_owner_root = None
    main = MAIN_STAGES.get((start.hour, start.minute))
    if main:
        folded = folded_readbacks(inputs, main, observed)
        if stage_owner_root is None:
            workload = run_slot(cfg, day, slot, phase=phase, stage=main.stage_id, lease=lease,
                                receipt_provenance=receipt_provenance)
        else:
            store = V4Store(cfg.db_path)
            isolated = set(store.get_a_workbench_quarantines(day))
            stage_result = materialize_stage_window(
                cfg.data_dir, stage_owner_root, start, main.stage_id, observed, isolated_a=isolated,
                provenance=receipt_provenance,
            )
            stage_result = {**stage_result, **(receipt_provenance or {})}
            status = "DONE" if stage_result["status"] == "READY" else stage_result["status"]
            clock = start.strftime("%H:%M")
            prior = next((row for row in store.get_slot_executions(day) if row["slot_id"] == slot), None)
            preserved = _stage_writeback_guard(cfg, day, slot, clock, prior, receipt_provenance)
            if preserved:
                workload = {"trade_date": day, "slot_id": slot, "schedule_time": clock, "status": status,
                            "run_id": lease.owner["token"], "detail": stage_result,
                            "slot_writeback": preserved}
            else:
                workload = store.record_slot_execution(
                    day, slot, f"Stage Center {main.stage_id}", clock, status, lease.owner["token"], stage_result,
                )
        details: dict[str, Any] = {"folded_tasks": folded}
        if phase == "main_stage7":
            try:
                require(inputs is not None, inputs_gap)
                _qualified_asof(inputs.entry("stage7"), day, observed, "STAGE7")
                details["stage7_formal"] = publish_stage7(cfg.data_dir, inputs)
            except EvidenceError as exc:
                details["stage7_formal"] = _gap(str(exc))
        if phase == "main_preopen" and inputs and inputs.payload.get("stage7_prior_source_date"):
            try:
                source = iso_date(inputs.payload["stage7_prior_source_date"])
                details["stage7_prior"], _ = read_stage7(cfg.data_dir, source, day)
            except EvidenceError as exc:
                details["stage7_prior"] = _gap(str(exc))
        all_ready = workload.get("status") == "DONE" and all(value["status"] == "READY" for value in folded.values())
        linked = [value["status"] for key, value in details.items() if key != "folded_tasks"]
        all_ready = all_ready and all(status == "READY" for status in linked)
        any_ready = workload.get("status") in {"DONE", "PARTIAL"} or "READY" in linked or any(
            value["status"] == "READY" for value in folded.values()
        )
        return ("DONE" if all_ready else "PARTIAL" if any_ready else "CANNOT_CONFIRM"), workload, details

    if phase == "native_workflow":
        if native_outcome is None:
            return "CANNOT_CONFIRM", _gap("NATIVE_WORKFLOW_PROVENANCE_UNAVAILABLE"), {}
        status = {"READY": "DONE", "PARTIAL": "PARTIAL"}.get(native_outcome["status"], "CANNOT_CONFIRM")
        return status, native_outcome, {}

    if phase == "source_check":
        try:
            formal, _ = read_stage7(cfg.data_dir, day)
        except EvidenceError as exc:
            formal = _gap(str(exc))
            if inputs is not None and str(exc) == "VERIFIED_STAGE7_REGISTRY_UNAVAILABLE":
                try:
                    _qualified_asof(inputs.entry("stage7"), day, observed, "STAGE7")
                    publish_stage7(cfg.data_dir, inputs)
                    formal, _ = read_stage7(cfg.data_dir, day)
                except EvidenceError as fallback:
                    formal = _gap(str(fallback))
        return formal["status"], formal, {}

    if phase == "preopen_research":
        sources = None
        if cfg.native_workflows:
            from v4_core.publications import NativePublications

            record = NativePublications(cfg.data_dir, cfg.logs_dir).read(day, "preopen", "0700")
            data = record["payload"] if record else {}
            sources = {"materials_count": _known_count(data.get("materials")),
                       "announcements_count": _known_count(data.get("announcements")),
                       "morning_news_count": _known_count(data.get("morning_news")),
                       "us_market_count": _known_count(data.get("us_market")),
                       "publication_id": record["publication_id"] if record else None}
        elif preopen_owner_root is not None:
            _, news = owner_roots()
            sources = preopen_sources(day, start, roots=(preopen_owner_root / "data", news))
        workload = run_slot(cfg, day, slot, phase=phase, lease=lease, receipt_provenance=receipt_provenance,
                            source_summary=sources)
        return workload["status"], workload, {"native_publications": native_outcome} if native_outcome else {}

    if phase == "hk_ingest":
        workload = run_slot(cfg, day, slot, phase=phase, hk_bars_json=hk_bars_json, lease=lease)
        return workload["status"], workload, {}

    if inputs is None:
        paired = ({"next_day_observation": _gap("NEXT_DAY_OBSERVATION_UPSTREAM_COMPLETION_UNVERIFIED")}
                  if phase == "evening" else {})
        if native_outcome and native_outcome["publications"]:
            return "PARTIAL", _gap(inputs_gap), {**paired, "native_publications": native_outcome}
        return "CANNOT_CONFIRM", _gap(inputs_gap), paired

    if phase == "a_daily":
        evidence_asof = a_daily_evidence_asof or observed
        hk_close = lane_or_gap(cfg, inputs, "hk_close", evidence_asof, stage_owner_root=stage_owner_root)
        phases = {"hk_connect_close_review": hk_close}
        try:
            _qualified_asof(inputs.entry("a_daily"), day, evidence_asof, "A_DAILY")
            store = V4Store(cfg.db_path)
            authority = publish_a_daily(cfg.data_dir, store, inputs, lease)
        except EvidenceError as exc:
            workload = _gap(str(exc))
            return ("PARTIAL" if hk_close["status"] in {"READY", "PARTIAL"} else "CANNOT_CONFIRM"), workload, phases
        try:
            factor_identity, bound_factors = _bind_factors(inputs, store)
            downstream = run_a_pipeline(bound_factors)
            downstream["factor_identity"] = factor_identity
        except EvidenceError as exc:
            downstream = _gap(str(exc))
        workload = {**authority, "downstream": downstream}
        done = (authority["status"] == "READY" and downstream["status"] == "DONE"
                and downstream.get("top200_reference_status") == "READY" and hk_close["status"] == "READY")
        return ("DONE" if done else "PARTIAL"), workload, phases

    if phase in {"hk_cache_write", "hk_cache_read"}:
        try:
            if phase == "hk_cache_write":
                workload = write_hk_cache(cfg.data_dir, inputs, asof=observed)
            else:
                entry = inputs.entry("hk_cache")
                workload, _ = read_hk_cache(
                    cfg.data_dir, day, iso_date(entry.get("target_date")), expected_entry=entry, asof=observed,
                )
        except EvidenceError as exc:
            workload = _gap(str(exc))
        if native_outcome and native_outcome["publications"]:
            status = "PARTIAL" if workload["status"] == "CANNOT_CONFIRM" else workload["status"]
            return status, workload, {"native_publications": native_outcome}
        return workload["status"], workload, {}

    if phase == "evening":
        hourly = lane_or_gap(cfg, inputs, "hourly_announcements", observed)
        if hourly["status"] == "READY":
            observation = (wait_for_observation(hourly) if wait_for_observation is not None
                           else lane_or_gap(cfg, inputs, "next_day_observation", observed, hourly=hourly))
        else:
            observation = _gap("NEXT_DAY_OBSERVATION_UPSTREAM_COMPLETION_UNVERIFIED")
        status = "DONE" if hourly["status"] == observation["status"] == "READY" else (
            "PARTIAL" if hourly["status"] in {"READY", "PARTIAL"} else "CANNOT_CONFIRM"
        )
        return status, hourly, {"next_day_observation": observation}

    if phase == "review":
        workload = compose_review_core(cfg, inputs, observed, stage_owner_root=stage_owner_root)
        return workload["status"], workload, {}

    raise ValueError(f"Unknown scheduled phase: {phase}")
