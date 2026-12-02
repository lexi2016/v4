from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

from v4_core.runner import preopen_board_gate as gate
from v4_core.runner.plan_dispatch import PlanDispatcher, SourceDecision
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.state import publish_json


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "launch" / "plan_tick.py"
LAUNCH = runpy.run_path(str(ENTRY))
DAY = "2026-12-02"
NOW = datetime.fromisoformat(f"{DAY}T07:00:01+08:00")
SEAL = "b" * 64
COMMIT = "a" * 40
NATIVE_EVENT = "fixed:0700:preopen_research"
SCRIPT = "v4_core/runner/preopen_board_gate.cjs"


def _manifest(root, **extra):
    members = {
        "launch/plan_tick.py": ENTRY.read_bytes(),
        "v4_core/runner/plan_dispatch.py": b"fixture only",
        SCRIPT: b"fixture script",
        "pins/ops.json": json.dumps({
            "schema": LAUNCH["PROFILE"], "network": "DENY", "external_process": "DENY",
            "worker_capacity": 2, "allow_natural_admitted_owner": True,
        }).encode(),
        "pins/cal.json": b"{}",
    }
    for name, raw in members.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    parent = root.parent
    body = {
        "schema": LAUNCH["BUNDLE_SCHEMA"], "production_switch": "NO_GO", "candidate_commit_sha": COMMIT,
        "track": "r21_isolated_readonly_18874", **LAUNCH["_SAFE"], "worker_capacity": 2,
        "legacy_paths": [str(parent / "legacy" / f"{i}.py") for i in range(41)],
        "protected_roots": [str(parent / "protected")],
        "files": {name: sha256(raw).hexdigest() for name, raw in members.items()},
        "operation_policy": "pins/ops.json", "session_calendar": "pins/cal.json",
    }
    body.update(extra)
    seal = publish_json(root / "release_manifest.json", body)
    return body, seal


def test_manual_natural_denied_even_with_copied_launchd_label(tmp_path):
    root = tmp_path.resolve() / "bundle"
    _, seal = _manifest(root)
    env = {
        "HOME": str(tmp_path.resolve() / "fake-home"),
        LAUNCH["SEAL_ENV"]: seal, LAUNCH["COMMIT_ENV"]: COMMIT,
        "XPC_SERVICE_NAME": LAUNCH["NATIVE_LABEL"], "V4_PLAN_NATIVE_LAUNCH_LABEL": LAUNCH["NATIVE_LABEL"],
    }
    replay = subprocess.run(
        [sys.executable, "-IBS", str(root / "launch" / "plan_tick.py"), "--owner-mode", "natural", "daemon"],
        env=env, capture_output=True, timeout=8, input=b"",
    )
    assert replay.returncode and b"PLAN_NATURAL_OWNER_SUPERVISOR_UNBOUND" in replay.stderr
    assert not (root / LAUNCH["STATE_DIR"]).exists()


def test_sealed_gap_only_pins_script_and_side_loading_browser_config_is_refused(tmp_path):
    root = tmp_path.resolve() / "bundle"
    script_sha = sha256(b"fixture script").hexdigest()
    capability = {"status": "BLOCKED", "script": SCRIPT, "script_sha256": script_sha}
    _, seal = _manifest(root, preopen_browser_capability=capability)
    assert LAUNCH["pin_release"](root, seal, COMMIT)["preopen_browser_capability"] == capability
    for extra in (
        {"preopen_browser": {"node": "/tmp/node", "playwright": "/tmp/playwright"}},
        {"preopen_browser_capability": {**capability, "status": "READY"}},
        {"preopen_browser_capability": {**capability, "script_sha256": "c" * 64}},
    ):
        _, seal = _manifest(root, **extra)
        with pytest.raises(ValueError, match="PLAN_PREOPEN_BROWSER_CAPABILITY_UNATTESTED"):
            LAUNCH["pin_release"](root, seal, COMMIT)


