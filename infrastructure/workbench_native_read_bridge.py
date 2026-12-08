"""Read the A-share workbench from the verified local composite publication."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from collections.abc import Callable
from datetime import date
from functools import wraps
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from starlette.datastructures import QueryParams
from starlette.routing import Match


SOURCE_DATE = "2026-12-07"
OBSERVATION_DATE = "2026-12-08"
GENERATION = "aa6bbfe698847ed17bce8cc2396f879cbce49fa9a483268dce74f25bb33e58f7"
REVISION = "00f39957201813109be0988b1a029da63e6e619d9768bba02180f6bde7889412"
INPUT_SHA256 = "4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590"
PRODUCT_SHA256 = "fc6079a0af205984d3a0f1b8ad1aef545a4b9728c993b897856c9fd250fc5b5f"
LEGACY_OWNER_GENERATION = "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79"
_ROUTE_PREFIX = "/api/v4/research/workbench"
_WORKBENCH_DAY = "/days/{source_date}"
_EVENT_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
_NATIVE_DAY_ROUTES = frozenset({
    "/perfect-pattern",
    _WORKBENCH_DAY,
    _WORKBENCH_DAY + "/formula-daily-k/{symbol}",
    _WORKBENCH_DAY + "/f10/{symbol}",
    _WORKBENCH_DAY + "/single-research/{symbol}",
    _WORKBENCH_DAY + "/company/{symbol}",
    _WORKBENCH_DAY + "/context",
    _WORKBENCH_DAY + "/observations",
    _WORKBENCH_DAY + "/perfect-pattern",
    _WORKBENCH_DAY + "/perfect-pattern/original/{kind}",
})


def _iso_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _prospective_day(value: str) -> bool:
    return _iso_date(value) and value > SOURCE_DATE


class ExactSourceRoute(APIRoute):
    def matches(self, scope):
        match, child_scope = super().matches(scope)
        if match == Match.NONE:
            return match, child_scope
        source_date = child_scope["path_params"].get("source_date")
        if self.path.endswith("/perfect-pattern") and source_date is None:
            dates = QueryParams(scope["query_string"]).getlist("close_date")
            source_date = dates[0] if len(dates) == 1 else None
        if source_date != SOURCE_DATE and ("/perfect-pattern" in self.path or not _prospective_day(source_date)):
            return Match.NONE, {}
        return match, child_scope


def _read_release(path: Path, digest: str) -> dict:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("WORKBENCH_NATIVE_RELEASE_PATH_INVALID")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("WORKBENCH_NATIVE_RELEASE_SHA_MISMATCH")
    release = json.loads(raw)
    if (release.get("RESEARCH_ONLY") is not True or
            any(release.get(key) is not False for key in ("production_allowed", "buy_gate_updated", "orders_sent"))):
        raise ValueError("WORKBENCH_NATIVE_RELEASE_SAFETY_INVALID")
    return release


def _load_native_package(path: Path) -> None:
    package = "v4_core"
    root = path / "source" / "r16_v4_core"
    if not (root / package / "__init__.py").is_file():
        raise ValueError("WORKBENCH_NATIVE_READER_NOT_AVAILABLE")
    if package not in sys.modules:
        sys.path.append(str(root))
    reader = importlib.import_module(package)
    if Path(reader.__file__).resolve() != root / package / "__init__.py":
        raise ValueError("WORKBENCH_NATIVE_READER_RELEASE_CONFLICT")


def _verify_close_projection_reader(root: Path, source_files: dict) -> None:
    # The projection-aware native factory and Reader are part of the pinned release.
    for name in ("api/routes_workbench.py", "read_models/workbench_native.py"):
        relative = f"r16_v4_core/v4_core/{name}"
        source = root / "source" / relative
        if (source.resolve(strict=True) != source or
                sha256(source.read_bytes()).hexdigest() != source_files.get(relative)):
            raise ValueError("WORKBENCH_NATIVE_CLOSE_READER_SHA_MISMATCH")


def create_exact_workbench_router(
    release_path: Path, release_sha256: str, *, read_history: Callable[[], dict] | None = None,
    calendar_path: Path | None = None, calendar_sha256: str | None = None,
) -> APIRouter:
    release = _read_release(release_path, release_sha256)
    inputs = release["inputs"]
    projections = inputs.get("workbench_release_projections", {})
    if not isinstance(projections, dict):
        raise ValueError("WORKBENCH_RELEASE_PROJECTION_REGISTRATION_INVALID")
    if "close_prices" in projections:
        _verify_close_projection_reader(release_path.parent, release["source_files"])
    _load_native_package(release_path.parent)
    from v4_core.api.routes_sse import CompositeEventFeed, EventBus
    from v4_core.api.routes_workbench import build_workbench_router
    from v4_core.api.workflows import stock_symbol
    from v4_core.composite_manifest import PublicationUnavailable
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.contracts.workbench import SAFETY_FLAGS
    from v4_core.publication_index import PublicationIndex
    from v4_core.read_models.workbench_native import KIND, SLOT, bind_workbench, day_identity
    from v4_core.read_models.workbench_owner_evidence import WorkbenchOwnerEvidence

    root = Path(inputs["publication_root"])
    index = PublicationIndex(root, root.parent / "logs")
    calendar = None
    if calendar_path is not None or calendar_sha256 is not None:
        if (calendar_path is None or calendar_sha256 is None or not calendar_path.is_absolute()
                or calendar_path.resolve(strict=True) != calendar_path):
            raise ValueError("WORKBENCH_NATIVE_A_CALENDAR_PIN_INVALID")
        calendar = SessionCalendar.load(calendar_path, calendar_sha256, require_v2=True)
        index.native.enable_read_only_cache()
    owner_evidence = inputs["workbench_owner_evidence"]
    owner = WorkbenchOwnerEvidence(owner_evidence,
                                   release_path.parent / release["private_state_root"])
    feed = CompositeEventFeed(index.native)
    daily_suffix = f"/{KIND}/{SLOT}"

    def validate_observation(source_date, observation):
        if (calendar is None or calendar.session("A", source_date) is None
                or calendar.next_session("A", source_date).date != observation):
            raise PublicationUnavailable("WORKBENCH_NATIVE_A_SESSION_UNBOUND")

    def exact_identity():
        try:
            binding = bind_workbench(index.native, SOURCE_DATE, REVISION)
            if binding is None or binding.record["kind"] != KIND:
                raise ValueError("WORKBENCH_NATIVE_DAILY_UNAVAILABLE")
            identity = day_identity(binding.record, binding)
            if (identity["source_date"] != SOURCE_DATE or identity["observation_date"] != OBSERVATION_DATE
                    or identity["generation"] != GENERATION or identity["revision"] != REVISION
                    or identity["input_sha256"] != INPUT_SHA256
                    or identity["numeric_manifest"]["sha256"] != PRODUCT_SHA256):
                raise ValueError("WORKBENCH_NATIVE_DAILY_IDENTITY_MISMATCH")
            return binding
        except (ValueError, OSError) as error:
            raise HTTPException(409, "WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE") from error

    def prospective_binding(source_date, revision=None, *, head=None):
        # Resolve only composite pins. Native bind_workbench also accepts
        # owner-only legacy pins and D-1 pools, which cannot authorize this route.
        try:
            snapshot = head if head is not None else index.native.manifests.active()
            if revision is not None:
                snapshot = index.native.manifests.resolve(revision, head=snapshot)
            if snapshot is None or source_date + daily_suffix not in snapshot.references:
                raise PublicationUnavailable("WORKBENCH_DAILY_REFERENCE_UNBOUND")
            binding = bind_workbench(index.native, source_date, head=snapshot)
            if (binding is None or binding.requested_owner_id is not None
                    or binding.record["kind"] != KIND or binding.record["slot"] != SLOT):
                raise PublicationUnavailable("WORKBENCH_DAILY_REFERENCE_INVALID")
            identity = day_identity(binding.record, binding)
            if identity["source_date"] != source_date:
                raise PublicationUnavailable("WORKBENCH_DAILY_IDENTITY_INVALID")
            validate_observation(source_date, identity["observation_date"])
            return binding, identity
        except (ValueError, OSError, KeyError, TypeError) as error:
            raise HTTPException(409, "WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE") from error

    # The accepted exact routes use the native publication index for all data.
    # Provide only the path required by the router factory. No V4Store is opened.
    no_sqlite = SimpleNamespace(db_path=root / "v4_state.sqlite3")
    close_projection = {}
    if "close_prices" in projections:
        from v4_core.read_models.workbench_native import WorkbenchReleaseProjections

        close_projection["workbench_release_projections"] = WorkbenchReleaseProjections(
            release_path.parent, {"close_prices": projections["close_prices"]},
        )
    native = build_workbench_router(no_sqlite, index, native=True, default_ui_compat=True,
                                    workbench_owner_evidence=owner, **close_projection)
    router = APIRouter(route_class=ExactSourceRoute)

    def pin(endpoint, path: str):
        @wraps(endpoint)
        def read(**kwargs):
            source_date = kwargs.get("source_date") or kwargs.get("close_date")
            if source_date == SOURCE_DATE:
                if kwargs.get("revision") not in (None, GENERATION, REVISION):
                    raise HTTPException(409, "WORKBENCH_NATIVE_REVISION_UNAVAILABLE")
                binding = exact_identity()
            else:
                symbol = kwargs.get("symbol")
                if (kwargs.get("market", "A") != "A" or (symbol and stock_symbol(symbol).endswith(".HK"))):
                    raise HTTPException(422, "WORKBENCH_A_SHARE_SYMBOL_REQUIRED")
                binding, _ = prospective_binding(source_date, kwargs.get("revision"))
            kwargs["revision"] = binding.revision
            try:
                response = endpoint(**kwargs)
                if path.endswith("/single-research/{symbol}") and response.get("status") == "MATERIALIZED":
                    if response.get("owner_evidence"):
                        return {**response, "score_source": "NUMERIC_OWNER_SCORE"}
                    original = owner.score(binding.record, response["symbol"])
                    return {**response, "score_source": "PUBLISHED_FORMULA_SCORE",
                            "numeric_owner_score_status": (original or {}).get("status", "CANNOT_CONFIRM")}
                if path.endswith("/f10/{symbol}") and response.get("source_generation"):
                    # The old UI binds panels to the workbench generation.
                    # Keep the verified receipt's distinct generation as provenance.
                    record = binding.record
                    if (response.get("generation") != record["publication_id"]
                            or response.get("input_sha256") != record["input_sha256"]
                            or response.get("source_date") != record["trade_date"]):
                        raise HTTPException(409, "WORKBENCH_NATIVE_F10_IDENTITY_MISMATCH")
                    return {**response, "source_generation": record["publication_id"],
                            "owner_source_generation": response["source_generation"]}
                return response
            except PublicationUnavailable as error:
                raise HTTPException(409, "WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE") from error
        return read

    for route in native.routes:
        path = route.path.removeprefix(_ROUTE_PREFIX)
        if path in _NATIVE_DAY_ROUTES:
            endpoint = pin(route.endpoint, path)
            router.add_api_route(path, endpoint, methods=["GET"],
                                 response_class=route.response_class)

    if read_history is not None:
        owner_manifest = owner_evidence["days"][SOURCE_DATE]["numeric_manifest"]

        def history():
            native_days, gaps = [], []
            if calendar is not None:
                try:
                    head = index.native.manifests.active()
                except PublicationUnavailable:
                    head = None
                    gaps.append("WORKBENCH_NATIVE_HISTORY_UNAVAILABLE")
                if head is not None:
                    for key in head.references:
                        day = key.removesuffix(daily_suffix)
                        if day == key or not _prospective_day(day):
                            continue
                        try:
                            info = index.native.workbench_names(head, day)
                            if info is None:
                                raise PublicationUnavailable("WORKBENCH_DAILY_REFERENCE_INVALID")
                            observation = info["observation_date"]
                            validate_observation(day, observation)
                        except (ValueError, OSError, KeyError, TypeError):
                            gaps.append(f"{day}:WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE")
                            continue
                        native_days.append({"source_date": day, "observation_date": observation,
                                            "generation": info["publication_id"], "revision": head.publication_id,
                                            "observation_date_basis": "PINNED_NATIVE_SESSION_INPUT"})
            try:
                result = read_history()
            except HTTPException as error:
                if not native_days or error.status_code not in (404, 409, 503):
                    raise
                result = {"status": "PARTIAL", "days": [], **SAFETY_FLAGS}
                gaps.append("WORKBENCH_LEGACY_HISTORY_UNAVAILABLE")
            days = []
            gaps.extend(result.get("cannot_confirm") or [])
            legacy_prospective = set()
            for entry in result["days"]:
                if _prospective_day(entry["source_date"]):
                    legacy_prospective.add(entry["source_date"])
                    continue
                if (entry["source_date"] == SOURCE_DATE and entry["observation_date"] == OBSERVATION_DATE
                        and entry.get("revision") == LEGACY_OWNER_GENERATION
                        and entry.get("numeric_manifest") == owner_manifest):
                    try:
                        binding = exact_identity()
                    except HTTPException as error:
                        if error.status_code != 409 or error.detail != "WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE":
                            raise
                        gaps.append(f"{SOURCE_DATE}:{error.detail}")
                        continue
                    identity = day_identity(binding.record)
                    entry = {
                        **entry,
                        "revision": identity["generation"],
                        "numeric_manifest": identity["numeric_manifest"],
                        "legacy_owner_revision": entry["revision"],
                        "legacy_owner_numeric_manifest": entry["numeric_manifest"],
                    }
                days.append(entry)
            unbound_days = legacy_prospective.difference(entry["source_date"] for entry in native_days)
            gaps.extend(f"{day}:WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE" for day in sorted(unbound_days))
            if native_days:
                days.extend(native_days)
                days.sort(key=lambda entry: entry["source_date"], reverse=True)
                result = {**result, "revision_kind": "SOURCE_GENERATION_OR_NATIVE_COMPOSITE"}
            return {**result, "days": days, **({"cannot_confirm": list(dict.fromkeys(gaps))} if gaps else {})}

        router.add_api_route("/history", history, methods=["GET"], route_class_override=APIRoute)

    @router.get(_WORKBENCH_DAY + "/events")
    def events(request: Request, source_date: str, once: bool = False, revision: str | None = None):
        cursor = request.headers.get("last-event-id")
        try:
            if source_date == SOURCE_DATE:
                binding = exact_identity()
            else:
                binding, _ = prospective_binding(source_date, revision)
            event = feed.exact(binding.revision, source_date)
        except PublicationUnavailable as error:
            raise HTTPException(409, "WORKBENCH_NATIVE_EVENT_UNAVAILABLE") from error

        async def stream():
            if once or cursor != event["id"]:
                yield EventBus._format_sse(event)
            while not once and not await request.is_disconnected():
                await asyncio.sleep(15)
                yield ": connected\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers=_EVENT_HEADERS)

    return router


def configured_exact_workbench_router(*, read_history: Callable[[], dict] | None = None) -> APIRouter | None:
    path = os.environ.get("V4_8873_REPAIR_NATIVE_RELEASE")
    digest = os.environ.get("V4_8873_REPAIR_NATIVE_RELEASE_SHA256")
    if not (path or digest):
        return None
    if not (path and digest):
        raise ValueError("WORKBENCH_NATIVE_READ_RELEASE_INCOMPLETE")
    calendar = os.environ.get("V4_8873_REPAIR_A_CALENDAR")
    return create_exact_workbench_router(
        Path(path), digest, read_history=read_history,
        calendar_path=Path(calendar) if calendar else None,
        calendar_sha256=os.environ.get("V4_8873_REPAIR_A_CALENDAR_SHA256"),
    )
