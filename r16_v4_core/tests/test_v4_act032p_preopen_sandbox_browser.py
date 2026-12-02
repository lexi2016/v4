"""Controlled, provider-free system policy test for a child process tree."""
from contextlib import contextmanager
from hashlib import file_digest, sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace

import pytest

from v4_core.runner import preopen_board_gate as gate
from v4_core.runner.state import json_bytes


@contextmanager
def _scratch_http():
    traffic = SimpleNamespace(accepts=0)

    class Fixture(ThreadingHTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            traffic.accepts += 1
            return connection, address

    with Fixture(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        port = server.server_address[1]
        assert port >= 49152
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield port, traffic
        finally:
            server.shutdown()
            worker.join(timeout=2)


def _sha(path):
    with path.open("rb") as content:
        return file_digest(content, "sha256").hexdigest()


_ZSXQ_ROLE_BOUNDARY = r"""
import errno, json, os, pathlib, socket, subprocess, sys
role, port, protected_file = sys.argv[1:]
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as handle:
    handle.settimeout(1)
    connect_status = handle.connect_ex(("127.0.0.1", int(port)))
try:
    pathlib.Path(protected_file).read_bytes()
except OSError as exc:
    protected_status = exc.errno
else:
    protected_status = 0
assert not any(key in os.environ for key in ("SSH_AUTH_SOCK", "HTTP_PROXY", "ZSXQ_COOKIE"))
assert connect_status in (errno.EACCES, errno.EPERM), connect_status
assert protected_status in (errno.EACCES, errno.EPERM), protected_status
result = {"role": role, "connect_errno": connect_status, "protected_read_errno": protected_status}
if role == "ZSXQ_SHAPED_CHILD":
    descendant = subprocess.run([sys.executable, "-IBS", sys.argv[0], "ZSXQ_SHAPED_DESCENDANT", port,
                                 protected_file], capture_output=True, text=True, timeout=5, check=True)
    result["descendant"] = json.loads(descendant.stdout)
print(json.dumps(result))
"""


@pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("V4_G11_HERMETIC_PROBE") != "1",
                    reason="Explicit local macOS Seatbelt probe using a substitute process")
def test_controlled_zsxq_shaped_child_and_descendant_denied(tmp_path):
    # Use the same sandbox policy creator while keeping the provider and credentials absent.
    protected = tmp_path / "protected"
    protected.mkdir()
    target = protected / "fixture.txt"
    target.write_text("Synthetic protected marker")
    private = tmp_path / "sandbox-home"
    private.mkdir()
    script = private / "role_boundary.py"
    script.write_text(_ZSXQ_ROLE_BOUNDARY)
    executable = str(Path(sys.executable).resolve(strict=True))
    profile = gate._sandbox_profile((str(protected),), (executable,))
    with _scratch_http() as (port, traffic):
        command = ["/usr/bin/sandbox-exec", "-p", profile, executable, "-IBS", str(script),
                   "ZSXQ_SHAPED_CHILD", str(port), str(target)]
        result = subprocess.run(command, env=gate._browser_environment(str(private)), capture_output=True,
                                text=True, timeout=15)
        assert result.returncode == 0, result.stderr[-1300:]
        assert traffic.accepts == 0
    observed = json.loads(result.stdout)
    assert observed["role"] == "ZSXQ_SHAPED_CHILD"
    assert observed["descendant"]["role"] == "ZSXQ_SHAPED_DESCENDANT"
    if location := os.environ.get("V4_G11_ZSXQ_EVIDENCE"):
        with Path(location).open("xb") as output:
            output.write(json_bytes({"scope": "CONTROLLED_HERMETIC_ZSXQ_SHAPE", "provider_fetch": "NOT_RUN",
                                     "executable_sha256": _sha(Path(executable)), "fixture_tcp_accepts": traffic.accepts,
                                     "program_sha256": sha256(_ZSXQ_ROLE_BOUNDARY.encode()).hexdigest(),
                                     "profile_sha256": sha256(profile.encode()).hexdigest(), "observed": observed,
                                     "production_provider_capability": "UNBOUND"}))
