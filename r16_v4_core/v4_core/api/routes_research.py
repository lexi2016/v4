"""Pure V4 Unified Research & Announcements Index router (Domain 3: 研报指挥台域, 38 routes, strict UI validator parity)."""
from __future__ import annotations

from datetime import date as dt_date, time, timedelta
from hashlib import sha256
from io import BytesIO
import json
import math
import re
import uuid
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, HTTPException, Query
from starlette.responses import JSONResponse, Response

from v4_core.api.manager_saved import (
    archived_manager_response, latest_native_manager_day, select_archived_manager,
    select_current_owner_manager, select_latest_owner_manager,
)
from v4_core.api.mapping_catalog import FrozenMappingCatalog, native_mapping_catalog
from v4_core.decoupled.us_mapping_catalog import RESEARCH_USES
from v4_core.api.wechat_stage_a import STAGE_A_SLOT, open_stage_a_archive
from v4_core.api.native_business_date import owner_now
from v4_core.api.workflows import manager_envelope, stock_symbol, workflow_reads
from v4_core.api.vertical import publication_reads, request_day
from v4_core.composite_manifest import PublicationUnavailable
from v4_core.contracts.http_v1 import us_mapping_row_id_v1
from v4_core.contracts.research_day import (
    COUNTS as DAILY_COUNTS, EXCLUSIONS as DAILY_EXCLUSIONS, PASS_SIGNAL as DAILY_PASS, SCHEMA as DAILY_SCHEMA,
    SLOTS as DAILY_SLOTS, WORKFLOW as DAILY_WORKFLOW,
)
from v4_core.contracts.session_calendar import SessionCalendar, US_CALENDAR_URL, US_ZONE
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, SHA256, aware_timestamp, shanghai_request_date, timestamp
from v4_core.decoupled.wechat_archive import ArchiveError
from v4_core.strategies.manager_us.common import membership
from v4_core.read_models.live_owner_view import LiveOwnerView
from v4_core.runner.live_research_owner import approved_us_0515_sector_dates, owner_read, read_us_0515_sector_snapshot
from v4_core.read_models.research_projections import CARD_LIMIT, machine_cards_v1, string_list, unavailable_stock_clues_v1
from v4_core.runner.pdf_partial_enqueue import read_pdf_partial_enqueue_summary
from v4_core.runner.state import json_bytes
from v4_core.storage.db import V4Store, normalize_compact_date, normalize_iso_date, normalize_symbol


_CLUE_SOURCE_LIMIT = 500
_TITLE_LIMIT = 5
_CONFIRM_REASONS = {"CODE", "CONTEXT", "COHERENCE"}
_NO_SIDE_EFFECTS = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
_WECHAT_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_WECHAT_ARTIFACT = re.compile(r"(?:report|coverage|mentions|unmapped|summary|source_[A-Z0-9_]+)\Z")


class _ResearchJSONResponse(JSONResponse):
    """Encode archive DTOs without building a second full-size JSON string."""

    def render(self, content: Any) -> bytes:
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with BytesIO() as body:
            for chunk in encoder.iterencode(content):
                body.write(chunk.encode("utf-8"))
            return body.getvalue()


def _evidence_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    compact = normalize_compact_date(value)
    if len(compact) != 8 or not (compact.isascii() and compact.isdecimal()):
        return None
    try:
        dt_date.fromisoformat(normalize_iso_date(compact))
    except ValueError:
        return None
    return compact


_US_BENCHMARK_SYMBOLS = (".DJI", ".SPX", ".IXIC")
_US_CLOSE_SCHEMA = "v4.native_us_close_evidence.v1"
_US_CLOSE_GAPS = ["BOUND_OFFICIAL_SECTOR_MARKET_ARCHIVE_UNAVAILABLE", "BOUND_US_ISSUER_MARKET_ARCHIVE_UNAVAILABLE"]
_US_CLOSE_REF = re.compile(r"staged:workbench/context-us-close:(\d{4}-\d{2}-\d{2}):([0-9a-f]{64}):([0-9a-f]{64})")


def _us_close_ref_evidence(reference, day, expected) -> str | None:
    if not isinstance(reference, dict):
        return None
    digest = reference.get("sha256")
    if (not isinstance(digest, str) or not SHA256.fullmatch(digest)
            or digest != expected
            or reference.get("path") != f"/native_inputs/{day}/staged/{digest}.json"):
        return None
    return digest


def _native_us_close_projection(record, day) -> dict:
    """Validate the sealed 06:30 packet without opening owner inputs or discovering other publications."""
    body = record["payload"]
    if (record["execution_mode"] != "NATURAL"
            or body["schema"] != "v4.native_overnight_checkpoint.v1" or body["checkpoint"] != "0630"
            or body["trade_date"] != day or any(body.get(flag) is not False for flag in _NO_SIDE_EFFECTS)
            or sha256(json_bytes(body)).hexdigest() != record["input_sha256"]):
        raise ValueError("US_CLOSE_CHECKPOINT_UNBOUND")
    cutoff = timestamp(body["cutoff_at"], day)
    observed = timestamp(record["observed_at"], day)
    if cutoff.time() != time(6, 30) or not cutoff <= observed < cutoff + timedelta(minutes=2):
        raise ValueError("US_CLOSE_CHECKPOINT_CLOCK_UNBOUND")

    packet, refs = body["us_close_benchmarks"], body["us_close_refs"]
    if (not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], str)
            or body["refs"]["verified_us"] != refs or not (binding := _US_CLOSE_REF.fullmatch(refs[0]))):
        raise ValueError("US_CLOSE_SOURCE_REF_UNBOUND")
    capture_day, stage_sha, raw_sha = binding.groups()
    us_session = dt_date.fromisoformat(body["source_session"]).isoformat()
    close_text = packet["session_close_at"]
    close = aware_timestamp(close_text)
    recorded = timestamp(packet["recorded_at"], capture_day)
    if (not us_session < capture_day <= day or body["source_session"] != us_session
            or close.date().isoformat() != capture_day
            or close.astimezone(US_ZONE).isoformat() != close_text
            or close.astimezone(US_ZONE).date().isoformat() != us_session
            or not close <= recorded <= cutoff
            or packet["schema"] != "V4_WORKBENCH_US_BENCHMARKS_V1" or packet["status"] != "DATED_US_BENCHMARKS"
            or packet["provider"] != "Futunn" or packet["observation_date"] != capture_day
            or packet["market_context_research_date"] != capture_day.replace("-", "")
            or packet["us_session_date"] != us_session.replace("-", "")
            or packet.get("RESEARCH_ONLY") is not True
            or any(packet.get(flag) is not False for flag in _NO_SIDE_EFFECTS)
            or not _us_close_ref_evidence(packet["raw_ref"], capture_day, raw_sha)
            or not _us_close_ref_evidence(packet["calendar_ref"], capture_day, body["calendar_sha256"])
            or packet["calendar_ref"]["source_url"] != US_CALENDAR_URL):
        raise ValueError("US_CLOSE_SOURCE_SESSION_UNBOUND")

    rows = []
    if not isinstance(packet["rows"], list) or len(packet["rows"]) != len(_US_BENCHMARK_SYMBOLS):
        raise ValueError("US_CLOSE_BENCHMARK_SET_UNBOUND")
    for symbol, row in zip(_US_BENCHMARK_SYMBOLS, packet["rows"], strict=True):
        raw_ref = _us_close_ref_evidence(row["raw_ref"], capture_day, row["raw_sha256"])
        values = (row["value"], row["previous_close"], row["change_pct"])
        if (row["symbol"] != symbol or row["status"] != "DATED_CLOSE" or row["provider"] != "Futunn"
                or row["source_url"] != f"https://www.futunn.com/index/{symbol}-US"
                or row["session_date"] != packet["us_session_date"] or row["timezone"] != US_ZONE.key
                or row["source_asof"] != close_text
                or not close < timestamp(row["read_at"], capture_day) <= recorded
                or raw_ref is None
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in values)
                or min(values[:2]) <= 0 or abs((values[0] / values[1] - 1) * 100 - values[2]) > 0.015):
            raise ValueError("US_CLOSE_BENCHMARK_ROW_UNBOUND")
        rows.append({key: row[key] for key in (
            "symbol", "status", "provider", "value", "previous_close", "change_pct", "source_url",
            "session_date", "timezone", "source_asof", "read_at", "raw_sha256",
        )})
    return {
        "status": "PARTIAL", "source_date": packet["us_session_date"], "source_session": us_session,
        "capture_session_date": capture_day.replace("-", ""), "capture_phase": "POST_CLOSE",
        "provider": "Futunn", "provider_session_dates": [packet["us_session_date"]],
        "provider_session_times": [close_text], "source_response_sha256": raw_sha,
        "execution_mode": record["execution_mode"], "checkpoint_publication_id": record["publication_id"],
        "calendar_sha256": body["calendar_sha256"], "staging_manifest_sha256": stage_sha,
        "observed_at": record["observed_at"], "source_recorded_at": packet["recorded_at"],
        "rows": rows, "items": rows,
        "quotes": [{"symbol": row["symbol"], "exchange": "US", "session_date": row["session_date"],
                    "session_time": row["source_asof"], "last": row["value"], "previous_close": row["previous_close"],
                    "change_pct": row["change_pct"], "provider": row["provider"]} for row in rows],
        "coverage": {"benchmarks_available": len(rows), "benchmarks_requested": len(_US_BENCHMARK_SYMBOLS),
                     "official_sector_archive": "CANNOT_CONFIRM", "issuer_archive": "CANNOT_CONFIRM"},
        "cannot_confirm": _US_CLOSE_GAPS,
    }


_MANAGER_DISPLAY_LANES = {"announcement": "ANNOUNCEMENT", "us_mapping": "US_MAPPING", "oversold": "OVERSOLD",
                          "hk_core": "STAGE_REFERENCE", "review": "CLOSE_REFERENCE"}
_MANAGER_DISPLAY_STATES = {"READY", "READY_EMPTY", "PARTIAL", "NOT_RUN", "RUNNING", "FAILED", "NOT_APPLICABLE"}
_MANAGER_DISPLAY_DECISIONS = {"SELECTED", "CONDITIONAL_WATCH", "UNASSESSED", "NOT_SELECTED", "OBSERVATION_ONLY"}


def _manager_display_stock(row: dict, lane: str, *, date: str, cutoff: str | None) -> dict | None:
    code = row["symbol"]
    if not code.endswith(".HK"):
        return None
    decision = row.get("decision")
    if decision not in _MANAGER_DISPLAY_DECISIONS:
        decision = "OBSERVATION_ONLY" if row.get("recommendation_status") == "WATCH_ONLY" else "UNASSESSED"
    metrics = row.get("metrics") or {}
    reason = row.get("reason")
    membership_status = row.get("membership_status")
    changed = row.get("changed")
    if lane == "OVERSOLD":
        eligible = membership(row, {"target_date": date, "cutoff": cutoff})
        membership_status = {True: "IN", False: "OUT"}.get(eligible)
        if all(metrics.get(key) is not None for key in ("close", "max_high_60", "volume_ratio")):
            reason = (f"{reason} · 收盘 {float(metrics['close']):.3f} HKD / 近60日最高 "
                      f"{float(metrics['max_high_60']):.3f} HKD · 5日量比 {float(metrics['volume_ratio']):.2f}")
    if lane == "US_MAPPING" and row.get("relation_type") == "SAME_ISSUER_CROSS_LISTING":
        changed = None
        quote = row.get("quote") or {}
        quote_date, change_pct = quote.get("trade_date"), quote.get("change_pct")
        source_day, target_day = _evidence_date(quote_date), _evidence_date(date)
        if (source_day and target_day and source_day < target_day
                and quote.get("currency") == "USD" and type(change_pct) in (int, float)
                and math.isfinite(change_pct)):
            changed = f"美股 {quote_date} 收盘 {change_pct:+.2f}%"
    projected = {**row, "decision": decision, "membership_status": membership_status, "changed": changed, "reason": reason}
    if lane == "US_MAPPING":
        projected["row_id"] = us_mapping_row_id_v1(row, trade_date=date)
    return {**projected, "market": "HK_CONNECT", "symbol": "HK." + code.removesuffix(".HK"),
            "lane_decisions": {lane: [projected]},
            "reasons": row.get("reasons", []), "conditions": row.get("conditions", []),
            "invalidation_conditions": row.get("invalidation_conditions", []), "risks": row.get("risks", []),
            "evidence_ids": row.get("evidence_ids", [])}


