"""Acceptance for the disabled provider and the controlled CLI identity probe."""
from datetime import datetime
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys

import pytest

from v4_core.contracts.workflows import ZONE
from v4_core.runner import zsxq_capture
from v4_core.runner import zsxq_broker as broker


PROBE = runpy.run_path(str(Path(__file__).resolve().parents[1] / "launch" / "probe_zsxq_version.py"))


def test_candidate_default_provider_refuses_before_reading_config(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("provider capability must refuse before reading config or spawning")

    monkeypatch.setattr(zsxq_capture, "_read_local", unexpected)
    monkeypatch.setattr(zsxq_capture.subprocess, "run", unexpected)
    start = datetime(2026, 12, 2, 19, tzinfo=ZONE)
    result = zsxq_capture.capture_for_next_research_window(None, start, config_sha="a" * 64)
    assert result["status"] == "CANNOT_CONFIRM" and result["collector_invoked"] is False
    assert result["reason"] == "NATIVE_ZSXQ_PROVIDER_CAPABILITY_UNBOUND"
    telemetry = result["provider_telemetry"]
    assert telemetry["scope"] == "PROVIDER_NOT_ADMITTED" and telemetry["adapter_attempts"] == 0
    assert telemetry["native_descendant_events"]["http_methods"] is None
    with pytest.raises(PermissionError, match=result["reason"]):
        zsxq_capture._fetch_topics("/unread-executable", "unread-group")


def test_zsxq_version_probe_rejects_an_arbitrary_executable(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("unrecognized executable must not be launched")

    monkeypatch.setattr(PROBE["subprocess"], "run", unexpected)
    with pytest.raises(ValueError, match="ZSXQ_VERSION_EXECUTABLE_NOT_ADMITTED"):
        PROBE["probe_version"](Path("/usr/bin/true"))


@pytest.mark.skipif(sys.platform != "darwin" or not os.environ.get("V4_G11_ZSXQ_VERSION_EXECUTABLE"),
                    reason="requires explicit locally installed exact 0.4.9 CLI")
def test_exact_installed_zsxq_version_under_zero_network_policy():
    result = PROBE["probe_version"](Path(os.environ["V4_G11_ZSXQ_VERSION_EXECUTABLE"]))
    assert result["observed_version_completions"] == 1
    assert result["source_config_admitted"] is False and result["provider_fetch"] == "NOT_RUN"
    assert result["process_internal_method_counts"] == {
        "status": "UNKNOWN", "network_attempts": None, "process_attempts": None, "futu_history_calls": None,
    }
    if name := os.environ.get("V4_G11_ZSXQ_VERSION_EVIDENCE"):
        with Path(name).open("x") as handle:
            json.dump(result, handle, sort_keys=True)


@pytest.mark.parametrize("frame", [
    b"GET https://mcp.zsxq.com HTTP/1.1\r\nHost: mcp.zsxq.com\r\n\r\n",
    b"CONNECT mcp.zsxq.com:80 HTTP/1.1\r\nHost: mcp.zsxq.com:80\r\n\r\n",
    b"CONNECT 127.0.0.1:8873 HTTP/1.1\r\nHost: 127.0.0.1:8873\r\n\r\n",
    b"CONNECT mcp.zsxq.com:443 HTTP/1.1\r\nHost: mcp.zsxq.com:443\r\nHost: localhost\r\n\r\n",
    b"CONNECT mcp.zsxq.com:443 HTTP/1.1\r\nHost: mcp.zsxq.com:443\r\nProxy-Authorization: blocked\r\n\r\n",
])
def test_broker_rejects_unscoped_connect_or_credential_header(frame):
    with pytest.raises(ValueError, match="ZSXQ_BROKER_CONNECT_"):
        broker.connect_authority(frame)


def test_broker_accepts_only_the_exact_provider_connect():
    frame = b"CONNECT mcp.zsxq.com:443 HTTP/1.1\r\nHost: mcp.zsxq.com:443\r\nUser-Agent: Go\r\n\r\n"
    assert broker.connect_authority(frame) == ("mcp.zsxq.com", 443)


@pytest.mark.skipif(sys.platform != "darwin" or not os.environ.get("V4_G11_ZSXQ_VERSION_EXECUTABLE"),
                    reason="requires explicit locally installed exact 0.4.9 CLI")
def test_topic_contract_pins_real_cli_without_provider_access(tmp_path):
    executable = Path(os.environ["V4_G11_ZSXQ_VERSION_EXECUTABLE"])
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    protected = tmp_path / "protected"
    legacy = tuple(protected / f"legacy-{i}.py" for i in range(41))
    group = sorted(broker.GROUPS)[0]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        policy = {"user_home": Path.home(), "protected_roots": (protected,), "legacy_files": legacy}
        plan = broker.prepare_topic_process(executable, group, scratch, port, **policy)
        assert plan.argv[3:] == (str(executable), "group", "+topics", "--group-id", group, "--limit", "30", "--json")
        assert plan.executable_sha256 == broker.KNOWN_BINARY_SHA256
        assert plan.broker_authority == "mcp.zsxq.com:443"
        assert dict(plan.environment) == {"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": "/usr/bin:/bin",
                                          "HTTPS_PROXY": f"http://127.0.0.1:{port}", "NO_PROXY": ""}
        assert f"localhost:{port}" in plan.argv[2]
        assert "/usr/bin/security" not in plan.argv[2]
        with pytest.raises(ValueError, match="ZSXQ_BROKER_TOPIC_SCOPE_UNBOUND"):
            broker.prepare_topic_process(executable, "111111", scratch, port, **policy)
        # Exercise native startup under the exact profile and observe whether
        # the version command reaches the synthetic local broker port.
        version = subprocess.run([*plan.argv[:4], "--version"], cwd=scratch, env=dict(plan.environment),
                                 capture_output=True, timeout=5, check=False)
        assert version.returncode == 0 and version.stdout.strip() == b"zsxq-cli version 0.4.9"
        listener.setblocking(False)
        with pytest.raises(BlockingIOError):
            listener.accept()


_NATIVE_FIXTURE = r"""
#include <arpa/inet.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

static int connected(int port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in target = {0};
    target.sin_family = AF_INET;
    target.sin_port = htons(port);
    inet_pton(AF_INET, "127.0.0.1", &target.sin_addr);
    int ok = connect(fd, (struct sockaddr *) &target, sizeof(target)) == 0;
    close(fd);
    return ok;
}

int main(int argc, char **argv) {
    if (argc != 7 || !connected(atoi(argv[1])) || connected(atoi(argv[2]))) return 11;
    pid_t child = fork();
    if (child < 0) return 12;
    if (child == 0) {
        if (connected(atoi(argv[2])) || open(argv[4], O_RDONLY) >= 0
            || openat(atoi(argv[3]), "member", O_RDONLY) >= 0
            || open(argv[5], O_RDONLY) >= 0 || open(argv[6], O_RDONLY) >= 0) _exit(13);
        char *other[] = {"/usr/bin/true", NULL};
        execv(other[0], other);
        _exit(23);
    }
    int status;
    if (waitpid(child, &status, 0) < 0 || !WIFEXITED(status) || WEXITSTATUS(status) != 23) return 14;
    return 0;
}
"""


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("cc"),
                    reason="requires local macOS Seatbelt and native fixture compiler")
def test_synthetic_native_child_tree_obeys_loopback_filesystem_and_exec_boundary(tmp_path):
    root = tmp_path.resolve()
    source = root / "probe.c"
    source.write_text(_NATIVE_FIXTURE)
    exe = root / "probe"
    subprocess.run([shutil.which("cc"), str(source), "-o", str(exe)], check=True, capture_output=True, timeout=20)
    scratch, protected, fake_home = (root / name for name in ("scratch", "protected", "host"))
    for path in (scratch, protected, fake_home):
        path.mkdir(mode=0o700)
    member = protected / "member"
    member.write_text("controlled marker")
    legacy = root / "legacy.py"
    legacy.write_text("controlled marker")
    through_link = scratch / "alias"
    through_link.symlink_to(member)
    directory = os.open(protected, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with socket.socket() as allowed, socket.socket() as denied:
            for listener in (allowed, denied):
                listener.bind(("127.0.0.1", 0))
                listener.listen(4)
            port = allowed.getsockname()[1]
            profile = broker.confined_profile(exe, scratch, port, user_home=fake_home,
                                               protected_roots=(protected,), legacy_files=(legacy,))
            args = [str(broker.SANDBOX), "-p", profile, str(exe), str(port),
                    str(denied.getsockname()[1]), str(directory), str(member), str(through_link), str(legacy)]
            result = subprocess.run(args, capture_output=True, timeout=5, pass_fds=(directory,),
                                    env={"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": "/usr/bin:/bin"})
            assert result.returncode == 0, (result.returncode, result.stderr.decode())
    finally:
        os.close(directory)
