"""Exercise the actual macOS worker launcher without opening an SDK socket."""
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import json
import runpy
import shutil
import subprocess
import sys

import pytest

from v4_core.publications import NativePublications
from v4_core.runner.native_capture import role_cutoff
from v4_core.runner.native_capture_scope import MARKER_NAME, MARKER_SCHEMA, PURPOSE
from v4_core.runner.state import json_bytes
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar


ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-12-03"
ROLE = "stage/STAGE_0930_0935"
CLOSE_ROLE = "stage/STAGE_1445_1500"
WORKER = "v4_core/runner/futu_stage_worker.py"
COMMIT = "f" * 40


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes(value))


@pytest.fixture(scope="module")
def runtime_pins():
    return runpy.run_path(str(ROOT / "launch/pin_runtime_dependencies.py"))["runtime_pins"]()


def _prior_proof(day):
    endpoint, principal, digest = "127.0.0.1:11111", "d" * 64, "e" * 64
    return {
        "schema": "v4.futu_prior_symbol_entitlement.v1", "effective_date": day,
        "endpoint": endpoint, "principal_binding_sha256": principal,
        "sources": [{"source_sha256": digest, "observed_at": "2026-12-04T09:25:00+08:00",
                     "endpoint": endpoint, "principal_binding_sha256": principal}],
        "markets": {"A": [{"provider_symbol": "SH.600000", "source_sha256": digest}]},
    }


