"""Read the verified manager archive selected for the 18874 handoff."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from datetime import date

from fastapi import HTTPException

from v4_core.api.native_business_date import dated_directories, owner_now
from v4_core.api.workflows import manager_envelope
from v4_core.composite_manifest import read_json_file
from v4_core.contracts.workflows import SHA256, aware_timestamp


SAVED_DATE = "20261204"
SAVED_PHASE = "NEXT_DAY"
SAVED_RUN = "301a2b99f3a94ef5b15af3c20a450042"
SAVED_SHA = "419de3f5daa435e64e03a2e3c0a88d4420116ab8dd5944f4a02217533e4d7962"
SAVED_PRODUCT_SHA = "c13502c68cb5a1538147895f4e16a367a014a0d490c790c6ef51608134537054"
SAVED_BYTES = 1_404_933
SAVED_RELATIVE = Path("manager_saved") / SAVED_DATE / SAVED_PHASE / f"{SAVED_RUN}.json"
_ORIGIN = "HISTORICAL_SAVED"
_OWNER_PHASES = ("PREOPEN", "INTRADAY")
_OWNER_SNAPSHOT_LIMIT = 2 * 1024 * 1024
_OWNER_CATALOG_LIMIT = 64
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


def _read_owner_snapshot(root: Path, day: str, phase: str, indexed: dict, now):
    run = indexed["run_id"]
    if not isinstance(run, str) or re.fullmatch(r"[0-9a-f]{32}", run) is None:
        return None
    relative = Path("snapshots") / f"{run}.json"
    if (root / relative).stat().st_size > _OWNER_SNAPSHOT_LIMIT:
        return None
    body, file_sha = read_json_file(root, relative)
    product = body.pop("product_sha256")
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    context = body["context"]
    if (
        body.get("schema_version") != "v4.manager_workbench.v1"
        or body.get("run_id") != run
        or indexed != {"run_id": run, "product_sha256": product, "generated_at": body["generated_at"],
                       "input_sha256": body["input_sha256"]}
        or not isinstance(body["input_sha256"], str) or not SHA256.fullmatch(body["input_sha256"])
        or sha256((canonical + "\n").encode()).hexdigest() != product
        or context["target_date"] != day or context["phase"] != phase or context["market"] != "HK_CONNECT"
        or not aware_timestamp(context["cutoff"]) <= aware_timestamp(body["generated_at"])
            <= aware_timestamp(body["available_at"]) <= now
        or body["RESEARCH_ONLY"] is not True
        or any(body[key] is not False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))
    ):
        return None
    return {**body, "product_sha256": product, "source_sha256": file_sha}


def _owner_catalog(root: Path, day: str, now) -> list[tuple[str, dict]]:
    entries = []
    checked = 0
    for phase in _OWNER_PHASES:
        folder = root / "catalog" / day / phase
        if not folder.is_dir() or folder.resolve() != folder:
            continue
        for path in folder.iterdir():
            if path.suffix != ".json" or re.fullmatch(r"[0-9a-f]{32}", path.stem) is None:
                continue
            checked += 1
            if checked > _OWNER_CATALOG_LIMIT:
                raise ValueError("MANAGER_OWNER_CATALOG_LIMIT")
            try:
                indexed, _ = read_json_file(root, path.relative_to(root))
                if (indexed.get("run_id") == path.stem and SHA256.fullmatch(indexed.get("product_sha256", ""))
                        and aware_timestamp(indexed["generated_at"]) <= now):
                    entries.append((phase, indexed))
            except (OSError, ValueError, TypeError, KeyError):
                continue
    return sorted(entries, key=lambda entry: (
        aware_timestamp(entry[1]["generated_at"]), entry[1]["run_id"],
    ), reverse=True)


def _owner_pointer_matches(root: Path, day: str, phase: str, indexed: dict) -> bool:
    try:
        pointer, _ = read_json_file(root, Path("pointers") / day / f"{phase}.json")
    except (OSError, ValueError):
        return False
    return pointer == {key: indexed[key] for key in ("run_id", "product_sha256", "generated_at")}


def _owner_root(replay) -> Path:
    return replay.root.parent.parent / "com.lexi.v4.local/state/manager_workbench/manager_workbench"


def latest_native_manager_day(snapshot, through: str) -> str | None:
    references = snapshot.references if snapshot else {}
    return max((day for key in references for raw, kind, _ in (key.split("/"),)
                if kind == "manager" and (day := raw.replace("-", "")) <= through), default=None)


def select_latest_owner_manager(index, replay, phase: str | None = None):
    """Discover the last actual manager product for an unpinned default view."""
    if replay is None:
        return None
    today = owner_now(index).strftime("%Y%m%d")
    try:
        current = index.native.manifests.active()
    except (OSError, ValueError):
        return None
    latest_native = latest_native_manager_day(current, today)
    try:
        days = tuple(dated_directories(_owner_root(replay) / "catalog", today, compact=True))
    except (OSError, RuntimeError):
        return None
    for day in days:
        if latest_native and day <= latest_native:
            return None
        selected = select_current_owner_manager(index, replay, day, phase, None, None)
        if selected is not None:
            saved = selected[0]
            if saved["stocks"] or any(lane.get("state") in {"READY", "READY_EMPTY"} or lane.get("rows")
                                      for lane in saved["lanes"]):
                return selected
    return None


def select_current_owner_manager(index, replay, day: str, phase: str | None,
                                 run_id: str | None, publication_id: str | None):
    """Read an actual owner product for the exact date and optional immutable identity."""
    if (replay is None or not isinstance(day, str) or re.fullmatch(r"\d{8}", day) is None
            or (phase is not None and phase not in _OWNER_PHASES) or publication_id == SAVED_SHA):
        return None
    now = owner_now(index)
    try:
        calendar_day = date.fromisoformat(day)
    except ValueError:
        return None
    if calendar_day > now.date() or (publication_id is None and active_manager_present(index, day)):
        return None
    if publication_id is not None and not SHA256.fullmatch(publication_id):
        return None
    root = _owner_root(replay)
    try:
        catalog = _owner_catalog(root, day, now)
    except (OSError, ValueError):
        return None
    selected = None
    for kind, indexed in catalog:
        if (phase is not None and phase != kind) or (run_id is not None and indexed["run_id"] != run_id):
            continue
        if publication_id is not None:
            if indexed["product_sha256"] != publication_id:
                continue
        elif run_id is None and not _owner_pointer_matches(root, day, kind, indexed):
            continue
        try:
            selected = _read_owner_snapshot(root, day, kind, indexed, now)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if selected is not None:
            break
    if selected is None:
        return None
    # Freeze discovered versions at the selected immutable product's availability time.
    cutoff = aware_timestamp(selected["available_at"])
    versions = []
    for kind, indexed in catalog:
        if aware_timestamp(indexed["generated_at"]) > cutoff:
            continue
        try:
            saved = (selected if selected["run_id"] == indexed["run_id"]
                     else _read_owner_snapshot(root, day, kind, indexed, cutoff))
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if saved is not None:
            versions.append(_current_version(saved))
    return selected, versions, selected["product_sha256"]


def _current_version(saved: dict) -> dict:
    return {
        "origin": "NEW", "run_id": saved["run_id"], "phase": saved["context"]["phase"],
        "target_date": saved["context"]["target_date"], "recorded_at": saved["generated_at"],
        "generated_at": saved["generated_at"], "observed_at": saved["available_at"],
        "available_at": saved["available_at"], "product_sha256": saved["product_sha256"],
        "source_sha256": saved["source_sha256"], "publication_id": saved["product_sha256"],
        "execution_mode": "OWNER_NATURAL_READ_ONLY",
    }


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
                              decision: str | None = None, q: str | None = None,
                              owner_versions: list[dict] | None = None, current_pin: str | None = None) -> dict:
    current = owner_versions is not None
    version = _current_version(saved) if current else _version(saved)
    versions = owner_versions if current else [version]
    date = version["target_date"]
    item = {**version, "publication_id": current_pin if current else SAVED_SHA, "date": date, "status": "PARTIAL"}
    if history and current:
        return manager_envelope(item, {"date": date, "versions": versions}, status="READY")
    if history:
        entry = {"origin": "LEGACY", "target_date": SAVED_DATE, "phase": SAVED_PHASE,
                 "recorded_at": version["recorded_at"], "original_run_id": SAVED_RUN,
                 "original_schema": saved["schema_version"], "original_sha256": SAVED_SHA,
                 "verification": "VERIFIED"}
        return manager_envelope(item, {"date": SAVED_DATE, "versions": [entry]}, status="READY")
    lanes = {group["lane"]: group for group in saved["lanes"]}
    group = lanes.get(lane)
    counts_by_lane = {
        key: ({counter: None for counter in _COUNTERS}
              if current and value["state"] in {"NOT_RUN", "INPUT_MISSING", "CANNOT_CONFIRM"}
              else _counts(value["rows"]))
        for key, value in lanes.items()
    }
    context = {key: saved["context"][key] for key in (
        "market", "target_date", "phase", "cutoff", "trigger", "source_sessions", "rules_version",
    )}
    snapshot = {
        **version, "input_sha256": saved["input_sha256"], "context": context, "counts": saved["counts"],
        "lanes": [{**{key: value[key] for key in ("lane", "state", "coverage", "input_sha256", "run_id")},
                   "gaps": _gaps(value["gaps"]), "rows_count": len(value["rows"])} for value in lanes.values()],
        "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    }

    input_gaps = {}
    if current and group and lane == "OVERSOLD":
        lane_gaps = set(group["gaps"])
        missing_membership = "MONTHLY_CONNECT_MEMBERSHIP_UNVERIFIED" in lane_gaps
        for lane_row in group["rows"]:
            symbol = lane_row.get("symbol")
            if lane_row["decision"] != "UNASSESSED" or not symbol:
                continue
            flags = []
            if missing_membership and lane_row.get("reason") == "CONNECT_MEMBERSHIP_NOT_VERIFIED":
                flags.append("MONTHLY_CONNECT_MEMBERSHIP_UNVERIFIED")
            if f"TDXPY_EXACT_HISTORY_UNAVAILABLE:{symbol}" in lane_gaps:
                flags.append("TDXPY_EXACT_HISTORY_UNAVAILABLE")
            if flags:
                input_gaps[symbol] = flags
    allowed = {decision} if decision else {"SELECTED", "CONDITIONAL_WATCH"} if recommendations else None
    term = (q or "").strip().casefold()
    rows = []
    for row in saved["stocks"]:
        if ((lane and lane not in row["lane_decisions"])
                or (allowed is not None and row["decision"] not in allowed)
                or (term and not any(term in (row[field] or "").casefold() for field in ("symbol", "name")))):
            continue
        visible_row = {**{key: row[key] for key in _VISIBLE_STOCK_FIELDS}, "display_only": True}
        if current:
            visible_row["detail_unavailable_reason"] = "MANAGER_OWNER_NATIVE_STOCK_DETAIL_UNBOUND"
        if row["symbol"] in input_gaps:
            visible_row["evaluation_missing_inputs"] = input_gaps[row["symbol"]]
        rows.append(visible_row)
    visible = rows[offset:offset + limit]
    status = group["state"] if recommendations and group else "CANNOT_CONFIRM" if recommendations else "PARTIAL"
    gaps = group["gaps"] if group else saved["gaps"]
    data = {
        "snapshot": snapshot, "versions": versions, "stocks": visible,
        "counts": counts_by_lane.get(lane) if recommendations else saved["counts"],
        "recommendation_counts": counts_by_lane, "lane_state": status, "gaps": _gaps(gaps),
        "pagination": {"total": len(rows), "offset": offset, "limit": limit, "returned": len(visible)},
        "display_projection": {"display_only": True, "snapshot_hash_basis": "ORIGINAL_SAVED_SNAPSHOT"},
        "legacy": not current, "selection_identity": None, "evaluation_complete": None,
    }
    if input_gaps:
        data["evaluation_input_gaps"] = {
            "missing_input_count": len(input_gaps),
            "missing_connect_membership_count": sum("MONTHLY_CONNECT_MEMBERSHIP_UNVERIFIED" in value
                                                    for value in input_gaps.values()),
            "missing_exact_history_count": sum("TDXPY_EXACT_HISTORY_UNAVAILABLE" in value
                                              for value in input_gaps.values()),
        }
    return {**manager_envelope({**item, "status": status, "cannot_confirm": gaps}, data), **data}
