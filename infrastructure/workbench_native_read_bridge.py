"""Serve the verified 12/07 workbench from its existing local publication."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from collections.abc import Callable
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


class ExactSourceRoute(APIRoute):
    def matches(self, scope):
        match, child_scope = super().matches(scope)
        if match == Match.NONE:
            return match, child_scope
        source_date = child_scope["path_params"].get("source_date")
        if self.path.endswith("/perfect-pattern") and source_date is None:
            dates = QueryParams(scope["query_string"]).getlist("close_date")
            source_date = dates[0] if len(dates) == 1 else None
        if source_date != SOURCE_DATE:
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
    from v4_core.composite_manifest import PublicationUnavailable
    from v4_core.publication_index import PublicationIndex
    from v4_core.read_models.workbench_native import KIND, bind_workbench, day_identity
    from v4_core.read_models.workbench_owner_evidence import WorkbenchOwnerEvidence

    root = Path(inputs["publication_root"])
    index = PublicationIndex(root, root.parent / "logs")
    owner_evidence = inputs["workbench_owner_evidence"]
    owner = WorkbenchOwnerEvidence(owner_evidence,
                                   release_path.parent / release["private_state_root"])
    feed = CompositeEventFeed(index.native)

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
            if kwargs.get("revision") not in (None, GENERATION, REVISION):
                raise HTTPException(409, "WORKBENCH_NATIVE_REVISION_UNAVAILABLE")
            binding = exact_identity()
            kwargs["revision"] = REVISION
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
                    if (response.get("generation") != GENERATION or response.get("input_sha256") != INPUT_SHA256
                            or response.get("source_date") != SOURCE_DATE):
                        raise HTTPException(409, "WORKBENCH_NATIVE_F10_IDENTITY_MISMATCH")
                    return {**response, "source_generation": GENERATION,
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
            result = read_history()
            days = []
            exact_gap = None
            for entry in result["days"]:
                if (entry["source_date"] == SOURCE_DATE and entry["observation_date"] == OBSERVATION_DATE
                        and entry.get("revision") == LEGACY_OWNER_GENERATION
                        and entry.get("numeric_manifest") == owner_manifest):
                    try:
                        binding = exact_identity()
                    except HTTPException as error:
                        if error.status_code != 409 or error.detail != "WORKBENCH_NATIVE_EXACT_BINDING_UNAVAILABLE":
                            raise
                        exact_gap = f"{SOURCE_DATE}:{error.detail}"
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
            if exact_gap:
                return {**result, "days": days,
                        "cannot_confirm": [*(result.get("cannot_confirm") or []), exact_gap]}
            return {**result, "days": days}

        router.add_api_route("/history", history, methods=["GET"], route_class_override=APIRoute)

    @router.get(_WORKBENCH_DAY + "/events")
    def events(request: Request, source_date: str, once: bool = False):
        exact_identity()
        try:
            event = feed.exact(REVISION, source_date)
        except PublicationUnavailable as error:
            raise HTTPException(409, "WORKBENCH_NATIVE_EVENT_UNAVAILABLE") from error

        async def stream():
            if once or request.headers.get("last-event-id") != event["id"]:
                yield EventBus._format_sse(event)
            while not once and not await request.is_disconnected():
                await asyncio.sleep(15)
                yield ": connected\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return router


def configured_exact_workbench_router(*, read_history: Callable[[], dict] | None = None) -> APIRouter | None:
    path = os.environ.get("V4_8873_REPAIR_NATIVE_RELEASE")
    digest = os.environ.get("V4_8873_REPAIR_NATIVE_RELEASE_SHA256")
    if not (path or digest):
        return None
    if not (path and digest):
        raise ValueError("WORKBENCH_NATIVE_READ_RELEASE_INCOMPLETE")
    return create_exact_workbench_router(Path(path), digest, read_history=read_history)
