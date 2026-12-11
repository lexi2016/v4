"""Pure V4 Review & Task Status router (Domain 4: 复盘状态域, 11 routes + /healthz in app.py = 12)."""
from __future__ import annotations

from datetime import date as dt_date, datetime
from hashlib import sha256
import json
import math
import os
import uuid
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response

from v4_core.read_models.scheduler_registration import SchedulerRegistration
from v4_core.api.manager_saved import (
    SAVED_SHA, latest_native_manager_day, select_archived_manager,
    select_current_owner_manager, select_latest_owner_manager,
)
from v4_core.api.native_business_date import owner_now
from v4_core.api.workflows import latest_materialized_day, manager_envelope, publication_day, stock_symbol, workflow_reads
from v4_core.runner.a_share_intraday_quote_fallback import read_a_stage_fallback_selection, read_intraday_quote_fallback_receipt
from v4_core.composite_manifest import PublicationUnavailable
from v4_core.contracts.http_v1 import review_v1
from v4_core.contracts.workflows import aware_timestamp, safe_record, shanghai_request_date
from v4_core.read_models.live_owner_view import LiveOwnerView
from v4_core.read_models.review_evidence import hk_close_cache_evidence, read_hk_owner_close
from v4_core.runner.live_research_owner import owner_read
from v4_core.read_models.workflows import read_sop, schedule_registrations, snapshot_for_manager_run
from v4_core.api.vertical import publication_reads, request_day
from v4_core.api.routes_workbench import SIX_SLOT_CONTRACT
from v4_core.api.plan_status import (
    plan_readback, read_isolated_owner_plan_source, read_latest_completed_plan, read_plan_status,
)
from v4_core.storage.db import V4Store, normalize_iso_date


def _finite_number(value):
    if type(value) not in (int, float, str):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _sample_count(value):
    number = _finite_number(value)
    return int(number) if number is not None and 0 <= number <= 2**53 - 1 and number.is_integer() else None


def _review_envelope(report: dict, *, trade_date: str) -> dict:
    result = review_v1(report, trade_date=trade_date)
    review = result["market_reviews"]["A"]
    markets = report.get("market_reviews")
    original = markets.get("A") if isinstance(markets, dict) else None
    if (isinstance(original, dict) and "status" not in original
            and original.get("schema_version") == "v3_5.a_share_review.v1"
            and original.get("trade_date") == trade_date
            and original.get("write_policy") == "review_only_read_only" and safe_record(original)
            and isinstance(model := original.get("model_review"), dict)
            and model.get("schema_version") == "replay_model_v1" and model.get("review_date") == trade_date
            and model.get("status") == "INDEPENDENT_CLOSE_REVIEW_READY"
            and isinstance(model.get("market_summary"), dict)):
        review.update(market="A", status="PARTIAL")
    replay = review.get("replay_model")
    if (isinstance(replay, dict) and replay.get("schema") == "review_core.local_replay.v1"
            and replay.get("schema_version") == "replay_model_v1"
            and replay.get("review_date") == trade_date
            and replay.get("status") == "INDEPENDENT_CLOSE_REVIEW_READY"
            and isinstance(replay.get("safety"), dict) and safe_record(replay["safety"])
            and isinstance(replay.get("market_summary"), dict)
            and all(isinstance(replay.get(key), list) and all(isinstance(row, dict) for row in replay[key])
                    for key in ("board_rows", "anchor_role_rows"))):
        fields = ("schema_version", "status", "run_id", "review_date", "as_of", "objective",
                  "producer_type", "learning_status", "formal_generalization", "model_promotion",
                  "semantic_model_status", "semantic_model_call_count", "visibility_stage",
                  "target_video_review_status", "previous_plan_realization", "market_summary",
                  "board_rows", "anchor_role_rows", "shadow_watch_pool", "safety", "cannot_confirm")
        review["model_review"] = {key: replay[key] for key in fields if key in replay}
    return result


def _manager_top20_valid(rows) -> bool:
    if rows is None:
        return True
    if not isinstance(rows, list) or len(rows) > 20:
        return False
    symbols = set()
    for order, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or type(row.get("rank")) is not int or row["rank"] != order
                or not isinstance(row.get("symbol"), str)
                or ("actual_change" in row and row["actual_change"] is not None
                    and (type(row["actual_change"]) not in (int, float) or _finite_number(row["actual_change"]) is None))):
            return False
        try:
            symbol = stock_symbol(row["symbol"])
        except HTTPException:
            return False
        if not symbol.endswith(".HK") or symbol in symbols:
            return False
        symbols.add(symbol)
    return True


