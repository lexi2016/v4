from hashlib import sha256
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.read_models import scheduler_registration as registrations

GRAPH = "/api/v4/runtime-graph/status?date=20261208"


def _member(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {"path": str(path), "sha256": sha256(content).hexdigest()}


def _proof(tmp_path):
    home = tmp_path.resolve()
    launch_agents = home / "Library/LaunchAgents"
    candidates = home / "Library/Application Support/com.lexi.v4.local/candidates"
    native_root = candidates / "native"
    shared_root = candidates / "shared"
    previous = candidates / "previous"
    native = registrations.NATIVE
    shared = registrations.SHARED
    native_files = {
        "plist": _member(launch_agents / (native + ".plist"), b"native plist"),
        "release": _member(native_root / "runtime_source/release_manifest.json", b"native seal"),
        "addon": _member(native_root / "addon/addon_manifest.json", b"native addon"),
        "entry": _member(native_root / "addon/launch/plan_hk_r03_addon.py", b"native entry"),
        "base_addon": _member(previous / "addon/addon_manifest.json", b"base addon"),
        "base_entry": _member(previous / "addon/launch/plan_a_workbench_export_early.py", b"base entry"),
    }
    shared_files = {
        "plist": _member(launch_agents / (shared + ".plist"), b"shared plist"),
        "release": _member(shared_root / "startup-manifest.json", b"shared seal"),
        "entry": _member(shared_root / "app/ops/launch_v4_macos_scheduler.sh", b"shared entry"),
    }
    jobs = [
        {"label": native, "pid": 72384, "process_birth_us": 1767232800000000, "schedule_mode": "LAUNCHD_CALENDAR",
         "windows": ["15:40", "15:55", "19:00"], "files": native_files, "launchctl_report_sha256": "a" * 64},
        {"label": shared, "pid": 52617, "process_birth_us": 1767233800000000, "schedule_mode": "PERSISTENT_MINUTE",
         "windows": [], "files": shared_files, "launchctl_report_sha256": "b" * 64},
    ]
    proof = {"schema": registrations.SCHEMA, "uid": os.getuid(), "jobs": jobs,
             "verified_at": "2026-01-02T00:00:00+08:00", **registrations.PUBLIC_SAFETY}
    return proof, candidates / "proof/scheduler-registration.json"


def test_host_registration_projection_and_revalidation(tmp_path, monkeypatch):
    proof, path = _proof(tmp_path)
    binding = _member(path, json.dumps(proof).encode())
    births = {job["pid"]: job["process_birth_us"] for job in proof["jobs"]}
    monkeypatch.setattr(registrations, "process_birth_us", births.__getitem__)
    current = registrations.SchedulerRegistration(binding, home=tmp_path.resolve())
    cfg = V4Config.from_env(tmp_path / "isolated", api_port=18874, enable_native_workflows=True)
    runtime = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(),
               "candidate_commit_sha": "a" * 40, "process_started_at": "2026-01-01T00:00:00+08:00"}
    with TestClient(create_app(cfg, default_ui_compat=True, runtime_identity=runtime,
                               scheduler_registration=current)) as client:
        response = client.get(GRAPH)
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "VERIFIED" and payload["cannot_confirm"] == []
        result = payload["scheduler_registration"]
        assert result["window_count"] == 3 and result["schema_version"] == registrations.SCHEMA
        native, shared = result["jobs"]
        assert (native["pid"], shared["pid"]) == (72384, 52617)
        assert native["addon_manifest_sha256"] == proof["jobs"][0]["files"]["addon"]["sha256"]
        assert shared["release_manifest_sha256"] == proof["jobs"][1]["files"]["release"]["sha256"]
        assert shared["schedule_mode"] == "PERSISTENT_MINUTE"
        assert "launchd 验签" in payload["scheduler_observation"]["message"]
        assert payload["orders_sent"] is False
        births[shared["pid"]] += 1
        assert client.get(GRAPH).json()["status"] == "CANNOT_CONFIRM"
        births[shared["pid"]] -= 1
        shared_release = Path(proof["jobs"][1]["files"]["release"]["path"])
        shared_release.write_bytes(b"changed shared seal")
        assert client.get(GRAPH).json()["scheduler_registration"] is None


def test_bad_seal_missing_owner_and_bad_source_paths_fail_closed(tmp_path):
    proof, path = _proof(tmp_path)
    binding = _member(path, json.dumps(proof).encode())
    assert registrations.SchedulerRegistration({**binding, "sha256": "0" * 64}).read() is None

    only_native = {**proof, "jobs": proof["jobs"][:1]}
    binding = _member(path, json.dumps(only_native).encode())
    assert registrations.SchedulerRegistration(binding, home=tmp_path.resolve()).read() is None

    proof["jobs"][1]["files"]["entry"]["path"] = str(path)
    binding = _member(path, json.dumps(proof).encode())
    assert registrations.SchedulerRegistration(binding, home=tmp_path.resolve()).read() is None
