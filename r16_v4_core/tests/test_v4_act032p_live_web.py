from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import runpy
import subprocess
import sys

import pytest

from test_v4_act032p_bundle import BUILDER, ROOT, bundle_input, wire
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar
from v4_core.api.app import _frontend_build


LAUNCH = runpy.run_path(str(ROOT / "launch" / "plan_tick.py"))


def test_read_only_launch_rejects_tampered_changed_source_with_unchanged_head(tmp_path, monkeypatch):
    namespace = runpy.run_path(str(ROOT / "launch" / "serve_act032_read_only.py"))
    verify = namespace["_verified_release"]
    repo = tmp_path / "source"
    source_paths = sorted(namespace["_SOURCE_FILES"])
    changed = "r16_v4_core/v4_core/runner/plan_products.py"
    for relative in [*source_paths, changed]:
        source = repo / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(f"# fixture: {relative}\n")

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", "--", *source_paths, changed)
    git("-c", "user.name=V4 Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture source")
    head = git("rev-parse", "HEAD")
    launcher = repo / "r16_v4_core/launch/serve_act032_read_only.py"
    monkeypatch.setitem(verify.__globals__, "__file__", str(launcher))

    def reached_frontend(_manifest):
        raise RuntimeError("source verification reached frontend")

    monkeypatch.setitem(verify.__globals__, "_verified_frontend", reached_frontend)
    manifest_path = tmp_path / "release.json"
    manifest = {"candidate_commit": head, "inputs": {},
                "target": {"host": "127.0.0.1", "port": 18874, "read_only": True},
                "source_files": {name: sha256((repo / name).read_bytes()).hexdigest() for name in source_paths}}

    def verify_manifest():
        raw = json.dumps(manifest).encode()
        manifest_path.write_bytes(raw)
        return verify(manifest_path, sha256(raw).hexdigest())

    with pytest.raises(RuntimeError, match="source verification reached frontend"):
        verify_manifest()
    expected = sha256((repo / changed).read_bytes()).hexdigest()
    changed_map = {changed: expected}
    manifest["candidate_changed_file_sha256"] = changed_map
    with pytest.raises(RuntimeError, match="source verification reached frontend"):
        verify_manifest()
    (repo / changed).write_text("# changed authority that git rev-parse does not detect\n")
    assert git("rev-parse", "HEAD") == head
    with pytest.raises(ValueError, match="ACT032_CHANGED_SOURCE_FILE_SHA_MISMATCH"):
        verify_manifest()

    (repo / changed).unlink()
    outside = tmp_path / "outside.py"
    outside.write_text("# Changed module outside the verified tree\n")
    (repo / changed).symlink_to(outside)
    changed_map[changed] = sha256(outside.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="ACT032_CHANGED_SOURCE_FILE_SHA_MISMATCH"):
        verify_manifest()
    manifest["candidate_changed_file_sha256"] = {"../outside.py": changed_map[changed]}
    with pytest.raises(ValueError, match="ACT032_CHANGED_SOURCE_FILE_INVALID"):
        verify_manifest()


def test_live_web_plist_is_pinned_and_direct_start_is_denied(tmp_path, bundle_input):
    if sys.platform != "darwin":
        pytest.skip("macOS launchd contract")
    home = tmp_path / "release" / "home"
    (home / "data" / "bars").mkdir(parents=True)
    (home / "logs").mkdir()
    output = home.parent / "runtime_source"
    frontend = tmp_path / "dist"
    built = {"index.html": b'<script type="module" src="/assets/live.js"></script>',
             "daily-research-command/index.html": b"research",
             "manager-selection/index.html": b"manager",
             "assets/live.js": b"const live = true;"}
    for name, body in built.items():
        path = frontend / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    spec = tmp_path / "live.json"
    spec_pin = wire(spec, {"schema": LAUNCH["WEB_SCHEMA"], "port": 18874, "home": str(home),
                           "candidate_commit_sha": bundle_input["commit"], "frontend_script": "/assets/live.js",
                           "frontend_files": {name: sha256(body).hexdigest() for name, body in built.items()}})
    deps = tmp_path / "deps.json"
    pin = runpy.run_path(str(ROOT / "launch" / "pin_runtime_dependencies.py"))["runtime_pins"]
    build = BUILDER["build_bundle"](output=output, live_api_manifest=spec, live_api_sha256=spec_pin, live_web_dist=frontend,
                                    api_runtime_dependency_manifest=deps, api_runtime_dependency_sha256=wire(deps, pin(api=True)),
                                    **bundle_input)
    release = json.loads((output / "release_manifest.json").read_bytes())
    assert release["live_api"] == "pins/live-api.json"
    assert release["files"][release["live_api"]] == spec_pin
    assert release["api_runtime_dependency_manifest"] in release["files"]
    assert "scratch_api" not in release
    assert "rollout/dist/assets/plan-fixture.js" not in release["files"]
    assert "rollout/dist/assets/live.js" in release["files"]

    env = {LAUNCH["SEAL_ENV"]: build["release_manifest_sha256"], LAUNCH["COMMIT_ENV"]: bundle_input["commit"]}
    argv = [sys.executable, "-IBS", str(output / "launch" / "plan_tick.py")]
    render = subprocess.run([*argv, "render-web-plist"], env=env, capture_output=True, check=True)
    plist = plistlib.loads(render.stdout)
    assert plist["Label"] == LAUNCH["WEB_LABEL"]
    assert plist["ProgramArguments"] == [*argv, "serve-18874"]
    assert plist["WorkingDirectory"] == str(output)
    assert plist["EnvironmentVariables"] == env
    assert plist["KeepAlive"] and plist["RunAtLoad"]

    direct = subprocess.run([*argv, "serve-18874"], env=env, capture_output=True, check=False)
    assert direct.returncode == 1
    assert b"PLAN_LIVE_WEB_SUPERVISOR_UNBOUND" in direct.stderr
    assert not (home / "data" / "v4_state.sqlite3").exists()
    tamper = output / "rollout" / "dist" / "assets" / "live.js"
    tamper.write_bytes(b"changed js")
    rerender = subprocess.run([*argv, "render-web-plist"], env=env, capture_output=True, check=False)
    assert rerender.returncode == 1
    assert b"PLAN_RELEASE_MEMBER_SHA_MISMATCH" in rerender.stderr