def _review_slot_metrics(report: dict) -> dict:
    intraday = report.get("intraday_research")
    if not isinstance(intraday, dict) or not isinstance(intraday.get("slots"), list):
        return report
    settled, unavailable = [], []
    for row in intraday["slots"]:
        if not isinstance(row, dict) or not isinstance(row.get("slot"), str):
            continue
        sample, expected = _sample_count(row.get("sample")), _sample_count(row.get("expected_sample"))
        rate = _finite_number(row.get("up_rate"))
        coverage = sample / expected if expected and sample is not None and sample <= expected else None
        if not sample or rate is None or not 0 <= rate <= 1:
            # The frozen screen multiplies up_rate unconditionally; null would appear as a measured 0%.
            unavailable.append({"slot": row["slot"], "status": "CANNOT_CONFIRM",
                                "reason": "INTRADAY_RATE_DENOMINATOR_OR_UP_RATE_UNAVAILABLE",
                                "coverage_rate": coverage, "up_rate": None,
                                "sample": sample, "expected_sample": expected,
                                "stage_evidence": {
                                    **{key: row[key] for key in ("status", "trade_date", "cutoff", "cutoff_at",
                                       "data_origin", "market_evidence", "cannot_confirm", "summary") if key in row},
                                    "reported_coverage_rate": _finite_number(row.get("coverage_rate")),
                                }})
            continue
        settled.append({**row, "sample": sample, "expected_sample": expected, "coverage_rate": coverage,
                        "up_rate": rate, "avg": _finite_number(row.get("avg")),
                        "median": _finite_number(row.get("median")), "deep_loss_5": _sample_count(row.get("deep_loss_5")),
                        "drift_minutes": _finite_number(row.get("drift_minutes"))})
    missing = list(dict.fromkeys([*intraday.get("missing_slots", []), *(row["slot"] for row in unavailable)]))
    diagnostics = [*intraday.get("read_diagnostics", []), *unavailable]
    return {**report, "intraday_research": {**intraday, "slots": settled,
                                            "missing_slots": sorted(missing), "read_diagnostics": diagnostics}}


def _catalog_date(raw: str) -> str:
    iso = normalize_iso_date(raw)
    try:
        parsed = dt_date.fromisoformat(iso)
    except ValueError:
        return ""
    return iso.replace("-", "") if parsed.isoformat() == iso else ""


def _runtime_identity(request: Request) -> dict:
    fallback = {"application": "V4", "status": "CANNOT_CONFIRM", "release_id": "", "process_status": "CANNOT_CONFIRM"}
    facts = getattr(request.app.state, "runtime_identity", None)
    if not facts or facts.get("status") != "MANIFEST_EXECUTION_FILES_VERIFIED" or facts.get("pid") != os.getpid():
        return fallback
    commit = facts.get("candidate_commit_sha", "")
    if not isinstance(commit, str) or len(commit) != 40 or any(ch not in "0123456789abcdef" for ch in commit):
        return fallback
    try:
        started_at = aware_timestamp(facts.get("process_started_at") or facts.get("started_at"))
    except ValueError:
        return fallback
    if started_at > datetime.now(ZoneInfo("Asia/Shanghai")):
        return fallback
    return {"application": "V4", "status": facts["status"], "release_id": commit[:12], "process_status": "RUNNING",
            "pid": os.getpid(), "candidate_commit_sha": commit, "started_at": started_at.isoformat(),
            **({"serving_role": facts["serving_role"]} if facts.get("serving_role") else {})}


def _scheduler_registration(request: Request) -> dict | None:
    facts = getattr(request.app.state, "scheduler_registration", None)
    if isinstance(facts, SchedulerRegistration):
        config = request.app.state.config
        return facts.read() if (config.api_host, config.api_port) == ("127.0.0.1", 18874) else None
    if not facts or facts.get("status") != "VERIFIED":
        return None
    from v4_core.runner.cli import NATURAL_SCHEDULER_LABEL, NATIVE_WORKFLOW_WINDOWS

    labels = (NATURAL_SCHEDULER_LABEL, "com.lexi.v4core.r21-d30-admission-observer")
    windows = [f"{hour:02d}:{minute:02d}" for hour, minute in NATIVE_WORKFLOW_WINDOWS]
    jobs = facts.get("jobs")
    if (not isinstance(jobs, list) or len(jobs) != len(labels)
            or any(not isinstance(job, dict) or job.get("windows") != windows for job in jobs)
            or any(job.get("label") not in labels for job in jobs)
            or jobs[0]["label"] == jobs[1]["label"]):
        return None
    return {"status": "VERIFIED", "jobs": jobs, "window_count": len(windows), "verified_at": facts.get("verified_at")}


