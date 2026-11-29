"""Serve the frozen r21 files on the dedicated, read-only loopback track."""
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import stat
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "act027_20261129/rollout/staged/runtime_source"
ZIP = ROOT / "act027_20261129/rollout/staged/v4_core_pure_r21_20261127.zip"
SHA256 = "37c9afc06d0ee280704c1fa8ed6f8bf75bd1f9776d2eff73e13047a0be617e49"
ZIP_PREFIX = ZIP.stem
HOST = "127.0.0.1"
PORT = 18874
IDENTITY_HEADER = b"x-v4-isolated-source-sha256"
FORBIDDEN_SEGMENTS = frozenset({
    "archive", "buy", "buy-gate", "collect", "dispatch", "ensure",
    "generate", "manual-collection", "order", "orders", "repair", "sync", "update",
})
SAFE_FLAGS = {
    "research_only": True, "production_allowed": False,
    "buy_gate_updated": False, "orders_sent": False,
}


def verify_source():
    if ZIP.is_symlink() or not ZIP.is_file() or sha256(ZIP.read_bytes()).hexdigest() != SHA256:
        raise ValueError("R21_SOURCE_ZIP_MISMATCH")
    expected = set()
    with ZipFile(ZIP) as archive:
        for entry in archive.infolist():
            parts = PurePosixPath(entry.filename).parts
            if (len(parts) < 2 or parts[0] != ZIP_PREFIX or ".." in parts
                    or entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("R21_SOURCE_ZIP_MEMBER_INVALID")
            relative = Path(*parts[1:])
            member = SOURCE / relative
            if (relative in expected or not member.is_file() or member.resolve() != member
                    or archive.read(entry) != member.read_bytes()):
                raise ValueError(f"R21_SOURCE_MEMBER_MISMATCH:{relative}")
            expected.add(relative)
    actual = set()
    for path in SOURCE.rglob("*"):
        if path.is_symlink():
            raise ValueError("R21_SOURCE_SYMLINK")
        if path.is_file():
            actual.add(path.relative_to(SOURCE))
    if len(expected) != 68 or actual != expected:
        raise ValueError("R21_SOURCE_INVENTORY_MISMATCH")
    return len(expected)


def validate_runtime():
    count = verify_source()
    home, dist, panel = ROOT / "home", ROOT / "frontend" / "dist", ROOT / "static" / "research-panel"
    for folder in (home, home / "data", home / "logs", dist, panel):
        if not folder.is_dir() or folder.resolve() != folder:
            raise ValueError(f"R21_ISOLATION_PATH_INVALID:{folder.relative_to(ROOT)}")
    for path in (dist / "index.html", dist / "daily-research-command" / "index.html", panel / "workbench.html"):
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"R21_FRONTEND_ENTRY_MISSING:{path.relative_to(ROOT)}")
    for path in (home / "data" / "v4_state.sqlite3", home / "data" / "bars",
                 home / "data" / "v4_state.sqlite3-wal", home / "data" / "v4_state.sqlite3-shm"):
        if path.resolve() != path:
            raise ValueError(f"R21_RUNTIME_PATH_ESCAPES:{path.relative_to(ROOT)}")
    return home, dist, panel, count


class ReadOnlyTrack:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        path_parts = frozenset(scope["path"].lower().split("/"))
        host_headers = [value for name, value in scope["headers"] if name.lower() == b"host"]
        if len(host_headers) != 1 or host_headers[0].lower() not in (
            b"127.0.0.1:18874", b"localhost:18874",
        ):
            status, reason = 400, "R21_LOOPBACK_HOST_ONLY"
        elif method not in ("GET", "HEAD"):
            status, reason = 405, "R21_READ_ONLY_METHOD"
        elif path_parts & FORBIDDEN_SEGMENTS:
            status, reason = 403, "R21_OPERATION_DISABLED"
        else:
            async def send_identified(message):
                if message["type"] == "http.response.start":
                    headers = [*message.get("headers", []), (IDENTITY_HEADER, SHA256.encode()),
                               (b"content-security-policy", b"connect-src 'self'")]
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_identified)
            return
        payload = json.dumps({"status": "DISABLED", "reason": reason, **SAFE_FLAGS}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"allow", b"GET, HEAD"),
        ]})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else payload})


def main():
    home, dist, panel, count = validate_runtime()
    sys.path.insert(0, str(SOURCE))
    import v4_core
    from v4_core.api.app import create_app
    from v4_core.config import V4Config
    import uvicorn

    if Path(v4_core.__file__).resolve().parent != SOURCE / "v4_core":
        raise RuntimeError("R21_WRONG_IMPORT_ROOT")
    data = home / "data"
    config = V4Config(
        base_dir=home, data_dir=data, db_path=data / "v4_state.sqlite3",
        bars_dir=data / "bars", logs_dir=home / "logs", api_host=HOST, api_port=PORT,
    )
    app = create_app(config=config, web_dist=dist, research_panel_root=panel)
    print(json.dumps({"track": "r21_isolated_readonly", "host": HOST, "port": PORT,
                      "source_sha256": SHA256, "source_files": count, **SAFE_FLAGS}), flush=True)
    from content_projection.read_overlay import ContentProjection
    from content_projection.annotated_workbench_reads import AnnotatedWorkbenchReads
    from content_projection.followup_f10_reads import F10ReferenceReads
    from content_projection.bounded_event_stream import BoundedIsolationEvents
    from content_projection.manager_owner_reads import ManagerOwnerReads
    reads = F10ReferenceReads(AnnotatedWorkbenchReads(ContentProjection(app, data, dist), ROOT))
    reads = BoundedIsolationEvents(reads, app.state.event_bus)
    reads = ManagerOwnerReads(reads)
    uvicorn.run(ReadOnlyTrack(reads), host=HOST, port=PORT, proxy_headers=False, access_log=False,
                ws="none", server_header=False)


if __name__ == "__main__":
    main()
