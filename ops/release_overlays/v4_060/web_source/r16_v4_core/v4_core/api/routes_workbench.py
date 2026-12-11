"""Pure V4 workbench, chart & research-board router (Domain 1: 看板域, 27 routes + top200 + 3 SSE = 31)."""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from v4_core.api.plan_status import read_plan_status
from v4_core.api.workflows import publication_day, stock_symbol, workflow_reads
from v4_core.api.workbench_formula_groups import FORMULA_LABELS, list_formula_days, read_formula_day
from v4_core.composite_manifest import PublicationUnavailable
from v4_core.read_models import perfect_pattern, workbench_native
from v4_core.read_models.a_close_review import a_close_intersections
from v4_core.read_models.workflows import WorkflowReads
from v4_core.runner.slots import SIX_SLOT_DEFS
from v4_core.runner.state import json_bytes
from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workflows import shanghai_request_date
from v4_core.storage.db import V4Store, normalize_symbol
from v4_core.strategies.indicators import compute_zhixing_lines

SIX_SLOT_CONTRACT = [
    {"slot_id": slot_id, "slot_name": name, "schedule_time": scheduled}
    for slot_id, (name, scheduled) in SIX_SLOT_DEFS.items()
]
# The SQLite store exposes one current day per source date. This selector is not a frozen revision.
SQLITE_CURRENT_REVISION = "sqlite-current"
_ORIGINAL_HISTORY_PROFILE = "ACTIVE_MA_USER_20261021_V1"
# Pin the calendar already shipped with this release to avoid treating missing products as closure evidence.
_WORKBENCH_CALENDAR_PATH = Path(__file__).resolve().parents[3] / "contracts" / "market_calendar_2026.json"
_WORKBENCH_CALENDAR_SHA256 = "9e2638b69e25495478cecb6ed551713178fcb989a63ebb4ecfd59689615f0acb"
_SINGLE_STOCK_SOP_PATH = (
    "/Users/lexi/Desktop/学习/因子工厂/research/a_share_local_panel_completion_20261024/SOP_SINGLE_STOCK_REPAIR.md"
)
_POSITION25_EXPECTED_SOURCE = {
    "artifact": "25_ZERO_FLOOR_HIGH_POSITION.csv",
    "sha256": "d8d61cc9583eea726c4c2f3b4d0705b2caf4af62d74ffa59eebec243688944b7",
    "binding_sha256": "a5e48f4d933b9ba43b1b33834be08c64c6e49bada24df1efea479b9e1ca273ed",
    "generation": "f3c4ce582565e4fb431766fd51c02233654e7d384240b7279154ea32691d7104",
    "asof": "20261023",
}


@lru_cache(maxsize=1)
def _workbench_session_calendar() -> SessionCalendar:
    return SessionCalendar.load(_WORKBENCH_CALENDAR_PATH, _WORKBENCH_CALENDAR_SHA256)


def _current_session_calendar(day: str) -> dict | None:
    try:
        calendar = _workbench_session_calendar()
        sessions = [calendar.session(market, day) for market in ("A", "HK")]
    except (OSError, ValueError):
        return None
    return {"date": day, "status": "OPEN" if any(sessions) else "CLOSED", "calendar_sha256": calendar.sha256}


def _stable_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _canonical_source_date(source_date: str) -> bool:
    try:
        return date.fromisoformat(source_date).isoformat() == source_date
    except ValueError:
        return False


def compute_observation_date(source_date: str) -> str:
    """Return next weekday observation_date (e.g., 2026-11-24 -> 2026-11-25)."""
    try:
        d = date.fromisoformat(source_date)
        nxt = d + timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
    except (ValueError, OverflowError):
        return source_date
    return nxt.isoformat()