def _manager_lane_counts(group: dict) -> dict | None:
    if not isinstance(group.get("diagnostic_rows"), list):
        return None
    decisions = [row.get("decision") for row in group["diagnostic_rows"]]
    keys = {"selected": "SELECTED", "watch": "CONDITIONAL_WATCH", "unassessed": "UNASSESSED",
            "observation_only": "OBSERVATION_ONLY", "not_selected": "NOT_SELECTED"}
    return {key: decisions.count(decision) for key, decision in keys.items()}


def _manager_display_day(item: dict, rows: list[dict], offset: int, limit: int) -> dict:
    versions = [{**version, "target_date": item["date"]}
                for version in item["versions"]]
    selected = next((version for version in versions if version["run_id"] == item.get("run_id")), None)
    lanes = [
        {"lane": _MANAGER_DISPLAY_LANES[key], "state": group["status"] if group["status"] in _MANAGER_DISPLAY_STATES else "INPUT_MISSING",
         "rows_count": group["count"], "coverage": group.get("coverage"),
         "gaps": [{"code": code} for code in group.get("cannot_confirm", [])]}
        for key, group in item["lanes"].items()
    ]
    snapshot = None
    if selected:
        snapshot = {**_NO_SIDE_EFFECTS, "RESEARCH_ONLY": True, "run_id": selected["run_id"], "lanes": lanes,
                    "observed_at": selected["observed_at"],
                    "context": {"market": "HK_CONNECT", "target_date": item["date"],
                                "phase": selected["phase"], "cutoff": item.get("cutoff_at")}}
    visible = rows[offset:offset + limit]
    return {"snapshot": snapshot, "versions": versions, "stocks": visible, "counts": None,
            "pagination": {"total": len(rows), "offset": offset, "limit": limit, "returned": len(visible)}}


def _manager_match(row: dict, term: str, decision: str | None) -> bool:
    fields = (row.get("symbol"), row.get("hk_symbol"), row.get("name"), row.get("us_symbol"))
    return (not term or any(isinstance(field, str) and term in field.casefold() for field in fields)) and (
        not decision or row.get("decision") == decision
    )


def _projection_date(store: V4Store, requested: str | None) -> str:
    dates = store.list_run_dates() if requested is None else []
    compact = _evidence_date(requested if requested is not None else (dates[0] if dates else shanghai_request_date().isoformat()))
    if compact is None:
        raise HTTPException(status_code=422, detail="Invalid research date")
    return compact


def _projection_inputs(store: V4Store, source_type: str, date: str, limit: int) -> tuple[list[dict], bool]:
    rows: dict[str, dict] = {}
    capped = False
    for alias in (normalize_iso_date(date), date):
        batch = store.query_research_materials(source_type=source_type, trade_date=alias, limit=limit)
        for row in batch:
            # Storage also matches applicable_date. A later record bound to an
            # earlier day cannot be new evidence in that day's response.
            stored_date = _evidence_date(row["trade_date"])
            if stored_date is not None and stored_date <= date:
                rows.setdefault(row["record_id"], row)
        capped = capped or len(batch) == limit
    return list(rows.values()), capped


def _clue_observation(row: dict, date: str) -> tuple[str, bool] | None:
    payload = row["payload"]
    if not isinstance(payload, dict) or _evidence_date(payload.get("research_date", row["trade_date"])) != date:
        return None
    if any(payload.get(flag, False) is not False for flag in _NO_SIDE_EFFECTS):
        return None
    code, name = payload.get("ts_code"), payload.get("name")
    if not isinstance(code, str) or not code.strip() or (name is not None and not isinstance(name, str)):
        return None
    code = normalize_symbol(code)
    if row["symbol"] and normalize_symbol(row["symbol"]) != code:
        return None
    count, weak = payload.get("document_count"), payload.get("weak_document_count")
    if type(count) is not int or type(weak) is not int or count < 0 or weak < 0:
        return None
    reasons = payload.get("confirm_reasons", [])
    first = _evidence_date(payload.get("first_seen_date"))
    last = _evidence_date(payload.get("last_seen_date"))
    if any(key in payload and (bound is None or bound > date)
           for key, bound in (("first_seen_date", first), ("last_seen_date", last))):
        return None
    if count == 0:
        return (code, False) if weak > 0 and name and reasons == [] else None
    titles, matched_by = payload.get("document_titles"), payload.get("matched_by")
    if not string_list(reasons) or not reasons or not set(reasons) <= _CONFIRM_REASONS:
        return None
    if len(set(reasons)) != len(reasons) or not string_list(titles) or matched_by not in ("NAME", "CODE", "BOTH"):
        return None
    if first is None or last is None or not first <= last <= date:
        return None
    return code, True


