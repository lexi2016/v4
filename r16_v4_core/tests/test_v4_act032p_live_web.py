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
from v4_core.api.app import _frontend_build


LAUNCH = runpy.run_path(str(ROOT / "launch" / "plan_tick.py"))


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