def build_review_router(store: V4Store, publication_index=None, *, native=False, sop_root=None,
                        default_ui_compat=False, same_source_replay=None) -> APIRouter:
    router = APIRouter(tags=["review-status"])

    @router.get("/readyz")
    def readyz():
        return {"status": "ready", "mode": "v4_core_single_root", "version": "4.0.0"}

    @router.get("/api/v1/runs/date-list")
    def get_v1_runs_date_list(request: Request, response: Response, date: str | None = None,
                              publication_id: str | None = None,
                              manager_run_id: str | None = None, manager_owner: bool = False,
                              manager_phase: Literal["PREOPEN", "INTRADAY", "NEXT_DAY", "RETROSPECTIVE", "MANUAL"]
                              | None = None):
        if default_ui_compat:
            response.headers["Cache-Control"] = "no-store"
        if date is not None and (not date or _catalog_date(date) != date):
            raise HTTPException(422, "date must be a real calendar date in YYYYMMDD format")
        if manager_run_id is not None and date is None:
            raise HTTPException(422, "MANAGER_BOOTSTRAP_EXACT_DATE_REQUIRED")
        if manager_phase is not None and not manager_owner and manager_run_id is None:
            raise HTTPException(422, "MANAGER_BOOTSTRAP_PHASE_OUTSIDE_MANAGER_SCOPE")
        if native and (manager_owner or manager_run_id is not None):
            current = (select_current_owner_manager(
                publication_index, same_source_replay, date, manager_phase, manager_run_id or None, publication_id,
            ) if date is not None else select_latest_owner_manager(
                publication_index, same_source_replay, manager_phase,
            ) if publication_id is None else None)
            if current:
                saved, _, pin = current
                manager_day = saved["context"]["target_date"]
                try:
                    companion = publication_index.native.manifests.active()
                except (OSError, ValueError):
                    companion = None
                return {"ok": True, "dates": [manager_day], "default_date": manager_day, "selected_date": manager_day,
                        "publication_id": pin, "source_scope": "VERIFIED_CURRENT_OWNER_MANAGER",
                        "native_companion_publication_id": companion.publication_id if companion else None}
        if native and manager_run_id is not None:
            saved = select_archived_manager(publication_index, date, manager_phase, manager_run_id or None,
                                            publication_id)
            if saved is not None:
                return {"ok": True, "dates": [date], "default_date": date, "selected_date": date,
                        "publication_id": SAVED_SHA, "source_scope": "VERIFIED_HISTORICAL_MANAGER"}
        timezone = "Asia/Shanghai"
        today = shanghai_request_date(publication_index.clock() if native else None).strftime("%Y%m%d")
        days: dict[str, set[str]] = {key: set() for key in ("run", "market", "stage", "pool", "review", "research")}
        snapshot = None
        if native and publication_index.native.manifests.claimed():
            manifests = publication_index.native.manifests
            try:
                snapshot = manifests.resolve(publication_id) if publication_id is not None else manifests.active()
                if snapshot is None:
                    raise PublicationUnavailable("NATIVE_COMPOSITE_HEAD_UNAVAILABLE")
                if manager_run_id:
                    chosen = snapshot_for_manager_run(publication_index.native, snapshot, request_day(date),
                                                      manager_run_id, exact=publication_id is not None)
                    if chosen is None:
                        raise PublicationUnavailable("MANAGER_RUN_PUBLICATION_UNAVAILABLE")
                    snapshot = chosen
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
            for key in snapshot.references:
                day, kind, slot = key.split("/")
                if (kind, slot) == ("workbench", "daily"):
                    days["market"].add(_catalog_date(day))
                elif (kind, slot) == ("pool", "d1"):
                    days["pool"].add(_catalog_date(day))
                elif kind in {"stage", "review", "research"} and (kind, slot) != ("research", "wechat-stage-a"):
                    days[kind].add(_catalog_date(day))
        elif publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        else:
            with store.connect() as conn:
                for lane, raw in conn.execute(
                    """
                    SELECT 'market', trade_date FROM workbench_scores
                    UNION SELECT 'market', trade_date FROM daily_bars
                    UNION SELECT 'run', trade_date FROM slot_executions
                    UNION SELECT 'run', trade_date FROM task_runs
                    UNION SELECT CASE WHEN status IN ('READY', 'PARTIAL') THEN 'stage' ELSE 'run' END,
                        trade_date FROM stage_selections
                    UNION SELECT CASE WHEN status IN ('READY', 'PARTIAL') THEN 'pool' ELSE 'run' END,
                        trade_date FROM preselection_pools
                    UNION SELECT 'review', trade_date FROM review_records
                    UNION SELECT 'research', trade_date FROM research_materials
                    """
                ):
                    if normalized := _catalog_date(raw):
                        days[lane].add(normalized)
        stage_dates = sorted(day for day in days["stage"] if day <= today)
        if native and today not in stage_dates:
            native_root = getattr(publication_index.native, "root", None)
            if native_root is not None:
                fb = read_intraday_quote_fallback_receipt(native_root, request_day(today))
                if fb and fb.get("status") == "READY" and read_a_stage_fallback_selection(native_root, request_day(today), "STAGE_0925"):
                    stage_dates.append(today)
                    stage_dates.sort()
        trading_days = days["market"] | set(stage_dates) | days["pool"] | days["review"]
        evidence_days = trading_days | days["research"]
        dates = sorted(evidence_days | days["run"] | days["stage"], reverse=True)
        latest = latest_materialized_day(snapshot, request_day(today))
        default_date = latest.replace("-", "") if latest else max((day for day in evidence_days if day <= today), default="")
        if manager_owner and not date and publication_id is None:
            default_date = latest_native_manager_day(snapshot, today) or today
        calendar_generation = None
        if snapshot is not None:
            # The verified same-day A fallback can change the calendar independently of the composite head.
            generation_input = (snapshot.publication_id, today, default_date, stage_dates)
            calendar_generation = sha256(json.dumps(generation_input, separators=(",", ":")).encode()).hexdigest()
        identity = getattr(request.app.state, "runtime_identity", {}) or {}
        display_generation = (identity.get("release_manifest_sha256")
                              if identity.get("status") == "MANIFEST_EXECUTION_FILES_VERIFIED" else None)
        return {
            "ok": True,
            "dates": dates,
            "latest_date": dates[0] if dates else None,
            "count": len(dates),
            "status": "AVAILABLE" if evidence_days else "CANNOT_CONFIRM" if dates else "EMPTY",
            "default_date": default_date,
            "system_date": today,
            "navigation_date": today,
            "navigation_timezone": timezone,
            "navigation_policy": "SHANGHAI_CIVIL_DATE_NOT_EXCHANGE_CALENDAR",
            "requested_date": date,
            "selected_date": date or default_date or today,
            "stage_navigation_dates": sorted(trading_days, reverse=True),
            "stage_dates": stage_dates,
            "future_target_dates": sorted(day for day in days["pool"] if day > today),
            "review_dates": sorted(days["review"]),
            "research_dates": sorted(days["research"]),
            **({"publication_id": snapshot.publication_id, "source_scope": "COMMITTED_PUBLICATION_REFERENCES",
                "calendar_generation": calendar_generation} if snapshot else {}),
            **({"display_generation": display_generation} if default_ui_compat and display_generation else {}),
            "research_source": {"table": "native_publications" if snapshot else "research_materials",
                                "status": "AVAILABLE" if days["research"] else "EMPTY"},
            # SQLite rows do not prove a market calendar or independently verified stage artifacts.
            "hk_observation_only_dates": [],
            "materialized": [],
            "partial": [],
            "blocked": [],
            "materialized_stage_dates": [],
            "partial_stage_dates": [],
            "blocked_stage_dates": [],
            "runtime_identity": _runtime_identity(request),
        }

    @router.get("/api/v4/runtime-graph/frontend-build")
    def get_frontend_build_identity(request: Request):
        identify = getattr(request.app.state, "frontend_build_identity", None)
        bound = identify() if identify else None
        if bound is not None:
            return bound
        return {
            "status": "CANNOT_CONFIRM",
            "cannot_confirm": ["FRONTEND_ASSET_OR_API_SEAL_UNAVAILABLE"],
            "mode": "v4_core_single_root",
            "version": "4.0.0-r10",
            "ui_contract_frozen": True,
            "api_namespace": "/api/v4",
        }

    @router.get("/api/v4/operations/sop")
    def get_operations_sop(doc: str | None = None):
        if sop_root is not None and (native or doc):
            return read_sop(sop_root, doc or "overview")
        return {
            "status": "READY",
            "version": "v4_core_r10",
            "slots": SIX_SLOT_CONTRACT,
            "single_directory_mode": True,
        }

    @router.get("/api/v4/review")
    def get_review(date: str | None = Query(default=None), publication_id: str | None = None,
                   owner_live: bool = False):
        if native and publication_index.native.manifests.claimed():
            target, snapshot = publication_day(publication_index, date, publication_id)
            reads = workflow_reads(publication_index, target, publication_id, snapshot=snapshot,
                                   kinds=frozenset({"stage", "pool", "review", "research", "stocks", "preopen"}))
            report = _review_slot_metrics(reads.review())
            close = reads.publication.owned.get("review", {}).get("close")
            payload = close["payload"] if close else {}
            response = _review_envelope({**report, "plan_run_id": payload.get("plan_run_id"),
                                         "slot_executions": payload.get("slot_executions", []), "data": payload},
                                        trade_date=reads.compact)
            hk = response["market_reviews"]["HK"]
            if (
                hk["status"] in {"CANNOT_CONFIRM", "NOT_MATERIALIZED"}
                and not hk.get("model_selection_review")
                and (view := LiveOwnerView.open(
                    publication_index, same_source_replay, reads.snapshot, reads.day, publication_id, owner_live,
                ))
            ):
                if observed := owner_read(read_hk_owner_close, view.root, view.day, view.now):
                    response["market_reviews"]["HK"] = {**hk, **observed}
            return same_source_replay.review(response) if same_source_replay is not None else response
        requested_date = date or (store.list_run_dates()[0] if store.list_run_dates() else shanghai_request_date().isoformat())
        target_date = request_day(requested_date)
        compact = target_date.replace("-", "")
        rec = store.get_review_record(target_date)
        slots = store.get_slot_executions(target_date)
        reads = publication_reads(publication_index, target_date, publication_id)
        if native:
            complete = rec["payload"] if rec and rec["status"] == "GENERATED" else None
            report = _review_slot_metrics(workflow_reads(publication_index, target_date, publication_id).review(complete))
            return _review_envelope({**report, "plan_run_id": rec["plan_run_id"] if rec else None, "slot_executions": slots,
                              "data": rec["payload"] if rec else {}}, trade_date=compact)
        if reads:
            complete = rec["payload"] if rec and rec["status"] == "GENERATED" else None
            return _review_envelope({**reads.review(complete), "plan_run_id": rec["plan_run_id"] if rec else None,
                              "data": rec["payload"] if rec else {}, "slot_executions": slots}, trade_date=compact)
        return _review_envelope({
            "trade_date": requested_date,
            "status": rec["status"] if rec else "NOT_MATERIALIZED",
            "plan_run_id": rec["plan_run_id"] if rec else None,
            "data": rec["payload"] if rec else {},
            "slot_executions": slots,
            "RESEARCH_ONLY": True,
        }, trade_date=compact)

    @router.post("/api/v4/review/generate", deprecated=True)
    def post_legacy_review_readback(body: dict[str, Any] = Body(default_factory=dict)):
        requested_date = body.get("date") or body.get("trade_date")
        pin = body.get("publication_id")
        if pin is not None and (not isinstance(pin, str) or not requested_date):
            raise HTTPException(422, "REVIEW_EXACT_DATE_AND_PUBLICATION_REQUIRED")
        served_trade_date = str(requested_date or shanghai_request_date(
            publication_index.clock() if native else None).isoformat())
        report = get_review(date=request_day(served_trade_date), publication_id=pin)
        payload = report.get("data") or {}
        # A stage scaffold alone is not a close review.
        existing = bool(payload) or report["status"] in {"READY", "GENERATED"}
        gap = [] if existing else ["EXACT_REVIEW_SOURCE_UNAVAILABLE"]
        return {"code": "OK" if existing else "CANNOT_CONFIRM",
                "status": "ALREADY_EXISTS" if existing else "CANNOT_CONFIRM",
                "operation": "READ_ONLY_REVIEW_READBACK", "detail": "EXACT_REVIEW_READBACK" if existing else gap[0],
                "trade_date": served_trade_date, "publication_id": report.get("publication_id"),
                "plan_run_id": report.get("plan_run_id"),
                "execution_ref": payload.get("execution_ref"),
                "data": report, "cannot_confirm": gap, "write_performed": False, "write_policy": "read_only",
                "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}

    @router.get("/api/v4/manager-workbench/reviews/{date}")
    def get_manager_workbench_review(date: str, plan_run_id: str | None = Query(default=None),
                                     publication_id: str | None = Query(default=None)):
        if native:
            if plan_run_id is None:
                report = get_review(date=date, publication_id=publication_id)
                return manager_envelope(
                    {"target_date": report["trade_date"], "plan_run_id": report["plan_run_id"],
                     "publication_id": report["publication_id"], "status": report["status"]},
                    report,
                )
            if publication_id is not None and (current := select_current_owner_manager(
                publication_index, same_source_replay, request_day(date).replace("-", ""),
                None, plan_run_id, publication_id,
            )):
                saved, _, pin = current
                return manager_envelope(
                    {"target_date": saved["context"]["target_date"], "plan_run_id": saved["run_id"],
                     "publication_id": pin, "status": "CANNOT_CONFIRM",
                     "cannot_confirm": ["MANAGER_OWNER_NATIVE_REVIEW_UNBOUND"]},
                    None,
                )
            reads = workflow_reads(publication_index, date, publication_id).manager_snapshot(plan_run_id)
            plan = reads.manager(run_id=plan_run_id)
            if not plan.get("run_id"):
                return manager_envelope(plan, None)
            close = reads.publication.owned.get("review", {}).get("close")
            report = close["payload"] if close and close["payload"].get("plan_run_id") == plan_run_id else None
            status = report.get("status", "PARTIAL") if report else "CANNOT_CONFIRM"
            if report is None and reads.snapshot is None:
                rec = store.get_review_record(reads.day, plan_run_id=plan_run_id)
                if rec is None:
                    rec = store.get_review_record(reads.compact, plan_run_id=plan_run_id)
                if rec:
                    report, status = rec["payload"], rec["status"]
            if report is None and (bound := reads.manager_bound_review(plan)):
                report, status = bound, bound["status"]
            report_date = report.get("target_date", report.get("trade_date")) if isinstance(report, dict) else None
            invalid = report is not None and (not isinstance(report, dict) or not safe_record(report)
                       or report.get("plan_run_id") != plan_run_id
                       or not isinstance(report_date, str) or _catalog_date(report_date) != reads.compact
                       or not _manager_top20_valid(report.get("top20_rows"))
                       or (status in {"READY", "GENERATED"} and report.get("top20_rows") is None))
            if invalid:
                report, status = None, "CANNOT_CONFIRM"
            data = {**(report or {}), "target_date": reads.compact, "plan_run_id": plan_run_id,
                    "top20_rows": (report or {}).get("top20_rows")}
            if report is None:
                gap = ("MANAGER_SAME_DAY_REVIEW_REQUIRES_PRE_CLOSE_PLAN" if plan.get("phase") == "NEXT_DAY"
                       else "MANAGER_BOUND_REVIEW_NOT_MATERIALIZED")
                if invalid:
                    gap = "MANAGER_BOUND_REVIEW_CONTRACT_INVALID"
                data["gaps"] = [{"code": gap}]
                plan = {**plan, "cannot_confirm": [gap]}
            return manager_envelope(plan, data, status=status)
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        rec = store.get_review_record(date, plan_run_id=plan_run_id)
        return {
            "target_date": date,
            "plan_run_id": rec["plan_run_id"] if rec else (plan_run_id or "default"),
            "status": rec["status"] if rec else "NOT_MATERIALIZED",
            "data": rec["payload"] if rec else {},
        }

    @router.post("/api/v4/manager-workbench/runs")
    def post_manager_workbench_runs(body: dict[str, Any] = Body(default_factory=dict)):
        target_date = str(body.get("date") or body.get("trade_date") or shanghai_request_date().isoformat())
        run_id = f"mrun-{uuid.uuid4().hex[:8]}"
        rec = store.upsert_manager_run(run_id, target_date, "QUEUED", payload=body)
        return {"ok": True, "id": run_id, "run_id": run_id, "data": rec}

    @router.get("/api/v4/manager-workbench/runs/{id}")
    def get_manager_workbench_run(id: str):
        rec = store.get_manager_run(id)
        return {"id": id, "status": rec["status"] if rec else "NOT_FOUND", "data": rec}

    @router.post("/api/v4/manager-workbench/runs/{id}/retry")
    def post_manager_workbench_run_retry(id: str):
        existing = store.get_manager_run(id)
        t_date = existing["trade_date"] if existing else shanghai_request_date().isoformat()
        rec = store.upsert_manager_run(id, t_date, "RETRIED", payload=existing["payload"] if existing else {})
        return {"ok": True, "id": id, "status": rec["status"], "data": rec}

    @router.get("/api/v4/tasks/status")
    def get_tasks_status(request: Request, date: str | None = Query(default=None),
                         backfill: Literal['status', 'dry-run'] | None = None, slot: str = 'all',
                         publication_id: str | None = None):
        if backfill is not None:
            if publication_id is not None:
                raise HTTPException(422, "BACKFILL_RECEIPT_SCOPE_IS_NOT_PUBLICATION")
            from v4_core.runner.backfill import query
            from v4_core.runner.evidence import EvidenceError

            try:
                result = query(request.app.state.config, date, slot, mode=backfill)
            except EvidenceError as exc:
                raise HTTPException(422, str(exc)) from exc
            if result['status'] == 'NOT_FOUND':
                raise HTTPException(404, 'No historical backfill receipt for the requested date and slot')
            return result
        if publication_id is not None and date is None:
            raise HTTPException(422, "TASK_STATUS_EXACT_DATE_REQUIRED")
        composite = native and publication_index.native.manifests.claimed()
        if publication_id is not None and not composite:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        needs_cross_day_proof = False
        plan_now = owner_now(publication_index) if native else None
        if composite:
            target_date = date or plan_now.date().isoformat()
            publications = publication_index.native
            try:
                if publication_id is not None:
                    try:
                        # This status route verifies every bound file and uses only its manifest.
                        bound, _ = publications.snapshot_records(
                            request_day(target_date), publication_id=publication_id, kinds=frozenset(),
                        )
                    except PublicationUnavailable as exc:
                        if str(exc) != "NATIVE_COMPOSITE_DATE_UNBOUND":
                            raise
                        # Some qualified evening events publish only into their next session.
                        bound = publications.manifests.resolve(publication_id)
                        needs_cross_day_proof = True
                else:
                    bound = publications.manifests.active()
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
        else:
            target_date = date or (store.list_run_dates()[0] if store.list_run_dates() else shanghai_request_date().isoformat())
            bound = None
        iso_date = request_day(target_date) if native else normalize_iso_date(target_date)
        if native:
            from v4_core.runner.preopen_board_gate import read_gate

            facts = getattr(request.app.state, "runtime_identity", None) or {}
            preopen = read_gate(request.app.state.config.logs_dir, iso_date,
                                release_seal=facts.get("release_manifest_sha256"),
                                commit=facts.get("candidate_commit_sha"))
        else:
            preopen = None
        plan = None
        owner_plan = None
        owner_scope = False
        date_readback = {}
        if native:
            logs = request.app.state.config.logs_dir
            seal = facts.get("release_manifest_sha256")
            owner_scope = bool(bound and same_source_replay is not None and iso_date <= plan_now.date().isoformat())
            if owner_scope:
                owner_plan = read_isolated_owner_plan_source(publication_index)
                if owner_plan is not None:
                    logs, seal = owner_plan
                else:
                    seal = None
            read_evidence = not owner_scope or owner_plan is not None
            plan = read_plan_status(logs, iso_date, publication_index.native, bound, seal, asof=plan_now,
                                    read_evidence=read_evidence)
            date_readback = {"plan_date_scope": "EXACT" if date is not None else "TODAY",
                             "native_plan": plan_readback(plan)}
            if date is None:
                recent, status = read_latest_completed_plan(
                    logs, iso_date, publication_index.native, bound, seal, asof=plan_now,
                ) if read_evidence else (None, "CANNOT_CONFIRM")
                date_readback.update(latest_completed_native_plan=recent, latest_completed_native_plan_status=status)
        if needs_cross_day_proof and not any(
            evidence["role"] == "PREPARED_D1"
            for attempt in plan["task_runs"] if attempt["result_code"] in {"DONE", "PARTIAL"}
            for evidence in attempt.get("native_publication_evidence", ())
        ):
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        plan_owned = bool(plan and plan["ledger_present"])
        if bound or plan_owned:
            runs, slots = plan["task_runs"], plan["slots"]
            a_bars = hk_bars = None
        else:
            runs = store.list_task_runs(iso_date)
            slots = {s["slot_id"]: s for s in store.get_slot_executions(target_date)}
            a_bars = store.get_date_bars("A", iso_date, table="daily_bars")
            hk_bars = store.get_date_bars("HK", iso_date, table="daily_bars")

        timeline_nodes = []
        logical_rows = []
        for slot_spec in SIX_SLOT_CONTRACT:
            rec = slots.get(slot_spec["slot_id"])
            exec_ref = rec["execution_ref"] if rec else None
            node = {
                "slot_id": slot_spec["slot_id"],
                "node_id": slot_spec["slot_id"],
                "name": slot_spec["slot_name"],
                "schedule_time": slot_spec["schedule_time"],
                "status": rec["status"] if rec else "CANNOT_CONFIRM" if bound else "SCHEDULED",
                "execution_ref": exec_ref,
                "run_id": rec["run_id"] if rec else None,
                "finished_at": rec["finished_at"] if rec else None,
                "error": rec["detail"].get("error") if (rec and isinstance(rec.get("detail"), dict)) else None,
                **({key: rec[key] for key in ("planned_window_count", "attempted_window_count", "publication_bound_window_count")
                    if key in rec} if rec else {}),
            }
            timeline_nodes.append(node)
            logical_rows.append(
                {
                    "workload_id": slot_spec["slot_id"],
                    "enabled": True,
                    "status": node["status"],
                    "last_run": node["finished_at"],
                    "next_due": slot_spec["schedule_time"],
                    "result_code": node["status"],
                    "receipt_path": exec_ref,
                }
            )
        historical = schedule_registrations(
            request.app.state.config.logs_dir, iso_date, publication_index, snapshot=bound
        ) if native and not plan_owned and not owner_scope else {}
        historical_count = len(historical.get("timeline", {}))
        historical_rows = historical.get("registrations", [])
        plan_observation = plan_owned or bool(plan and bound and not historical_count)
        active_registrations = plan["registrations"] if plan_observation else historical_rows
        logical_rows.extend(active_registrations)
        recorded = [node for node in timeline_nodes if node["execution_ref"]]
        finished_count = sum(bool(node["finished_at"]) for node in recorded)
        identity = _runtime_identity(request)
        registrations = _scheduler_registration(request)
        runtime_verified = identity["process_status"] == "RUNNING"
        host_verified = runtime_verified and registrations is not None
        message = (f"{len(recorded)}/{len(timeline_nodes)} stored slot records for {target_date}; process unverified")
        if runtime_verified:
            message = f"18874 PID {identity['pid']} · 提交 {identity['candidate_commit_sha']} · 启动 {identity['started_at']}"
        if registrations is not None:
            if registrations.get("verification_scope") == "LAUNCHD_REGISTRATION_AND_UNCHANGED_PROCESS":
                labels = "、".join(
                    f"{job['label']} PID {job['pid']} SHA {job.get('addon_manifest_sha256', job['release_manifest_sha256'])[:12]} "
                    + (f"{job['window_count']} 个日历窗口" if job["schedule_mode"] == "LAUNCHD_CALENDAR" else "持续分钟调度")
                    for job in registrations["jobs"]
                )
                message += f" · launchd 验签 {labels}"
            else:
                labels = "、".join(job["label"] for job in registrations["jobs"])
                message += f" · {len(registrations['jobs'])} 项 launchd 注册，每项 {registrations['window_count']} 个窗口 · {labels}"
        def read_close_product(day, kind, slot):
            try:
                return publications.read_pinned(bound, day, kind, slot)
            except PublicationUnavailable:
                return None

        close_products = {}
        if bound and (cache := hk_close_cache_evidence(iso_date, read_close_product)):
            close_products["hk100"] = cache
        return {
            "business_date": target_date,
            "close_products": close_products,
            **({"publication_id": bound.publication_id,
                "runtime_observation_scope": "CURRENT_RUNTIME_NOT_PUBLICATION_BOUND",
                "publication_diagnostics": {"status": plan["status"],
                                             "reason": None if plan["status"] == "PLAN_LEDGER_READ"
                                             else "BOUND_PLAN_LEDGER_UNAVAILABLE"}}
               if bound else {}),
            "logical_workload_count": len(logical_rows),
            "active_owner_count": len({row["owner"] for row in active_registrations}),
            "alias_count": 0,
            "retired_owner_count": 0,
            "task_registration_count": len(active_registrations),
            "timeline_nodes": timeline_nodes,
            "groups": {
                "logical": logical_rows,
                "active_owners": [{"owner_id": "v4_core.workflow_owner", "workload_id": "native_dispatch", "status": "CONFIGURED"}] if active_registrations else [],
                "aliases": [],
                "retired": [],
                "registrations": active_registrations,
            },
            "slots": timeline_nodes,
            "task_runs": runs,
            **date_readback,
            "preopen_board_gate": preopen,
            "market_evidence": {
                "A": {"status": "READY" if a_bars else "CANNOT_CONFIRM" if bound else "EMPTY",
                      "bar_count": None if a_bars is None else len(a_bars)},
                "HK": {"status": "READY" if hk_bars else "CANNOT_CONFIRM",
                       "bar_count": None if hk_bars is None else len(hk_bars)},
            },
            "scheduler_observation": {
                "status": "VERIFIED" if host_verified else "CANNOT_CONFIRM",
                "mode": "v4_core_single_root_6_slots",
                "receipt_count": (
                    None if plan["recorded_attempts"] is None
                    else len(plan["task_runs"]) if owner_plan is not None else plan["recorded_window_count"]
                ) if plan_observation else historical_count if native else len(recorded),
                "owner_plan_ledger_event_count": plan["recorded_window_count"] if owner_plan is not None else None,
                "process_status": identity["process_status"],
                "logical_row_evidence": plan["status"] if plan_observation else
                ("NATIVE_DAILY_WINDOW_RECEIPTS" if historical_count else "NO_NATIVE_DAILY_WINDOW_RECEIPTS")
                if native else ("SQLITE_SLOT_EXECUTIONS" if recorded else "NO_SQLITE_SLOT_EXECUTIONS"),
                "receipt_namespace": "plan_ledger" if plan_observation else "daily_windows" if native else None,
                "receipt_origin": "VERIFIED_NATIVE_OWNER" if owner_plan is not None else None,
                "message": message,
                "slot_count": len(timeline_nodes),
                "executed_slots": finished_count,
            },
            "runtime_identity": identity,
            "scheduler_registration": registrations,
            "cannot_confirm": [] if host_verified else ["SCHEDULER_PROCESS_AND_REGISTRATION_UNVERIFIED"],
            "RESEARCH_ONLY": True,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }

    if native and default_ui_compat:
        @router.get("/api/v4/runtime-graph/status")
        def get_runtime_graph_status(request: Request, date: str | None = None, publication_id: str | None = None):
            if request.app.state.config.api_host != "127.0.0.1" or request.app.state.config.api_port != 18874:
                raise HTTPException(404, "RUNTIME_GRAPH_REQUIRES_ISOLATED_18874")
            facts = get_tasks_status(request, date=request_day(date) if date is not None else None,
                                     backfill=None, slot="all", publication_id=publication_id)
            return {
                "schema_version": "v4.runtime_graph.status.v1",
                "status": facts["scheduler_observation"]["status"],
                "business_date": facts["business_date"],
                "source": "/api/v4/tasks/status",
                "publication_id": facts.get("publication_id"),
                "runtime_observation_scope": "CURRENT_RUNTIME_NOT_PUBLICATION_BOUND",
                "publication_diagnostics": facts.get("publication_diagnostics"),
                "runtime_identity": facts["runtime_identity"],
                "scheduler_observation": facts["scheduler_observation"],
                "scheduler_registration": facts["scheduler_registration"],
                "nodes": facts["timeline_nodes"],
                "cannot_confirm": facts["cannot_confirm"],
                "RESEARCH_ONLY": True,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            }

    return router
