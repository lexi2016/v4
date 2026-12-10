"""Closed-response and constrained module admissions for the controlled browser gate."""
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from time import monotonic

import pytest

from v4_core.runner.preopen_board_gate import _GateReadBroker, _read_http


class Response(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        raw = b'{"status":"BOUND"}'
        self.send_response(200)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw) + (8 if self.path == "/short" else 0)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_):
        pass


@pytest.fixture
def local_port():
    with HTTPServer(("127.0.0.1", 0), Response) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join(timeout=5)


def test_close_delimited_bound_response_reaches_browser(local_port):
    code, headers, data = _read_http("GET", "/", monotonic() + 3, port=local_port)
    assert code == 200
    assert headers == {"content-type": "application/json"}
    assert data == b'{"status":"BOUND"}'


def test_short_eof_is_not_delivered_as_success(local_port):
    with pytest.raises(IncompleteRead):
        _read_http("GET", "/short", monotonic() + 3, port=local_port)


@pytest.mark.parametrize(("path", "query"), [
    ("/api/v4/runtime-graph/frontend-build", {}),
    ("/research-panel/workbench-host/bootstrap.mjs", {"v": "workbench-archive-binding-v1"}),
    ("/research-panel/workbench-host/workbench.local.mjs", {}),
    ("/research-panel/workbench-host/dot/shell/workbench.local.mjs", {"v": "workbench-archive-binding-v1"}),
])
def test_workbench_has_only_required_additional_resources(path, query):
    target = _GateReadBroker("2026-12-10")._target(path, query)
    assert target.split("?", 1)[0] == path


@pytest.mark.parametrize(("path", "query"), [
    ("/api/v4/runtime-graph/frontend-build", {"source": "2026-12-09"}),
    ("/api/v4/runtime-graph/tasks", {}),
    ("/research-panel/workbench-host/bootstrap.mjs", {"v": "latest"}),
    ("/research-panel/assets/bootstrap.mjs", {"v": "workbench-archive-binding-v1"}),
    ("/research-panel/workbench-host/a/b.mjs", {"v": "workbench-archive-binding-v1"}),
    ("/research-panel/workbench-host/dot/../shell/workbench.local.mjs", {"v": "workbench-archive-binding-v1"}),
    ("/research-panel/workbench-host/dot/shell/workbench.local.mjs", {"v": "unknown"}),
])
def test_additional_resource_does_not_allow_queries_or_other_api(path, query):
    with pytest.raises(ValueError):
        _GateReadBroker("2026-12-10")._target(path, query)