def test_exact_unconfigured_native_owner_persists_blocked_for_the_claimed_attempt(tmp_path, monkeypatch):
    logs = tmp_path.resolve() / "logs"
    monkeypatch.setattr(gate, "_now", lambda: NOW)

    def forbidden(*_args, **_kwargs):
        pytest.fail("sealed gap must not start an external process")

    monkeypatch.setattr(gate.subprocess, "Popen", forbidden)
    isolated = SimpleNamespace(tasks={}, resolve_source=lambda *_: SourceDecision("BLOCKED", "NOT_A_BROWSER_OWNER"))
    release = {"protected_roots": [str(tmp_path.resolve() / "fixture-protected")]}
    ledger = PlanLedger(logs / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    owners, resolver = LAUNCH["_bind_preopen_gate"](
        isolated, logs=logs, ledger=ledger, release=release, seal=SEAL, commit=COMMIT, natural=True,
    )
    PlanDispatcher(ledger, clock=lambda: NOW, release_sha256=SEAL, resolve_source=resolver, owners=owners).tick()
    current = ledger.read(DAY)["events"][NATIVE_EVENT]["attempts"][-1]
    assert (current["execution_mode"], current["status"]) == ("NATURAL", "FAILED")
    assert current["reason"] == "PREOPEN_GATE_BROWSER_POLICY_UNBOUND"
    scheme, digest, relative = current["refs"][0].split(":", 2)
    raw = (logs / relative).read_bytes()
    assert (scheme, sha256(raw).hexdigest()) == ("preopen_gate", digest)
    receipt = json.loads(raw)
    assert (receipt["attempt_id"], receipt["status"]) == (current["attempt_id"], "BLOCKED")
    assert gate.read_gate(logs, DAY, release_seal=SEAL, attempt_id=current["attempt_id"]) == receipt


def test_launcher_keeps_deny_all_external_audit_fence(tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(sys, "addaudithook", lambda check: captured.append(check))
    monkeypatch.setattr(sys, "audit", lambda event, *args: [hook(event, args) for hook in captured])
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    root = tmp_path.resolve() / "bundle"
    release, _ = _manifest(root)
    audit_snapshot = LAUNCH["install_fence"](root, release)
    inventory = LAUNCH["_io_report"](None)["external_io_evidence"]
    assert inventory["launcher_python_audit_denials"] is None
    assert audit_snapshot()["denied_attempts"] == 0
    for event in ("subprocess.Popen", "os.posix_spawn", "os.killpg", "socket.__new__", "socket.connect"):
        with pytest.raises(PermissionError, match="PLAN_DRY_RUN_EXTERNAL_IO_DENIED"):
            captured[0](event, ())
    report = LAUNCH["_io_report"](audit_snapshot())
    assert report["history_calls"] == 0
    assert report["history_calls_basis"] == "DENY_POLICY_NOT_A_RUNTIME_COUNT"
    evidence = report["external_io_evidence"]
    assert evidence["launcher_python_audit_denials"] == 5
    assert evidence["runtime_telemetry"] == {
        "status": "UNAVAILABLE", "futu_history_calls": None,
        "network_connections": None, "descendant_processes": None,
    }


def test_controlled_scope_preserves_blocked_plan_reason_without_natural_receipt(tmp_path):
    logs = tmp_path.resolve() / "logs"
    isolated = SimpleNamespace(tasks={}, resolve_source=lambda *_: SourceDecision("BLOCKED", "NOT_A_BROWSER_OWNER"))
    ledger = PlanLedger(logs / "plan_ledger", origin="CONTROLLED_ADMITTED_OWNER")
    owners, resolver = LAUNCH["_bind_preopen_gate"](
        isolated, logs=logs, ledger=ledger, release={"protected_roots": []},
        seal=SEAL, commit=COMMIT, natural=False,
    )
    PlanDispatcher(ledger, clock=lambda: NOW, release_sha256=SEAL, resolve_source=resolver, owners=owners).tick()
    attempt = ledger.read(DAY)["events"][NATIVE_EVENT]["attempts"][-1]
    assert attempt["reason"] == "BLOCKED:PREOPEN_BROWSER_CAPABILITY_UNBOUND"
    assert not attempt["refs"]
    assert gate.read_gate(logs, DAY, release_seal=SEAL)["status"] == "NOT_RUN"



def test_controlled_browser_cli_stops_before_loading_release_or_runtime():
    entry = Path(LAUNCH["__file__"])
    result = subprocess.run([sys.executable, "-IBS", str(entry), "--owner-mode", "admitted", "verify-preopen",
                             "--observation-date", DAY], env={"V4_G11_REAL_CHROME": "1"},
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 1 and not result.stderr
    receipt = json.loads(result.stdout)
    assert (receipt["status"], receipt["reason"]) == ("BLOCKED", "PREOPEN_CHROME_CRASHPAD_PROCESS_UNADMITTED")
    assert receipt["seal_verified"] is False and receipt["browser_started"] is False


def test_runtime_fence_reports_real_scratch_denial_and_synthetic_targets(tmp_path):
    root = tmp_path.resolve() / "bundle"
    release, _ = _manifest(root)
    script = '''
import json, runpy, select, socket, subprocess, sys
from pathlib import Path
entry, root, release = sys.argv[1:]
launch = runpy.run_path(entry)
listener = socket.socket()
client = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen(1)
address = listener.getsockname()
assert address[1] not in {8873, 11111, 18874}
snapshot = launch["install_fence"](Path(root), json.loads(release))
try:
    client.connect(address)
except PermissionError as exc:
    assert str(exc) == "PLAN_DRY_RUN_EXTERNAL_IO_DENIED"
else:
    raise AssertionError("scratch connection escaped the audit fence")
assert not select.select([listener], [], [], 0.05)[0]
for port in (8873, 11111):
    try:
        sys.audit("socket.connect", object(), ("127.0.0.1", port))
    except PermissionError:
        pass
    else:
        raise AssertionError("synthetic connect method was admitted")
try:
    subprocess.Popen(["/usr/bin/true"])
except PermissionError:
    pass
else:
    raise AssertionError("unexpected executable was admitted")
print(json.dumps(snapshot(), sort_keys=True))
'''
    result = subprocess.run([sys.executable, "-IBS", "-c", script, LAUNCH["__file__"], str(root), json.dumps(release)],
                            capture_output=True, text=True, env={}, timeout=5)
    assert result.returncode == 0, result.stderr
    evidence = json.loads(result.stdout)
    assert evidence["denials_by_method"] == {"socket.connect": 3, "subprocess.Popen": 1}
    assert evidence["connect_denials_by_target"] == {
        "LOOPBACK_8873": 1, "LOOPBACK_DEFAULT_OPEND_PORT": 1, "OTHER_LOOPBACK_PORT": 1,
    }
    assert evidence["completions_of_denied_attempts"] == 0
    report = LAUNCH["_io_report"](evidence)["external_io_evidence"]
    assert report["whole_tree_coverage"] == "UNKNOWN" and report["admitted_executable_descendants"] == []
    assert report["runtime_telemetry"]["futu_history_calls"] is None
    if location := os.environ.get("V4_G11_FENCE_EVIDENCE"):
        with Path(location).open("x") as handle:
            json.dump({"scope": "CONTROLLED_CPYTHON_AUDIT_PROBE", "evidence": report,
                       "live_8873_opend_targets": "SYNTHETIC_AUDIT_ONLY",
                       "real_scratch_listener_readable_after_attempt": False,
                       "execution_probe": "UNAPPROVED_EXEC_DENIED_BEFORE_SPAWN"}, handle, sort_keys=True)


def test_runtime_fence_refuses_to_continue_if_registration_is_silenced(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "bundle"
    release, _ = _manifest(root)
    monkeypatch.setattr(sys, "addaudithook", lambda _check: None)
    with pytest.raises(PermissionError, match="PLAN_EXTERNAL_IO_AUDIT_NOT_OBSERVED"):
        LAUNCH["install_fence"](root, release)
