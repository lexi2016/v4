"""Read the verified manager archive selected for the 18874 handoff."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from fastapi import HTTPException

from v4_core.api.workflows import manager_envelope


SAVED_DATE = "20261204"
SAVED_PHASE = "NEXT_DAY"
SAVED_RUN = "301a2b99f3a94ef5b15af3c20a450042"
SAVED_SHA = "419de3f5daa435e64e03a2e3c0a88d4420116ab8dd5944f4a02217533e4d7962"
SAVED_PRODUCT_SHA = "c13502c68cb5a1538147895f4e16a367a014a0d490c790c6ef51608134537054"
SAVED_BYTES = 1_404_933
SAVED_RELATIVE = Path("manager_saved") / SAVED_DATE / SAVED_PHASE / f"{SAVED_RUN}.json"
_ORIGIN = "HISTORICAL_SAVED"
_VISIBLE_STOCK_FIELDS = (
    "market", "symbol", "name", "decision", "lane_decisions", "reasons",
    "conditions", "invalidation_conditions", "risks", "evidence_ids",
)
_COUNTERS = {
    "selected": "SELECTED", "watch": "CONDITIONAL_WATCH", "unassessed": "UNASSESSED",
    "not_selected": "NOT_SELECTED", "observation_only": "OBSERVATION_ONLY",
}


def archived_manager_selector(run_id: str | None, publication_id: str | None) -> bool:
    return bool(publication_id == SAVED_SHA or (run_id and re.fullmatch(r"[0-9a-f]{32}", run_id)))


def active_manager_present(index, day: str) -> bool:
    # Native releases keep their normal precedence for the default manager view.
    try:
        current = index.native.manifests.active()
    except (OSError, ValueError):
        return True
    prefix = f"{day[:4]}-{day[4:6]}-{day[6:]}/manager/"
    return bool(current and any(key.startswith(prefix) for key in current.references))


def open_archived_manager(data: Path, day: str, phase: str | None = None,
                          run_id: str | None = None, publication_id: str | None = None) -> dict | None:
    if (day != SAVED_DATE or phase not in (None, SAVED_PHASE) or run_id not in (None, SAVED_RUN)
            or publication_id not in (None, SAVED_SHA)):
        return None
    path = data / SAVED_RELATIVE
    try:
        if path.resolve() != path:
            return None
        with path.open("rb") as stream:
            raw = stream.read(SAVED_BYTES + 1)
        if len(raw) != SAVED_BYTES or sha256(raw).hexdigest() != SAVED_SHA:
            return None
        body = json.loads(raw)
        product_sha = body.pop("product_sha256")
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if product_sha != SAVED_PRODUCT_SHA or sha256((canonical + "\n").encode()).hexdigest() != product_sha:
            return None
        context = body["context"]
        if (body["schema_version"] != "v4.manager_workbench.v1" or body["run_id"] != SAVED_RUN
                or context["target_date"] != day or context["phase"] != SAVED_PHASE or context["market"] != "HK_CONNECT"
                or body["RESEARCH_ONLY"] is not True or any(body[key] is not False for key in (
                    "production_allowed", "buy_gate_updated", "orders_sent"))):
            return None
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return {**body, "product_sha256": product_sha}


def require_archived_manager(index, day: str, phase: str | None, run_id: str | None,
                             publication_id: str | None) -> dict:
    saved = open_archived_manager(index.data, day, phase, run_id, publication_id)
    if saved is None:
        raise HTTPException(404, "HISTORICAL_MANAGER_RUN_UNAVAILABLE")
    return saved


def select_archived_manager(index, day: str, phase: str | None, run_id: str | None,
                            publication_id: str | None) -> dict | None:
    if archived_manager_selector(run_id, publication_id):
        return require_archived_manager(index, day, phase, run_id, publication_id)
    if (day == SAVED_DATE and run_id is None and publication_id is None
            and not active_manager_present(index, day)):
        return open_archived_manager(index.data, day, phase)
    return None


def _gaps(values: list[str]) -> list[dict]:
    return [{"code": value} for value in values]


def _counts(rows: list[dict]) -> dict:
    return {key: sum(row["decision"] == decision for row in rows) for key, decision in _COUNTERS.items()}


def _version(saved: dict) -> dict:
    return {"origin": _ORIGIN, "run_id": SAVED_RUN, "phase": SAVED_PHASE, "target_date": SAVED_DATE,
            "recorded_at": saved["generated_at"], "generated_at": saved["generated_at"],
            "observed_at": saved["available_at"], "available_at": saved["available_at"],
            "product_sha256": SAVED_PRODUCT_SHA, "source_sha256": SAVED_SHA}


def archived_manager_response(saved: dict, *, lane: str | None = None, recommendations: bool = False,
                              history: bool = False, offset: int = 0, limit: int = 100,
                              decision: str | None = None, q: str | None = None) -> dict:
    version = _version(saved)
    item = {**version, "publication_id": SAVED_SHA, "date": SAVED_DATE, "status": "PARTIAL"}
    if history:
        entry = {"origin": "LEGACY", "target_date": SAVED_DATE, "phase": SAVED_PHASE,
                 "recorded_at": version["recorded_at"], "original_run_id": SAVED_RUN,
                 "original_schema": saved["schema_version"], "original_sha256": SAVED_SHA,
                 "verification": "VERIFIED"}
        return manager_envelope(item, {"date": SAVED_DATE, "versions": [entry]}, status="READY")
    lanes = {group["lane"]: group for group in saved["lanes"]}
    group = lanes.get(lane)
    counts_by_lane = {key: _counts(value["rows"]) for key, value in lanes.items()}
    context = {key: saved["context"][key] for key in (
        "market", "target_date", "phase", "cutoff", "trigger", "source_sessions", "rules_version",
    )}
    snapshot = {
        **version, "input_sha256": saved["input_sha256"], "context": context, "counts": saved["counts"],
        "lanes": [{**{key: value[key] for key in ("lane", "state", "coverage", "input_sha256", "run_id")},
                   "gaps": _gaps(value["gaps"]), "rows_count": len(value["rows"])} for value in lanes.values()],
        "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    }

    allowed = {decision} if decision else {"SELECTED", "CONDITIONAL_WATCH"} if recommendations else None
    term = (q or "").strip().casefold()
    rows = []
    for row in saved["stocks"]:
        if ((lane and lane not in row["lane_decisions"])
                or (allowed is not None and row["decision"] not in allowed)
                or (term and not any(term in (row[field] or "").casefold() for field in ("symbol", "name")))):
            continue
        rows.append({**{key: row[key] for key in _VISIBLE_STOCK_FIELDS}, "display_only": True})
    visible = rows[offset:offset + limit]
    status = group["state"] if recommendations else "PARTIAL"
    gaps = group["gaps"] if group else saved["gaps"]
    data = {
        "snapshot": snapshot, "versions": [version], "stocks": visible,
        "counts": counts_by_lane.get(lane) if recommendations else saved["counts"],
        "recommendation_counts": counts_by_lane, "lane_state": status, "gaps": _gaps(gaps),
        "pagination": {"total": len(rows), "offset": offset, "limit": limit, "returned": len(visible)},
        "display_projection": {"display_only": True, "snapshot_hash_basis": "ORIGINAL_SAVED_SNAPSHOT"},
        "legacy": True, "selection_identity": None, "evaluation_complete": None,
    }
    return {**manager_envelope({**item, "status": status, "cannot_confirm": gaps}, data), **data}
