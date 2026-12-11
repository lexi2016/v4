"""Pure V4 modular FastAPI app on port 8873 with 4-domain consolidated routers & cold-start SSE replay."""
from __future__ import annotations

from asyncio import Semaphore
from functools import lru_cache
from hashlib import file_digest
from html.parser import HTMLParser
import os
import re
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from v4_core.api.mapping_catalog import FrozenMappingCatalog
from v4_core.api.navigation_bundle import NavigationBundle
from v4_core.read_models.scheduler_registration import SchedulerRegistration
from v4_core.api.routes_research import build_research_router
from v4_core.api.routes_review import build_review_router
from v4_core.api.routes_sse import EventBus, build_sse_router
from v4_core.api.routes_stage import build_stage_router
from v4_core.api.routes_top200 import build_top200_router
from v4_core.api.routes_workbench import build_workbench_router
from v4_core.api.workflows import build_workflow_router
from v4_core.composite_manifest import PublicationUnavailable, sealed_file_identity
from v4_core.config import V4Config
from v4_core.contracts.workflows import ALIASES, SHA256
from v4_core.read_cache import ReadCache
from v4_core.read_models.same_source_replay import SameSourceReplay
from v4_core.read_models.workbench_native import WorkbenchReleaseProjections
from v4_core.read_models.workbench_owner_evidence import WorkbenchOwnerEvidence
from v4_core.storage.db import V4Store
from v4_core.publication_index import PublicationIndex
from v4_core.publications import NativePublications

class _ArchiveReadBudget:
    """Keep finite HTTP/1.1 archive reads within the worker's memory budget."""
    _heavy_reads = {
        "/api/v4/preselection-pools",
        "/api/v4/workbench/stage",
        "/api/v4/tasks/status",
        "/api/v4/workbench/stage-batch",
        "/api/v4/research/a-share/top200-hit",
        "/api/v4/research/workbench/perfect-pattern",
        "/api/v4/research/workbench/days",
        # The homepage opens these alongside a pool and two stage reads.
        "/api/v1/runs/date-list",
        "/api/v4/research/wechat/materials/mentions",
        "/api/v4/runtime-graph/frontend-build",
    }
    _daily_routes = ("/api/v4/manager-workbench/days/", "/api/v4/research/workbench/days/")

    def __init__(self, app):
        self.app = app
        self.budget = Semaphore(1)

    async def __call__(self, scope, receive, send):
        archive_send = send
        if scope["type"] == "http":
            if scope["method"] not in {"GET", "HEAD"}:
                response = PlainTextResponse("read-only archive replay", status_code=405)
                await response(scope, receive, send)
                return
            if scope.get("http_version") == "1.1":
                async def archive_send(message):
                    if message["type"] == "http.response.start":
                        headers = message.get("headers", ())
                        event_stream = any(
                            name.lower() == b"content-type" and
                            value.split(b";", 1)[0].strip().lower() == b"text/event-stream"
                            for name, value in headers
                        )
                        if not event_stream:
                            headers = [(name, value) for name, value in headers if name.lower() != b"connection"]
                            message = {**message, "headers": [*headers, (b"connection", b"close")]}
                    await send(message)

            path = scope["path"]
            daily_detail = any(path.startswith(prefix) and "/" not in path[len(prefix):]
                               for prefix in self._daily_routes)
            if path in self._heavy_reads or daily_detail:
                async with self.budget:
                    await self.app(scope, receive, archive_send)
                return
        await self.app(scope, receive, archive_send)


DEFAULT_WORKBENCH_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>V4 Research Workbench</title></head>
<body>
  <h1>V4 Research Workbench</h1>
  <p>Endpoints: /api/v4/research/workbench/days/{source_date}, /top200, /events</p>