def build_research_router(
    store: V4Store, publication_index=None, *, native=False, dashboard_router: APIRouter | None = None,
    same_source_replay=None, mapping_catalog: FrozenMappingCatalog | None = None, owner_research_peripherals=False,
) -> APIRouter:
    prefix, tags = "/api/v4", ["research-command"]
    router = APIRouter(prefix=prefix, tags=tags)
    dashboard = dashboard_router if dashboard_router is not None else router
    dashboard_prefix = prefix if dashboard_router is not None else ""
    dashboard_tags = tags if dashboard_router is not None else None

    def available_research_dates(snapshot, *, through, hourly=False):
        return sorted({d for key in snapshot.references for d, kind, slot in (key.split("/"),)
                       if kind == "research" and slot != STAGE_A_SLOT and (not hourly or slot != "day")
                       and (through is None or d <= through)}, reverse=True)

    def exact_research(day, publication_id, *, kinds=None):
        if publication_id is not None and day is None:
            raise HTTPException(422, "RESEARCH_EXACT_DATE_REQUIRED")
        if native and publication_index.native.manifests.claimed():
            if day is None:
                try:
                    snapshot = publication_index.native.manifests.active()
                except PublicationUnavailable as exc:
                    raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
                today = shanghai_request_date(publication_index.clock()).isoformat()
                dates = available_research_dates(snapshot, through=today)
                if dates:
                    day, publication_id = dates[0], snapshot.publication_id
            return workflow_reads(publication_index, day, publication_id, kinds=kinds)
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        return None

    def snapshot_for_read(publication_id):
        if not (native and publication_index.native.manifests.claimed()):
            if publication_id is not None:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
            return None
        manifests = publication_index.native.manifests
        try:
            head = manifests.resolve(publication_id) if publication_id is not None else manifests.active()
            if head is None:
                raise PublicationUnavailable("NATIVE_COMPOSITE_HEAD_UNAVAILABLE")
            return head
        except PublicationUnavailable as exc:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc

    def current_legacy_us_sector(snapshot, day, publication_id, owner_live):
        if snapshot is None or day is None or (publication_id is not None and not owner_live):
            return None
        now = publication_index.clock()
        if day > shanghai_request_date(now).isoformat():
            return None
        if publication_id is not None:
            try:
                head = publication_index.native.manifests.active()
            except PublicationUnavailable:
                return None
            if head is None or head.publication_id != snapshot.publication_id:
                return None
        return owner_read(read_us_0515_sector_snapshot, day, now)

    def material_gap(snapshot, reason, **view):
        return {"publication_id": snapshot.publication_id, "status": "NOT_MATERIALIZED",
                "items": [], "count": None, "cannot_confirm": [reason],
                "RESEARCH_ONLY": True, "write_policy": "read_only", **_NO_SIDE_EFFECTS, **view}

    def native_research_lane(reads, endpoint_mode, *, owner_view=None, owner_inputs=None):
        payload = reads.research(endpoint_mode, same_source_replay=same_source_replay)
        if owner_view is not None:
            owner_peripherals = owner_view.research_peripherals() if owner_research_peripherals else {}
            payload = owner_view.research(reads, payload, endpoint_mode, inputs=owner_inputs,
                                          peripherals=owner_peripherals)
        if same_source_replay is not None and endpoint_mode == "LATEST":
            payload = {**payload, "selected_date": reads.compact, "source_date": payload["research_date"]}
        native_data = (
            getattr(publication_index, "data", None)
            or getattr(getattr(publication_index, "native", None), "root", None)
            or getattr(getattr(publication_index, "native", None), "data", None)
        )
        if native and native_data is not None:
            pdf_summary = read_pdf_partial_enqueue_summary(native_data, reads.day)
            if pdf_summary is not None:
                payload = {**payload, "pdf_partial_enqueue": pdf_summary}
        try:
            response = _ResearchJSONResponse(payload)
        except TypeError:
            return payload
        # Preserve FastAPI's SQLAlchemy-key filtering for imported metadata.
        if b'"_sa' in response.body:
            return payload
        return response

    def wechat_record_missing(snapshot, record_id, artifact_id=None):
        if not SHA256.fullmatch(record_id):
            raise HTTPException(422, "WECHAT_RECORD_ID_INVALID")
        raise HTTPException(404, {"code": "BOUND_WECHAT_STAGE_A_ARCHIVE_UNAVAILABLE",
                                  "record_id": record_id, "artifact_id": artifact_id,
                                  **({"publication_id": snapshot.publication_id} if snapshot else {})})

    def wechat_archive_call(snapshot, method, *args, **kwargs):
        try:
            archive = open_stage_a_archive(publication_index, snapshot)
            return getattr(archive, method)(*args, **kwargs) if archive is not None else None
        except ArchiveError as exc:
            raise HTTPException(exc.status_code, {"code": exc.code, "publication_id": snapshot.publication_id},
                                headers=_WECHAT_HEADERS) from exc

    def wechat_archive_response(snapshot, value, *, date=None):
        if date is not None and "query" in value:
            value = {**value, "query": {**value["query"], "date": date}}
        return JSONResponse({**value, "publication_id": snapshot.publication_id,
                            "archive_scope": "BOUND_ORIGINAL_RECORDS"}, headers=_WECHAT_HEADERS)

    @router.get("/research/pdf-queue")
    def get_research_pdf_queue(date: str | None = Query(default=None)):
        day = request_day(date) if date is not None else shanghai_request_date(publication_index.clock()).isoformat() if publication_index is not None else shanghai_request_date().isoformat()
        native_data = (
            getattr(publication_index, "data", None)
            or getattr(getattr(publication_index, "native", None), "root", None)
            or getattr(getattr(publication_index, "native", None), "data", None)
        )
        if native and native_data is not None:
            summary = read_pdf_partial_enqueue_summary(native_data, day)
            if summary is not None:
                return summary
        return {
            "schema_version": "v4.pdf_partial_enqueue_receipt.v1",
            "trade_date": day,
            "status": "CANNOT_CONFIRM",
            "total_unique_enqueued_documents": 0,
            "cannot_confirm": ["PDF_PARTIAL_ENQUEUE_RECEIPT_UNAVAILABLE"],
            "RESEARCH_ONLY": True,
            **_NO_SIDE_EFFECTS,
        }

    # --- Baimao observations (2) ---

    @router.get("/baimao/observations")
    def get_baimao_observations(source_date: str | None = Query(default=None), publication_id: str | None = None):
        day = request_day(source_date) if source_date is not None else None
        if snapshot := snapshot_for_read(publication_id):
            return material_gap(snapshot, "BOUND_BAIMAO_OBSERVATIONS_UNAVAILABLE", source_date=day)
        items = store.query_research_materials(source_type="baimao", trade_date=source_date, limit=100)
        return {"source_date": source_date, "status": "READY" if items else "EMPTY", "items": items, "count": len(items)}

    @router.get("/baimao/x/latest")
    def get_baimao_x_latest(publication_id: str | None = None):
        if snapshot := snapshot_for_read(publication_id):
            return material_gap(snapshot, "BOUND_BAIMAO_X_ARCHIVE_UNAVAILABLE", source_date=None)
        items = store.query_research_materials(source_type="baimao_x", limit=20)
        return {"status": "READY" if items else "EMPTY", "latest": items[0] if items else None, "items": items}

    # --- Announcement flash control (5 kept; recover-cached-product pruned per blueprint) ---

    def default_announcement_flash_date(snapshot, *, pinned=False):
        today = shanghai_request_date(publication_index.clock()).isoformat()
        try:
            calendar = SessionCalendar.from_runtime()
            session = calendar.session("HK_CONNECT", today) or calendar.previous_session("HK_CONNECT", today)
        except (OSError, ValueError):
            # Historical pins do not determine which Hong Kong session is latest.
            # Only the date comes from the current manifest; the response uses the requested pin.
            if pinned:
                snapshot = snapshot_for_read(None)
            if snapshot is not None:
                products = publication_index.native
                market_roles = {("hk", "1730"), ("hk", "1800"), ("workbench", "hk-daily"), ("pool", "d1")}
                for key in sorted(snapshot.references, reverse=True):
                    day, kind, slot = key.split("/")
                    if day > today or (kind, slot) not in market_roles:
                        continue
                    try:
                        record = products.read_pinned(snapshot, day, kind, slot)
                    except PublicationUnavailable:
                        continue
                    if record is None:
                        continue
                    body = record["payload"]
                    if (kind == "hk" and body.get("status") == "READY" and body.get("market") == "HK_CONNECT"
                            and body.get("source_date") == day):
                        return day
                    if kind == "workbench":
                        connect = body.get("date_context", {}).get("HK_CONNECT", {})
                        if connect.get("observation_session") == day:
                            return day
                    if kind == "pool":
                        lane = body.get("pools", {}).get("hk_connect_pool", {})
                        binding = lane.get("source_binding", {})
                        if (lane.get("status") in {"READY", "READY_EMPTY"} and lane.get("market") == "HK"
                                and body.get("target_date") == day and SHA256.fullmatch(str(binding.get("calendar_sha256", "")))):
                            return day
            raise HTTPException(422, "ANNOUNCEMENT_DEFAULT_TRADE_DATE_UNAVAILABLE")
        else:
            return session.date

    @router.get("/manager-workbench/announcement-flash")
    def get_announcement_flash(target_date: str | None = Query(default=None), publication_id: str | None = None):
        if native:
            if target_date is None:
                snapshot = snapshot_for_read(publication_id)
                day = default_announcement_flash_date(snapshot, pinned=publication_id is not None)
            else:
                snapshot, day = None, request_day(target_date)
            read = workflow_reads(publication_index, day, publication_id, snapshot=snapshot)
            facts = read.announcements()
            screened = read.announcement_screen()
            articles = screened.get("articles", [])
            counts = screened.get("classification_counts", {})
            membership = screened.get("membership_counts", {})
            pending = counts.get("NOT_ASSESSED")
            gaps = []
            if not articles or pending:
                gaps.append({"code": "MANAGER_ANNOUNCEMENT_SELECTION_UNVERIFIED"})
            if screened.get("membership_evidence", {}).get("status") == "CANNOT_CONFIRM":
                gaps.append({"code": "HK_CONNECT_EXACT_DAY_AUTHORITY_UNAVAILABLE"})
            raw_gaps = facts["cannot_confirm"]
            if isinstance(raw_gaps, dict):
                gaps.extend({"code": key, "count": value} for key, value in raw_gaps.items())
            else:
                gaps.extend({"code": key} for key in raw_gaps)
            coverage = facts.get("coverage", {})
            missing_bodies = coverage["pdf_candidates"] - coverage["body_count"] if coverage else None
            data = {"state": "PARTIAL" if articles else "CANNOT_CONFIRM", "source_date": read.day,
                    "target_trade_date": read.day, "stocks": [], "failures": [], "pending": [], "gaps": gaps,
                    "counts": {"displayed_stocks": 0, "model_succeeded": None,
                               "source_catalogue_articles": coverage.get("directory_rows"), "body_gaps": missing_bodies,
                               "membership_eligible_stocks": membership.get("IN"), "membership_excluded_stocks": membership.get("OUT"),
                               "membership_unknown_stocks": membership.get("UNKNOWN")},
                    "classification_counts": counts, "membership": screened.get("membership_evidence"),
                    "review_status": "BOUNDED_NATIVE_RULE_SCREEN" if articles else "CANNOT_CONFIRM",
                    "provenance": {"provider": facts.get("provider"), "product_sha256": facts.get("product_sha256"),
                                   "rule_id": screened.get("rule_id"), "scope": screened.get("scope")},
                    "write_policy": "read_only", "RESEARCH_ONLY": True, **_NO_SIDE_EFFECTS}
            if articles:
                data["daily_delivery"] = {"publication_id": facts["product_sha256"], "state": "PARTIAL",
                                          "target_trade_date": read.day, "articles": articles,
                                          "counts": {**coverage, **counts}}
                data["preprocessing"] = {
                    "source": "港交所官方正文 · 已核验正文样本", "cutoff": facts["publication_cutoff_at"],
                    "counts": {"raw_rows": len(articles), "exact_duplicates": 0, "unique_articles": len(articles),
                               "primary_dispositions": counts, "workload_unknown_articles": pending},
                    "rules_explanation": ["FF301 例行证券变动月报不进入经营事件候选。",
                                          "计数限已核验正文。港股通资格按官方有效日证据确认，D-1 Top100 仅能确认正例。"],
                }
            return {**manager_envelope({"status": data["state"], "target_date": read.day,
                                        "publication_id": read.metadata["publication_id"]}, data), "gaps": gaps}
        if publication_id is not None:
            if target_date is None:
                raise HTTPException(422, "ANNOUNCEMENT_EXACT_DATE_REQUIRED")
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        t_date = target_date or (store.list_run_dates()[0] if store.list_run_dates() else shanghai_request_date().isoformat())
        rows = store.query_announcements(trade_date=t_date)
        return {"target_date": t_date, "data": {"items": rows, "count": len(rows)}, "gaps": []}

    @router.post("/manager-workbench/announcement-flash/update")
    def post_announcement_flash_update(body: dict[str, Any] = Body(default_factory=dict)):
        target_date = str(body.get("target_date") or body.get("requested_target_date") or shanghai_request_date().isoformat())
        job_id = f"ann-{uuid.uuid4().hex[:8]}"
        job = store.upsert_announcement_job(job_id, target_date, "QUEUED", payload=body)
        return {"job_id": job_id, "requested_target_date": target_date, "data": job}

    @router.post("/manager-workbench/announcement-flash/resume")
    def post_announcement_flash_resume(body: dict[str, Any] = Body(default_factory=dict)):
        source_job_id = str(body.get("source_job_id") or "")
        target_date = str(body.get("target_date") or shanghai_request_date().isoformat())
        job_id = f"ann-resume-{uuid.uuid4().hex[:8]}"
        job = store.upsert_announcement_job(job_id, target_date, "RESUMED", source_job_id=source_job_id, payload=body)
        return {"job_id": job_id, "source_job_id": source_job_id, "data": job}

    @router.post("/manager-workbench/announcement-flash/{job_id}/execute-preprocessed")
    def post_announcement_flash_execute(job_id: str):
        existing = store.get_announcement_job(job_id)
        t_date = existing["target_date"] if existing else shanghai_request_date().isoformat()
        job = store.upsert_announcement_job(job_id, t_date, "EXECUTED_PREPROCESSED")
        return {"job_id": job_id, "state": job["state"], "data": job}

    @router.post("/manager-workbench/announcement-flash/{job_id}/stop")
    def post_announcement_flash_stop(job_id: str):
        existing = store.get_announcement_job(job_id)
        t_date = existing["target_date"] if existing else shanghai_request_date().isoformat()
        job = store.upsert_announcement_job(job_id, t_date, "STOPPED")
        return {"job_id": job_id, "state": job["state"], "data": job}

    # --- Manager workbench command views (6) ---

    @router.get("/manager-workbench/days/{date}")
    def get_manager_workbench_day(
        date: str,
        phase: str | None = Query(default=None),
        run_id: str | None = Query(default=None),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=200),
        decision: str | None = Query(default=None),
        lane: str | None = Query(default=None),
        q: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        if native:
            day = request_day(date).replace("-", "")
            if current := select_current_owner_manager(
                publication_index, same_source_replay, day, phase, run_id, publication_id,
            ):
                saved, versions, pin = current
                return archived_manager_response(
                    saved, lane=lane.upper() if lane else None, offset=offset, limit=limit, decision=decision,
                    q=q, owner_versions=versions, current_pin=pin,
                )
            saved = select_archived_manager(publication_index, day, phase, run_id, publication_id)
            if saved is not None:
                return archived_manager_response(saved, lane=lane.upper() if lane else None,
                                                 offset=offset, limit=limit, decision=decision, q=q)
            reads = workflow_reads(publication_index, date, publication_id).manager_snapshot(run_id)
            item = reads.manager(run_id=run_id, phase=phase, lane=lane)
            term = q.strip().casefold() if q else ""
            rows = [
                row for key, group in item["lanes"].items() for source in group["rows"]
                if (row := _manager_display_stock(source, key.upper(), date=item["date"], cutoff=item.get("cutoff_at")))
                and _manager_match(row, term, decision)
            ]
            response = _manager_display_day(item, rows, offset, limit)
            return {**manager_envelope(item, response), **response}
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        materials = store.query_research_materials(trade_date=date, q=q, limit=limit)
        scores = store.get_workbench_scores(date)
        return {
            "date": date,
            "data": {"phase": phase, "run_id": run_id, "lane": lane, "decision": decision, "materials": materials[offset : offset + limit]},
            "stocks": scores,
            "snapshot": {"date": date, "materials_count": len(materials), "stocks_count": len(scores)},
        }

    @router.get("/manager-workbench/days/{date}/recommendations/{lane}")
    def get_manager_workbench_recommendations(
        date: str,
        lane: str,
        phase: str | None = Query(default=None),
        run_id: str | None = Query(default=None),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=200),
        decision: str | None = Query(default=None),
        q: str | None = Query(default=None),
        view: str | None = Query(default=None),
        projection: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        relationship_offset: int = Query(default=0, ge=0),
        relationship_limit: int = Query(default=50, ge=1, le=200),
        publication_id: str | None = None,
    ):
        if native:
            if lane.upper() not in {"US_MAPPING", "OVERSOLD"}:
                raise HTTPException(422, "INVALID_MANAGER_RECOMMENDATION_LANE")
            day = request_day(date).replace("-", "")
            if current := select_current_owner_manager(
                publication_index, same_source_replay, day, phase, run_id, publication_id,
            ):
                if view not in (None, "compact") or symbol is not None:
                    raise HTTPException(409, "MANAGER_OWNER_SELECTION_IDENTITY_UNAVAILABLE")
                saved, versions, pin = current
                return archived_manager_response(
                    saved, lane=lane.upper(), recommendations=True, offset=offset, limit=limit, decision=decision,
                    q=q, owner_versions=versions, current_pin=pin,
                )
            saved = select_archived_manager(publication_index, day, phase, run_id, publication_id)
            if saved is not None:
                if view not in (None, "compact") or symbol is not None:
                    raise HTTPException(409, "HISTORICAL_MANAGER_SELECTION_IDENTITY_UNAVAILABLE")
                return archived_manager_response(saved, lane=lane.upper(), recommendations=True,
                                                 offset=offset, limit=limit, decision=decision, q=q)
            reads = workflow_reads(publication_index, date, publication_id).manager_snapshot(run_id)
            item = reads.manager(run_id=run_id, phase=phase)
            group = item["lanes"].get(lane.lower(), {})
            term = q.strip().casefold() if q else ""
            target = stock_symbol(symbol) if symbol else None
            if view == "diagnostics":
                if lane.upper() != "US_MAPPING" or not target:
                    raise HTTPException(422, "INVALID_MANAGER_DIAGNOSTIC_SCOPE")
                if not group.get("selection_identity"):
                    raise HTTPException(409, {"code": "MANAGER_DIAGNOSTIC_SELECTION_IDENTITY_UNAVAILABLE"})
            rows = [
                row for raw in group.get("rows", [])
                if (not target or raw["symbol"] == target)
                and (row := _manager_display_stock(raw, lane.upper(), date=item["date"], cutoff=item.get("cutoff_at")))
                and _manager_match(row, term, decision)
            ]
            raw_status = group.get("status", "CANNOT_CONFIRM")
            response = _manager_display_day(item, rows, offset, limit)
            response["counts"] = _manager_lane_counts(group)
            response["gaps"] = [{"code": code} for code in group.get("cannot_confirm", item.get("cannot_confirm", []))]
            if view == "diagnostics":
                response["selection_identity"] = group["selection_identity"]
                for row in response["stocks"]:
                    relationships = row.get("relationships")
                    if not isinstance(relationships, list):
                        raise HTTPException(409, {"code": "MANAGER_RELATIONSHIPS_UNAVAILABLE"})
                    shown = relationships[relationship_offset:relationship_offset + relationship_limit]
                    row.update(relationships=shown, relationship_pagination={
                        "total": len(relationships), "offset": relationship_offset,
                        "limit": relationship_limit, "returned": len(shown),
                    })
            return {**manager_envelope(item, response, status=raw_status), "lane": lane, "status": raw_status}
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        items = store.query_research_materials(trade_date=date, symbol=symbol, q=q, limit=limit)
        return {
            "date": date,
            "lane": lane,
            "data": {"items": items[offset : offset + limit], "phase": phase, "run_id": run_id, "decision": decision, "view": view, "projection": projection},
            "snapshot": {"date": date, "lane": lane, "count": len(items), "relationship_offset": relationship_offset, "relationship_limit": relationship_limit},
        }

    @router.get("/manager-workbench/history")
    def get_manager_workbench_history(date: str | None = Query(default=None), publication_id: str | None = None):
        if publication_id is not None and date is None:
            raise HTTPException(422, "MANAGER_EXACT_DATE_REQUIRED")
        if native:
            if date is not None:
                day = request_day(date).replace("-", "")
                if current := select_current_owner_manager(
                    publication_index, same_source_replay, day, None, None, publication_id,
                ):
                    saved, versions, pin = current
                    return archived_manager_response(saved, history=True, owner_versions=versions, current_pin=pin)
                saved = select_archived_manager(publication_index, day, None, None, publication_id)
                if saved is not None:
                    return archived_manager_response(saved, history=True)
            else:
                if current := select_latest_owner_manager(publication_index, same_source_replay):
                    saved, versions, pin = current
                    return archived_manager_response(saved, history=True, owner_versions=versions, current_pin=pin)
                if publication_index.native.manifests.claimed():
                    try:
                        head = publication_index.native.manifests.active()
                    except PublicationUnavailable:
                        head = None
                    date = latest_native_manager_day(head, owner_now(publication_index).strftime("%Y%m%d"))
            item = workflow_reads(publication_index, date, publication_id).manager()
            versions = [
                {**version, "origin": "NEW", "target_date": item["date"], "recorded_at": version["observed_at"]}
                for version in item["versions"]
            ]
            return manager_envelope(item, {"date": item["date"], "versions": versions},
                                    status="READY" if versions else "CANNOT_CONFIRM")
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        dates = store.list_run_dates()
        return {"date": date, "data": {"dates": dates}, "count": len(dates)}

    @router.get("/manager-workbench/hk-history")
    def get_manager_workbench_hk_history(
        symbol: str | None = Query(default=None),
        start: str | None = Query(default=None),
        end: str | None = Query(default=None),
        offset: int = Query(default=0),
        limit: int = Query(default=100),
        mode: str | None = Query(default=None),
        fields: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        composite = native and publication_index.native.manifests.claimed()
        if publication_id is not None and not composite:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        if composite:
            manifests = publication_index.native.manifests
            try:
                snapshot = manifests.resolve(publication_id) if publication_id is not None else manifests.active()
                if snapshot is None:
                    raise PublicationUnavailable("HK_HISTORY_PUBLICATION_UNAVAILABLE")
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
            if symbol is None or start is None or end is None:
                raise HTTPException(422, "HK_HISTORY_SYMBOL_AND_DATE_RANGE_REQUIRED")
            canon = stock_symbol(symbol)
            if not canon.endswith(".HK") or int(canon.split(".")[0]) == 0:
                raise HTTPException(422, "HK_HISTORY_SYMBOL_INVALID")
            if request_day(start) > request_day(end) or offset < 0 or not 1 <= limit <= 200:
                raise HTTPException(422, "HK_HISTORY_RANGE_OR_PAGINATION_INVALID")
            selected_mode = "usable" if mode is None else mode
            selected_fields = ("open,high,low,close,amount,trade" if fields is None else fields).split(",")
            if selected_mode not in {"audit", "usable"} or any(
                field not in {"open", "high", "low", "close", "amount", "trade"} for field in selected_fields
            ):
                raise HTTPException(422, "HK_HISTORY_MODE_OR_FIELDS_INVALID")
            # The native chart checkpoint certifies adjusted chart bars. This
            # retained URL requires raw fields, counterpart and resolution proof.
            return manager_envelope(
                {"status": "CANNOT_CONFIRM", "publication_id": snapshot.publication_id,
                 "cannot_confirm": ["COMPOSITE_HK_RAW_HISTORY_UNAVAILABLE"]},
                {"symbol": symbol, "start": start, "end": end, "mode": selected_mode,
                 "required_fields": selected_fields, "rows": [], "total_matching_rows": None,
                 "offset": offset, "limit": limit, "descriptor_sha256": None,
                 "quarantine_count": None, "quarantine_reasons": [], "research_only": True,
                 "scoring_allowed": False},
            )
        bars = store.get_symbol_bars("HK", normalize_symbol(symbol) if symbol else "", table="daily_bars", limit=limit, asof_date=end) if symbol else []
        if start:
            bars = [b for b in bars if b["trade_date"] >= start]
        return {"symbol": symbol, "mode": mode, "fields": fields, "data": bars[offset : offset + limit], "count": len(bars)}

    @router.get("/manager-workbench/mapping-catalog")
    def get_manager_workbench_mapping_catalog(
        q: str | None = Query(default=None),
        research_use: str | None = Query(default=None),
        offset: int = Query(default=0),
        limit: int = Query(default=100),
        publication_id: str | None = None,
    ):
        if native:
            if (offset < 0 or not 1 <= limit <= 200 or len(q or "") > 128
                    or (mapping_catalog is not None and research_use and research_use not in RESEARCH_USES)):
                raise HTTPException(422, "NATIVE_MAPPING_CATALOG_QUERY_INVALID")
            publications = publication_index.native if publication_index is not None else None
            try:
                snapshot = (publications.manifests.resolve(publication_id) if publication_id is not None
                            else publications.manifests.active()) if publications is not None else None
                if publication_id is not None and snapshot is None:
                    raise PublicationUnavailable("MAPPING_CATALOG_PUBLICATION_UNAVAILABLE")
                if mapping_catalog is not None:
                    return mapping_catalog.read(q, research_use, offset, limit, snapshot=snapshot)
                return native_mapping_catalog(publications, q, research_use, offset, limit, snapshot=snapshot)
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        items = store.query_research_materials(source_type="us_mapping", q=q, limit=limit)
        return {
            "query": {"q": q, "research_use": research_use, "offset": offset, "limit": limit},
            "catalog_state": "READY",
            "data": items[offset : offset + limit],
        }

    @router.get("/manager-workbench/stocks/{symbol}")
    def get_manager_workbench_stock(
        symbol: str,
        date: str | None = Query(default=None),
        run_id: str | None = Query(default=None),
        lane: str | None = Query(default=None),
        row_id: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        if publication_id is not None and date is None:
            raise HTTPException(422, "MANAGER_EXACT_DATE_REQUIRED")
        if native:
            reads = workflow_reads(publication_index, date, publication_id).manager_snapshot(run_id)
            item = reads.manager(run_id=run_id, lane=lane)
            canon = stock_symbol(symbol)
            matches = []
            for key, group in item["lanes"].items():
                display_lane = _MANAGER_DISPLAY_LANES[key]
                for row in group["rows"]:
                    if row["symbol"] == canon:
                        stock = _manager_display_stock(row, display_lane, date=item["date"], cutoff=item.get("cutoff_at"))
                        if stock and (not row_id or stock.get("row_id") == row_id):
                            matches.append((display_lane, row, stock))
            details = None
            if len(matches) == 1 and item.get("run_id"):
                display_lane, row, stock = matches[0]
                details = {"plan_run_id": item["run_id"], "stock": stock,
                           "recommendation_lane": display_lane if display_lane in {"US_MAPPING", "OVERSOLD"} else None,
                           "lane_details": [{"lane": display_lane, "rows": [row], "evidence_refs": []}]}
            if details is None:
                item = {**item, "cannot_confirm": [*item.get("cannot_confirm", []), "MANAGER_STOCK_BINDING_UNAVAILABLE"]}
            return manager_envelope(item, details, status="READY" if details else "CANNOT_CONFIRM")
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        canon = normalize_symbol(symbol) or symbol
        materials = store.query_research_materials(trade_date=date, symbol=canon, limit=50)
        return {
            "symbol": canon,
            "display_name": store.resolve_security_name(date, canon) or canon,
            "plan_run_id": run_id or "default",
            "lane": lane,
            "row_id": row_id,
            "data": {"materials": materials, "count": len(materials)},
        }

    # --- Manager research announcements (3) ---

    def announcement_date(date, target_trade_date, publication_id):
        day = request_day(date) if date is not None else None
        alternate = request_day(target_trade_date) if target_trade_date is not None else None
        if day is not None and alternate is not None and day != alternate:
            raise HTTPException(422, "ANNOUNCEMENT_DATE_CONFLICT")
        if publication_id is not None and day is None and alternate is None:
            raise HTTPException(422, "ANNOUNCEMENT_EXACT_DATE_REQUIRED")
        return day or alternate or shanghai_request_date(
            publication_index.clock() if publication_index is not None else None).isoformat()

    def announcement_event_id(identifier, url):
        preimage = json.dumps(["HKEX_OFFICIAL_MARKET_DIRECTORY", identifier, url],
                              ensure_ascii=False, separators=(",", ":"))
        return sha256(preimage.encode()).hexdigest()

    def announcement_review(day, snapshot, scope_id=None, issuer_codes=None):
        compact = day.replace("-", "")
        result = {
            "schema_version": "v4.manager_research.announcement_review.v1", "target_trade_date": compact,
            "daily_publication_date": compact, "publication_timezone": "Asia/Hong_Kong", "status": "NOT_RUN",
            "count_known": False, "scope_id": None, "requested_scope_id": scope_id, "official_documents": [],
            "capture_runs": [], "retained_cross_day": {"counts_by_publication_date": {}, "source_products": []},
            "coverage": {"publication_date": compact, "source_coverage_cutoff": None, "observed_document_count": None,
                         "observed_count_is_not_market_total": True},
            "gaps": ["BOUND_ANNOUNCEMENT_REVIEW_UNAVAILABLE"], "write_policy": "read_only",
            "RESEARCH_ONLY": True, **_NO_SIDE_EFFECTS,
        }
        if snapshot:
            result["publication_id"] = snapshot.publication_id
        if scope_id is not None or issuer_codes is not None:
            return {**result, "status": "READBACK_FAILED", "gaps": ["BOUND_ANNOUNCEMENT_SCOPE_UNAVAILABLE"]}
        if not snapshot:
            return result
        try:
            record = publication_index.native.read_pinned(snapshot, day, "announcements", "exact")
        except PublicationUnavailable as exc:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
        if not record:
            return result
        payload = record["payload"]
        if (payload.get("provider") != "HKEX_OFFICIAL_TITLE_SEARCH"
                or payload.get("status") not in {"PARTIAL", "READY"}):
            return {**result, "status": "READBACK_FAILED", "gaps": ["ANNOUNCEMENT_REVIEW_OWNER_UNVERIFIED"]}
        official, seen = [], set()
        try:
            gaps = set(payload.get("cannot_confirm", []))
            if not all(isinstance(gap, str) and gap for gap in gaps):
                raise ValueError("ANNOUNCEMENT_REVIEW_GAP_LEDGER_INVALID")
            cutoff = aware_timestamp(payload["publication_cutoff_at"])
            observed = aware_timestamp(record["observed_at"])
            if cutoff.date().isoformat() != day or cutoff > observed:
                raise ValueError("ANNOUNCEMENT_REVIEW_CUTOFF_UNVERIFIED")
            for doc in payload["documents"]:
                published, retrieved = (aware_timestamp(doc[key]) for key in ("published_at", "retrieved_at"))
                url = urlsplit(doc["source_url"])
                identifier = doc["event_id"]
                issuers = doc["stock_symbols"]
                if (not isinstance(identifier, str) or not identifier
                        or url.scheme != "https" or url.netloc != "www.hkexnews.hk"
                        or published.date().isoformat() != day or not published <= min(retrieved, cutoff)
                        or retrieved > observed or not isinstance(doc["title"], str) or not doc["title"].strip()
                        or not SHA256.fullmatch(doc["document_sha256"])
                        or not issuers or any(not isinstance(code, str) or len(code) != 8 or not code.endswith(".HK")
                                             or not code[:5].isascii() or not code[:5].isdigit() or code[:5] == "00000"
                                             for code in issuers)):
                    raise ValueError("ANNOUNCEMENT_REVIEW_DOCUMENT_UNVERIFIED")
                event = announcement_event_id(identifier, doc["source_url"])
                if event in seen:
                    raise ValueError("ANNOUNCEMENT_REVIEW_DUPLICATE_DOCUMENT")
                seen.add(event)
                official.append({
                    "event_id": event, "news_id": identifier, "source_event_id": identifier,
                    "symbol": f"HK.{issuers[0][:5]}", "stock_symbols": issuers, "name": doc.get("issuer_name"),
                    "title": doc["title"], "source_url": doc["source_url"], "published_at": published.isoformat(),
                    "retrieved_at": retrieved.isoformat(), "available_at": retrieved.isoformat(),
                    "target_trade_date": compact, "publication_date": compact,
                    "document_sha256": doc["document_sha256"], "body_status": "BODY_PARSED",
                    "RESEARCH_ONLY": True, **_NO_SIDE_EFFECTS,
                })
        except (AttributeError, KeyError, TypeError, ValueError):
            return {**result, "status": "READBACK_FAILED", "gaps": ["ANNOUNCEMENT_REVIEW_DOCUMENT_EVIDENCE_UNVERIFIED"]}
        if not official:
            return {**result, "gaps": sorted(gaps | {"BOUND_ANNOUNCEMENT_REVIEW_UNAVAILABLE"})}
        # The native owner certifies a fetched PDF sample and a cutoff, not all
        # documents in an entire Hong Kong publication day.
        return {**result, "status": "PARTIAL", "count_known": True, "official_documents": official,
                "gaps": sorted(gaps | {"ANNOUNCEMENT_REVIEW_BOUND_PDF_SAMPLE"}),
                "coverage": {**result["coverage"], "observed_document_count": len(official),
                             "source_coverage_cutoff": cutoff.isoformat(),
                             "official_directory_rows": payload.get("directory_rows")},
                "capture_runs": [{"run_id": record["run_id"], "execution_mode": record["execution_mode"],
                                  "source_publication_id": record["publication_id"],
                                  "observed_at": observed.isoformat(), "source_coverage_cutoff": cutoff.isoformat()}]}

    @router.get("/manager/research/announcements")
    def get_manager_research_announcements(
        date: str | None = None, target_trade_date: str | None = None,
        scope_id: str | None = None, publication_id: str | None = None,
    ):
        day = announcement_date(date, target_trade_date, publication_id)
        return announcement_review(day, snapshot_for_read(publication_id), scope_id=scope_id)

    @router.get("/manager/research/announcements/body")
    def get_manager_research_announcement_body(
        date: str | None = None, target_trade_date: str | None = None, scope_id: str | None = None,
        product_sha256: str | None = None, event_id: str | None = None, publication_id: str | None = None,
    ):
        day = announcement_date(date, target_trade_date, publication_id)
        snapshot = snapshot_for_read(publication_id)
        if snapshot:
            base = {"publication_id": snapshot.publication_id, "target_trade_date": day, "scope_id": None,
                    "event_id": event_id, "body": "", "status": "CANNOT_CONFIRM"}
            if scope_id is not None:
                return {**base, "requested_scope_id": scope_id,
                        "cannot_confirm": ["BOUND_ANNOUNCEMENT_SCOPE_UNAVAILABLE"]}
            try:
                record = publication_index.native.read_pinned(snapshot, day, "announcements", "exact")
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
            if record and (product_sha256 is None or product_sha256 == record["publication_id"]):
                for row in record["payload"]["documents"]:
                    accepted_ids = {row["event_id"]}
                    if row.get("source_url"):
                        accepted_ids.add(announcement_event_id(row["event_id"], row["source_url"]))
                    if event_id in accepted_ids:
                        return {**base, "status": "READY", "body": row["body_text"],
                                "product_sha256": record["publication_id"],
                                "evidence": {key: value for key, value in row.items() if key != "body_text"}}
            return {**base, "cannot_confirm": ["HKEX_EVENT_NOT_BOUND"]}
        if scope_id is not None:
            return {"target_trade_date": day, "scope_id": None, "requested_scope_id": scope_id,
                    "event_id": event_id, "body": "", "status": "CANNOT_CONFIRM",
                    "cannot_confirm": ["BOUND_ANNOUNCEMENT_SCOPE_UNAVAILABLE"]}
        if native:
            reads = workflow_reads(publication_index, day, publication_id)
            result = reads.announcements(event_id=event_id or "", product_sha256=product_sha256)
            return {**result, "target_trade_date": day, "scope_id": None,
                    "event_id": event_id, "body": result.get("body", "")}
        rec = store.get_announcement(event_id) if event_id and scope_id is None else None
        if rec and (request_day(rec["trade_date"]) != day
                    or (product_sha256 is not None and product_sha256 != rec["product_sha256"])):
            rec = None
        return {"target_trade_date": day, "scope_id": None, "event_id": event_id,
                "product_sha256": rec["product_sha256"] if rec else None,
                "body": rec["body_text"] if rec else "", "status": "READY" if rec else "NOT_FOUND"}

    @router.post("/manager/research/announcements/refresh")
    def post_manager_research_announcements_refresh(
        date: str | None = None, target_trade_date: str | None = None, scope_id: str | None = None,
        issuer_codes: str | None = None, resume: bool = False, publication_id: str | None = None,
    ):
        day = announcement_date(date, target_trade_date, publication_id)
        view = announcement_review(day, snapshot_for_read(publication_id), scope_id=scope_id, issuer_codes=issuer_codes)
        return {**view, "refresh_performed": False, "write_performed": False, "resume_requested": resume,
                "gaps": [*view["gaps"], "ANNOUNCEMENT_REFRESH_OWNER_UNAVAILABLE"]}

    # --- Manual collection (2; strict manualCollection.ts contract: 32-hex job_id + trade_date) ---

    @router.post("/manual-collection")
    def post_manual_collection(body: dict[str, Any] = Body(default_factory=dict)):
        job_id = uuid.uuid4().hex  # exact 32 lowercase hex chars matching /^[a-f0-9]{32}$/
        req_date = str(body.get("date") or body.get("trade_date") or shanghai_request_date().strftime("%Y%m%d"))
        target = str(body.get("target") or "HK_STAGE")
        stage_id = body.get("stage_id")
        meta = {
            **body,
            "trade_date": req_date,
            "target": target,
            "stage_id": stage_id,
            "step": "QUEUED",
        }
        job = store.upsert_manual_collection_job(job_id, "READY", "Manual collection job accepted", payload=meta)
        return {
            "ok": True,
            "job_id": job_id,
            "trade_date": req_date,
            "target": target,
            "stage_id": stage_id,
            "status": job["status"],
            "step": "QUEUED",
            "message": job["message"],
            "cannot_confirm": [],
            "result": {"selected_rows": 0, "source_rows": 0, "returned_rows": 0},
        }

    @router.get("/manual-collection/{job_id}")
    def get_manual_collection(job_id: str):
        job = store.get_manual_collection_job(job_id)
        if not job:
            fallback_date = normalize_compact_date(store.list_run_dates()[0]) if store.list_run_dates() else shanghai_request_date().strftime("%Y%m%d")
            return {
                "ok": True,
                "job_id": job_id,
                "trade_date": fallback_date,
                "target": "HK_STAGE",
                "stage_id": None,
                "status": "CANNOT_CONFIRM",
                "step": "NOT_FOUND",
                "message": f"No manual collection job {job_id}",
                "cannot_confirm": [f"MANUAL_COLLECTION_JOB_NOT_FOUND:{job_id}"],
                "result": {"selected_rows": 0, "source_rows": 0, "returned_rows": 0},
                "payload": {},
            }
        payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
        t_date = str(payload.get("trade_date") or payload.get("date") or shanghai_request_date().strftime("%Y%m%d"))
        return {
            "ok": True,
            "job_id": job["job_id"],
            "trade_date": t_date,
            "target": str(payload.get("target") or "HK_STAGE"),
            "stage_id": payload.get("stage_id"),
            "status": job["status"],
            "step": str(payload.get("step") or "COMPLETED"),
            "message": job["message"],
            "cannot_confirm": [],
            "result": {"selected_rows": 0, "source_rows": 0, "returned_rows": 0},
            "payload": payload,
        }

    # --- Research articles / dates / day / lane / pdf / clues / us-market / wechat (20) ---

    def bound_article_archive(snapshot, archive_date, limit, *, publication_id, owner_live):
        native_products = publication_index.native
        today = shanghai_request_date(publication_index.clock()).isoformat()
        requested = request_day(archive_date) if archive_date is not None else None
        available = {}
        for key in snapshot.references:
            day, kind, slot = key.split("/")
            if day <= today and (kind == "preopen" or (kind == "research" and slot in HOURLY_RESEARCH_SLOTS)):
                available.setdefault(day, []).append((kind, slot))
        replay_day = same_source_replay.morning_archive_date(snapshot.publication_id) if same_source_replay else None
        if replay_day and replay_day <= today:
            available.setdefault(replay_day, [])
        owner_view = LiveOwnerView.open(publication_index, same_source_replay, snapshot,
                                        requested or today, publication_id, owner_live)
        if owner_view is not None:
            available.setdefault(today, [])
        for day in [requested] if requested is not None else sorted(available, reverse=True):
            items, bindings, gaps = {}, [], []
            confirmed_morning = False
            bound_hourly = False
            owner_metadata = {}

            def add_corpus(lane, rows, status, source, missing=()):
                nonlocal confirmed_morning
                well_formed = isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
                ready = status in {"READY", "READY_EMPTY", "MORNING_NEWS_READY"}
                bindings.append({"lane": lane, "status": status, **source})
                if not well_formed:
                    gaps.append("BOUND_ARTICLE_SOURCE_ROWS_INVALID")
                    return
                if (status == "READY_EMPTY" and rows) or (status == "PARTIAL_WITH_ROWS" and not rows):
                    gaps.append("BOUND_ARTICLE_STATUS_ROW_MISMATCH")
                    return
                if lane == "morning_news" and ready:
                    confirmed_morning = True
                gaps.extend(str(gap) for gap in missing)
                if not ready and not missing:
                    gaps.append("BOUND_ARTICLE_SOURCE_INCOMPLETE")
                for row in rows:
                    identity = row.get("url") or row.get("source_url") or row.get("article_id")
                    if isinstance(identity, str) and identity:
                        items[identity] = row
                    else:
                        gaps.append("BOUND_ARTICLE_IDENTITY_UNAVAILABLE")

            for kind, slot in sorted(available.get(day, ())):
                try:
                    record = native_products.read_pinned(snapshot, day, kind, slot)
                except PublicationUnavailable as exc:
                    raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
                if record is None:
                    continue
                payload = record["payload"]
                provenance = {key: record[key] for key in (
                    "publication_id", "input_sha256", "execution_mode", "observed_at",
                )}
                if kind == "research":
                    bound_hourly = True
                    status = payload.get("status")
                    if payload.get("source_status") == "PARTIAL_WITH_ROWS" and status in {"READY", "READY_EMPTY"}:
                        status = "PARTIAL_WITH_ROWS" if payload.get("articles") else "PARTIAL"
                    add_corpus("hourly", payload.get("articles"), status, {**provenance, "slot": slot},
                               payload.get("cannot_confirm", []))
                    if market_articles := payload.get("market_articles"):
                        add_corpus("morning_news", market_articles, status, {**provenance, "slot": slot})
                elif "morning_news" in payload:
                    news = payload["morning_news"]
                    if isinstance(news, list):
                        add_corpus("morning_news", news, "READY" if news else "READY_EMPTY", provenance)
            if owner_view is not None and day == today:
                research, news = owner_view.research_inputs(hourly=not bound_hourly, morning=not confirmed_morning)
                if research is not None:
                    payload, binding, _, hourly_gaps = research
                    add_corpus("hourly", payload["articles"], payload["status"],
                               {"source_binding": binding, "execution_mode": "OWNER_LIVE_HOURLY"}, hourly_gaps)
                if news is not None:
                    add_corpus("morning_news", news["articles"], news["status"],
                               {"source_binding": news["source_binding"], "execution_mode": "OWNER_LIVE_MORNING"})
                sources = owner_view.research_sources(research, news)
                if sources:
                    owner_metadata = owner_view.metadata(**sources)
            if not confirmed_morning and day == replay_day:
                if replay := same_source_replay.morning_archive(day, snapshot.publication_id):
                    add_corpus("morning_news", replay["articles"], replay["status"],
                               {"source_binding": replay["source_binding"], "execution_mode": "READ_ONLY_ARCHIVE_REPLAY"})
                else:
                    gaps.append("BOUND_MORNING_NEWS_REPLAY_UNVERIFIED")
            if bindings or gaps:
                ordered = sorted(items.values(), key=lambda row: str(
                    row.get("published_at") or row.get("fetched_at") or ""), reverse=True)
                status = ("PARTIAL_WITH_ROWS" if ordered else "CANNOT_CONFIRM") if gaps else (
                    "READY" if ordered else "READY_EMPTY")
                return {"archive_date": day, "publication_id": snapshot.publication_id,
                        "status": status, "items": ordered[:limit],
                        "count": min(limit, len(ordered)) if ordered or status == "READY_EMPTY" else None,
                        "available_count": len(ordered) if ordered or status == "READY_EMPTY" else None,
                        "source_bindings": bindings, "cannot_confirm": list(dict.fromkeys(gaps)),
                        **owner_metadata, "RESEARCH_ONLY": True, "write_policy": "read_only", **_NO_SIDE_EFFECTS}
        return material_gap(snapshot, "BOUND_RESEARCH_ARTICLE_ARCHIVE_UNAVAILABLE", archive_date=requested)

    @router.get("/research/articles")
    def get_research_articles(archive_date: str | None = Query(default=None), publication_id: str | None = None,
                              owner_live: bool = False):
        if snapshot := snapshot_for_read(publication_id):
            return bound_article_archive(snapshot, archive_date, 100, publication_id=publication_id,
                                         owner_live=owner_live)
        items = store.query_research_materials(source_type="article", trade_date=archive_date, limit=100)
        return {"archive_date": archive_date, "status": "READY" if items else "EMPTY", "items": items}

    @router.get("/research/articles/latest")
    def get_research_articles_latest(publication_id: str | None = None, owner_live: bool = False):
        if snapshot := snapshot_for_read(publication_id):
            return bound_article_archive(snapshot, None, 20, publication_id=publication_id,
                                         owner_live=owner_live)
        items = store.query_research_materials(source_type="article", limit=20)
        return {"status": "READY" if items else "EMPTY", "items": items}

    @router.get("/research/authoritative")
    def get_research_authoritative(archive_date: str | None = Query(default=None), publication_id: str | None = None):
        if snapshot := snapshot_for_read(publication_id):
            return material_gap(snapshot, "BOUND_AUTHORITATIVE_RESEARCH_UNAVAILABLE",
                                archive_date=request_day(archive_date) if archive_date else None)
        items = store.query_research_materials(source_type="authoritative", trade_date=archive_date, limit=100)
        return {"archive_date": archive_date, "status": "READY" if items else "EMPTY", "items": items}

    @router.get("/research/dates")
    def get_research_dates(publication_id: str | None = None, as_of: str | None = None, owner_live: bool = False):
        through = request_day(as_of) if as_of is not None else None
        if native and publication_index.native.manifests.claimed():
            manifests = publication_index.native.manifests
            try:
                snapshot = manifests.resolve(publication_id) if publication_id is not None else manifests.active()
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
            today = shanghai_request_date(publication_index.clock()).isoformat()
            if publication_id is None and through is None:
                through = today
            dates = [day.replace("-", "") for day in available_research_dates(snapshot, through=through)]
            sector_dates = [day.replace("-", "") for day in approved_us_0515_sector_dates()
                            if (through is None or day <= through)
                            and current_legacy_us_sector(snapshot, day, publication_id, owner_live) is not None]
            return {"schema_version": "v3_5.research_lane_dates.v1", "dates": dates, "as_of": through,
                    "latest_date": dates[0] if dates else None, "publication_id": snapshot.publication_id,
                    "market_snapshot_dates": sector_dates,
                    "us_close_availability": {"available": False, "latest_date": None,
                                              "reason": "BOUND_OFFICIAL_SECTOR_MARKET_ARCHIVE_UNAVAILABLE"}}
        if publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        if through is not None:
            raise HTTPException(422, "LEGACY_RESEARCH_DATES_AS_OF_UNSUPPORTED")
        dates = store.list_run_dates()
        us_items = store.query_research_materials(source_type="us_market", limit=10)
        return {
            "schema_version": "v3_5.research_lane_dates.v1",
            "dates": dates,
            "latest_date": dates[0] if dates else None,
            "us_close_availability": {
                "available": len(us_items) > 0,
                "latest_date": us_items[0]["trade_date"] if us_items else None,
            },
            "status": "READY",
        }

    @dashboard.get(f"{dashboard_prefix}/research/day", tags=dashboard_tags)
    def get_instruction_day(archive_date: str | None = Query(default=None), publication_id: str | None = None):
        mode = "EXACT" if archive_date is not None else "LATEST"
        reads = exact_research(archive_date, publication_id)
        if reads:
            compact, metadata = reads.compact, reads.metadata
        else:
            dates = store.list_run_dates() if archive_date is None else ()
            requested = archive_date if archive_date is not None else (dates[0] if dates else None)
            compact = request_day(requested).replace("-", "") if requested is not None else None
            metadata = {}
        # A whole-day product must have its own role under this read's composite manifest.
        record = reads.publication.owned.get("research", {}).get("day") if reads and reads.snapshot else None
        source = {
            "source_publication_id": record["publication_id"] if record else None,
            "source_input_sha256": record["input_sha256"] if record else None,
            "source_execution_mode": record["execution_mode"] if record else None,
            "source_observed_at": record["observed_at"] if record else None,
            "source_executed_at": record.get("executed_at") if record else None,
        }
        # The reader-owned binding selects "day" only after validating the
        # daily DTO. The projected payload may include hourly-source fields.
        projected = reads.publication.research if record else None
        binding = projected[1] if projected else None
        if binding and binding["slot"] == "day" and binding["payload_sha256"] == record["publication_id"]:
            payload = record["payload"]
            origin = payload.get("execution_origin")
            if origin not in ("AUTO_RETRY", "MANUAL_RECOVERY") and not (
                origin == "NATURAL" and record["execution_mode"] == "NATURAL"
            ):
                origin = "CANNOT_CONFIRM"
            return _ResearchJSONResponse({
                **payload, **metadata, **source, "execution_origin": origin, "endpoint_mode": mode,
                "requested_date": compact if mode == "EXACT" else None, "resolved_date": compact,
                "archive_date": compact, "is_full_day": True, "loading_complete": True,
            })
        gap = "BOUND_RESEARCH_DAY_ARCHIVE_INVALID" if record else "BOUND_RESEARCH_DAY_ARCHIVE_UNAVAILABLE"
        slots = list(DAILY_SLOTS)
        return {**metadata, **source, "schema_version": DAILY_SCHEMA, "contract_id": DAILY_SCHEMA,
                "workflow_name": DAILY_WORKFLOW, "pass_signal": DAILY_PASS,
                "date_mode": "EXACT", "timezone": "Asia/Shanghai", "execution_origin": "CANNOT_CONFIRM",
                "status": "NOT_MATERIALIZED", "authoritative": False, "endpoint_mode": mode,
                "archive_date": compact, "requested_date": compact if mode == "EXACT" else None, "resolved_date": None,
                "is_full_day": True, "loading_complete": True, "expected_slots": slots,
                "coverage": {"complete": False, "expected_slots": len(slots), "ready_slots": 0,
                             "missing_slots": slots, "slot_matrix": []},
                "counts": dict.fromkeys(DAILY_COUNTS, 0), "exclusions": dict.fromkeys(DAILY_EXCLUSIONS, 0),
                "excluded_by_date": {}, "evidence_rows": [], "slot_matrix": [], "stock_rollups": [],
                "mention_pairs": [], "high_priority": [],
                "high_priority_status": {"status": "CANNOT_CONFIRM", "rule_id": None,
                                         "registry": "MISSING", "cannot_confirm": gap},
                "jyg_coverage": {"status": "CANNOT_CONFIRM", "articles": None, "expected_articles": None,
                                 "stock_mentions": None, "registry": "MISSING", "gap": gap},
                "lineage": None, "cannot_confirm": [gap], "RESEARCH_ONLY": True, **_NO_SIDE_EFFECTS,
                "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY"}

    @router.get("/research/evidence-search")
    def get_research_evidence_search(
        text: str | None = Query(default=None),
        security: str | None = Query(default=None),
        market: str | None = Query(default=None),
        source: str | None = Query(default=None),
        date_from: str | None = Query(default=None),
        date_to: str | None = Query(default=None),
        mode: str | None = Query(default=None),
        as_of: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        publication_id: str | None = None,
    ):
        # The search reader has no committed observation timestamp index.
        # Publishing a raw SQLite result with the requested cutoff would mislabel it.
        if as_of is not None:
            raise HTTPException(422, "RESEARCH_EVIDENCE_AS_OF_FILTER_UNSUPPORTED")
        if reads := exact_research(date_to or date_from, publication_id):
            return {**reads.metadata, "status": "NOT_MATERIALIZED", "mode": mode, "as_of": None,
                    "items": [], "count": 0, "cannot_confirm": ["BOUND_RESEARCH_EVIDENCE_SEARCH_UNAVAILABLE"]}
        items = store.query_research_materials(source_type=source, symbol=security, market=market, q=text, limit=limit)
        if date_from:
            items = [i for i in items if i["trade_date"] >= date_from]
        if date_to:
            items = [i for i in items if i["trade_date"] <= date_to]
        return {"status": "READY", "mode": mode, "as_of": as_of, "items": items, "count": len(items)}

    @router.get("/research/hourly")
    def get_research_hourly(archive_date: str | None = Query(default=None), slot: str | None = Query(default=None),
                            publication_id: str | None = None):
        if snapshot := snapshot_for_read(publication_id):
            day = request_day(archive_date) if archive_date else None
            if slot is not None and slot not in HOURLY_RESEARCH_SLOTS:
                raise HTTPException(422, "RESEARCH_HOURLY_SLOT_INVALID")
            if publication_id is not None and day is None:
                raise HTTPException(422, "RESEARCH_EXACT_DATE_REQUIRED")
            if day is None:
                today = shanghai_request_date(publication_index.clock()).isoformat()
                dates = available_research_dates(snapshot, through=today, hourly=True)
                day = dates[0] if dates else None
            kind_prefix = f"{day}/research/"
            chosen = slot or max((key.split("/")[2] for key in snapshot.references
                                  if key.startswith(kind_prefix) and key.split("/")[2] in HOURLY_RESEARCH_SLOTS),
                                 default=None)
            try:
                record = (publication_index.native.read_pinned(snapshot, day, "research", chosen)
                          if day and chosen else None)
            except PublicationUnavailable as exc:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
            if not record:
                return material_gap(snapshot, "BOUND_HOURLY_RESEARCH_UNAVAILABLE", archive_date=day, slot=chosen)
            payload = record["payload"]
            items = payload["articles"]
            gaps = payload.get("cannot_confirm", [])
            state = payload.get("status")
            if state in {"READY", "READY_EMPTY"} and (gaps or payload.get("source_status") == "PARTIAL_WITH_ROWS"):
                state = "PARTIAL_WITH_ROWS" if items else "PARTIAL"
            if state == "READY" and not items:
                state = "READY_EMPTY"
            if state not in {"READY", "READY_EMPTY", "PARTIAL", "PARTIAL_WITH_ROWS", "CANNOT_CONFIRM"}:
                state, gaps = "CANNOT_CONFIRM", [*gaps, "BOUND_HOURLY_OWNER_STATUS_UNAVAILABLE"]
            if (state == "READY_EMPTY" and items) or (state == "PARTIAL_WITH_ROWS" and not items):
                state, gaps = "CANNOT_CONFIRM", [*gaps, "BOUND_HOURLY_OWNER_STATUS_ROW_MISMATCH"]
            return {**material_gap(snapshot, "BOUND_HOURLY_RESEARCH_UNAVAILABLE", archive_date=day, slot=chosen),
                    "status": state, "items": items, "count": len(items) if items or state == "READY_EMPTY" else None,
                    "cannot_confirm": gaps, "source_status": payload.get("source_status", payload.get("status")),
                    "source_publication_id": record["publication_id"], "execution_mode": record["execution_mode"]}
        items = store.query_research_materials(source_type="hourly", trade_date=archive_date, limit=100)
        return {"archive_date": archive_date, "slot": slot, "status": "READY" if items else "EMPTY", "items": items}

    @router.get("/research/hourly/latest")
    def get_research_hourly_latest(publication_id: str | None = None):
        if snapshot := snapshot_for_read(publication_id):
            dates = available_research_dates(snapshot, through=None if publication_id is not None else
                                             shanghai_request_date(publication_index.clock()).isoformat(), hourly=True)
            if not dates:
                return material_gap(snapshot, "BOUND_HOURLY_RESEARCH_UNAVAILABLE", archive_date=None, slot=None)
            return get_research_hourly(archive_date=dates[0], slot=None, publication_id=snapshot.publication_id)
        items = store.query_research_materials(source_type="hourly", limit=20)
        return {"status": "READY" if items else "EMPTY", "items": items}

    @dashboard.get(f"{dashboard_prefix}/research/lane", tags=dashboard_tags)
    def get_research_lane(
        research_date: str | None = Query(default=None),
        date: str | None = Query(default=None),
        publication_id: str | None = Query(default=None),
        owner_live: bool = False,
    ):
        endpoint_mode = "EXACT" if (research_date or date) else "LATEST"
        if native and publication_index.native.manifests.claimed():
            if endpoint_mode == "LATEST" and same_source_replay is not None and (publication_id is None or owner_live):
                today = shanghai_request_date(publication_index.clock()).isoformat()
                snapshot = snapshot_for_read(publication_id)
                if owner_view := LiveOwnerView.open(publication_index, same_source_replay, snapshot,
                                                    today, publication_id, owner_live):
                    reads = workflow_reads(publication_index, today, snapshot=snapshot,
                                           kinds=frozenset({"research", "preopen", "stage", "pool", "stocks"}))
                    owner_inputs = owner_view.research_inputs(hourly=reads.publication.research is None,
                                                             morning=reads.publication.morning_news is None)
                    if any(owner_inputs) or reads.publication.research is not None:
                        return native_research_lane(reads, endpoint_mode, owner_view=owner_view,
                                                    owner_inputs=owner_inputs)
            if endpoint_mode == "LATEST" and publication_id is not None:
                snapshot = snapshot_for_read(publication_id)
                dates = available_research_dates(snapshot, through=None)
                if not dates:
                    return {**material_gap(snapshot, "RESEARCH_OWNER_PUBLICATION_UNAVAILABLE"),
                            "schema_version": "v3_5.research_lane.v1", "endpoint_mode": "LATEST",
                            "research_date": "", "selected_date": None, "source_date": None,
                            "recommendation_status": "RESEARCH_ONLY"}
                return native_research_lane(workflow_reads(publication_index, dates[0], snapshot.publication_id),
                                            endpoint_mode)
            reads = exact_research(research_date or date, publication_id,
                                   kinds=frozenset({"research", "preopen", "stage", "pool", "stocks"}))
            owner_view = LiveOwnerView.open(publication_index, same_source_replay, reads.snapshot,
                                            reads.day, publication_id, owner_live)
            return native_research_lane(reads, endpoint_mode, owner_view=owner_view)
        raw_date = research_date or date or (store.list_run_dates()[0] if store.list_run_dates() else shanghai_request_date().strftime("%Y%m%d"))
        if not (research_date or date) and publication_index is not None:
            today = publication_index.clock().date().isoformat()
            if publication_index.owns(today):
                raw_date = today
        if native:
            return workflow_reads(publication_index, raw_date, publication_id).research(endpoint_mode)
        reads = publication_reads(publication_index, raw_date, publication_id)
        if reads:
            return reads.research(endpoint_mode)
        compact_date = normalize_compact_date(raw_date)
        iso_date = normalize_iso_date(raw_date)
        items = store.query_research_materials(trade_date=iso_date, limit=100) or store.query_research_materials(trade_date=compact_date, limit=100)
        status = "READY" if items else "NOT_MATERIALIZED"
        return {
            "schema_version": "v3_5.research_lane.v1",
            "endpoint_mode": endpoint_mode,
            "research_date": compact_date,
            "status": status,
            "lane_status": status,
            "daily_archive_status": status,
            "reason": "" if items else "RESEARCH_LANE_SNAPSHOT_NOT_FOUND",
            "items": items,
            "count": len(items),
            "stock_research_daily": [],
            "stock_research_timeline": [],
            "research_pool_bridge": [],
            "key_investment_messages": [],
            "research_quality_summary": {},
            "morning_news": {},
            "zsxq_hourly": {},
            "external_finance": {},
            "ai_news": {},
            "news_workbench": {},
            "hourly_research": {},
            "cannot_confirm": [],
            "write_policy": "read_only",
            "recommendation_status": "RESEARCH_ONLY",
            "RESEARCH_ONLY": True,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }

    @router.get("/research/machine-cards")
    def get_research_machine_cards(research_date: str | None = Query(default=None), publication_id: str | None = None):
        if native:
            reads = exact_research(research_date, publication_id) or workflow_reads(publication_index, research_date, publication_id)
            return reads.research_items("machine-cards", CARD_LIMIT, mode="EXACT" if research_date else "LATEST")
        compact_date = _projection_date(store, research_date)
        rows, capped = _projection_inputs(store, "machine_card", compact_date, CARD_LIMIT + 1)
        return machine_cards_v1(rows, compact_date, mode="EXACT" if research_date else "LATEST", capped=capped)

    @router.get("/research/pdf-documents/{document_id}")
    def get_research_pdf_document(document_id: str, research_date: str | None = Query(default=None),
                                  publication_id: str | None = None):
        if reads := exact_research(research_date, publication_id):
            return {**reads.metadata, "schema_version": "v4.zsxq_pdf_document_detail.v1", "document_id": document_id,
                    "research_date": research_date if research_date is not None else reads.compact,
                    "status": "NOT_FOUND", "pages": [], "document": None,
                    "cannot_confirm": ["BOUND_RESEARCH_PDF_PAGES_UNAVAILABLE"]}
        rec = store.get_research_material(document_id)
        # Echo exact research_date param when provided (matches research_lane.ts strict equality check)
        echo_date = research_date if research_date is not None else (normalize_compact_date(rec["trade_date"]) if rec else "")
        if rec and research_date is not None:
            requested = _evidence_date(research_date)
            if requested is None or requested != _evidence_date(rec.get("trade_date")):
                rec = None
        pages: list[dict[str, Any]] = []
        if rec and isinstance(rec.get("payload"), dict) and isinstance(rec["payload"].get("pages"), list):
            pages = [p for p in rec["payload"]["pages"] if isinstance(p, dict)]
        return {
            "schema_version": "v4.zsxq_pdf_document_detail.v1",
            "document_id": document_id,
            "research_date": echo_date,
            "status": "READY" if rec else "NOT_FOUND",
            "pages": pages,
            "document": rec,
        }

    @router.get("/research/pdf-relations")
    def get_research_pdf_relations(
        symbols: str | None = Query(default=None),
        identity_date: str | None = Query(default=None),
        hints: str | None = Query(default=None),
        max_dates: int = Query(default=10),
        max_documents: int = Query(default=50),
        cursor: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        day = request_day(identity_date) if identity_date else None
        if not 1 <= max_dates <= 30 or not 1 <= max_documents <= 200:
            raise HTTPException(422, "PDF_RELATIONS_LIMIT_INVALID")
        if cursor is not None:
            raise HTTPException(422, "PDF_RELATIONS_CURSOR_UNAVAILABLE")
        if hints is not None:
            raise HTTPException(422, "PDF_RELATIONS_HINTS_UNAVAILABLE")
        if day is None:
            raise HTTPException(422, "PDF_RELATIONS_EXACT_IDENTITY_DATE_REQUIRED")
        snapshot = snapshot_for_read(publication_id)
        sym_list = [stock_symbol(s.strip()) for s in (symbols or "").split(",") if s.strip()]
        if snapshot:
            return {"publication_id": snapshot.publication_id, "identity_date": day, "status": "CANNOT_CONFIRM",
                    "incomplete": True, "coverage": {"requested_symbols": len(sym_list),
                                                        "matched_documents": None, "max_dates": max_dates},
                    "data": [], "cursor": None, "hints": hints,
                    "cannot_confirm": ["BOUND_PDF_RELATIONS_ARCHIVE_UNAVAILABLE"],
                    "RESEARCH_ONLY": True, **_NO_SIDE_EFFECTS}
        items = store.query_research_materials(source_type="pdf", trade_date=day, limit=None, exact_session=True)
        items = [i for i in items if _evidence_date(i["trade_date"]) == day.replace("-", "")
                 and (not sym_list or i["symbol"] in sym_list)]
        return {
            "incomplete": len(items) > max_documents,
            "coverage": {"requested_symbols": len(sym_list), "matched_documents": len(items), "max_dates": max_dates},
            "data": items[:max_documents],
            "cursor": None,
            "hints": None,
        }

    @router.get("/research/stage-report-evidence")
    def get_research_stage_report_evidence(
        date: str | None = Query(default=None),
        stage: str | None = Query(default=None),
        selection_run: str | None = Query(default=None),
        market: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        if stage is not None or selection_run is not None:
            raise HTTPException(422, "RESEARCH_STAGE_OR_SELECTION_RUN_FILTER_UNSUPPORTED")
        if reads := exact_research(date, publication_id):
            return {**reads.metadata, "date": date, "stage": None, "selection_run": None,
                    "market": market, "status": "NOT_MATERIALIZED", "items": [],
                    "cannot_confirm": ["BOUND_RESEARCH_STAGE_EVIDENCE_UNAVAILABLE"]}
        items = store.query_research_materials(trade_date=date, market=market, limit=100)
        return {"date": date, "stage": stage, "selection_run": selection_run, "market": market, "status": "READY", "items": items}

    @router.get("/research/stock-clues")
    def get_research_stock_clues(research_date: str | None = Query(default=None),
                                 limit: int = Query(default=50, ge=1, le=200), publication_id: str | None = None):
        if native:
            reads = exact_research(research_date, publication_id) or workflow_reads(publication_index, research_date, publication_id)
            return reads.research_items("stock-clues", limit, mode="EXACT" if research_date else "LATEST")
        compact_date = _projection_date(store, research_date)
        rows, capped = _projection_inputs(store, "stock_clue", compact_date, _CLUE_SOURCE_LIMIT)
        confirmed, weak_only = set(), set()
        rejected = 0
        for row in rows:
            observation = _clue_observation(row, compact_date)
            if observation is None:
                rejected += 1
                continue
            code, has_confirmed_payload = observation
            (confirmed if has_confirmed_payload else weak_only).add(code)
        # Owner rows are observations only until the reader can prove the name map,
        # corpus and scan. The frontend contract requires zero actionable rows for
        # a non-ready status, independently of the number of stored observations.
        return unavailable_stock_clues_v1(
            compact_date, mode="EXACT" if research_date else "LATEST", limit=limit,
            observation_count=len(rows), rejected=rejected, confirmed=len(confirmed),
            weak_only=len(weak_only - confirmed), capped=capped,
        )

    @router.get("/research/us-market")
    def get_research_us_market(research_date: str | None = Query(default=None), publication_id: str | None = None,
                               owner_live: bool = False):
        snapshot = snapshot_for_read(publication_id)
        if native:
            day = request_day(research_date) if research_date is not None else None
            compact = day.replace("-", "") if day else None
            response = {"schema_version": _US_CLOSE_SCHEMA, "publication_id": snapshot.publication_id if snapshot else None,
                        "research_date": compact, "target_date": compact, "source_date": None, "source_session": None,
                        "status": "CANNOT_CONFIRM", "rows": [], "items": [], "quotes": [],
                        "coverage": {"benchmarks_available": None, "benchmarks_requested": len(_US_BENCHMARK_SYMBOLS),
                                     "official_sector_archive": "CANNOT_CONFIRM", "issuer_archive": "CANNOT_CONFIRM"},
                        "RESEARCH_ONLY": True, "recommendation_status": "RESEARCH_ONLY", **_NO_SIDE_EFFECTS}
            if sector := current_legacy_us_sector(snapshot, day, publication_id, owner_live):
                response["legacy_sector_snapshot"] = sector
            reason = "BOUND_US_CLOSE_0630_PUBLICATION_UNAVAILABLE"
            if day is None:
                reason = "US_CLOSE_EXACT_RESEARCH_DATE_REQUIRED"
            elif snapshot is not None:
                try:
                    record = publication_index.native.read_pinned(snapshot, day, "preopen", "0630")
                    if record and isinstance(record.get("payload"), dict) and "us_close_benchmarks" in record["payload"]:
                        return {**response, **_native_us_close_projection(record, day)}
                except (PublicationUnavailable, KeyError, TypeError, ValueError, OverflowError):
                    reason = "BOUND_US_CLOSE_0630_EVIDENCE_UNVERIFIED"
            return {**response, "cannot_confirm": [reason, *_US_CLOSE_GAPS]}
        target_date = research_date or (store.list_run_dates()[0] if store.list_run_dates() else shanghai_request_date().isoformat())
        items = store.query_research_materials(source_type="us_market", trade_date=target_date, limit=50)
        return {"research_date": target_date, "status": "READY" if items else "EMPTY", "items": items}

    @router.get("/research/wechat/materials")
    def get_wechat_materials(
        date: str | None = Query(default=None),
        date_basis: str | None = Query(default=None),
        q: str | None = Query(default=None, max_length=500),
        cursor: str | None = Query(default=None, max_length=4000),
        limit: int = Query(default=50),
        publication_id: str | None = None,
    ):
        snapshot = snapshot_for_read(publication_id)
        basis = date_basis or "article"
        compact = request_day(date).replace("-", "") if date is not None else None
        if basis not in {"article", "received"} or not 1 <= limit <= 200:
            raise HTTPException(422, "WECHAT_STAGE_A_QUERY_UNAVAILABLE")
        value = wechat_archive_call(snapshot, "list_materials", date=compact, date_basis=basis,
                                    q=q or "", cursor=cursor, limit=limit)
        if value is not None:
            return wechat_archive_response(snapshot, value, date=date)
        if cursor is not None:
            raise HTTPException(422, "WECHAT_STAGE_A_QUERY_UNAVAILABLE")
        return {"schema_version": "v4.wechat_materials.stage_a.v1", "status": "NOT_INDEXED",
                **({"publication_id": snapshot.publication_id} if snapshot else {}),
                "query": {"date": date, "date_basis": basis, "q": (q or "").strip(), "limit": limit},
                "timezone": "Asia/Shanghai", "items": [], "total": 0, "returned": 0,
                "next_cursor": None, "index_revision": None,
                "cannot_confirm": ["NATIVE_WECHAT_STAGE_A_ARCHIVE_NOT_BOUND"],
                "RESEARCH_ONLY": True, "WATCH_ONLY": True, "NO_BUY_GATE": True, **_NO_SIDE_EFFECTS}

    @router.get("/research/wechat/materials/mentions")
    def get_wechat_materials_mentions(
        date: str | None = Query(default=None),
        date_basis: str | None = Query(default=None),
        market: str | None = Query(default=None),
        q: str | None = Query(default=None, max_length=500),
        cursor: str | None = Query(default=None, max_length=4000),
        limit: int = Query(default=50),
        publication_id: str | None = None,
    ):
        snapshot = snapshot_for_read(publication_id)
        if date_basis not in {None, "article"} or not 1 <= limit <= 200:
            raise HTTPException(422, "WECHAT_MENTIONS_STAGE_A_QUERY_UNAVAILABLE")
        compact = request_day(date).replace("-", "") if date is not None else None
        value = wechat_archive_call(snapshot, "list_mentions", date=compact, market=market, q=q or "", cursor=cursor,
                                    limit=limit)
        if value is not None:
            return wechat_archive_response(snapshot, value, date=date)
        if cursor is not None:
            raise HTTPException(422, "WECHAT_MENTIONS_STAGE_A_QUERY_UNAVAILABLE")
        if native:
            # SQLite material summaries do not bind an original mentions.csv archive.
            return {
                "schema_version": "v4.wechat_mentions.stage_a.v1", "status": "NOT_INDEXED",
                **({"publication_id": snapshot.publication_id} if snapshot else {}),
                "query": {"record_id": None, "date": date, "date_basis": "article",
                          "market": market, "q": (q or "").strip(), "limit": limit},
                "date_basis": "article", "article_date": date, "timezone": "Asia/Shanghai",
                "record_id": None, "record_ids": [], "material": None, "materials": [],
                "items": [], "rows": [], "total": 0, "returned": 0, "next_cursor": None,
                "counts": None, "provenance": [], "summary_status": None,
                "cannot_confirm": ["NATIVE_WECHAT_STAGE_A_ARCHIVE_NOT_BOUND"],
                "RESEARCH_ONLY": True, "WATCH_ONLY": True, "NO_BUY_GATE": True, **_NO_SIDE_EFFECTS,
            }
        items = store.query_research_materials(source_type="wechat", trade_date=date, market=market, q=q, limit=limit)
        return {"date": date, "date_basis": date_basis, "status": "READY", "items": items, "cursor": cursor}

    @router.get("/research/wechat/materials/{record_id}")
    def get_wechat_material_detail(record_id: str, publication_id: str | None = None):
        snapshot = snapshot_for_read(publication_id)
        if (value := wechat_archive_call(snapshot, "detail", record_id)) is not None:
            return wechat_archive_response(snapshot, value)
        wechat_record_missing(snapshot, record_id)

    @router.get("/research/wechat/materials/{record_id}/artifacts/{artifact_id}")
    def get_wechat_material_artifact(record_id: str, artifact_id: str, publication_id: str | None = None):
        snapshot = snapshot_for_read(publication_id)
        if not _WECHAT_ARTIFACT.fullmatch(artifact_id):
            raise HTTPException(422, "WECHAT_ARTIFACT_ID_INVALID")
        if (value := wechat_archive_call(snapshot, "artifact", record_id, artifact_id)) is not None:
            content, name, mime = value
            return Response(content, media_type=mime, headers={
                **_WECHAT_HEADERS, "Content-Disposition": f'attachment; filename="{name}"',
                "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
                "X-V4-Publication-Id": snapshot.publication_id,
            })
        wechat_record_missing(snapshot, record_id, artifact_id)

    @router.get("/research/wechat/materials/{record_id}/mentions")
    def get_wechat_material_record_mentions(
        record_id: str,
        market: str | None = Query(default=None),
        q: str | None = Query(default=None, max_length=500),
        cursor: str | None = Query(default=None, max_length=4000),
        limit: int = Query(default=50),
        publication_id: str | None = None,
    ):
        snapshot = snapshot_for_read(publication_id)
        if not 1 <= limit <= 200:
            raise HTTPException(422, "WECHAT_MENTIONS_STAGE_A_QUERY_UNAVAILABLE")
        value = wechat_archive_call(snapshot, "list_mentions", record_id=record_id,
                                    market=market, q=q or "", cursor=cursor, limit=limit)
        if value is not None:
            return wechat_archive_response(snapshot, value)
        if cursor is not None:
            raise HTTPException(422, "WECHAT_MENTIONS_STAGE_A_QUERY_UNAVAILABLE")
        wechat_record_missing(snapshot, record_id)

    return router