def _stage_fixture(folder, *, delay, runtime_pins, native_calendar, day=DAY, role=ROLE, forbid_sdk=False, proof=None):
    user = folder / "fixture-user"
    workspace = user / "Library/Application Support/com.lexi.v4.local/candidates/fixture-stage-release"
    source, home, sdk = workspace / "runtime_source", workspace / "home", workspace / "futu-stage-sdk"
    shutil.copytree(ROOT / "v4_core", source / "v4_core", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    launch = source / "launch" / "plan_tick.py"
    launch.parent.mkdir()
    shutil.copyfile(ROOT / "launch" / "plan_tick.py", launch)
    # Freeze both launcher clocks and replace the SDK with a socket-free fixture.
    cutoff = role_cutoff(day, role)
    scheduled = cutoff.isoformat()
    quote_time = (cutoff - timedelta(seconds=1)).isoformat(sep=" ")[:19]
    worker = source / WORKER
    worker.write_text(worker.read_text().replace(
        "return datetime.now(ZONE)", f'return datetime.fromisoformat("{scheduled}")'))
    scope = source / "v4_core/runner/native_capture_scope.py"
    scope.write_text(scope.read_text().replace(
        "now = datetime.now(ZONE)", f'now = datetime.fromisoformat("{scheduled}")'))
    capture = source / "v4_core/runner/native_capture.py"
    profile = '(allow network-outbound (remote ip "localhost:11111"))'
    capture_text = capture.read_text()
    assert capture_text.count(profile) == 1
    capture.write_text(capture_text.replace(profile, ""))
    sdk_code = sdk / "futu/__init__.py"
    sdk_code.parent.mkdir(parents=True)
    sdk_code.write_text(f"""
from logging import NullHandler
from time import sleep
from types import SimpleNamespace

ft_logger = SimpleNamespace(logger=SimpleNamespace(consoleHandler=NullHandler()))

class Frame:
    def to_dict(self, orient):
        assert orient == "records"
        return [{{"code": "SH.600000", "last_price": 11., "prev_close_price": 10.,
                  "open_price": 10.5, "high_price": 11.5, "low_price": 10.,
                  "turnover": 20000000., "update_time": "{quote_time}"}}]

class OpenQuoteContext:
    def __init__(self, *, host, port, is_async_connect=False):
        assert (host, port) == ("127.0.0.1", 11111)
        assert is_async_connect is {role == CLOSE_ROLE}
        self.is_async = is_async_connect
        self.calls = 0
        self.connect_timeout = None
    def set_sync_query_connect_timeout(self, value):
        assert self.is_async and value == 3.0
        self.connect_timeout = value
    def get_market_snapshot(self, codes):
        assert codes == ["SH.600000"]
        assert self.connect_timeout == (3.0 if self.is_async else None)
        self.calls += 1
        return 0, Frame()
    def close(self):
        assert self.calls == 1
        sleep({delay})
""")
    if forbid_sdk:
        sdk_code.write_text(
            'from pathlib import Path\nPath("sdk-imported").touch()\n'
            'raise AssertionError("Futu fixture must not be imported")\n'
        )
    pandas_stub = sdk / "pandas/__init__.py"
    pandas_stub.parent.mkdir()
    pandas_stub.write_text("# controlled stub for the eager owner import, unused by snapshot\n")
    specs = {
        "live_api": ("live-api", {"schema": "v4.plan_live_web_api.v1", "home": str(home), "port": 18874}),
        "native_capture_roles": ("native-capture-roles", {
            "schema": "v4.native_capture_roles.v1", "home": str(home), "production_switch": "NO_GO",
            "roles_by_date": {day: [role, "pool/d1", "preopen/0850"]},
        }),
        "futu_stage_worker": ("futu-stage-worker", {
            "schema": "v4.futu_stage_worker_policy.v1", "home": str(home), "production_switch": "NO_GO",
            "worker": WORKER, "python": str(Path(sys.executable).resolve()),
            "python_sha256": _digest(Path(sys.executable).resolve()),
            "sandbox_sha256": _digest(Path("/usr/bin/sandbox-exec")),
            "sdk_root": str(sdk), "sdk_files": {"futu/__init__.py": _digest(sdk_code),
                                                "pandas/__init__.py": _digest(pandas_stub)},
            "stage_roles_by_date": {day: [role]},
        }),
    }
    if proof is not None:
        specs["futu_stage_worker"][1]["prior_symbol_entitlement"] = proof
    pointers = {}
    for role, (name, value) in specs.items():
        pointers[role] = f"pins/{name}.json"
        _write(source / pointers[role], value)
    pointers["runtime_dependency_manifest"] = "pins/runtime-dependencies.json"
    _write(source / pointers["runtime_dependency_manifest"], runtime_pins)
    pointers["session_calendar"] = "pins/calendar.json"
    (source / pointers["session_calendar"]).write_bytes(native_calendar.raw)
    release = source / "release_manifest.json"
    _write(release, {"schema": "v4.plan_candidate_bundle.v1", "track": "r21_isolated_readonly_18874",
                     "candidate_commit_sha": COMMIT, "production_switch": "NO_GO", "RESEARCH_ONLY": True,
                     "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
                     "protected_roots": [str(folder / "protected")],
                     "legacy_paths": [str(folder / "legacy" / f"{i}.py") for i in range(41)], **pointers,
                     "files": {p.relative_to(source).as_posix(): _digest(p) for p in source.rglob("*") if p.is_file()}})
    marker = home / MARKER_NAME
    _write(marker, {"schema": MARKER_SCHEMA, "workspace": str(workspace), "home": str(home),
                    "purpose": PURPOSE, "production_allowed": False})
    marker.chmod(0o600)
    native = NativePublications(home / "data", home / "logs")
    rows = [{"symbol": "600000.SH", "name": "Fixture"}]
    if proof is not None:
        rows.append({"symbol": "600001.SH", "name": "Outside proof"})
    pool = native.publish(day, "pool", "d1", {"pools": {"a_share_main_pool": {"market": "A", "rows": rows}}},
                          input_sha256="a" * 64, observed_at=f"{day}T08:50:00+08:00", mode="NATURAL",
                          run_id="fixture-pool")
    return user, source, _digest(release), pool["publication_id"]


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
@pytest.mark.parametrize(("delay", "budget", "role", "day"), [
    (0, 10, ROLE, DAY), (8, 4, ROLE, DAY), (0, 10, CLOSE_ROLE, DAY), (0, 10, ROLE, "2026-12-07"),
])
def test_default_stage_worker_under_live_shaped_audit_fence(
    tmp_path, delay, budget, role, day, runtime_pins, native_calendar,
):
    proof = _prior_proof(day) if day == "2026-12-07" else None
    user, source, seal, pool_id = _stage_fixture(tmp_path.resolve(), delay=delay, runtime_pins=runtime_pins,
                                                  native_calendar=native_calendar, role=role, day=day, proof=proof)
    program = """
from datetime import datetime, timedelta
import json, os, runpy, socket, subprocess, sys
from types import SimpleNamespace
from pathlib import Path
root, day, role, budget = Path(sys.argv[1]), sys.argv[2], sys.argv[3], float(sys.argv[4])
launch = runpy.run_path(str(root / "launch/plan_tick.py"))
release = launch["pin_release"](root, os.environ["V4_RELEASE_MANIFEST_SHA256"], os.environ["V4_CANDIDATE_COMMIT_SHA"])
home = launch["_admitted_home"](root, release, natural=True)
runtime = launch["_runtime_pins"](root, release)
audit = launch["install_fence"](root, release, writable_state=home, runtime=runtime, allow_futu_stage_worker=True)
from v4_core.config import V4Config
from v4_core.runner.native_capture import collect_window_inputs, prepare_futu_stage_snapshot, role_cutoff
from v4_core.runner.plan import SessionScope
from v4_core.runner.plan_dispatch import TaskContext
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.native_capture_scope import require_capture_config
cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
require_capture_config(cfg, day, roles=frozenset({role, "pool/d1", "preopen/0850"}))
for operation in (lambda: subprocess.Popen(["/bin/true"]), lambda: os.kill(os.getpid(), 0), socket.socket):
    try:
        operation()
    except PermissionError:
        pass
    else:
        raise AssertionError("a generic process or network syscall escaped")
now = role_cutoff(day, role)
if budget < 10:
    result = prepare_futu_stage_snapshot(cfg, now, role, clock=lambda: now, budget_seconds=budget)
    owner_result = None
else:
    intake = {}
    def admit(*args, **kwargs):
        intake.update(collect_window_inputs(*args, **kwargs))
        return intake
    session = SimpleNamespace(open_at=now - timedelta(minutes=5), close_at=now + timedelta(hours=5))
    calendar = SimpleNamespace(session=lambda market, date: session if market == "A" and date == day else None)
    bindings = NativePlanOwners(cfg, calendar=calendar, clock=lambda: now, admit=admit)
    task_name = "main_stage7" if now.hour == 15 else "main_stage"
    decision = bindings.resolve_source({"task": task_name, "execution_date": day,
                                        "scheduled_for": now.isoformat()}, now, "NATURAL")
    assert decision.session_scopes == (SessionScope("A", day, day),)
    task = bindings.execute(TaskContext(day, f"fixed:{now:%H%M}:{task_name}", task_name, now,
                                        now - timedelta(minutes=2), now, "b" * 32, "NATURAL",
                                        os.environ["V4_RELEASE_MANIFEST_SHA256"], decision.session_scopes,
                                        None, lambda: None))
    result = intake.get("futu_stage_acquisition")
    assert result is not None, (intake, task)
    owner_result = {"status": task.status, "refs": task.refs, "reason": task.reason}
print(json.dumps({"result": result, "audit": audit(), "owner": owner_result}))
"""
    completed = subprocess.run([sys.executable, "-IBS", "-c", program, str(source), day, role, str(budget)],
        env={"HOME": str(user), "V4_RELEASE_MANIFEST_SHA256": seal, "V4_CANDIDATE_COMMIT_SHA": COMMIT,
             "PATH": "/usr/bin:/bin", "TZ": "Asia/Shanghai"}, capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stderr
    outcome = json.loads(completed.stdout)
    result, observed = outcome["result"], outcome["audit"]

    assert result["history_requests"] == 0
    assert observed["futu_stage_worker_authorized_events"].get("subprocess.Popen") == 1, (
        result.get("reason"), observed["denials_by_method"])
    assert observed["denials_by_method"]["subprocess.Popen"] == 1
    assert observed["denials_by_method"]["socket.__new__"] == 1
    assert observed["denials_by_method"]["os.kill"] == 1
    if delay:
        assert result["status"] == "CANNOT_CONFIRM" and result["sdk_worker_reaped"] is True
        assert observed["futu_stage_worker_authorized_events"]["os.killpg"] == 1
        assert result["capture_performed"] is False
    else:
        assert result["status"] == "STAGED" and result["sdk_process"]["reaped"] is True, result.get("reason")
        assert result["snapshot_requests"] == 1
        assert outcome["owner"]["status"] in {"DONE", "PARTIAL"}, outcome["owner"]
        assert any(ref.startswith(f"native:{role}:") for ref in outcome["owner"]["refs"])
        staged = source.parent / "home/data/native_inputs" / day / "staged"
        stage_index = json.loads((staged / f"{result['stage_manifest_sha256']}.json").read_bytes())
        member = json.loads((staged / stage_index["sources"][role]["path"]).read_bytes())
        assert member["upstream_evidence"]["d1_publication_id"] == pool_id
        assert len(member["upstream_evidence"]["d1_composite_id"]) == 64
        if proof is not None:
            assert result["market_counts"]["A"]["eligible_d1_rows"] == 2
            assert result["market_counts"]["A"]["requested"] == 1



@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
@pytest.mark.parametrize(("role", "proof_kind", "code", "reason"), [
    (ROLE, None, "600000", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND"),
    (CLOSE_ROLE, "valid", "600000", "NATIVE_STAGE7_PRIMARY_PLAN_REFERENCE_UNBOUND"),
    (ROLE, "valid", "600001", "FUTU_STAGE_WORKER_SYMBOL_ENTITLEMENT_UNBOUND"),
    (ROLE, "different_principal", "600000", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_INVALID"),
])
def test_032w_sealed_child_rejects_unproven_data_before_sdk_import(
    tmp_path, runtime_pins, native_calendar, role, proof_kind, code, reason,
):
    day = "2026-12-07"
    proof = _prior_proof(day) if proof_kind else None
    if proof_kind == "different_principal":
        proof["sources"][0]["principal_binding_sha256"] = "c" * 64
    _, source, seal, pool_id = _stage_fixture(
        tmp_path.resolve(), delay=0, runtime_pins=runtime_pins, native_calendar=native_calendar,
        day=day, role=role, forbid_sdk=True, proof=proof,
    )
    sdk = source.parent / "futu-stage-sdk"
    home = source.parent / "home"
    scratch = home / "data/futu_stage_acquisition/stage-direct-regression"
    zones = scratch / "zoneinfo"
    for name in ("Asia/Shanghai", "Asia/Hong_Kong", "America/New_York", "UTC", "Etc/UTC"):
        target = zones / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path("/usr/share/zoneinfo") / name, target)
    request = json_bytes({
        "schema": "v4.futu_stage_worker_wire.v1",
        "production_switch": "NO_GO",
        "day": day,
        "role": role,
        "scheduled_for": role_cutoff(day, role).isoformat(),
        "d1_publication_id": pool_id,
        "d1_composite_id": "c" * 64,
        "totals": {"A": 1, "HK": 0},
        "candidates": {"A": [[f"SH.{code}", {"symbol": f"{code}.SH", "name": "Fixture"}]]},
    })
    command = [
        "/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)",
        sys.executable, "-IBS", str(source / WORKER), str(source), str(sdk), str(scratch),
        sha256(request).hexdigest(), seal,
    ]
    child = subprocess.run(command, input=request, cwd=scratch,
                           env={"HOME": str(scratch), "PATH": "/usr/bin:/bin"}, capture_output=True, timeout=10)
    assert child.returncode != 0
    assert child.stderr.splitlines()[-1] == f"ValueError: {reason}".encode()
    assert not (scratch / "sdk-imported").exists()
    assert not (scratch / "reply.json").exists()