</body>
</html>"""

_PANEL_ASSET_SUFFIXES = frozenset({".js", ".mjs", ".css", ".svg", ".png", ".webp", ".ico", ".woff2"})
_PANEL_HTML_ASSETS = frozenset({"legacy-daily.html"})


# Vite/Rollup emits an eight-character base64url fingerprint under /assets.
_VITE_FINGERPRINT = re.compile(r"-[A-Za-z0-9_-]{8}\.[^.]+$")


class _RevalidatingAssets(StaticFiles):
    def __init__(self, *, fingerprinted=False, **kwargs):
        super().__init__(**kwargs)
        self.fingerprinted = fingerprinted

    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        if not self.fingerprinted or not _VITE_FINGERPRINT.search(Path(scope["path"]).name):
            response.headers["Cache-Control"] = "no-cache"
        return response


class _OriginalPanelAssets(_RevalidatingAssets):
    def lookup_path(self, path: str):
        if Path(path).suffix.lower() not in _PANEL_ASSET_SUFFIXES and path not in _PANEL_HTML_ASSETS:
            return "", None
        return super().lookup_path(path)


def _read_html_or_default(path: Path | None, fallback: str) -> str:
    if path and path.exists():
        return path.read_text(encoding="utf-8")
    return fallback


class _FrontendEntry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and attributes.get("type") == "module" and attributes.get("src"):
            self.scripts.append(attributes["src"])


@lru_cache(maxsize=8)
def _verified_frontend_asset(index, bundle, script_path, digest, index_identity, bundle_identity):
    entry = _FrontendEntry()
    entry.feed(index.read_text(encoding="utf-8"))
    if entry.scripts != [script_path]:
        return False
    with bundle.open("rb") as target:
        return file_digest(target, "sha256").hexdigest() == digest


def _frontend_build(dist, facts, navigation_bundle=None):
    if (dist is None or not facts or facts.get("status") != "MANIFEST_EXECUTION_FILES_VERIFIED"
            or facts.get("pid") != os.getpid()):
        return None
    path, digest, seal, commit = (facts.get(key) for key in (
        "script_path", "bundle_sha256", "release_manifest_sha256", "candidate_commit_sha",
    ))
    if (not isinstance(path, str) or not re.fullmatch(r"/assets/[A-Za-z0-9_.-]+[.]js", path)
            or any(not isinstance(v, str) or not SHA256.fullmatch(v) for v in (digest, seal))
            or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit)):
        return None
    root = dist.absolute()
    bundle = root / path.lstrip("/")
    index = root / "index.html"
    try:
        index_identity = sealed_file_identity(root, index)
        bundle_identity = sealed_file_identity(root, bundle)
        if not _verified_frontend_asset(index, bundle, path, digest, index_identity, bundle_identity):
            return None
    except (OSError, UnicodeError, PublicationUnavailable):
        return None
    if navigation_bundle is not None:
        path = navigation_bundle.path
        digest = navigation_bundle.sha256
    identity = {"status": "VERIFIED", "script_path": path, "bundle_sha256": digest,
                "api_manifest_sha256": seal, "api_release_id": commit[:12]}
    if facts.get("serving_role") in {"ISOLATED_READ_ONLY_ARCHIVE_18874", "LIVE_READONLY_18874"}:
        identity.update({key: facts[key] for key in (
            "serving_role", "process_status", "pid", "process_started_at", "candidate_commit_sha",
            "release_manifest_sha256", "production_switch", "content_projection", "RESEARCH_ONLY",
            "production_allowed", "buy_gate_updated", "orders_sent",
        )})
    return identity


def create_app(
    config: V4Config | None = None,
    bus: EventBus | None = None,
    web_dist: Path | None = None,
    research_panel_root: Path | None = None,
    publication_index: PublicationIndex | None = None,
    sop_root: Path | None = None,
    default_ui_compat: bool = False,
    runtime_identity: dict | None = None,
    scheduler_registration: SchedulerRegistration | dict | None = None,
    same_source_replay: SameSourceReplay | None = None,
    read_only_replay: bool = False,
    workbench_owner_evidence: WorkbenchOwnerEvidence | None = None,
    workbench_release_projections: WorkbenchReleaseProjections | None = None,
    mapping_catalog: FrozenMappingCatalog | None = None,
    owner_research_peripherals: bool = False,
    navigation_bundle: NavigationBundle | None = None,
) -> FastAPI:
    cfg = config or V4Config.from_env()
    if default_ui_compat and (not cfg.native_workflows or (publication_index and publication_index.reference)):
        raise ValueError("DEFAULT_UI_COMPAT_REQUIRES_ISOLATED_NATIVE_BACKEND")
    replay_allowed = (
        cfg.api_host == "127.0.0.1" and cfg.api_port == 18874 and cfg.native_workflows
        and default_ui_compat and read_only_replay
    )
    if same_source_replay is not None and not replay_allowed:
        raise ValueError("SAME_SOURCE_REPLAY_REQUIRES_EXPLICIT_READ_ONLY_18874")
    if workbench_owner_evidence is not None and not replay_allowed:
        raise ValueError("WORKBENCH_OWNER_EVIDENCE_REQUIRES_EXPLICIT_READ_ONLY_18874")
    if workbench_release_projections is not None and not replay_allowed:
        raise ValueError("WORKBENCH_RELEASE_PROJECTIONS_REQUIRE_EXPLICIT_READ_ONLY_18874")
    if mapping_catalog is not None and not replay_allowed:
        raise ValueError("FROZEN_MAPPING_CATALOG_REQUIRES_EXPLICIT_READ_ONLY_18874")
    if owner_research_peripherals and not replay_allowed:
        raise ValueError("OWNER_RESEARCH_PERIPHERALS_REQUIRES_EXPLICIT_READ_ONLY_18874")
    if read_only_replay and (same_source_replay is None or not replay_allowed):
        raise ValueError("READ_ONLY_REPLAY_REQUIRES_EXPLICIT_18874_ADAPTER")
    if navigation_bundle is not None and not read_only_replay:
        raise ValueError("NAVIGATION_BUNDLE_REQUIRES_READ_ONLY_18874")
    cfg.ensure_dirs()
    store = V4Store(cfg.db_path)
    event_bus = bus or EventBus(store=store)
    if event_bus.store is None:
        event_bus.store = store

    dist_dir = web_dist
    if dist_dir is None and os.environ.get("V4_WEB_DIST"):
        dist_dir = Path(os.environ["V4_WEB_DIST"])
    panel_dir = research_panel_root
    if panel_dir is None and os.environ.get("V4_RESEARCH_PANEL_ROOT"):
        panel_dir = Path(os.environ["V4_RESEARCH_PANEL_ROOT"])

    app = FastAPI(title="V4 Core Research API", version="4.0.0")
    app.state.config = cfg
    app.state.store = store
    app.state.event_bus = event_bus
    app.state.read_only_replay = read_only_replay
    index = publication_index or PublicationIndex(cfg.data_dir, cfg.logs_dir)
    app.state.publication_index = index
    native = cfg.native_workflows and not index.reference
    app.state.runtime_identity = runtime_identity if default_ui_compat else None
    app.state.frontend_build_identity = lambda: _frontend_build(dist_dir, app.state.runtime_identity, navigation_bundle)
    app.state.scheduler_registration = scheduler_registration if default_ui_compat else None

    pool_pages_cache = None
    if read_only_replay:
        pool_pages_cache = ReadCache.configured(
            "POOL", budget_bytes=4 * 1024**2, entry_bytes=2 * 1024**2, max_entries=8,
        )
        if isinstance(index.native, NativePublications):
            index.native.enable_read_only_cache(
                record_cache=ReadCache.configured(
                    "RECORD", budget_bytes=0, entry_bytes=512 * 1024, max_entries=40,
                ),
                projection_cache=ReadCache.configured(
                    "PROJECTION", budget_bytes=2 * 1024**2, entry_bytes=1024**2, max_entries=256,
                ),
            )
            index.native.manifests.set_read_cache(ReadCache.configured(
                "COMPOSITE", budget_bytes=4 * 1024**2, entry_bytes=1024**2, max_entries=256,
            ))

            @app.get("/api/v4/runtime/read-cache", include_in_schema=False)
            def runtime_read_cache():
                return {**index.native.read_cache_stats(), "pool": pool_pages_cache.stats()}
        app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=4)

        # Wrap the response middleware so the budget covers socket backpressure.
        app.add_middleware(_ArchiveReadBudget)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "mode": "v4_core_single_root", "version": "4.0.0", "port": cfg.api_port}

    if default_ui_compat:
        @app.api_route("/research-panel", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/research-panel/", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/research-panel/index.html", methods=["GET", "HEAD"], include_in_schema=False)
        def research_panel_entry(request: Request):
            target = "/research-panel/workbench.html"
            if query := request.url.query:
                target = f"{target}?{query}"
            return RedirectResponse(target, status_code=307, headers={"Cache-Control": "no-store"})

    @app.get("/research-panel/workbench.html", response_class=HTMLResponse)
    def research_panel_workbench_page(source_date: str | None = None, observation_date: str | None = None):
        panel_page = panel_dir / "workbench.html" if panel_dir else None
        if default_ui_compat and panel_page and panel_page.resolve() != panel_page.absolute():
            panel_page = None
        html = _read_html_or_default(panel_page, DEFAULT_WORKBENCH_HTML)
        return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})

    if navigation_bundle is not None:
        @app.api_route(navigation_bundle.path, methods=["GET", "HEAD"], include_in_schema=False)
        def navigation_entry_script():
            return Response(navigation_bundle.body, media_type="application/javascript",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get("/", response_class=HTMLResponse)
    def root_page():
        if navigation_bundle is not None:
            return HTMLResponse(navigation_bundle.index, headers={"Cache-Control": "no-cache"})
        html = _read_html_or_default(
            dist_dir / "index.html" if dist_dir else None,
            "<!doctype html><html><head><meta charset='utf-8'><title>V4</title></head><body><h1>V4 Core 8873</h1></body></html>",
        )
        return HTMLResponse(content=html, headers={"Cache-Control": "no-cache"})

    def stock_research_entry(request: Request):
        params = {key: request.query_params[key] for key in ("source_date", "observation_date", "symbol")
                  if key in request.query_params}
        raw_date = request.query_params.get("date", "")
        if len(raw_date) == 8 and raw_date.isascii() and raw_date.isdigit() and "source_date" not in params:
            params["source_date"] = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
        query = params if {"source_date", "observation_date"} & params.keys() else {"mode": "current", **params}
        return RedirectResponse(f"/research-panel/workbench.html?{urlencode(query)}")

    def review_entry(request: Request):
        params = {"view": "review"}
        if requested := request.query_params.get("date"):
            params["date"] = requested
        return RedirectResponse(f"/?{urlencode(params)}")

    default_entries = {"stock": stock_research_entry, "review": review_entry}
    for alias, role in ALIASES.items():
        handler = default_entries.get(role, root_page) if default_ui_compat else root_page
        for target in (alias, f"{alias}/", f"{alias}/index.html"):
            app.add_api_route(target, handler, methods=["GET"], include_in_schema=False)

    @app.get("/manager-selection/", response_class=HTMLResponse)
    @app.get("/manager-selection/index.html", response_class=HTMLResponse)
    def manager_selection_page():
        html = _read_html_or_default(
            dist_dir / "manager-selection" / "index.html" if dist_dir else None,
            "<!doctype html><html><head><meta charset='utf-8'><title>经理工作台</title></head><body><h1>经理工作台</h1></body></html>",
        )
        return HTMLResponse(content=html, headers={"Cache-Control": "no-cache"})

    @app.get("/daily-research-command/", response_class=HTMLResponse)
    @app.get("/daily-research-command/index.html", response_class=HTMLResponse)
    def daily_research_command_page():
        html = _read_html_or_default(
            dist_dir / "daily-research-command" / "index.html" if dist_dir else None,
            "<!doctype html><html><head><meta charset='utf-8'><title>全天研究指挥台</title></head><body><h1>全天研究指挥台</h1></body></html>",
        )
        return HTMLResponse(content=html, headers={"Cache-Control": "no-cache"})

    if default_ui_compat and cfg.api_host == "127.0.0.1" and cfg.api_port == 18874:
        @app.api_route("/preview/research-lane.html", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/preview/research-lane.css", methods=["GET", "HEAD"], include_in_schema=False)
        def research_lane_preview(request: Request):
            if dist_dir is None:
                raise HTTPException(404, "RESEARCH_LANE_PREVIEW_ASSET_UNAVAILABLE")
            root = dist_dir.absolute()
            asset = root / request.url.path.lstrip("/")
            try:
                sealed_file_identity(root, asset)
            except (OSError, PublicationUnavailable) as error:
                raise HTTPException(404, "RESEARCH_LANE_PREVIEW_ASSET_UNAVAILABLE") from error
            return FileResponse(asset, headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    # Register the two fixed dashboard paths before the grouped routes.
    # Their first request then avoids materializing unrelated route contexts.
    research_router = build_research_router(store, index, native=native, dashboard_router=(
        app.router if default_ui_compat else None
    ), same_source_replay=same_source_replay, mapping_catalog=mapping_catalog,
        owner_research_peripherals=owner_research_peripherals)

    # Four consolidated pure-V4 domain routers (92 kept URLs; pure V4 namespace only; 6 pruned routes excluded)
    app.include_router(build_workbench_router(store, index, native=native, default_ui_compat=default_ui_compat,
                                              workbench_owner_evidence=workbench_owner_evidence,
                                              workbench_release_projections=workbench_release_projections,
                                              read_only_replay=read_only_replay))
    app.include_router(build_top200_router(store, index if default_ui_compat else None))
    app.include_router(build_sse_router(event_bus, store=store, publication_index=index if native else None))
    docs = sop_root or Path(os.environ.get("V4_SOP_ROOT", Path(__file__).resolve().parents[3] / "docs"))
    app.include_router(build_stage_router(store, index, native=native, default_ui_compat=default_ui_compat,
                                          same_source_replay=same_source_replay, pool_pages_cache=pool_pages_cache))
    app.include_router(research_router)
    app.include_router(build_review_router(store, index, native=native, sop_root=docs.resolve(),
                                           default_ui_compat=default_ui_compat, same_source_replay=same_source_replay))
    app.include_router(build_workflow_router(index, store))

    if panel_dir and panel_dir.is_dir():
        panel_assets = _OriginalPanelAssets if default_ui_compat else StaticFiles
        app.mount("/research-panel", panel_assets(directory=panel_dir), name="research-panel")

    if dist_dir and (dist_dir / "assets").is_dir():
        assets = (_RevalidatingAssets(directory=dist_dir / "assets", fingerprinted=True)
                  if default_ui_compat else StaticFiles(directory=dist_dir / "assets"))
        app.mount("/assets", assets, name="assets")

    return app