def compute_workbench_lineage(source_date: str, scores: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic shared lineage bound identically by workbench API and SSE completion events."""
    rows = [
        {"symbol": row["symbol"], "selection_group": row["selection_group"], "score": row["score"],
         "status": row["status"], "rule_version": row["rule_version"],
         "action": row["action"], "detail": row.get("detail")}
        for row in sorted(scores, key=lambda row: row["symbol"])
    ]
    input_sha256 = _stable_hash({
        "source_date": source_date,
        "inputs": [{key: row[key] for key in ("symbol", "rule_version", "detail")} for row in rows],
    })
    generation = _stable_hash({"source_date": source_date, "input_sha256": input_sha256, "rows": rows})
    manifest_sha = _stable_hash({"generation": generation, "input_sha256": input_sha256, "count": len(scores)})
    numeric_manifest = {
        "path": f"v4_core://workbench/{source_date}/numeric_manifest.json",
        "sha256": manifest_sha,
    }
    return {
        "source_date": source_date,
        "observation_date": compute_observation_date(source_date),
        "generation": generation,
        "input_sha256": input_sha256,
        "numeric_manifest": numeric_manifest,
    }


def _build_hold_score_dict(item: dict[str, Any] | None) -> dict[str, Any]:
    if item is None:
        return {
            "score": None,
            "status": "UNKNOWN",
            "action": "UNKNOWN",
            "reason": "SCORE_NOT_FOUND",
        }
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    if isinstance(detail.get("hold_score"), dict):
        return detail["hold_score"]
    raw_score = item.get("score")
    hold_val = int(round(float(raw_score) / 25.0)) if raw_score is not None else None
    return {
        "score": hold_val,
        "structural_score": raw_score,
        "status": item["status"],
        "action": item["action"],
        "rule_version": item["rule_version"],
    }


def workbench_revision_unavailable(source_date: str, revision: str | None = None, *,
                                   reason: str = "WORKBENCH_REVISION_NOT_MATERIALIZED") -> HTTPException:
    if revision is None:
        return HTTPException(404, detail=f"{reason}:{source_date}")
    return HTTPException(404, detail={
        "status": "CANNOT_CONFIRM", "source_date": source_date, "requested_revision": revision,
        "reason": reason, "reason_code": "INPUT_PIN_UNKNOWN",
    })


def require_current_workbench_revision(source_date: str, revision: str | None) -> str:
    """A mutable SQLite view has one selector; immutable pins never select it."""
    if revision not in (None, SQLITE_CURRENT_REVISION):
        raise workbench_revision_unavailable(source_date, revision)
    return SQLITE_CURRENT_REVISION


def _build_chart_response(
    store: V4Store,
    symbol: str,
    market: str,
    source_date: str,
    limit: int,
) -> dict[str, Any]:
    canon = normalize_symbol(symbol) or symbol
    if market.upper() == "A" and canon in store.get_a_workbench_quarantines(source_date):
        raise HTTPException(status_code=404, detail=f"WORKBENCH_SYMBOL_QUARANTINED:{canon}")
    bars = store.get_symbol_bars(market, canon, table="qfq_bars", limit=limit, asof_date=source_date)
    price_basis = f"QFQ_ASOF_{source_date.replace('-', '')}"
    if not bars:
        bars = store.get_symbol_bars(market, canon, table="daily_bars", limit=limit, asof_date=source_date)
        price_basis = "RAW"
    if not bars:
        raise HTTPException(status_code=404, detail=f"BARS_NOT_FOUND:{symbol}")

    enriched = compute_zhixing_lines(bars)
    matched_item: dict[str, Any] | None = None
    for item in store.get_workbench_scores(source_date):
        if item["symbol"] in {symbol, canon}:
            matched_item = item
            break

    hold_score = _build_hold_score_dict(matched_item)
    status_val = matched_item["status"] if matched_item else str(hold_score.get("status", "UNKNOWN"))
    action_val = matched_item["action"] if matched_item else str(hold_score.get("action", "UNKNOWN"))
    score_block: dict[str, Any] = {
        "status": status_val,
        "score": matched_item["score"] if matched_item else None,
        "hold_score": hold_score,
        "action": action_val,
        **(
            {
                "rule_version": matched_item["rule_version"],
                "selection_group": matched_item["selection_group"],
                "detail": matched_item["detail"],
            }
            if matched_item
            else {"reason": "SCORE_NOT_FOUND"}
        ),
    }

    input_sha256 = _stable_hash({"source_date": source_date, "symbol": canon,
                                "price_basis": price_basis, "rows": bars})
    digest = _stable_hash({"input_sha256": input_sha256, "rows": enriched, "score": score_block})
    return {
        "source_date": source_date,
        "symbol": canon,
        "market": market,
        "generation": digest,
        "input_sha256": input_sha256,
        "numeric_manifest": {"path": f"v4_core://chart/{source_date}/{canon}.json", "sha256": digest},
        "price_basis": price_basis,
        "volume_basis": "SHARES_INT64",
        "bar_count": len(enriched),
        "rows": enriched,
        "original_marks": [],
        "score": score_block,
    }


def _native_workbench_day(record: dict, executions: list[dict]) -> dict[str, Any]:
    """Expose verified date evidence while leaving both formula groups unassessed."""
    source_date = record["trade_date"]
    revision = record["publication_id"]
    statuses = {item["slot_id"]: item["status"] for item in executions}
    return {
        "schema": "RESEARCH_SYSTEM_DAY_V1",
        "source_date": source_date,
        "observation_date": compute_observation_date(source_date),
        "observation_date_basis": "NEXT_WEEKDAY_PROJECTION",
        "revision": revision,
        "generation": revision,
        "input_sha256": record["input_sha256"],
        "numeric_manifest": {
            "path": f"v4_core://publications/{source_date}/pool/d1/{revision}.json",
            "sha256": hashlib.sha256(json_bytes(record)).hexdigest(),
        },
        "count": 0,
        "scope_count": 0,
        "rows": [],
        "formula_review": "PENDING",
        "chart_review": "UNKNOWN_NOT_REVIEWED",
        "formula_groups": {
            "labels": FORMULA_LABELS,
            "group_counts": dict.fromkeys(FORMULA_LABELS),
            "status": "CANNOT_CONFIRM_NOT_MATERIALIZED",
        },
        "workflow": [
            {"label": slot["slot_name"], "status": statuses.get(slot["slot_id"], "NOT_MATERIALIZED")}
            for slot in SIX_SLOT_CONTRACT
        ],
        "materials": [],
        "reference_links": [],
        "source_close_reference": {"source_date": source_date, "basis": "CANNOT_CONFIRM"},
        "status": "CANNOT_CONFIRM",
        "cannot_confirm": ["NATIVE_WORKBENCH_FORMULA_GROUPS_UNAVAILABLE", "NATIVE_WORKBENCH_SOURCE_CLOSE_UNBOUND"],
        "native_evidence": {
            "kind": "pool",
            "slot": "d1",
            "publication_id": revision,
            "observed_at": record["observed_at"],
            "execution_mode": record["execution_mode"],
            "pools": {
                name: {"row_count": len(pool["rows"]), "status": pool.get("status", "CANNOT_CONFIRM")}
                for name, pool in record["payload"]["pools"].items()
            },
        },
        "RESEARCH_ONLY": True,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }


def build_workbench_router(store: V4Store, publication_index=None, *, native=False, default_ui_compat=False,
                           workbench_owner_evidence=None, workbench_release_projections=None, read_only_replay=False) -> APIRouter:
    router = APIRouter(prefix="/api/v4/research", tags=["research-workbench"])
    formula_root = store.db_path.parent / "workbench_formula_groups"
    shared_pattern_root = perfect_pattern.root_path(os.environ.get(perfect_pattern.ROOT_ENV)) if default_ui_compat else None
    native_default = default_ui_compat and publication_index is not None

    def composite_binding(source_date, revision=None):
        if not native_default or not publication_index.native.manifests.claimed():
            return None
        if not _canonical_source_date(source_date):
            raise workbench_revision_unavailable(source_date, revision)
        try:
            return workbench_native.bind_workbench(publication_index.native, source_date, revision)
        except PublicationUnavailable as exc:
            raise workbench_revision_unavailable(source_date, revision) from exc

    def a_share_binding(date_value, publication_id=None, *, generation=None, input_sha256=None):
        composite = publication_index is not None and native and publication_index.native.manifests.claimed()
        pinned = any(value is not None for value in (publication_id, generation, input_sha256))
        if not composite:
            if publication_id is not None:
                raise workbench_revision_unavailable(date_value)
            return pinned, None
        if date_value is None:
            if pinned:
                raise HTTPException(422, "A_SHARE_EXACT_DATE_REQUIRED")
            return True, None
        try:
            day = trade_date(date_value)
        except ValueError as exc:
            raise HTTPException(422, "A_SHARE_EXACT_DATE_INVALID") from exc
        try:
            selector = publication_id if publication_id is not None else generation
            binding = workbench_native.bind_workbench(publication_index.native, day, selector)
        except PublicationUnavailable as exc:
            if pinned:
                raise workbench_revision_unavailable(day) from exc
            return True, None
        if binding and ((generation is not None and generation != binding.record["publication_id"])
                        or (input_sha256 is not None and input_sha256 != binding.record["input_sha256"])):
            raise HTTPException(412, "A_SHARE_WORKBENCH_IDENTITY_MISMATCH")
        return True, binding

    def unavailable_a_share(context, reason, binding):
        return {"context": context, "length": 0, "rows": [], "status": "CANNOT_CONFIRM",
                "cannot_confirm": [reason], **(binding.identity() if binding else {}), **workbench_native.SAFETY_FLAGS}

    def release_projections(binding):
        return workbench_release_projections if binding.requested_owner_id is None else None

    def bound_day(binding):
        record = binding.record
        if record["kind"] == workbench_native.KIND:
            return workbench_native.day_view(record, binding, release_projections(binding))
        # A D-1 pool may verify a date without materializing formula data.
        return {**_native_workbench_day(record, []), **binding.identity()}

    def daily_product(binding, source_date):
        if binding.record["kind"] != workbench_native.KIND:
            raise workbench_revision_unavailable(source_date)
        return binding.record

    def isolated_day(source_date, revision=None):
        if binding := composite_binding(source_date, revision):
            return bound_day(binding), binding
        if not native_default or not _canonical_source_date(source_date):
            return None, None
        real = workbench_native.read_workbench(publication_index, source_date, revision)
        if real is not None:
            return workbench_native.day_view(real, release_projections=workbench_release_projections), None
        prior = publication_index.native.read(source_date, "pool", "d1", publication_id=revision)
        return (_native_workbench_day(prior, store.get_slot_executions(source_date)) if prior else None), None

    def workbench_day(source_date: str, revision: str | None, binding):
        if binding:
            return bound_day(binding)
        if not _canonical_source_date(source_date):
            raise HTTPException(status_code=404, detail=f"WORKBENCH_DATE_NOT_MATERIALIZED:{source_date}")
        if default_ui_compat:
            native_record = workbench_native.read_workbench(publication_index, source_date, revision)
            if native_record is not None:
                return workbench_native.day_view(native_record, release_projections=workbench_release_projections)
        formula_day = read_formula_day(formula_root, source_date)
        if formula_day is not None:
            if revision is not None and revision != formula_day["revision"]:
                raise workbench_revision_unavailable(source_date, revision)
            return formula_day
        if revision not in (None, SQLITE_CURRENT_REVISION):
            if native_default:
                record = publication_index.native.read(source_date, "pool", "d1", publication_id=revision)
                if record is not None:
                    return _native_workbench_day(record, store.get_slot_executions(source_date))
            raise workbench_revision_unavailable(source_date, revision)
        scores = store.get_workbench_scores(source_date)
        if not scores and native_default and revision is None:
            record = publication_index.native.read(source_date, "pool", "d1")
            if record is not None:
                return _native_workbench_day(record, store.get_slot_executions(source_date))
        if not scores:
            raise HTTPException(status_code=404, detail=f"WORKBENCH_DATE_NOT_MATERIALIZED:{source_date}")

        lineage = compute_workbench_lineage(source_date, scores)
        day_bars = {
            b["symbol"]: b
            for b in store.get_date_bars("A", source_date, table="qfq_bars", asof_date=source_date)
        }
        if not day_bars:
            day_bars = {b["symbol"]: b for b in store.get_date_bars("A", source_date, table="daily_bars")}
        selection_names = store.get_workbench_selection_names(source_date)
        top200_names = {r["symbol"]: r["name"] for r in store.get_top200(source_date)}
        compact_date = source_date.replace("-", "")
        authority_isolation = store.get_a_workbench_quarantines(source_date)

        rows = []
        formula_groups: dict[str, int] = {}
        for item in scores:
            sym = item["symbol"]
            grp = str(item["selection_group"])
            formula_groups[grp] = formula_groups.get(grp, 0) + 1
            bar = day_bars.get(sym)
            detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
            reasons = authority_isolation.get(normalize_symbol(sym))
            authority_block = item["status"] == "QUARANTINED" or bool(reasons)
            quarantined = grp.upper() == "UNKNOWN" or authority_block
            if authority_block:
                item = {**item, "status": "QUARANTINED", "score": None, "action": "UNKNOWN"}
                detail = {
                    "reason": "A_DAILY_AUTHORITY_QUARANTINE", "tradable": False,
                    "isolation_reasons": reasons or detail.get("isolation_reasons", []),
                }
                item["detail"] = detail
                bar = None
            hold_score = _build_hold_score_dict(item)
            display_name = str(
                detail.get("display_name")
                or selection_names.get(sym)
                or top200_names.get(sym)
                or store.resolve_security_name(source_date, sym)
                or sym
            )

            source_row = {
                **(bar if bar is not None else {}),
                "symbol": sym,
                "date": compact_date,
                "data_date": compact_date,
                "trade_date": source_date,
                "display_name": display_name,
            }
            group_states = {
                "192": not quarantined and grp in {"192", "both"},
                "backtest": not quarantined and grp in {"backtest", "both"},
                "b23_entry": "UNKNOWN",
                "pb2_confirm": "UNKNOWN",
                "selection_group": grp,
                "status": "CANNOT_CONFIRM_NOT_MATERIALIZED",
            }

            rows.append(
                {
                    "symbol": sym,
                    "display_name": display_name,
                    "selection_group": grp,
                    "identity_gate": "QUARANTINED" if quarantined else "PASSED",
                    "eligible_candidate": not quarantined,
                    "group_states": group_states,
                    "source_row": source_row,
                    "classification": {
                        "action": item["action"],
                        "score": item["score"],
                        "hold_score": hold_score,
                        "rule_version": item["rule_version"],
                    },
                    "history_rates": {key: value for key, value in detail.items() if key != "group_states"},
                    "score": item["score"],
                    "hold_score": hold_score,
                    "action": item["action"],
                    "status": item["status"],
                    "rule_version": item["rule_version"],
                }
            )

        executions = {slot["slot_id"]: slot for slot in store.get_slot_executions(source_date)}
        return {
            **lineage,
            "revision": SQLITE_CURRENT_REVISION,
            "schema": "RESEARCH_SYSTEM_DAY_V1",
            "count": len(rows),
            "scope_count": len(rows),
            "rows": rows,
            "formula_review": "PENDING",
            "chart_review": "UNKNOWN_NOT_REVIEWED",
            "formula_groups": {
                **formula_groups,
                "labels": FORMULA_LABELS,
                "group_counts": {"b23_entry": None, "pb2_confirm": None},
                "status": "CANNOT_CONFIRM_NOT_MATERIALIZED",
            },
            "workflow": [
                {"label": slot["slot_name"], "status": executions.get(slot["slot_id"], {}).get("status", "NOT_MATERIALIZED")}
                for slot in SIX_SLOT_CONTRACT
            ],
            "materials": [],
            "reference_links": [],
            "source_close_reference": {"source_date": source_date, "basis": f"QFQ_ASOF_{compact_date}"},
        }

    def pattern_publication(source_date, observation_date, binding, revision):
        root = shared_pattern_root
        if binding and "authority_panel" in binding.record["payload"]:
            root = publication_index.native.root.joinpath(*perfect_pattern.ROOT_SUFFIX)
        if root is None:
            return None
        try:
            if binding:
                payload = binding.record["payload"]
                expected_observation = payload.get("observation_date")
                if (binding.record["kind"] != workbench_native.KIND or not expected_observation
                        or (observation_date is not None and observation_date != expected_observation)):
                    return None
                manifest = payload.get("perfect_pattern_binding")
                ref = payload.get("source_refs", {}).get("perfect_pattern")
                if manifest is None and binding.requested_owner_id is None:
                    native = publication_index.native
                    attachment = native.read_pinned(binding.snapshot, source_date, workbench_native.KIND,
                                                    perfect_pattern.ATTESTATION_SLOT)
                    companion = attachment["payload"] if attachment else {}
                    if (companion.get("schema") == perfect_pattern.ATTESTATION_SCHEMA
                            and companion.get("source_date") == source_date
                            and companion.get("observation_date") == expected_observation
                            and companion.get("workbench_publication_id") == binding.record["publication_id"]
                            and companion.get("workbench_input_sha256") == binding.record["input_sha256"]):
                        source_ref = companion.get("source_ref")
                        if (isinstance(source_ref, dict) and source_ref.get("sha256") == attachment["input_sha256"]
                                and (ref is None or ref == source_ref)):
                            manifest, ref = companion.get("perfect_pattern_binding"), source_ref
                return perfect_pattern.read_bound(root, source_date, expected_observation, manifest, ref)
            if revision is None:
                return perfect_pattern.read(root, source_date, observation_date)
        except (perfect_pattern.Unavailable, PublicationUnavailable):
            pass
        return None

    def pattern_material(day, binding, revision):
        close, observation = day["source_date"], day["observation_date"]
        product = pattern_publication(close, observation, binding, revision)
        return perfect_pattern.publication_material(close, observation, product, binding.revision if binding else revision)

    @router.get("/workbench/days")
    @router.get("/workbench/days/{source_date}")
    def get_workbench_day(source_date: str | None = None, revision: str | None = Query(default=None)):
        if source_date is None and native_default and publication_index.native.manifests.claimed():
            source_date, head = publication_day(publication_index, None, workbench=True)
            try:
                binding = workbench_native.bind_workbench(publication_index.native, source_date, revision, head=head)
            except PublicationUnavailable as exc:
                raise workbench_revision_unavailable(source_date, revision) from exc
        else:
            if source_date is None:
                dates = [day for day in store.list_workbench_dates()
                         if _canonical_source_date(day) and day <= shanghai_request_date().isoformat()]
                source_date = max(dates, default=shanghai_request_date().isoformat())
            binding = composite_binding(source_date, revision)
        day = workbench_day(source_date, revision, binding)
        if (shared_pattern_root is not None or "authority_panel" in day) and day.get("source_date") and day.get("observation_date"):
            return {**day, "materials": [*day["materials"], pattern_material(day, binding, revision)]}
        return day

    if default_ui_compat:
        pattern_path = "/workbench/days/{source_date}/perfect-pattern"

        @router.get("/workbench/perfect-pattern")
        def get_perfect_pattern_manifest(close_date: str, observation_date: str | None = None,
                                         revision: str | None = None):
            binding = composite_binding(close_date, revision)
            publication = pattern_publication(close_date, observation_date, binding, revision)
            if publication is None:
                return {"status": "CANNOT_CONFIRM", "reason": "PERFECT_PATTERN_EXACT_ARTIFACT_UNAVAILABLE"}
            manifest = publication["manifest"]
            return {**manifest["view"], "files": manifest["files"],
                    **({"revision": binding.revision, "publication_version": manifest["version"]} if binding else {}),
                    "original_base": f"/api/v4/research/workbench/days/{close_date}/perfect-pattern/original"}

        @router.get(pattern_path, response_class=HTMLResponse)
        def get_perfect_pattern(source_date: str, observation_date: str | None = Query(default=None),
                                revision: str | None = None):
            binding = composite_binding(source_date, revision)
            publication = pattern_publication(source_date, observation_date, binding, revision)
            return HTMLResponse(
                perfect_pattern.detail_html(publication, revision=binding.revision if binding else revision),
                status_code=200 if publication is not None else 404,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                         "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"},
            )

        @router.get(pattern_path + "/original/{kind}")
        def get_perfect_pattern_original(
            source_date: str, kind: str, artifact_sha: str = Query(alias="sha256", pattern=r"^[0-9a-f]{64}$"),
            revision: str | None = None,
        ):
            if kind not in perfect_pattern.ARTIFACT_LABELS:
                raise HTTPException(status_code=404, detail="PERFECT_PATTERN_ORIGINAL_UNAVAILABLE")
            binding = composite_binding(source_date, revision)
            publication = pattern_publication(source_date, None, binding, revision)
            if publication is None:
                raise HTTPException(status_code=404, detail="PERFECT_PATTERN_ORIGINAL_UNAVAILABLE")
            ref = publication["manifest"]["files"][kind]
            if artifact_sha != ref["sha256"]:
                raise HTTPException(status_code=412, detail="PERFECT_PATTERN_ORIGINAL_VERSION_MOVED")
            return Response(
                publication["originals"][kind], media_type="application/octet-stream",
                headers={"Content-Disposition": f'attachment; filename="{ref["name"]}"',
                         "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

    @router.get("/workbench/days/{source_date}/formula-daily-k/{symbol}")
    def get_formula_daily_k(
        source_date: str,
        symbol: str,
        revision: str | None = Query(default=None),
        market: str = Query(default="A"),
        limit: int = Query(default=120),
    ):
        if native_default and not _canonical_source_date(source_date) and publication_index.native.manifests.claimed():
            raise workbench_revision_unavailable(source_date, revision)
        if default_ui_compat and _canonical_source_date(source_date):
            canon = stock_symbol(symbol)
            if canon.endswith(".HK"):
                try:
                    return workbench_native.native_hk_daily_chart(publication_index, source_date, canon, limit, revision)
                except PublicationUnavailable as exc:
                    raise workbench_revision_unavailable(source_date, revision) from exc
            if binding := composite_binding(source_date, revision):
                return workbench_native.native_daily_chart(publication_index.native.root, daily_product(binding, source_date),
                                                          canon, limit, binding, release_projections(binding))
            record = workbench_native.read_workbench(publication_index, source_date, revision)
            if record is not None:
                return workbench_native.native_daily_chart(publication_index.native.root, record, canon, limit,
                                                          release_projections=workbench_release_projections)
        current_revision = require_current_workbench_revision(source_date, revision)
        payload = _build_chart_response(store, symbol, market, source_date, limit)
        payload["revision"] = current_revision
        return payload

    def bound_stock(source_date: str, symbol: str, revision: str | None):
        canon = stock_symbol(symbol)
        try:
            return workflow_reads(publication_index, source_date, revision).stock(canon)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            raise HTTPException(404, detail={"status": "CANNOT_CONFIRM", "source_date": source_date,
                                            "symbol": canon, "requested_revision": revision,
                                            "reason": "STOCK_REVISION_NOT_MATERIALIZED"}) from exc

    @router.get("/workbench/days/{source_date}/single-research/{symbol}")
    def get_single_research(
        source_date: str,
        symbol: str,
        revision: str | None = Query(default=None),
        market: str = Query(default="A"),
    ):
        if binding := composite_binding(source_date, revision):
            record = daily_product(binding, source_date)
            canon = stock_symbol(symbol)
            original = (workbench_owner_evidence.score(record, canon)
                        if workbench_owner_evidence and binding.requested_owner_id is None else None)
            if original is not None and original.get("row") is not None:
                identity = workbench_native.day_identity(record, binding)
                return {**identity, **original, "schema": "v4.workbench.daily_kb_research.v1",
                        "symbol": canon, "name": record["payload"]["security_names"].get(canon),
                        "historical_PIT": False, **workbench_native.SAFETY_FLAGS}
            return workbench_native.single_research_view(record, canon, binding, release_projections(binding))
        if default_ui_compat and _canonical_source_date(source_date):
            record = workbench_native.read_workbench(publication_index, source_date, revision)
            if record is not None:
                return workbench_native.single_research_view(record, stock_symbol(symbol),
                                                             release_projections=workbench_release_projections)
        if native:
            exact = bound_stock(source_date, symbol, revision)
            identity = exact["publication_id"]
            item = {"source_date": source_date, "symbol": exact["symbol"], "revision": identity,
                    "generation": identity, "publication_id": identity, "numeric_manifest": {"publication_id": identity}}
            if exact["score"] is None:
                return {**item, "status": "CANNOT_CONFIRM", "row": None,
                        "cannot_confirm": ["BOUND_STOCK_SCORE_NOT_MATERIALIZED"]}
            stage = exact.get("stage_selection") or {}
            score = {"status": "MATERIALIZED", "score": exact["score"], "hold_score": None, "action": None}
            bars = exact["bars"]
            return {**item, "status": score["status"], "row": {
                "symbol": exact["symbol"], "display_name": (exact["f10"] or {}).get("name") or stage.get("name"),
                "score": score, "hold_score": None, "latest_bar": bars[-1] if bars else None,
                "bar_count": len(bars) if bars is not None else None,
            }}
        current_revision = require_current_workbench_revision(source_date, revision)
        chart = _build_chart_response(store, symbol, market, source_date, 120)
        return {
            "source_date": source_date,
            "symbol": chart["symbol"],
            "revision": current_revision,
            "generation": chart["generation"],
            "numeric_manifest": chart["numeric_manifest"],
            "status": chart["score"]["status"],
            "row": {
                "symbol": chart["symbol"],
                "display_name": store.resolve_security_name(source_date, chart["symbol"]) or chart["symbol"],
                "score": chart["score"],
                "hold_score": chart["score"]["hold_score"],
                "latest_bar": chart["rows"][-1] if chart["rows"] else None,
                "bar_count": chart["bar_count"],
            },
        }

    def bound_asset(source_date: str, symbol: str, scope: str, selectors: dict, kind: str | None = None):
        requested = {key: value for key, value in selectors.items() if value is not None}
        canon = stock_symbol(symbol) if native else normalize_symbol(symbol) or symbol
        absent = {"source_date": source_date, "symbol": canon, "kind": kind, "status": "CANNOT_CONFIRM",
                  "requested": requested, "assets": [], "sha256": None, "url": None,
                  "cannot_confirm": ["BOUND_ASSET_NOT_MATERIALIZED"]}
        if not native or any(value is None or value == "" for value in selectors.values()):
            return absent
        try:
            lineage, items, _ = workflow_reads(publication_index, source_date).stock_evidence(canon)
        except (ValueError, TypeError, KeyError):
            return absent
        matches = [
            item for item in items if item["scope"] == scope and (kind is None or item["kind"] == kind)
            and all(item.get(key) == value for key, value in selectors.items())
        ]
        if not matches or (kind is not None and len(matches) != 1):
            return absent
        if kind is None:
            return {**lineage, "status": "READY", "source_date": source_date, "symbol": canon,
                    "assets": [{key: value for key, value in item.items() if key != "content_base64"} for item in matches],
                    "revision": requested["revision"], "model_sha256": requested["model_sha256"]}
        return {**matches[0], **lineage, "source_date": source_date, "status": "READY", "url": None,
                "artifact_source_sha256": matches[0]["source_sha256"]}

    def current_lineage(source_date: str, scores: list[dict], revision: str | None):
        lineage = compute_workbench_lineage(source_date, scores) if scores else {
            "source_date": source_date, "observation_date": compute_observation_date(source_date), "generation": None,
        }
        return {**lineage, "revision": require_current_workbench_revision(source_date, revision)}

    @router.get("/workbench/days/{source_date}/single-research/{symbol}/assets/{kind}")
    def get_single_research_asset(source_date: str, symbol: str, kind: str,
                                  panel_revision: str | None = Query(None), revision: str | None = Query(None),
                                  sha256: str | None = Query(None)):
        return bound_asset(source_date, symbol, "single-research", {"panel_revision": panel_revision, "revision": revision,
                                                       "sha256": sha256}, kind)

    @router.get("/workbench/days/{source_date}/skill-r2/assets/{symbol}/{kind}")
    def get_skill_r2_asset(source_date: str, symbol: str, kind: str,
                           revision: str | None = Query(None), sha256: str | None = Query(None)):
        return bound_asset(source_date, symbol, "skill-r2", {"revision": revision, "sha256": sha256}, kind)

    @router.get("/workbench/days/{source_date}/charts")
    def get_workbench_charts(source_date: str, revision: str | None = Query(None)):
        if binding := composite_binding(source_date, revision):
            record = daily_product(binding, source_date)
            histories = record["payload"].get("history_sha256", {})
            charts = [{"symbol": symbol, "status": "BOUND_HISTORY_REFERENCE", "history_sha256": digest}
                      for symbol, digest in sorted(histories.items())]
            return {**workbench_native.day_identity(record, binding), "count": len(charts), "charts": charts}
        scores = store.get_workbench_scores(source_date)
        return {**current_lineage(source_date, scores, revision), "count": len(scores),
                "charts": [{"symbol": score["symbol"], "status": score["status"]} for score in scores]}

    @router.get("/workbench/days/{source_date}/context")
    def get_workbench_context(source_date: str, revision: str | None = Query(None)):
        day, binding = isolated_day(source_date, revision)
        if day:
            keys = ("source_date", "observation_date", "generation", "revision", "input_sha256", "numeric_manifest")
            identity = {key: day[key] for key in keys}
            if binding:
                identity.update(binding.identity())
            try:
                return workbench_native.context_view(identity, publication_index, binding)
            except PublicationUnavailable as exc:
                raise workbench_revision_unavailable(source_date) from exc
        scores = store.get_workbench_scores(source_date)
        return {**current_lineage(source_date, scores, revision), "workbench_count": len(scores),
                "slot_executions": store.get_slot_executions(source_date), "RESEARCH_ONLY": True}

    @router.get("/workbench/days/{source_date}/company/{symbol}")
    def get_workbench_company(source_date: str, symbol: str, revision: str | None = Query(default=None)):
        binding = composite_binding(source_date, revision)
        if binding or (default_ui_compat and _canonical_source_date(source_date)):
            record = daily_product(binding, source_date) if binding else workbench_native.read_workbench(publication_index, source_date, revision)
            if record is not None:
                canon = stock_symbol(symbol)
                return {"schema": "V4_RECEIVED_COMPANY_VIEW_V1", **workbench_native.day_identity(record, binding),
                        "symbol": canon, "display_name": record["payload"]["security_names"].get(canon),
                        "status": "CANNOT_CONFIRM", "business": {}, "facts": [],
                        "cannot_confirm": ["BOUND_COMPANY_EVIDENCE_UNAVAILABLE"], **workbench_native.SAFETY_FLAGS}
        current_revision = require_current_workbench_revision(source_date, revision)
        canon = normalize_symbol(symbol) or symbol
        name = store.resolve_security_name(source_date, canon) or canon
        materials = store.query_research_materials(trade_date=source_date, symbol=canon, limit=20)
        return {
            "source_date": source_date,
            "symbol": canon,
            "display_name": name,
            "revision": current_revision,
            "summary": f"{name} ({canon})",
            "business": {"materials_count": len(materials)},
            "value": {"status": "READY" if materials else "PARTIAL"},
            "rows": materials,
        }

    @router.get("/workbench/days/{source_date}/f10/{symbol}")
    def get_workbench_f10(source_date: str, symbol: str, revision: str | None = Query(default=None)):
        binding = composite_binding(source_date, revision)
        if binding or (default_ui_compat and _canonical_source_date(source_date)):
            record = daily_product(binding, source_date) if binding else workbench_native.read_workbench(publication_index, source_date, revision)
            if record is not None:
                canon = stock_symbol(symbol)
                original = (workbench_owner_evidence.f10(record, canon)
                            if workbench_owner_evidence and binding and binding.requested_owner_id is None else None)
                evidence = original if original is not None else {
                    "status": "CANNOT_CONFIRM", "f10": None, "cannot_confirm": ["BOUND_F10_EVIDENCE_UNAVAILABLE"],
                }
                return {**workbench_native.day_identity(record, binding), **evidence, "symbol": canon,
                        "display_name": record["payload"]["security_names"].get(canon), **workbench_native.SAFETY_FLAGS}
        if native:
            exact = bound_stock(source_date, symbol, revision)
            f10 = exact["f10"]
            identity = exact["publication_id"]
            return {"status": "READY" if f10 is not None else "CANNOT_CONFIRM", "source_date": source_date,
                    "symbol": exact["symbol"], "display_name": (f10 or {}).get("name"), "revision": identity,
                    "source_generation": identity, "publication_id": identity, "f10": f10}
        current_revision = require_current_workbench_revision(source_date, revision)
        canon = normalize_symbol(symbol) or symbol
        scores = store.get_workbench_scores(source_date)
        gen = compute_workbench_lineage(source_date, scores)["generation"] if scores else _stable_hash({"date": source_date, "symbol": canon})
        return {
            "status": "READY",
            "source_date": source_date,
            "symbol": canon,
            "display_name": store.resolve_security_name(source_date, canon) or canon,
            "revision": current_revision,
            "source_generation": gen,
            "f10": {},
        }

    @router.get("/workbench/days/{source_date}/observations")
    def get_workbench_observations(source_date: str, observation_date: str | None = Query(None),
                                   revision: str | None = Query(None)):
        day, binding = isolated_day(source_date, revision)
        if day:
            try:
                requested = trade_date(observation_date) if observation_date is not None else None
            except ValueError as exc:
                raise HTTPException(422, detail="WORKBENCH_OBSERVATION_DATE_INVALID") from exc
            try:
                return workbench_native.observations_view(day, requested, index=publication_index, binding=binding)
            except PublicationUnavailable as exc:
                raise workbench_revision_unavailable(source_date) from exc
        scores = store.get_workbench_scores(source_date)
        lineage = current_lineage(source_date, scores, revision)
        if observation_date is not None and observation_date.replace("-", "") != lineage["observation_date"].replace("-", ""):
            return {**lineage, "status": "CANNOT_CONFIRM", "requested_observation_date": observation_date,
                    "rows": [], "count": 0, "cannot_confirm": ["OBSERVATION_DATE_NOT_MATERIALIZED"]}
        items = store.query_research_materials(source_type="observation", trade_date=source_date, limit=100)
        return {**lineage, "status": "READY", "rows": items, "count": len(items)}

    @router.get("/workbench/days/{source_date}/projections")
    def get_workbench_projections(source_date: str, revision: str | None = Query(None)):
        if binding := composite_binding(source_date, revision):
            record = daily_product(binding, source_date)
            return {**workbench_native.day_identity(record, binding), "status": "CANNOT_CONFIRM", "rows": [], "count": 0,
                    "cannot_confirm": ["BOUND_WORKBENCH_PROJECTION_UNAVAILABLE"],
                    **workbench_native.SAFETY_FLAGS}
        scores = store.get_workbench_scores(source_date)
        return {**current_lineage(source_date, scores, revision), "status": "READY" if scores else "EMPTY",
                "rows": scores, "count": len(scores)}

    @router.get("/workbench/days/{source_date}/v192")
    def get_workbench_v192(source_date: str, revision: str | None = Query(default=None)):
        if binding := composite_binding(source_date, revision):
            day = bound_day(binding)
            return {**{key: day[key] for key in ("source_date", "observation_date", "generation", "input_sha256")},
                    **binding.identity(), "schema": "V4_WORKBENCH_V192_GROUP_V1", "group_id": "v192",
                    "label": "v1.9.2候选", "status": "CANNOT_CONFIRM", "count": 0, "symbols": [], "rows": [],
                    "cannot_confirm": ["BOUND_V192_EVIDENCE_UNAVAILABLE"], **workbench_native.SAFETY_FLAGS}
        current_revision = require_current_workbench_revision(source_date, revision)
        selections = store.get_workbench_selections(source_date)
        v192_syms = [s for s, g in selections.items() if g in {"192", "both"}]
        scores = store.get_workbench_scores(source_date)
        lineage = compute_workbench_lineage(source_date, scores) if scores else {
            "source_date": source_date,
            "observation_date": compute_observation_date(source_date),
            "generation": _stable_hash({"source_date": source_date, "v192": v192_syms}),
        }
        return {**lineage, "revision": current_revision, "count": len(v192_syms), "symbols": v192_syms, "rows": [{"symbol": s} for s in v192_syms]}

    @router.get("/workbench/days/{source_date}/v192-assets/{symbol}")
    def get_workbench_v192_assets(source_date: str, symbol: str, model_sha256: str | None = Query(None),
                                  revision: str | None = Query(None)):
        return bound_asset(source_date, symbol, "v192", {"model_sha256": model_sha256, "revision": revision})

    @router.get("/workbench/days/{source_date}/v192-assets/{symbol}/{kind}")
    def get_workbench_v192_asset_kind(source_date: str, symbol: str, kind: str,
                                      model_sha256: str | None = Query(None), revision: str | None = Query(None),
                                      sha256: str | None = Query(None)):
        return bound_asset(source_date, symbol, "v192", {"model_sha256": model_sha256, "revision": revision,
                                                       "sha256": sha256}, kind)

    @router.get("/workbench/days/{source_date}/versions")
    def get_workbench_versions(source_date: str, revision: str | None = Query(default=None)):
        if binding := composite_binding(source_date, revision):
            item = workbench_native.day_identity(daily_product(binding, source_date), binding)
            return {"source_date": source_date, **binding.identity(), "current": item, "versions": [item]}
        current_revision = require_current_workbench_revision(source_date, revision)
        scores = store.get_workbench_scores(source_date)
        lineage = compute_workbench_lineage(source_date, scores) if scores else None
        return {
            "source_date": source_date,
            "revision": current_revision,
            "current": lineage,
            "versions": [lineage] if lineage else [],
        }

    @router.get("/workbench/history")
    def get_workbench_history():
        if native_default and publication_index.native.manifests.claimed():
            native = publication_index.native
            try:
                head = native.manifests.active()
                suffix = f"/{workbench_native.KIND}/{workbench_native.SLOT}"
                dates = sorted((key.split("/", 1)[0] for key in head.references if key.endswith(suffix)), reverse=True)
                days = []
                for day in dates:
                    binding = workbench_native.bind_workbench(native, day, head=head)
                    identity = workbench_native.day_identity(binding.record, binding)
                    days.append({key: identity[key] for key in ("source_date", "observation_date", "revision", "generation")}
                                | {"observation_date_basis": "PINNED_NATIVE_SESSION_INPUT"})
                today = shanghai_request_date(publication_index.clock()).isoformat()
                return {"dates": dates, "rows": [{"source_date": d} for d in dates], "count": len(dates), "days": days,
                        "composite_publication_id": head.publication_id,
                        "current_session_calendar": _current_session_calendar(today)}
            except PublicationUnavailable as exc:
                raise workbench_revision_unavailable("history") from exc
        formula_days = list_formula_days(formula_root)
        sqlite_dates = {source_date for source_date in store.list_workbench_dates() if _canonical_source_date(source_date)}
        workbench_days = {}
        if native_default:
            for day in publication_index.native.dates_for(workbench_native.KIND, workbench_native.SLOT):
                if record := workbench_native.read_workbench(publication_index, day):
                    workbench_days[day] = workbench_native.day_identity(record)
        dates = sorted(sqlite_dates | formula_days.keys() | workbench_days.keys(), reverse=True)
        days = []
        for source_date in dates:
            if native_day := workbench_days.get(source_date):
                days.append({key: native_day[key] for key in ("source_date", "observation_date", "revision")}
                            | {"observation_date_basis": "PINNED_NATIVE_SESSION_INPUT"})
                continue
            formula_day = formula_days.get(source_date)
            if formula_day is not None:
                days.append({
                    "source_date": source_date,
                    "observation_date": formula_day["observation_date"],
                    "observation_date_basis": "VERIFIED_OWNER_FORMULA_BINDING",
                    "revision": formula_day["revision"],
                })
                continue
            observation_date = compute_observation_date(source_date)
            if observation_date == source_date:
                continue
            days.append({
                "source_date": source_date,
                "observation_date": observation_date,
                "observation_date_basis": "NEXT_WEEKDAY_PROJECTION",
                "revision": SQLITE_CURRENT_REVISION,
            })
        return {"dates": dates, "rows": [{"source_date": d} for d in dates], "count": len(dates), "days": days}

    @router.get("/workbench/classifications/{market}")
    def get_workbench_classifications(market: str):
        selected = market.upper()
        if selected not in {"A", "HK", "BJ"}:
            raise HTTPException(422, "WORKBENCH_CLASSIFICATION_MARKET_INVALID")
        return {"market": selected, "classifications": [], "status": "CANNOT_CONFIRM",
                "cannot_confirm": ["WORKBENCH_CLASSIFICATION_ARCHIVE_UNAVAILABLE"],
                **workbench_native.SAFETY_FLAGS}

    @router.get("/workbench/workflow-contract")
    def get_workflow_contract(request: Request, source_date: str | None = Query(default=None), revision: str | None = None):
        if revision is not None and source_date is None:
            raise HTTPException(422, "WORKBENCH_EXACT_SOURCE_DATE_REQUIRED")
        composite = native_default and publication_index.native.manifests.claimed()
        fixed = snapshot = plan = None
        if composite:
            try:
                target_date = trade_date(source_date) if source_date is not None else shanghai_request_date().isoformat()
            except ValueError as exc:
                raise HTTPException(422, "WORKBENCH_EXACT_SOURCE_DATE_INVALID") from exc
            native_store = publication_index.native
            current = native_store.manifests.active()
            try:
                snapshot = native_store.manifests.resolve(revision, head=current) if revision is not None else current
            except PublicationUnavailable:
                # Archived owner-only links can still name their producer, but cannot read companion slots.
                try:
                    fixed = workbench_native.bind_workbench(native_store, target_date, revision, head=current)
                except PublicationUnavailable as exc:
                    raise workbench_revision_unavailable(target_date, revision) from exc
            else:
                if snapshot is not None:
                    try:
                        fixed = workbench_native.bind_workbench(native_store, target_date, head=snapshot)
                    except PublicationUnavailable:
                        pass  # The plan can have evidence before its daily workbench product exists.
        else:
            dates = store.list_run_dates() if source_date is None else []
            target_date = source_date or (dates[0] if dates else shanghai_request_date().isoformat())
            require_current_workbench_revision(target_date, revision)
        if native and publication_index is not None:
            try:
                plan_day = trade_date(target_date)
            except ValueError as exc:
                raise HTTPException(422, "WORKBENCH_EXACT_SOURCE_DATE_INVALID") from exc
            facts = getattr(request.app.state, "runtime_identity", None) or {}
            plan = read_plan_status(request.app.state.config.logs_dir, plan_day, publication_index.native, snapshot,
                                    facts.get("release_manifest_sha256"))
        uses_plan = plan is not None and (composite or plan["ledger_present"])
        executed = (plan["slots"] if uses_plan else
                    {slot["slot_id"]: slot for slot in store.get_slot_executions(target_date)})
        rows = []
        for slot in SIX_SLOT_CONTRACT:
            rec = executed.get(slot["slot_id"])
            rows.append(
                {
                    **slot,
                    "trade_date": target_date,
                    "status": rec["status"] if rec else "CANNOT_CONFIRM" if composite else "SCHEDULED",
                    "execution_ref": rec["execution_ref"] if rec else None,
                    "run_id": rec["run_id"] if rec else None,
                    "finished_at": rec["finished_at"] if rec else None,
                    **({key: rec[key] for key in ("planned_window_count", "attempted_window_count",
                                                  "publication_bound_window_count")} if uses_plan and rec else {}),
                }
            )
        nodes = []
        if shared_pattern_root is not None and source_date and _canonical_source_date(source_date):
            try:
                binding = fixed
                day = workbench_day(source_date, revision, binding) if (binding is not None or not composite) else {}
            except HTTPException:
                if revision is not None:
                    raise
                day = {}
            if observation := day.get("observation_date"):
                material = pattern_material(day, binding, revision)
                nodes.append({
                    "id": "shared-perfect-pattern", "stage_index": 4, "label_zh": material["label"],
                    "rule_zh": f"共享研究资料，{source_date} 收盘、{observation} 观察",
                    "execution_status": "共享研究资料（不作调度回执）", "materials": [material],
                })
        return {
            "source_date": target_date,
            "slot_count": len(rows),
            "rows": rows,
            "name_overlay": {},
            "status": "READY",
            "visual_stages": [],
            "time_contract": {"nodes": nodes, "status": "CANNOT_CONFIRM"},
            **({"plan_projection_status": plan["status"],
                "task_runs": plan["task_runs"]} if uses_plan else {}),
            **(fixed.identity() if fixed else {"revision": snapshot.publication_id,
                                              "composite_publication_id": snapshot.publication_id} if snapshot else {}),
        }

    @router.get("/a-share/company-materials")
    def get_a_share_company_materials(
        date: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        generation: str | None = Query(default=None),
        input_sha256: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        context = {"date": date, "symbol": normalize_symbol(symbol) if symbol else None,
                   "generation": generation, "input_sha256": input_sha256}
        exact, binding = a_share_binding(date, publication_id, generation=generation, input_sha256=input_sha256)
        if exact:
            return unavailable_a_share(context, "BOUND_COMPANY_MATERIALS_UNAVAILABLE", binding)
        rows = store.query_research_materials(trade_date=date, symbol=symbol, market="A", limit=100)
        return {"context": context, "length": len(rows), "rows": rows}

    @router.get("/a-share/daily-product")
    def get_a_share_daily_product(date: str | None = Query(default=None), symbol: str | None = Query(default=None),
                                  publication_id: str | None = None):
        exact, binding = a_share_binding(date, publication_id)
        if exact:
            rows = list(binding.record["payload"].get("daily_scores", {}).values()) if binding else []
            rule_evidence = None
            if symbol:
                canon = normalize_symbol(symbol)
                rows = [row for row in rows if row.get("symbol") == canon]
                if (workbench_owner_evidence and binding and binding.record["kind"] == workbench_native.KIND
                        and binding.requested_owner_id is None):
                    rule_evidence = workbench_owner_evidence.rules(binding.record, canon)
            return {"date": date, "count": len(rows), "rows": rows, "status": "READY" if rows else "CANNOT_CONFIRM",
                    **({"rule_evidence": rule_evidence} if rule_evidence is not None else {}),
                    **(binding.identity() if binding else {}), **workbench_native.SAFETY_FLAGS}
        target_date = date or (store.list_workbench_dates()[0] if store.list_workbench_dates() else "")
        scores = store.get_workbench_scores(target_date) if target_date else []
        if symbol:
            canon = normalize_symbol(symbol)
            scores = [s for s in scores if s["symbol"] in {symbol, canon}]
        return {"date": target_date, "count": len(scores), "rows": scores, "status": "READY" if scores else "EMPTY"}

    @router.get("/a-share/event-cases")
    def get_a_share_event_cases(
        date: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        group: str | None = Query(default=None),
        horizon: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        context = {"date": date, "symbol": symbol, "group": group, "horizon": horizon}
        exact, binding = a_share_binding(date, publication_id)
        if exact:
            return unavailable_a_share(context, "BOUND_EVENT_CASES_UNAVAILABLE", binding)
        rows = store.query_research_materials(source_type="event_case", trade_date=date, symbol=symbol, limit=100)
        return {"context": context, "length": len(rows), "rows": rows}

    @router.get("/a-share/history")
    def get_a_share_history(
        ts_code: str = Query(...),
        start_date: str | None = Query(default=None),
        end_date: str | None = Query(default=None),
        formula_version: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        exact, binding = a_share_binding(end_date, publication_id)
        if formula_version == _ORIGINAL_HISTORY_PROFILE:
            try:
                valid = trade_date(start_date) <= trade_date(end_date) and stock_symbol(ts_code).endswith((".SH", ".SZ", ".BJ"))
            except ValueError:
                valid = False
            if not valid:
                raise HTTPException(422, "A_SHARE_ORIGINAL_FORMULA_HISTORY_REQUEST_INVALID")
            return {"schema_version": "v4.a_share_original_formula_history.v1", "status": "CANNOT_CONFIRM",
                    "ts_code": ts_code, "start_date": start_date, "end_date": end_date,
                    "formula_version": formula_version, "profile_id": formula_version,
                    "rows": [], "cannot_confirm": ["EXACT_ORIGINAL_FORMULA_HISTORY_UNAVAILABLE"],
                    **(binding.identity() if binding else {})}
        if exact:
            return {"status": "CANNOT_CONFIRM", "ts_code": ts_code, "trade_date": end_date,
                    "formula_version": formula_version, "rows": [], "cannot_confirm": ["BOUND_DAILY_HISTORY_UNAVAILABLE"],
                    **(binding.identity() if binding else {})}
        canon = normalize_symbol(ts_code) or ts_code
        bars = store.get_symbol_bars("A", canon, table="qfq_bars", limit=250, asof_date=end_date)
        if not bars:
            bars = store.get_symbol_bars("A", canon, table="daily_bars", limit=250, asof_date=end_date)
        if start_date:
            bars = [b for b in bars if b["trade_date"] >= start_date]
        if end_date:
            bars = [b for b in bars if b["trade_date"] <= end_date]
        return {
            "status": "READY" if bars else "EMPTY",
            "ts_code": canon,
            "trade_date": bars[-1]["trade_date"] if bars else end_date,
            "formula_version": formula_version or "v4_core",
            "rows": bars,
        }

    @router.get("/a-share/original-chart")
    def get_a_share_original_chart(
        date: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        generation: str | None = Query(default=None),
        input_sha256: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        context = {"date": date, "symbol": symbol, "generation": generation, "input_sha256": input_sha256}
        exact, binding = a_share_binding(date, publication_id, generation=generation, input_sha256=input_sha256)
        if exact:
            return unavailable_a_share(context, "BOUND_ORIGINAL_CHART_UNAVAILABLE", binding)
        rows = []
        if symbol:
            bars = store.get_symbol_bars("A", normalize_symbol(symbol) or symbol, table="qfq_bars", limit=120, asof_date=date)
            rows = compute_zhixing_lines(bars) if bars else []
        return {
            "context": context,
            "length": len(rows),
            "rows": rows,
        }

    @router.get("/a-share/original-chart/{asset}")
    def get_a_share_original_chart_asset(
        asset: str,
        date: str | None = Query(default=None),
        symbol: str | None = Query(default=None),
        generation: str | None = Query(default=None),
        input_sha256: str | None = Query(default=None),
        sha256: str | None = Query(default=None),
        publication_id: str | None = None,
    ):
        exact, binding = a_share_binding(date, publication_id, generation=generation, input_sha256=input_sha256)
        if exact:
            return {"asset": asset, "sha256": None, "url": None, "status": "CANNOT_CONFIRM",
                    "projection": {"date": date, "symbol": symbol, "input_sha256": input_sha256},
                    "cannot_confirm": ["BOUND_ORIGINAL_CHART_ASSET_UNAVAILABLE"],
                    **(binding.identity() if binding else {}), **workbench_native.SAFETY_FLAGS}
        digest = sha256 or _stable_hash({"asset": asset, "date": date, "symbol": symbol, "generation": generation})
        return {"asset": asset, "sha256": digest, "url": None, "projection": {"date": date, "symbol": symbol, "input_sha256": input_sha256}}

    @router.get("/a-share/top200-hit")
    def get_a_share_top200_hit(date: str | None = Query(default=None), publication_id: str | None = None):
        if native_default:
            native_store = publication_index.native
            try:
                snapshot = native_store.manifests.resolve(publication_id) if publication_id is not None else native_store.manifests.active()
            except PublicationUnavailable as exc:
                raise workbench_revision_unavailable(date) from exc
            if snapshot:
                available = [key.split("/", 1)[0] for key in snapshot.references if key.endswith("/workbench/daily")]
            else:
                available = native_store.dates_for("workbench", "daily")
            try:
                day = trade_date(date) if date else (max(available) if available else None)
            except ValueError as exc:
                raise HTTPException(422, "A_CLOSE_REVIEW_DATE_INVALID") from exc
            if publication_id is not None and day not in available:
                # A verified archive snapshot can contain this session before the
                # close owner has published. Keep unknown dates and pins fail-closed.
                if not (read_only_replay and snapshot and day and
                        any(key.startswith(f"{day}/") for key in snapshot.references)):
                    raise workbench_revision_unavailable(day)
            read = (lambda business_day, kind, slot: native_store.read_pinned(snapshot, business_day, kind, slot)) if snapshot else None
            try:
                pool_view = None
                if day in available and snapshot and f"{day}/pool/d1" in snapshot.references:
                    workflows = WorkflowReads(publication_index, day, snapshot=snapshot,
                                              kinds=frozenset({"pool"}), include_bindings=False)
                    pool_view = workflows.pools(limit=10000, offset=0, page=1)
                entry = a_close_intersections(publication_index, day, read=read, pool_view=pool_view) if day else None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            except PublicationUnavailable as exc:
                raise workbench_revision_unavailable(day) from exc
            return {"schema_version": "v4.research.a_share_pool_top200.v1", "requested_date": day.replace("-", "") if day else None,
                    "selected_source_status": entry["status"] if entry else "CANNOT_CONFIRM", "dates": [entry] if entry else [],
                    "latest_available_date": max(available).replace("-", "") if available else None,
                    "archive_source": "V4_CORE_ISOLATED_NATIVE_PUBLICATIONS",
                    **({"publication_id": snapshot.publication_id} if snapshot else {}), **workbench_native.SAFETY_FLAGS}
        if publication_id is not None:
            raise workbench_revision_unavailable(date)
        target_date = date or (store.list_workbench_dates()[0] if store.list_workbench_dates() else "")
        top_rows = store.get_top200(target_date) if target_date else []
        return {"status": "READY" if top_rows else "EMPTY", "date": target_date, "top200": top_rows, "rows": top_rows}

    @router.get("/single-stock-repair-sop")
    def get_single_stock_repair_sop(symbol: str | None = Query(default=None)):
        return {
            "schema_version": "v4.research.single_stock_repair_sop.v1",
            "status": "CANNOT_CONFIRM",
            "symbol": normalize_symbol(symbol) if symbol else None,
            "content": None,
            "source": {"path": _SINGLE_STOCK_SOP_PATH, "sha256": None},
            "cannot_confirm": ["ISOLATED_SINGLE_STOCK_REPAIR_SOP_UNAVAILABLE"],
            "write_policy": "read_only", **workbench_native.SAFETY_FLAGS,
        }

    @router.get("/zero-to-history-high-position")
    def get_zero_to_history_high_position(date: str | None = Query(default=None),
                                          asof: str | None = Query(None), ts_code: str | None = Query(None),
                                          publication_id: str | None = None):
        if publication_id is not None and not native:
            raise workbench_revision_unavailable(asof or date)
        if native or asof is not None or ts_code is not None:
            try:
                requested_date = trade_date(asof or date) if (asof or date) else None
                if asof and date and trade_date(date) != requested_date:
                    raise ValueError("ASOF_DATE_CONFLICT")
            except ValueError as exc:
                raise HTTPException(422, "INVALID_ASOF_DATE") from exc
            symbol = stock_symbol(ts_code) if ts_code is not None else None
            if publication_id is not None and (requested_date is None or symbol is None):
                raise HTTPException(422, "POSITION_EXACT_DATE_AND_SYMBOL_REQUIRED")
            unavailable = {"status": "CANNOT_CONFIRM", "date": requested_date, "symbol": symbol,
                           "rows": [], "count": 0, "cannot_confirm": ["BOUND_POSITION_EVIDENCE_NOT_MATERIALIZED"]}
            if requested_date and symbol and not symbol.endswith(".HK"):
                # The frozen card's fixed archive date can be absent from a valid page generation.
                # A generic per-stock history entry cannot attest its frozen CSV and bindings.
                snapshot = None
                if native:
                    manifests = publication_index.native.manifests
                    try:
                        snapshot = manifests.resolve(publication_id) if publication_id is not None else manifests.active()
                    except PublicationUnavailable as exc:
                        raise workbench_revision_unavailable(requested_date) from exc
                lineage = {"publication_id": snapshot.publication_id} if snapshot else {}
                return {**unavailable, **lineage, "schema_version": "v4.research.zero_to_history_high_position.v1",
                        "ts_code": symbol, "asof": requested_date.replace("-", ""),
                        "source_asof": _POSITION25_EXPECTED_SOURCE["asof"],
                        "field": "zero_to_history_high_position_pct", "zero_to_history_high_position_pct": None,
                        "basis": None, "formula": "100 * close_D / max(high_t for t<=D)",
                        "metric_kind": "PRICE_INTERVAL_ZERO_TO_HISTORY_PCT; not empirical CDF",
                        "history_scope": "FULL_AVAILABLE_ACCEPTED_SAME_VINTAGE_PREFIX; NOT_CERTIFIED_LISTING_HISTORY",
                        "summary": "冻结来源未获核验。",
                        "source": dict(_POSITION25_EXPECTED_SOURCE), "source_attested": False,
                        "cannot_confirm": ["BOUND_POSITION25_FROZEN_ARTIFACT_UNAVAILABLE"],
                        "write_policy": "read_only", **workbench_native.SAFETY_FLAGS}
            if native and requested_date and symbol:
                reader = workflow_reads(publication_index, requested_date, publication_id)
                unavailable.update(reader.metadata)
                try:
                    lineage, _, position = reader.stock_evidence(symbol)
                except (ValueError, KeyError, TypeError):
                    position = None
                if position:
                    return {**position, **lineage, "status": "READY", "date": requested_date, "symbol": symbol,
                            "rows": [position], "count": 1}
            return unavailable
        target_date = date or (store.list_workbench_dates()[0] if store.list_workbench_dates() else "")
        rows = store.get_workbench_scores(target_date) if target_date else []
        return {"status": "READY" if rows else "EMPTY", "date": target_date, "rows": rows, "count": len(rows)}

    return router
