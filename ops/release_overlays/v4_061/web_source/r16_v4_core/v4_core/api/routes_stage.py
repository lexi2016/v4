"""Pure V4 Stage Selection & Preselection Pools router (Domain 2: 阶段选股域, 11 routes, strict UI validator parity)."""
from __future__ import annotations

import csv
import io
import json
import sys
from threading import Lock
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from v4_core.api.default_ui import IncrementalJSONResponse, JSONBodyLimitExceeded, default_ui_pool_payload
from v4_core.api.workflows import publication_day, stock_symbol, workflow_reads
from v4_core.contracts.http_v1 import InvalidStageEnvelope, stage_timeline_summary_v1
from v4_core.contracts.workflows import SAFE, STAGE_CLOCKS, shanghai_request_date
from v4_core.api.vertical import publication_reads, request_day
from v4_core.publication_index import SLICE_STAGE
from v4_core.read_cache import ReadCache
from v4_core.read_models.live_owner_view import LiveOwnerView
from v4_core.read_models.workflows import registered_optional_pool_display
from v4_core.runner.a_share_intraday_quote_fallback import read_intraday_quote_fallback_receipt
from v4_core.runner.cache_lanes import STAGE7_ID, read_stage7
from v4_core.runner.evidence import EvidenceError
from v4_core.runner.schedule import MAIN_STAGES
from v4_core.storage.db import V4Store, normalize_compact_date, normalize_symbol


STAGE_IDS = tuple(stage.stage_id for stage in MAIN_STAGES.values())
# Keep the established 1000-row caller and default 200-row pages. Larger
# responses must be requested using the same publication_id and next_offset.
_NATIVE_POOL_PAGE_MAX_ROWS = 1000
_NATIVE_POOL_PAGE_MAX_BYTES = 8 * 1024**2


def _stage_definition(stage_id: str) -> dict[str, str]:
    if stage_id == "STAGE_0925":
        return {"stage_id": stage_id, "label": "09:20/09:25竞价参考",
                "window": "09:20-09:25", "start": "09:20:00", "cutoff": "09:25:05"}
    start, end = stage_id.removeprefix("STAGE_").split("_")
    start = f"{start[:2]}:{start[2:]}"
    end = f"{end[:2]}:{end[2:]}"
    window = f"{start}-{end}"
    label = f"{window}港股" if stage_id == "STAGE_1545_1555" else window
    seconds = "05" if end in {"09:35", "09:40", "09:45"} else "00"
    return {"stage_id": stage_id, "label": label, "window": window,
            "start": f"{start}:00", "cutoff": f"{end}:{seconds}"}


def _page_entry(total_rows: int, offset: int, limit: int, returned_rows: int) -> dict[str, Any]:
    has_more = (offset + returned_rows) < total_rows
    return {
        "total_rows": total_rows,
        "offset": offset,
        "limit": limit,
        "returned_rows": returned_rows,
        "has_more": has_more,
        "next_offset": (offset + limit) if has_more else None,
        "complete": not has_more,
    }


_STAGE_READBACK_CLAIMS = frozenset({
    "status", "source_status", "selection_status", "owner_selection_status", "display_status", "display_mode",
    "data_level", "recommendation_status", "selection_manifest_receipt", "selection_manifest_receipt_verified",
    "receipt_verified", "execution_evidence", "execution_verified", "natural_verified", "readback_provenance",
    "research_only", "write_performed", "production_allowed", "buy_gate_updated", "orders_sent",
})


def _stage_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _stage_metadata(item) for key, item in value.items() if key.casefold() not in _STAGE_READBACK_CLAIMS}
    if isinstance(value, list):
        return [_stage_metadata(item) for item in value]
    return value


def _stage_lane(row: dict[str, Any]) -> str:
    return "HK" if row.get("market") in {"HK", "HK_CONNECT"} else "A"


def _stage_readback_status(row: dict[str, Any]) -> tuple[str, str]:
    payload = row.get("payload")
    source_status = payload.get("source_status", "") if isinstance(payload, dict) else ""
    stored_status = str(row["status"]).strip().upper()
    source_partial = "PARTIAL" in str(source_status).upper()
    if "PARTIAL" in stored_status or source_partial:
        status = "PARTIAL"
    elif stored_status in {"CANNOT_CONFIRM", "UNKNOWN", "WATCH_ONLY"}:
        status = stored_status
    else:
        status = "OBSERVATION_UNVERIFIED"
    return status, "PARTIAL" if source_partial else "CANNOT_CONFIRM"


def _stage_aggregate_status(row_count: int, has_partial: bool) -> str:
    if has_partial:
        return "PARTIAL"
    return "OBSERVATION_UNVERIFIED" if row_count else "CANNOT_CONFIRM"


