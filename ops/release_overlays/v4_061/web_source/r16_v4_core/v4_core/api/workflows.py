"""Native workflow and alias entrypoints. No service forwarding."""
from fastapi import APIRouter, HTTPException, Query

from v4_core.composite_manifest import PublicationUnavailable
from v4_core.contracts.workflows import STAGE_CLOCKS, WORKFLOWS, shanghai_request_date
from v4_core.read_models.workflows import WorkflowReads, match_trade_date
from v4_core.runner.evidence import EvidenceError, symbol as normalize_symbol


def latest_materialized_day(snapshot, through: str, *, workbench=False) -> str | None:
    if snapshot is None:
        return None
    eligible = {("workbench", "daily"), ("pool", "d1")}
    return max((day for key in snapshot.references for day, kind, slot in (key.split("/"),)
                if day <= through and ((kind, slot) in eligible or (not workbench and kind in {"stage", "review"}))),
               default=None)


def publication_day(index, day, publication_id=None, *, workbench=False):
    if day is not None:
        return day, None
    manifests = index.native.manifests
    try:
        snapshot = manifests.resolve(publication_id) if publication_id is not None else manifests.active()
    except PublicationUnavailable as exc:
        raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
    today = shanghai_request_date(index.clock()).isoformat()
    return latest_materialized_day(snapshot, today, workbench=workbench) or today, snapshot


def workflow_reads(index, day: str | None, publication_id: str | None = None, *,
                   kinds=None, include_bindings=True, snapshot=None, binding_slots=frozenset(),
                   project_research_news=False) -> WorkflowReads:
    try:
        return WorkflowReads(index, day, publication_id=publication_id, kinds=kinds,
                             include_bindings=include_bindings, snapshot=snapshot, binding_slots=binding_slots,
                             project_research_news=project_research_news)
    except KeyError as exc:
        raise HTTPException(404, "PUBLICATION_ID_NOT_AVAILABLE_FOR_DATE") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def manager_envelope(item: dict, data: dict | None, *, status: str | None = None) -> dict:
    return {**item, "schema_version": "v4.manager_workbench.v1", "state": status or item["status"],
            "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
            "gaps": [{"code": code} for code in item.get("cannot_confirm", [])], "data": data}


def stock_symbol(raw: str) -> str:
    try:
        for market in ("A", "HK"):
            try:
                return normalize_symbol(raw, market)
            except EvidenceError:
                continue
    except TypeError as exc:
        raise HTTPException(422, "INVALID_SECURITY_SYMBOL") from exc
    raise HTTPException(422, "INVALID_SECURITY_SYMBOL")


def build_workflow_router(index, store):
    router = APIRouter(prefix="/api/v4", tags=["workflows"])

    @router.get("/workflows/announcements")
    def get_official_announcements(date: str | None = None, symbol: str | None = None,
                                   publication_id: str | None = None, limit: int = Query(100, ge=1, le=200)):
        return workflow_reads(index, date, publication_id).announcements(
            symbol=stock_symbol(symbol) if symbol else None, limit=limit)

    @router.get("/workflows/announcements/{event_id}")
    def get_official_announcement_body(event_id: str, date: str | None = None, symbol: str | None = None,
                                       publication_id: str | None = None, product_sha256: str | None = None):
        return workflow_reads(index, date, publication_id).announcements(
            symbol=stock_symbol(symbol) if symbol else None, event_id=event_id, product_sha256=product_sha256)

    @router.get("/workflows/{workflow}")
    def get_workflow(workflow: str, date: str | None = None, stage: str | None = None,
                     symbol: str | None = None, publication_id: str | None = None):
        if workflow not in WORKFLOWS:
            raise HTTPException(404, "WORKFLOW_NOT_AVAILABLE")
        if stage is not None and stage not in STAGE_CLOCKS:
            raise HTTPException(422, "UNKNOWN_STAGE")
        return workflow_reads(index, date, publication_id).workflow(
            workflow, stage=stage, symbol=stock_symbol(symbol) if symbol else None)

    @router.get("/research/preopen-slot")
    def get_preopen_slot(date: str | None = None, publication_id: str | None = None):
        reads = workflow_reads(index, date, publication_id)
        executions = store.get_slot_executions(reads.day) if reads.snapshot is None else ()
        return reads.preopen(executions)

    @router.get("/workflows/stock/{symbol}")
    def get_stock(symbol: str, date: str | None = None, stage: str | None = None,
                  publication_id: str | None = None):
        if stage is not None and stage not in STAGE_CLOCKS:
            raise HTTPException(422, "UNKNOWN_STAGE")
        return workflow_reads(index, date, publication_id).stock(stock_symbol(symbol), stage)

    return router