def test_act032_launcher_keeps_one_worker_default_and_pins_multiprocess_factory(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import uvicorn
    import v4_core.storage.db as storage

    program = ROOT / "launch" / "serve_act032_read_only.py"
    launch = runpy.run_path(str(program))
    main, factory = launch["main"], launch["worker_app"]
    namespace = main.__globals__
    manifest = tmp_path / "release_manifest.json"
    manifest.touch()
    runs, initializations = [], []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: runs.append((args, kwargs)))
    monkeypatch.setattr(storage, "V4Store", lambda path: initializations.append(path))
    monkeypatch.setitem(namespace, "build_app", lambda path, digest=None: (path, digest))
    config = SimpleNamespace(db_path=tmp_path / "private/db", ensure_dirs=lambda: None)
    monkeypatch.setitem(namespace, "_verified_release", lambda path: (config, "commit", "a" * 64))

    argv = [str(program), "--manifest", str(manifest)]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    assert runs[0][0] == ((manifest, None),)
    assert {key: runs[0][1][key] for key in ("workers", "host", "port")} == {
        "workers": 1, "host": "127.0.0.1", "port": 18874,
    }
    assert not initializations

    monkeypatch.setenv(launch["_WORKER_MANIFEST"], "")
    monkeypatch.setenv(launch["_WORKER_MANIFEST_SHA"], "")
    monkeypatch.setattr(sys, "argv", [*argv, "--workers", "2", "--uds", "runtime/test.sock"])
    main()
    assert runs[1][0] == ("serve_act032_read_only:worker_app",)
    assert {key: runs[1][1][key] for key in ("workers", "uds", "factory")} == {
        "workers": 2, "uds": "runtime/test.sock", "factory": True,
    }
    assert initializations == [config.db_path]
    assert factory() == (manifest, "a" * 64)

    monkeypatch.setattr(sys, "argv", [*argv, "--workers", "3"])
    with pytest.raises(SystemExit) as rejected:
        main()
    assert rejected.value.code == 2 and len(runs) == 2


def test_live_web_frontend_facts_require_the_exact_served_bundle(tmp_path):
    asset = tmp_path / "assets" / "plan.js"
    asset.parent.mkdir()
    asset.write_bytes(b"const formal = true;")
    (tmp_path / "index.html").write_text('<script type="module" src="/assets/plan.js"></script>')
    facts = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "script_path": "/assets/plan.js",
             "bundle_sha256": sha256(asset.read_bytes()).hexdigest(),
             "release_manifest_sha256": "a" * 64, "candidate_commit_sha": "b" * 40,
             "serving_role": LAUNCH["WEB_ROLE"], "pid": os.getpid(), "process_status": "RUNNING",
             "process_started_at": "2026-12-02T23:30:00+08:00", "production_switch": "NO_GO",
             "content_projection": 0, "RESEARCH_ONLY": True, "production_allowed": False,
             "buy_gate_updated": False, "orders_sent": False}
    identity = _frontend_build(tmp_path, facts)
    assert identity["pid"] == os.getpid()
    assert identity["candidate_commit_sha"] == "b" * 40
    assert identity["content_projection"] == 0
    assert identity["production_switch"] == "NO_GO"
    asset.write_bytes(b"changed js")
    assert _frontend_build(tmp_path, facts) is None


def test_buffered_socket_reply_stays_bound_to_the_exact_loopback_listener(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("macOS TCP socket contract")
    source = """
import runpy
import socket
import sys
from pathlib import Path

root, work = map(Path, sys.argv[1:])
launch = runpy.run_path(str(root / "launch" / "plan_tick.py"))
listener, other = socket.socket(), socket.socket()
for server in (listener, other):
    server.bind(("127.0.0.1", 0))
    server.listen()
client = socket.create_connection(listener.getsockname())
other_client = socket.create_connection(other.getsockname())
reply, _ = listener.accept()
other_reply, _ = other.accept()
snapshot = launch["install_fence"](root, {"legacy_paths": [], "protected_roots": [], "files": {}},
                                  writable_state=work, api_db=work / "unused.db",
                                  api_listener=listener.getsockname())
assert reply.sendmsg([b"partial ", b"reply"]) == 13
assert client.recv(13, socket.MSG_WAITALL) == b"partial reply"
for method, args in (
    ("socket.sendmsg", (reply, ("127.0.0.1", 8873))),
    ("socket.sendmsg", (other_reply, None)),
    ("socket.connect", (reply, ("127.0.0.1", 8873))),
    ("socket.sendto", (reply, ("127.0.0.1", 11111))),
):
    try:
        sys.audit(method, *args)
    except PermissionError:
        continue
    raise AssertionError(method)
assert snapshot()["denials_by_method"] == {"socket.sendmsg": 2, "socket.connect": 1, "socket.sendto": 1}
"""
    result = subprocess.run([sys.executable, "-IBS", "-c", source, str(ROOT), str(tmp_path)],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