def _enrich_stage_row(store: V4Store, trade_date: str, stage_id: str, row: dict[str, Any]) -> dict[str, Any]:
    raw_sym = str(row["symbol"])
    canon = normalize_symbol(raw_sym) or raw_sym
    resolved_name = (
        row.get("display_name")
        or store.resolve_security_name(trade_date, canon)
        or store.resolve_security_name(trade_date, raw_sym)
    )
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    readback_status, source_status = _stage_readback_status(row)
    out = {
        **_stage_metadata(payload),
        "trade_date": trade_date,
        "stage": row["stage"],
        "stage_id": stage_id,
        "market": _stage_lane(row),
        "symbol": raw_sym,
        "canonical_symbol": canon,
        "name": resolved_name,
        "display_name": resolved_name,
        "rank": row["rank"],
        "signal_date": row["signal_date"] or trade_date,
        "status": readback_status,
        "selection_status": readback_status,
        "source_status": source_status,
        "owner_selection_status": "WATCH_ONLY" if payload.get("owner_selection_status") == "WATCH_ONLY" else "CANNOT_CONFIRM",
        "display_mode": "OBSERVATION_UNVERIFIED",
        "display_status": readback_status,
        "execution_ref": row["execution_ref"],
        "data_level": "OBSERVATION_UNVERIFIED",
        "selection_manifest_receipt_verified": False,
        "execution_verified": False,
        "natural_verified": False,
        "recommendation_status": "WATCH_ONLY",
        "execution_evidence": {
            "status": "CANNOT_CONFIRM",
            "execution_verified": False,
            "natural_verified": False,
        },
        "RESEARCH_ONLY": True,
        "write_performed": False,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
        "readback_provenance": {
            "store": "SQLITE_STAGE_SELECTIONS",
            "stored_trade_date": row["trade_date"],
            "stored_stage": row["stage"],
            "stored_status": row["status"],
            "stored_execution_ref": row["execution_ref"],
            "receipt_verified": False,
        },
    }
    if resolved_name and not out.get("stock_name"):
        out["stock_name"] = resolved_name
    return out


def _build_stage_payload(
    store: V4Store,
    trade_date: str,
    stage: str | None,
    market: str | None,
    limit: int | None,
) -> dict[str, Any]:
    stage_id = stage or "STAGE_0930_0935"
    req_market = market.upper() if market else None
    db_market = "HK" if req_market in {"HK", "HK_CONNECT"} else ("A" if req_market in {"A", "A_SHARE"} else None)
    rows = store.get_stage_selections(trade_date, stage=stage_id, market=db_market)
    totals = {"A": 0, "HK": 0}
    partial_lanes = set()
    for row in rows:
        lane = _stage_lane(row)
        totals[lane] += 1
        status, _ = _stage_readback_status(row)
        if status == "PARTIAL":
            partial_lanes.add(lane)
    displayed = rows[:limit] if limit is not None and limit > 0 else rows
    enriched = [_enrich_stage_row(store, trade_date, stage_id, row) for row in displayed]

    a_rows = [r for r in enriched if r["market"] == "A"]
    hk_rows = [r for r in enriched if r["market"] == "HK"]
    exec_refs = sorted({r["execution_ref"] for r in enriched if r.get("execution_ref")})
    markets = {}
    selection_markets = {}
    for lane, alias, lane_rows in (("A", "A_SHARE", a_rows), ("HK", "HK_CONNECT", hk_rows)):
        has_partial = lane in partial_lanes
        lane_total = totals[lane]
        mode = "OBSERVATION_UNVERIFIED" if lane_total else "CANNOT_CONFIRM"
        state = _stage_aggregate_status(lane_total, has_partial)
        summary = {
            "market": alias,
            "status": state,
            "selection_status": state,
            "source_status": "PARTIAL" if has_partial else "CANNOT_CONFIRM",
            "display_mode": mode,
            "data_level": mode,
            "candidate_count": lane_total,
            "source_rows": None,
            "requested_rows": None,
            "selected_rows": lane_total or None,
            "observation_count": lane_total,
            "rows": lane_rows,
            "selection_manifest_receipt_verified": False,
            "execution_verified": False,
            "natural_verified": False,
        }
        markets[lane] = summary
        selection_markets[alias] = {
            **summary,
            "trade_date": trade_date,
            "stage_id": stage_id,
            "coverage_ratio": None,
            "source_evidence": sorted({row["execution_ref"] for row in lane_rows if row["execution_ref"]}),
            "cannot_confirm": ["OWNER_SELECTION_MANIFEST_RECEIPT_UNVERIFIED"],
        }
    overall_status = _stage_aggregate_status(len(rows), bool(partial_lanes))
    return {
        "schema_version": "v4.stage_workbench.v1",
        "trade_date": trade_date,
        "date": trade_date,
        "target_date": trade_date,
        "stage_id": stage_id,
        "status": overall_status,
        "execution_verified": False,
        "natural_verified": False,
        "stage": {
            "stage_id": stage_id,
            "status": overall_status,
            "display_status": overall_status,
        },
        "market": req_market or "ALL",
        "markets": markets,
        "market_summaries": markets,
        "selection_markets": selection_markets,
        "selected_a_rows": totals["A"],
        "selected_hk_rows": totals["HK"],
        "selected_total_rows": len(rows),
        "count": len(enriched),
        "unified_rows": enriched,
        "rows": enriched,
        "items": enriched,
        "execution_evidence": {
            "status": "CANNOT_CONFIRM",
            "trade_date": trade_date,
            "stage_id": stage_id,
            "execution_verified": False,
            "natural_verified": False,
            "write_performed": False,
            "cannot_confirm": ["OWNER_EXECUTION_RECEIPT_UNVERIFIED"],
            "execution_refs": exec_refs,
            "stage7_role": "A_SHARE_1MIN_STAGE_1445_1500",
        },
        "cannot_confirm": ["OWNER_SELECTION_MANIFEST_RECEIPT_UNVERIFIED"],
        "RESEARCH_ONLY": True,
        "write_performed": False,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }


_STAGE_READ_KINDS = frozenset({"stage", "observation", "pool", "stocks", "research", "preopen"})
_STAGE_BINDINGS_ONLY = frozenset({("research", "day")})

def build_stage_router(store: V4Store, publication_index=None, *, native=False, default_ui_compat=False,
                       same_source_replay=None, pool_pages_cache: ReadCache | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/v4", tags=["stage-selection"])

    @router.get("/meta/stages")
    def get_meta_stages():
        return {"stages": list(STAGE_IDS), "definitions": [_stage_definition(stage_id) for stage_id in STAGE_IDS],
                "count": len(STAGE_IDS), "status": "READY"}

    pool_pages = pool_pages_cache or ReadCache(
        budget_bytes=24 * 1024**2, entry_bytes=3 * 1024**2, max_entries=8,
    )
    pool_pages_lock = Lock()

    def compat_pool_payload(result):
        if result is None:
            return None
        payload = default_ui_pool_payload(result)
        if result.get("publication_id") and result.get("input_fingerprint"):
            payload["export_markets"] = [market for market in ("A", "HK") if result["market_totals"][market]]
        return payload

    def compat_pool_response(reads, limit, offset, page, owner_display):
        snapshot = reads.snapshot
        if snapshot is None:
            return compat_pool_payload(reads.pools(limit=limit, offset=offset, page=page, owner_display=owner_display))
        names = tuple((day, bound["publication_id"] if bound else None) for day, bound in reads.pool_names.items())
        key = (snapshot.publication_id, reads.day, names, limit, offset, page,
               owner_display['sha256'] if owner_display else None)
        with pool_pages_lock:
            body = pool_pages.get(key)
            if body is None:
                result = reads.pools(limit=limit, offset=offset, page=page, owner_display=owner_display)
                try:
                    body = IncrementalJSONResponse(
                        compat_pool_payload(result), maximum_body_bytes=_NATIVE_POOL_PAGE_MAX_BYTES,
                    ).body
                except JSONBodyLimitExceeded as error:
                    raise HTTPException(413, "NATIVE_POOL_PAGE_TOO_LARGE_USE_SMALLER_LIMIT") from error
                pool_pages.put(key, body)
        return Response(body, media_type="application/json")

    @router.get("/preselection-pools")
    def get_preselection_pools(
        request: Request,
        date: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1),
        offset: int = Query(default=0, ge=0),
        page: int = Query(default=1, ge=1),
        publication_id: str | None = Query(default=None),
    ):
        if native and limit > _NATIVE_POOL_PAGE_MAX_ROWS:
            raise HTTPException(422, "NATIVE_POOL_PAGE_LIMIT_EXCEEDED_MAX_1000")
        composite = native and publication_index.native.manifests.claimed()
        snapshot = None
        if composite:
            req_date, snapshot = publication_day(publication_index, date, publication_id)
        elif date:
            req_date = date
        else:
            dates = store.list_run_dates()
            req_date = normalize_compact_date(dates[0]) if dates else shanghai_request_date().strftime("%Y%m%d")

        if native:
            reads = workflow_reads(publication_index, req_date, publication_id, snapshot=snapshot,
                                   kinds=frozenset({"pool"}) if composite else None, include_bindings=not composite)
            owner_display = registered_optional_pool_display(request.app.state, reads, same_source_replay)
            result = (compat_pool_response(reads, limit, offset, page, owner_display) if default_ui_compat
                      else reads.pools(limit=limit, offset=offset, page=page))
            if result is not None:
                return result
        if publication_id is not None or composite:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        raw_rows = store.get_preselection_pools(req_date)
        grouped: dict[str, list[dict[str, Any]]] = {}
        unified: list[dict[str, Any]] = []
        for r in raw_rows:
            canon = normalize_symbol(r["symbol"]) or r["symbol"]
            resolved_name = r.get("display_name") or store.resolve_security_name(req_date, canon)
            mkt = "HK" if str(r["market"]).upper() in {"HK", "HK_CONNECT"} else "A"
            if not canon or mkt != ("HK" if canon.endswith(".HK") else "A"):
                continue
            entry = {
                **(r.get("payload") if isinstance(r.get("payload"), dict) else {}),
                "pool_name": r["pool_name"],
                "market": mkt,
                "symbol": r["symbol"],
                "canonical_symbol": canon,
                "name": resolved_name,
                "display_name": resolved_name,
                "status": r["status"],
            }
            grouped.setdefault(r["pool_name"], []).append(entry)
            unified.append(entry)

        # Account for the entire exact-session source before any display page.
        wechat_items = store.query_research_materials(
            source_type="wechat", trade_date=request_day(req_date), limit=None, exact_session=True,
        ) if "wechat_materials" not in grouped else ()
        wechat_rows = []
        seen = set()
        exact_day = request_day(req_date)
        for material in wechat_items:
            try:
                future_material = any(request_day(material[key]) > exact_day
                                      for key in ("trade_date", "publish_date", "collected_date"))
            except (HTTPException, KeyError):
                continue
            if future_material:
                continue
            raw = material.get("symbol")
            if not raw:
                continue
            try:
                canon = stock_symbol(raw)
            except HTTPException:
                continue
            market = "HK" if canon.endswith(".HK") else "A"
            source_market = str(material.get("market") or "").upper()
            if source_market not in ({"HK", "HK_CONNECT"} if market == "HK" else {"A", "A_SHARE", "BJ"}):
                continue
            if (market, canon) in seen or not material.get("record_id"):
                continue
            seen.add((market, canon))
            name = store.resolve_security_name(req_date, canon) or canon
            wechat_rows.append({
                "pool_name": "wechat_materials" if market == "A" else "wechat_materials_hk",
                "market": market, "symbol": canon, "canonical_symbol": canon,
                "name": name, "display_name": name, "title": material["title"], "status": "READY",
                "record_id": material["record_id"], "source_date": material["trade_date"],
            })
        for row in wechat_rows:
            grouped.setdefault(row["pool_name"], []).append(row)
            unified.append(row)
        # The aggregate is by market/security, while each source group remains intact.
        unique = {}
        for row in unified:
            unique.setdefault((row["market"], row["canonical_symbol"]), row)
        unified = list(unique.values())

        eff_offset = offset if offset > 0 else max(0, (page - 1) * limit)
        sliced_unified = unified[eff_offset : eff_offset + limit]
        a_rows = [r for r in unified if r["market"] == "A"]
        hk_rows = [r for r in unified if r["market"] == "HK"]
        sliced_a = a_rows[eff_offset : eff_offset + limit]

        pools_list: list[dict[str, Any]] = []
        pool_pages: dict[str, dict[str, Any]] = {}
        for pool_id, items in sorted(grouped.items()):
            p_slice = items[eff_offset : eff_offset + limit]
            p_mkt = items[0]["market"] if items else "A"
            p_page = _page_entry(len(items), eff_offset, limit, len(p_slice))
            pool_pages[pool_id] = p_page
            pools_list.append(
                {
                    "pool_id": pool_id,
                    "market": p_mkt,
                    "status": "READY" if items else "READY_EMPTY",
                    "pool_size": len(items),
                    "returned_rows": len(p_slice),
                    "page_offset": eff_offset,
                    "page_limit": limit,
                    "complete": p_page["complete"],
                    "has_more": p_page["has_more"],
                    "rows": p_slice,
                }
            )

        data_status = "READY" if unified else "CANNOT_CONFIRM" if native else "MATERIALIZED_EMPTY"
        root_page = _page_entry(len(unified), eff_offset, limit, len(sliced_unified))
        pagination = {
            **root_page,
            "arrays": {
                "unified_rows": root_page,
                "a_all_pool_rows": _page_entry(len(a_rows), eff_offset, limit, len(sliced_a)),
                "a_source_only_rows": _page_entry(len(a_rows), eff_offset, limit, len(sliced_a)),
            },
            "pools": pool_pages,
        }
        return {
            "trade_date": req_date,
            "requested_date": req_date,
            "selected_date": req_date,
            "date": req_date,
            "data_status": data_status,
            "status": data_status,
            "pool_count": len(pools_list),
            "pools": pools_list,
            "row_count": len(unified),
            "rows": sliced_unified,
            "unified_row_count": len(unified),
            "unified_rows": sliced_unified,
            "a_all_pool_row_count": len(a_rows),
            "a_all_pool_rows": sliced_a,
            "a_source_only_row_count": len(a_rows),
            "a_source_only_rows": sliced_a,
            "market_totals": {"A": len(a_rows), "HK": len(hk_rows)},
            "pagination": pagination,
            "page": {"page": page, "limit": limit, "offset": eff_offset, "total": len(unified)},
            "wechat_upstream_mode": "PURE_V4_RESEARCH_MATERIALS",
            "write_policy": "read_only",
            "RESEARCH_ONLY": True,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
            "write_performed": False,
        }

    if native:
        @router.get("/preselection-pools/export")
        def export_preselection_pool(
            request: Request,
            date: str,
            market: Literal["A", "HK"],
            publication_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")],
            input_fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")],
            include_coverage: bool = False,
        ):
            reads = workflow_reads(publication_index, date, publication_id)
            owner_display = registered_optional_pool_display(request.app.state, reads, same_source_replay)
            payload = reads.pools(limit=sys.maxsize, offset=0, page=1, owner_display=owner_display)
            if not payload or payload.get("input_fingerprint") != input_fingerprint:
                raise HTTPException(404, "D1_EXPORT_EXACT_SCOPE_UNAVAILABLE")
            rows = {}
            for row in payload["unified_rows"]:
                if row["market"] == market:
                    rows.setdefault(row["canonical_symbol"], row)
            if not rows or len(rows) != payload["market_totals"][market]:
                raise HTTPException(404, "D1_EXPORT_EXACT_MARKET_UNAVAILABLE")

            output = io.StringIO(newline="")
            writer = csv.writer(output)
            columns = ("market", "symbol", "display_name", "signal_date", "target_date", "source_pools",
                       "source_pool_launches", "input_fingerprint", "composite_publication_id", "data_status")
            coverage = ()
            if include_coverage:
                columns += ("unavailable_pools",)
                coverage = (json.dumps(payload.get("unavailable_pools", {}), ensure_ascii=False, sort_keys=True),)
            writer.writerow(columns)
            for symbol, row in rows.items():
                name = str(row.get("display_name") or "")
                # A name is data in both the browser and spreadsheet export.
                if name.lstrip().startswith(("=", "+", "-", "@")) or name.startswith(("\t", "\r", "\n")):
                    name = "'" + name
                writer.writerow((
                    market, symbol, name, row.get("signal_date"), payload["trade_date"],
                    json.dumps(row["source_pools"], ensure_ascii=False),
                    json.dumps(row["source_pool_launches"], ensure_ascii=False, sort_keys=True),
                    input_fingerprint, publication_id, payload["data_status"], *coverage,
                ))
            return Response(
                output.getvalue(), media_type="text/csv",
                headers={"Content-Disposition": f'attachment; filename="d1-{payload["trade_date"]}-{market}.csv"',
                         "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

    @router.get("/workbench/stage")
    def get_workbench_stage(
        date: str | None = Query(default=None),
        stage: str | None = Query(default=None),
        limit: int = Query(default=50),
        market: str | None = Query(default=None),
        backfill_run_id: str | None = Query(default=None),
        source_date: str | None = Query(default=None),
        publication_id: str | None = Query(default=None),
        owner_live: bool = False,
    ):
        composite = native and publication_index.native.manifests.claimed()
        snapshot = None
        if composite:
            target_date, snapshot = publication_day(publication_index, date, publication_id)
        elif date is not None:
            target_date = date
        else:
            dates = store.list_run_dates()
            target_date = normalize_compact_date(dates[0]) if dates else shanghai_request_date().strftime("%Y%m%d")
        same_scope = source_date is None or request_day(source_date) == request_day(target_date)
        if composite or (native and not backfill_run_id and same_scope):
            if not same_scope:
                raise HTTPException(404, "PUBLICATION_STAGE_SCOPE_MISMATCH")
            if stage is not None and stage not in STAGE_CLOCKS:
                raise HTTPException(422, "UNKNOWN_STAGE")
            reads = workflow_reads(publication_index, target_date, publication_id, snapshot=snapshot,
                                   kinds=_STAGE_READ_KINDS if composite else None,
                                   binding_slots=_STAGE_BINDINGS_ONLY if composite else frozenset(),
                                   project_research_news=composite and same_source_replay is not None)
            if backfill_run_id is not None:
                record = reads.publication.owned.get("stage", {}).get(stage)
                if (not record or record["execution_mode"] != "BACKFILL"
                        or backfill_run_id not in {record["run_id"], record["publication_id"]}):
                    raise HTTPException(404, "PUBLICATION_STAGE_BACKFILL_UNAVAILABLE")
            market = market.upper() if market else None
            result = reads.stage(stage, market, limit,
                                 same_source_replay=same_source_replay if backfill_run_id is None else None)
            if backfill_run_id is not None:
                result["backfill_run_id"] = backfill_run_id
            elif owner_view := LiveOwnerView.open(publication_index, same_source_replay, reads.snapshot,
                                                  reads.day, publication_id, owner_live):
                result = owner_view.stage(reads, result, market, limit)
            return result
        if stage == SLICE_STAGE and not backfill_run_id and (
            source_date is None or request_day(source_date) == request_day(target_date)
        ):
            reads = publication_reads(publication_index, target_date, publication_id)
            if reads:
                return reads.stage(market.upper() if market else None, limit)
        elif publication_id:
            raise HTTPException(404, "PUBLICATION_STAGE_SCOPE_MISMATCH")
        payload = _build_stage_payload(store, target_date, stage, market, limit)
        payload["backfill_run_id"] = backfill_run_id
        if stage == STAGE7_ID and (market is None or market.upper() in {"A", "A_SHARE"}):
            try:
                binding, rows = read_stage7(store.db_path.parent, source_date or target_date,
                                            target_date if source_date else None)
                shown = rows[:limit] if limit > 0 else rows
                payload["source_pool"] = {**binding, "rows": shown, "returned_rows": len(shown)}
            except EvidenceError as exc:
                payload["source_pool"] = {"status": "CANNOT_CONFIRM", "reason": str(exc), "rows": []}
        return payload

    @router.get("/workbench/stage/stock/{symbol}")
    def get_stage_stock(symbol: str, date: str, publication_id: str | None = None, stage: str | None = None):
        if native:
            return workflow_reads(publication_index, date, publication_id).stock(stock_symbol(symbol), stage)
        reads = publication_reads(publication_index, date, publication_id)
        result = reads.stock(normalize_symbol(symbol)) if reads else None
        if result is None:
            raise HTTPException(404, "PUBLICATION_STAGE_STOCK_NOT_FOUND")
        return result

    @router.get("/workbench/stage-batch")
    def get_workbench_stage_batch(
        date: str | None = Query(default=None),
        stages: str | None = Query(default=None),
        publication_id: str | None = None,
        owner_live: bool = False,
    ):
        composite = native and publication_index.native.manifests.claimed()
        target_date = date
        if target_date is None and publication_id is not None:
            raise HTTPException(422, "STAGE_BATCH_EXACT_DATE_REQUIRED")
        snapshot = None
        if composite:
            target_date, snapshot = publication_day(publication_index, target_date, publication_id)
        if target_date is None and not composite:
            stored_dates = store.list_run_dates()
            target_date = stored_dates[0] if stored_dates else None
        target_date = request_day(target_date or shanghai_request_date().isoformat()).replace("-", "")
        stage_list = [s.strip() for s in (stages or "").split(",") if s.strip()] or list(STAGE_IDS)
        if any(stage_id not in STAGE_IDS and stage_id not in STAGE_CLOCKS for stage_id in stage_list):
            raise HTTPException(422, "UNKNOWN_STAGE")
        workflow = workflow_reads(publication_index, target_date, publication_id, snapshot=snapshot,
                                  kinds=_STAGE_READ_KINDS if composite else None,
                                  binding_slots=_STAGE_BINDINGS_ONLY if composite else frozenset(),
                                  project_research_news=composite and same_source_replay is not None) if native else None
        reads = publication_reads(publication_index, target_date, publication_id) if not native and (
            publication_id is not None or SLICE_STAGE in stage_list) else None
        if reads and publication_id is not None and any(stage != SLICE_STAGE for stage in stage_list):
            raise HTTPException(412, "STAGE_BATCH_PIN_DOES_NOT_COVER_REQUESTED_STAGES")
        replay_bound = bool(workflow and workflow.snapshot and same_source_replay is not None)
        owner_view = LiveOwnerView.open(publication_index, same_source_replay, workflow.snapshot,
                                        workflow.day, publication_id, owner_live) if replay_bound else None
        results, summaries, projected, owner_generations = [], {}, {}, {}
        for stage_id in stage_list:
            if replay_bound and stage_id in projected:
                results.append(projected[stage_id])
                continue
            bound = bool((workflow and stage_id in STAGE_CLOCKS) or (reads and stage_id == SLICE_STAGE))
            try:
                if workflow and stage_id in STAGE_CLOCKS:
                    payload = workflow.stage(stage_id, same_source_replay=same_source_replay)
                    if owner_view is not None:
                        payload = owner_view.stage(workflow, payload, None, 50)
                elif reads and stage_id == SLICE_STAGE:
                    payload = reads.stage(None, 50)
                else:
                    payload = _build_stage_payload(store, target_date, stage_id, None, 50)
                summary = stage_timeline_summary_v1(payload)
            except (EvidenceError, InvalidStageEnvelope, KeyError):
                # Refuse the bad slot without replacing its authority with another reader.
                payload = {
                    "schema_version": "v4.stage_workbench.v1", "date": target_date,
                    "trade_date": target_date, "stage_id": stage_id, "target_date": target_date,
                    "stage": {**_stage_definition(stage_id), "status": "CANNOT_CONFIRM",
                              "display_status": "CANNOT_CONFIRM"},
                    "status": "CANNOT_CONFIRM", "selected_a_rows": 0, "selected_hk_rows": None,
                    "markets": {}, "unified_rows": [], "rows": [], "items": [], "count": 0,
                    "RESEARCH_ONLY": True, "write_performed": False, "production_allowed": False,
                    "buy_gate_updated": False, "orders_sent": False, "execution_verified": False,
                    "natural_verified": False,
                    "execution_evidence": {"status": "CANNOT_CONFIRM", "trade_date": target_date,
                                           "stage_id": stage_id, "execution_verified": False,
                                           "natural_verified": False, "write_performed": False,
                                           "cannot_confirm": ["STAGE_EVIDENCE_UNAVAILABLE"]},
                }
                summary = stage_timeline_summary_v1(payload)
            if not bound:
                # The legacy timeline never projected display-only execution metadata.
                summary.pop("execution_evidence", None)
            if generation := payload.get("owner_live_generation"):
                summary["owner_live_generation"] = generation
                owner_generations[stage_id] = generation
            summaries[stage_id] = summary
            item = {"date": target_date, "trade_date": target_date, "stage": stage_id, "payload": payload}
            if replay_bound and stage_id in STAGE_CLOCKS:
                projected[stage_id] = item
            results.append(item)
        states = {summary["status"] for summary in summaries.values()}
        status = "CANNOT_CONFIRM"
        if "PARTIAL" in states or "PARTIAL_WITH_ROWS" in states:
            status = "PARTIAL"
        elif "OBSERVATION_UNVERIFIED" in states:
            status = "OBSERVATION_UNVERIFIED"
        elif states & {"READY", "READY_EMPTY"}:
            status = "PARTIAL" if "CANNOT_CONFIRM" in states else "READY" if "READY" in states else "READY_EMPTY"
        result = {
            "schema_version": "v4.stage_timeline_batch.v1",
            "date": target_date,
            "trade_date": target_date,
            "stage_ids": stage_list,
            **({"publication_id": workflow.metadata["publication_id"]} if workflow and workflow.snapshot else {}),
            "stages": summaries,
            **(owner_view.metadata(stage_generations=owner_generations) if owner_generations else {}),
            "items": results,
            "status": status,
            "execution_verified": False,
            "natural_verified": False,
            "RESEARCH_ONLY": True,
            "write_performed": False,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }

        if replay_bound:
            # The replay projections usually contain only JSON values. FastAPI
            # otherwise traverses every market and row alias separately.
            try:
                response = JSONResponse(result)
            except TypeError:
                return result
            # Match FastAPI's default exclusion of SQLAlchemy private fields.
            if b'"_sa' not in response.body:
                return response
        return result

    @router.post("/workbench/stage/ensure")
    def post_workbench_stage_ensure(
        date: str | None = Query(default=None),
        stage: str | None = Query(default=None),
        force: bool = Query(default=False),
        publication_id: str | None = None,
    ):
        if publication_id is not None and date is None:
            raise HTTPException(422, "STAGE_ENSURE_EXACT_DATE_REQUIRED")
        target_date = date or shanghai_request_date().strftime("%Y%m%d")
        target_stage = stage or "STAGE_0930_0935"
        stage_id = target_stage
        if ":" in stage_id:
            stage_id = "STAGE_" + stage_id.replace(":", "").replace("-", "_")
        if stage_id not in STAGE_IDS and stage_id not in STAGE_CLOCKS:
            raise HTTPException(422, "UNKNOWN_STAGE")
        result = None
        if native and publication_index.native.manifests.claimed():
            result = workflow_reads(publication_index, target_date, publication_id).stage(stage_id, limit=0)
        elif publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        if result is None:
            existing = store.get_stage_selections(target_date, stage=stage_id)
            refs = {row["execution_ref"] for row in existing if row.get("execution_ref")}
            materialized, count = bool(refs), len(existing)
        else:
            refs = set()
            materialized, count = result["source_verified"], result["count"]
        return {
            "ok": True,
            "ensure_status": "MATERIALIZED" if materialized else "CANNOT_CONFIRM",
            "trade_date": target_date,
            "date": target_date,
            "stage": target_stage,
            "stage_id": stage_id,
            "force": force,
            "count": count,
            "execution_ref": next(iter(refs)) if len(refs) == 1 else None,
            **({"publication_id": result["publication_id"]} if result is not None else {}),
            "message": f"Stage {target_stage} readback for {target_date}",
            "write_performed": False,
        }

    def stage_alias(date, stage, market, limit, publication_id):
        if not native:
            if publication_id is not None:
                raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
            target_date = date or (normalize_compact_date(store.list_run_dates()[0]) if store.list_run_dates()
                                   else shanghai_request_date().strftime("%Y%m%d"))
            return _build_stage_payload(store, target_date, stage, market, limit)
        target_date = date or shanghai_request_date().isoformat()
        if stage and ":" in stage:
            stage = "STAGE_" + stage.replace(":", "").replace("-", "_")
        if not 1 <= limit <= 200 or (market and market.upper() not in {"A", "HK", "A_SHARE", "HK_CONNECT"}):
            raise HTTPException(422, "STAGE_ALIAS_QUERY_INVALID")
        return get_workbench_stage(date=target_date, stage=stage, market=market, limit=limit,
                                   backfill_run_id=None, source_date=None, publication_id=publication_id)

    @router.get("/manager/stage-selection")
    def get_manager_stage_selection(
        date: str | None = Query(default=None), stage: str | None = Query(default=None),
        market: str | None = Query(default=None), limit: int = Query(default=50),
        publication_id: str | None = None,
    ):
        result = stage_alias(date, stage, market, limit, publication_id)
        if native and market and market.upper() == "HK_CONNECT":
            def alias_rows(rows):
                return [{**row, "market": "HK_CONNECT"} for row in rows]

            rows = alias_rows(result["rows"])
            markets = dict(result["markets"])
            hk = markets.get("HK")
            if hk is not None:
                hk_rows = alias_rows(hk["rows"])
                markets["HK"] = {**hk, "market": "HK_CONNECT", "rows": hk_rows,
                                 "returned_rows": len(hk_rows)}
            return {**result, "rows": rows, "unified_rows": rows, "items": rows, "markets": markets,
                    "market": "HK_CONNECT", "pagination": {"total": result["selected_total_rows"],
                                                            "returned": len(rows), "limit": limit}}
        return result

    @router.get("/stage-center/selection")
    def get_stage_center_selection(
        date: str | None = Query(default=None), stage: str | None = Query(default=None),
        limit: int = Query(default=50), publication_id: str | None = None,
    ):
        return stage_alias(date, stage, None, limit, publication_id)

    @router.post("/stage-center/selection/ensure")
    def post_stage_center_selection_ensure(
        date: str | None = Query(default=None),
        stage: str | None = Query(default=None),
        force: bool = Query(default=False),
        publication_id: str | None = None,
    ):
        return post_workbench_stage_ensure(date=date, stage=stage, force=force, publication_id=publication_id)

    @router.get("/research/opening-observation")
    def get_opening_observation(
        date: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        candidate_source_date: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        composite = native and publication_index.native.manifests.claimed()
        if publication_id is not None and not composite:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        if composite:
            requested = date or shanghai_request_date().isoformat()
            reads = workflow_reads(publication_index, requested, publication_id)
            result = reads.stage("STAGE_0930_0935", limit=0)
            target = stock_symbol(symbol) if symbol else None
            rows = [row for row in result["rows"] if target is None or row["symbol"] == target]
            gaps = []
            if candidate_source_date is not None:
                request_day(candidate_source_date)
                rows = []
                gaps.append("BOUND_OPENING_CANDIDATE_SOURCE_DATE_UNAVAILABLE")
            return {**reads.metadata, "date": reads.compact, "candidate_source_date": candidate_source_date,
                    "symbol": target, "status": result["status"] if rows else "CANNOT_CONFIRM",
                    "natural_verified": False, "rows": rows, "cannot_confirm": gaps}
        target_date = date or (normalize_compact_date(store.list_run_dates()[0]) if store.list_run_dates() else shanghai_request_date().strftime("%Y%m%d"))
        rows = store.get_stage_selections(target_date, stage="STAGE_0930_0935")
        if symbol:
            canon = normalize_symbol(symbol)
            rows = [r for r in rows if normalize_symbol(r["symbol"]) == canon]
        enriched = [_enrich_stage_row(store, target_date, "STAGE_0930_0935", r) for r in rows]
        return {
            "trade_date": target_date,
            "date": target_date,
            "candidate_source_date": candidate_source_date,
            "symbol": normalize_symbol(symbol) if symbol else None,
            "status": _stage_aggregate_status(len(enriched), any(row["status"] == "PARTIAL" for row in enriched)),
            "natural_verified": False,
            "rows": enriched,
        }

    def selection_date(response, target, publication_id):
        day = request_day(target).replace("-", "")
        if native and publication_index.native.manifests.claimed():
            reads = workflow_reads(publication_index, day, publication_id)
            response.headers["X-V4-Publication-ID"] = reads.metadata["publication_id"]
        elif publication_id is not None:
            raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE")
        return day

    @router.get("/research/selection", deprecated=native, responses={410: {"description": "Native product retired"}} if native else None)
    def get_research_selection(response: Response, target_trade_date: str = Query(...),
                               market_focus: str | None = None, publication_id: str | None = None):
        day = selection_date(response, target_trade_date, publication_id)
        if native:
            raise HTTPException(410, detail={"code": "NATIVE_SELECTION_PRODUCT_RETIRED", "target_trade_date": day,
                                             "supported_product": "/api/v4/manager-workbench/days/{date}"},
                                headers={"X-V4-Publication-ID": response.headers["X-V4-Publication-ID"]}
                                if "X-V4-Publication-ID" in response.headers else None)
        phases = ("2200", "0830", "0935", "1620")
        unavailable = "NOT_MATERIALIZED"
        product = "v3_5.selection_research_product.v1"
        reason = "BOUND_SELECTION_RESEARCH_PRODUCT_UNAVAILABLE"
        return {"schema_version": product, "contract_id": product, "workflow_name": "V4_SELECTION_RESEARCH_PRODUCT",
                "pass_signal": "V4_SELECTION_RESEARCH_VERTICAL_SLICE_VERIFIED", "source_date": None,
                "status": unavailable, "acceptance": unavailable, "target_trade_date": day, "requested_date": day,
                "timezone": "Asia/Shanghai", "endpoint_mode": "EXACT", "lineage": None,
                "run_id": None, "origin": None, "generated_at": None, "cutoff_at": None,
                "research_candidates": [], "formal_shortlist": [], "intraday_observations": [], "outcomes": [],
                "snapshots": {phase: {"phase": phase, "status": unavailable, "run_id": None, "event_at": None,
                                      "artifact_sha256": None, "candidate_ids": [], "changes": [], "freeze_run_id": None,
                                      "freeze_snapshot_sha256": None, "snapshot_sha256": None} for phase in phases},
                "counts": {"research_candidates": 0, "formal_shortlist": 0, "snapshots": len(phases),
                           "intraday_observations": 0, "outcomes": 0},
                "route_status": dict.fromkeys(("R1", "R2", "R6", "GEMINI"), unavailable), "gemini_status": unavailable,
                "formal_authority": {"status": unavailable, "target_trade_date": day, "pit_status": "CANNOT_CONFIRM",
                                     "selector_status": unavailable, "research_evidence": False, "manager_decision": False,
                                     "source_sha256": None, "evidence_refs": [], "manager_decision_ref": None},
                "first_failed_layer": reason, "cannot_confirm": [reason], "source_refs": [],
                "RESEARCH_ONLY": True, **SAFE}

    @router.get("/research/selection/manager-decision", deprecated=native, responses={410: {"description": "Native product retired"}} if native else None)
    def get_manager_decision(response: Response, target_trade_date: str = Query(...), publication_id: str | None = None):
        day = selection_date(response, target_trade_date, publication_id)
        if native:
            raise HTTPException(410, detail={"code": "NATIVE_MANAGER_DECISION_RETIRED", "target_trade_date": day,
                                             "supported_product": "/api/v4/manager-workbench/days/{date}"},
                                headers={"X-V4-Publication-ID": response.headers["X-V4-Publication-ID"]}
                                if "X-V4-Publication-ID" in response.headers else None)
        return {"schema_version": "v3_5.manager_research_decision_read.v1",
                "document_schema_version": "v3_5.manager_research_decision.v1",
                "endpoint_mode": "EXACT", "status": "NOT_MATERIALIZED", "target_trade_date": day, "requested_date": day,
                "reason": "SELECTION_PRODUCT_NOT_MATERIALIZED", "lineage": None, "cannot_confirm": [],
                "source_date": None, "phase": None, "decision_state": None, "run_id": None,
                "generated_at": None, "cutoff_at": None,
                "core": [], "conditional": [], "KEEP": [], "ADD": [], "REMOVE": [], "qualification_refs": [],
                "safety": {"RESEARCH_ONLY": True, "WATCH_ONLY": True, **SAFE}}

    @router.get("/workbench/intraday-quote-fallback")
    def get_intraday_quote_fallback(date: str | None = Query(default=None)):
        day = request_day(date) if date is not None else shanghai_request_date(publication_index.clock()).isoformat() if publication_index is not None else shanghai_request_date().isoformat()
        native_data = (
            getattr(publication_index, "data", None)
            or getattr(getattr(publication_index, "native", None), "root", None)
            or getattr(getattr(publication_index, "native", None), "data", None)
        )
        if native and native_data is not None:
            receipt = read_intraday_quote_fallback_receipt(native_data, day)
            if receipt is not None:
                return receipt
        return {
            "schema_version": "v4.a_share_intraday_quote_fallback.v1",
            "trade_date": day,
            "status": "CANNOT_CONFIRM",
            "fetched_count": 0,
            "futu_history_calls": 0,
            "cannot_confirm": ["A_SHARE_INTRADAY_FALLBACK_RECEIPT_UNAVAILABLE"],
            "RESEARCH_ONLY": True,
            **SAFE,
        }

    return router
