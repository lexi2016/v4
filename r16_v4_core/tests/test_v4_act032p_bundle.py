from hashlib import sha256
import json
from pathlib import Path
import plistlib
import runpy
import shutil
import subprocess
import sys

import pytest

from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA

from test_v4_act032p_session_calendar import native_calendar, pinned_calendar


ROOT = Path(__file__).resolve().parents[1]
BUILDER = runpy.run_path(str(ROOT / "launch" / "build_plan_bundle.py"))


def wire(path, body):
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout.strip().decode()


@pytest.fixture
def bundle_input(tmp_path, native_calendar):
    folder = tmp_path.resolve()
    repo = folder / "git-fixture"
    repo.mkdir()
    git(repo, "init", "-q")
    for subtree in ("launch", "v4_core"):
        shutil.copytree(ROOT / subtree, repo / "r16_v4_core" / subtree,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    overlays = {}
    unmodified_static_count = BUILDER["BASELINE_COUNT"] - 3 - len(BUILDER["REPLACEMENTS"])
    originals = {f"rollout/dist/file-{i}.js": f"frozen-{i}".encode() for i in range(unmodified_static_count)}
    originals.update({
        "rollout/dist/index.html": b'<html><script type="module" src="/assets/plan-fixture.js"></script></html>',
        "rollout/dist/assets/plan-fixture.js": b"const fixture = true;",
        "rollout/research-panel/workbench.html": b"<html>scratch panel</html>",
    })
    for index, (name, git_path) in enumerate(BUILDER["REPLACEMENTS"].items()):
        originals[name] = f"old-{index}".encode()
        raw = f"reviewed-{index}".encode()
        source = repo / git_path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(raw)
        overlays[name] = sha256(raw).hexdigest()
    legacy_patch = repo / "r16_v4_core" / "patches" / "retained.cjs"
    legacy_patch.parent.mkdir(parents=True)
    legacy_patch.write_text("old release patch must stay outside runtime")
    git(repo, "add", "r16_v4_core", "apps")
    git(repo, "-c", "user.name=Local Test", "-c", "user.email=local@example.invalid",
        "commit", "--no-verify", "-qm", "fixture source selection")
    commit = git(repo, "rev-parse", "HEAD")
    (repo / next(iter(BUILDER["REPLACEMENTS"].values()))).write_text("uncommitted data excluded")

    archived = folder / "archived-original"
    for name, raw in originals.items():
        file = archived / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(raw)
    frozen = folder / "032O.json"
    frozen_pin = wire(frozen, {"commit": BUILDER["BASELINE_COMMIT"], "current_static_count": BUILDER["BASELINE_COUNT"],
                              "files": {name: {"after_sha256": sha256(raw).hexdigest()} for name, raw in originals.items()}})
    calendar = folder / "calendar.json"
    calendar.write_bytes(native_calendar.raw)
    calendar_pin = native_calendar.sha256
    dependency = folder / "dependency.json"
    dependency_pin = wire(dependency, {"production_switch": "NO_GO", "files": {"runtime_deps/mock": "a" * 64}})
    runtime_deps = folder / "local-runtime-pins.json"
    runtime = runpy.run_path(str(ROOT / "launch" / "pin_runtime_dependencies.py"))["runtime_pins"]()
    runtime_pin = wire(runtime_deps, runtime)
    retained = folder / "retained-protected-policy.json"
    retained_pin = wire(retained, {"track": "r21_isolated_readonly_18874", "production_switch": "NO_GO",
                                  "home": str(folder / "active" / "release_home"),
                                  "legacy_paths": [str(folder / "legacy" / f"{i}.py") for i in range(41)],
                                  "protected_roots": [str(folder / "protected")]})
    ops = folder / "operations.json"
    ops_pin = wire(ops, {"schema": BUILDER["PROFILE"], "worker_capacity": 2, "network": "DENY",
                         "external_process": "DENY", "allow_local_admitted_owner": True,
                         "allow_natural_admitted_owner": True})
    return {"repo": repo, "commit": commit, "archived_static": (("rollout/", archived / "rollout"),),
            "frozen_manifest": frozen, "frozen_sha256": frozen_pin,
            "calendar_manifest": calendar, "calendar_sha256": calendar_pin,
            "dependency_manifest": dependency, "dependency_sha256": dependency_pin,
            "runtime_dependency_manifest": runtime_deps, "runtime_dependency_sha256": runtime_pin,
            "protection_manifest": retained, "protection_sha256": retained_pin,
            "operation_policy": ops, "operation_sha256": ops_pin, "overlay_pins": overlays}


def inventory(bundle):
    return {path.relative_to(bundle).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in bundle.rglob("*") if path.is_file()}


def test_stage_worker_and_native_roles_have_separate_exact_release_pins(tmp_path, bundle_input):
    folder = tmp_path.resolve()
    home = folder / "formal" / "home"
    sdk = home.parent / "futu-stage-sdk"
    sdk_pins = {}
    for name in BUILDER["FUTU_SDK_ANCHORS"]:
        path = sdk / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# isolated synthetic SDK member\n")
        sdk_pins[name] = sha256(path.read_bytes()).hexdigest()
    day, role = "2026-12-03", "stage/STAGE_0930_0935"
    capture = {"schema": "v4.native_capture_roles.v1", "production_switch": "NO_GO", "home": str(home),
               "roles_by_date": {day: [role, "pool/d1", "preopen/0850"]}}
    worker = {"schema": "v4.futu_stage_worker_policy.v1", "production_switch": "NO_GO", "home": str(home),
              "worker": BUILDER["FUTU_WORKER"], "stage_roles_by_date": {day: [role]},
              "python": sys.executable, "python_sha256": "a" * 64, "sandbox_sha256": "b" * 64,
              "sdk_root": str(sdk), "sdk_files": sdk_pins}
    capfile, futufile = folder / "cap.json", folder / "futu.json"
    inputs = {**bundle_input, "native_capture_roles_manifest": capfile, "native_capture_roles_sha256": wire(capfile, capture),
              "futu_stage_worker_manifest": futufile, "futu_stage_worker_sha256": wire(futufile, worker)}
    out = folder / "release-worker"
    BUILDER["build_bundle"](output=out, **inputs)
    release = json.loads((out / "release_manifest.json").read_bytes())
    for role_key, name, packet in (("native_capture_roles", BUILDER["CAPTURE_SCOPE"], capture),
                                   ("futu_stage_worker", BUILDER["FUTU_SCOPE"], worker)):
        assert release[role_key] == name
        assert release["files"][name] == sha256((out / name).read_bytes()).hexdigest()
        assert json.loads((out / name).read_bytes()) == packet
    malformed = {**worker, "stage_roles_by_date": {day: ["stage/STAGE_0935_0940"]}}
    with pytest.raises(ValueError, match="CANDIDATE_FUTU_WORKER_SCOPE_UNBOUND"):
        BUILDER["build_bundle"](output=folder / "ungranted", **{
            **inputs, "futu_stage_worker_sha256": wire(futufile, malformed),
        })
    inputs["futu_stage_worker_sha256"] = wire(futufile, worker)
    (sdk / "six.py").write_text("# changed after seal")
    with pytest.raises(ValueError, match="CANDIDATE_FUTU_SDK_SHA_MISMATCH"):
        BUILDER["build_bundle"](output=folder / "changed-sdk", **inputs)


def test_standard_bundle_seals_existing_timed_source_actor_and_rejects_interactive_capture(tmp_path, bundle_input):
    from launch.plan_public_source import ENTRY, OPERATIONS, POLICY, SCHEMA

    home, day = tmp_path / "sealed" / "home", "2026-12-03"
    capture, actor = tmp_path / "capture.json", tmp_path / "actor.json"
    scoped = {"schema": "v4.native_capture_roles.v1", "production_switch": "NO_GO", "home": str(home),
              "roles_by_date": {day: [role for role, _ in OPERATIONS.values()]}}
    policy = {"schema": SCHEMA, "production_switch": "NO_GO", "home": str(home),
              "operations": {alias: {"https_host": host, "role": role} for alias, (role, host) in OPERATIONS.items()}}
    inputs = {**bundle_input, "native_capture_roles_manifest": capture,
              "native_capture_roles_sha256": wire(capture, scoped), "timed_context_owner_manifest": actor}
    denied = {**policy, "operations": {**policy["operations"], "us-close": {
        **policy["operations"]["us-close"], "https_host": "wrong.example"}}}
    with pytest.raises(ValueError, match="PLAN_TIMED_CONTEXT_POLICY_UNBOUND"):
        BUILDER["build_bundle"](output=tmp_path / "wrong-host", **inputs,
                               timed_context_owner_sha256=wire(actor, denied))
    out = tmp_path / "timed-source"
    receipt = BUILDER["build_bundle"](output=out, **inputs, timed_context_owner_sha256=wire(actor, policy))
    release = json.loads((out / "release_manifest.json").read_bytes())
    assert release["timed_context_owner"] == POLICY
    assert release["files"][ENTRY] == sha256((out / ENTRY).read_bytes()).hexdigest()
    env = {"V4_RELEASE_MANIFEST_SHA256": receipt["release_manifest_sha256"],
           "V4_CANDIDATE_COMMIT_SHA": bundle_input["commit"]}

    def run(action):
        return subprocess.run([sys.executable, "-IBS", str(out / ENTRY), action],
                              env=env, capture_output=True, timeout=12)

    inspected = run("inspect")
    assert inspected.returncode == 0, inspected.stderr.decode()
    detail = json.loads(inspected.stdout)
    assert detail["owner_started"] is False and detail["calendar_sha256"] == bundle_input["calendar_sha256"]
    refused = run("us-close")
    assert refused.returncode != 0 and b"SUPERVISOR_UNBOUND" in refused.stderr


def test_timed_actor_python_audit_limits_dns_port_stage_and_subprocess(tmp_path):
    from launch.plan_public_source import audit_hook

    allowed_address = ("203.0.113.3", 443)
    stage = tmp_path / "data" / "native_inputs" / "2026-12-03" / "staged"
    audit = audit_hook("www.futunn.com", lambda address: address == allowed_address, stage,
                       (tmp_path / "protected",), frozenset())
    audit("socket.getaddrinfo", ("www.futunn.com", 443))
    audit("socket.connect", (None, allowed_address))
    with pytest.raises(PermissionError, match="EXTERNAL_IO_DENIED"):
        audit("socket.getaddrinfo", ("query1.finance.yahoo.com", 443))
    with pytest.raises(PermissionError, match="EXTERNAL_IO_DENIED"):
        audit("socket.connect", (None, ("127.0.0.1", 8873)))
    with pytest.raises(PermissionError, match="EXTERNAL_IO_DENIED"):
        audit("subprocess.Popen", ())
    audit("os.mkdir", (stage.parent,))
    with pytest.raises(PermissionError, match="WRITE_OUTSIDE_STAGE"):
        audit("os.rename", (stage / "packet.json", stage.parent / "manifest.json"))


def test_bundle_refuses_legacy_natural_calendar_but_preserves_replay(tmp_path, bundle_input, pinned_calendar):
    bundle_input["calendar_manifest"].write_bytes(pinned_calendar.raw)
    bundle_input["calendar_sha256"] = pinned_calendar.sha256
    output = tmp_path.resolve() / "legacy-natural"
    with pytest.raises(ValueError, match="CANDIDATE_SEALED_MARKET_CALENDAR_REQUIRED:EXCHANGE_CALENDAR_NATIVE_V2_REQUIRED"):
        BUILDER["build_bundle"](output=output, **bundle_input)
    assert not output.exists()
    policy = bundle_input["operation_policy"]
    operations = json.loads(policy.read_bytes())
    operations["allow_natural_admitted_owner"] = False
    bundle_input["operation_sha256"] = wire(policy, operations)
    with pytest.raises(ValueError, match="CANDIDATE_SEALED_MARKET_CALENDAR_REQUIRED:EXCHANGE_CALENDAR_NATIVE_V2_REQUIRED"):
        BUILDER["build_bundle"](output=tmp_path.resolve() / "legacy-local", **bundle_input)
    operations["allow_local_admitted_owner"] = False
    bundle_input["operation_sha256"] = wire(policy, operations)
    output = tmp_path.resolve() / "legacy-replay"
    BUILDER["build_bundle"](output=output, **bundle_input)
    assert (output / "pins/calendar.json").read_bytes() == pinned_calendar.raw


def test_build_is_reproducible_without_uncommitted_source_or_historical_patch(tmp_path, bundle_input):
    first, second = tmp_path.resolve() / "release-a", tmp_path.resolve() / "release-b"
    left = BUILDER["build_bundle"](output=first, **bundle_input)
    right = BUILDER["build_bundle"](output=second, **bundle_input)
    assert left == right and inventory(first) == inventory(second)
    assert left["frozen_static"]["verified"] == 50 and left["historical_patch_runtime_members"] == 0
    assert (first / next(iter(BUILDER["REPLACEMENTS"]))).read_bytes() == b"reviewed-0"
    assert not any("patches/" in path for path in inventory(first))
    manifest = json.loads((first / "release_manifest.json").read_bytes())
    assert len(manifest["legacy_paths"]) == 41 and manifest["production_allowed"] is False
    assert not {"trade_date", "next_trade_date"} & manifest.keys()
    script = "v4_core/runner/preopen_board_gate.cjs"
    assert manifest["preopen_browser_capability"] == {
        "status": "BLOCKED", "script": script, "script_sha256": manifest["files"][script],
    }
    assert manifest["files"][script] == sha256((first / script).read_bytes()).hexdigest()

    archived = bundle_input["archived_static"][0][1] / "dist" / "file-0.js"
    archived.write_bytes(b"broken evidence")
    missing = tmp_path.resolve() / "should-not-be-created"
    with pytest.raises(ValueError, match="FROZEN_STATIC_UNAVAILABLE"):
        BUILDER["build_bundle"](output=missing, **bundle_input)
    assert not missing.exists()


def test_bundle_recurring_plist_and_controlled_admitted_owner(tmp_path, bundle_input):
    folder = tmp_path.resolve()
    homeschool = folder / "fake-home"
    workspace = homeschool / ".codex" / "isolated-runs" / "fixture"
    rollout = workspace / "rollout"
    rollout.mkdir(parents=True)
    output = rollout / "runtime_source"
    release = BUILDER["build_bundle"](output=output, **bundle_input)
    entry = output / "launch" / "plan_tick.py"
    env = {"HOME": str(homeschool), "V4_RELEASE_MANIFEST_SHA256": release["release_manifest_sha256"],
           "V4_CANDIDATE_COMMIT_SHA": bundle_input["commit"]}

    def run(*args):
        return subprocess.run([sys.executable, "-IBS", str(entry), *args], env=env,
                              cwd=output, capture_output=True, timeout=10)

    rendered = run("--owner-mode", "natural", "render-plist")
    assert rendered.returncode == 0, rendered.stderr.decode()
    plist = plistlib.loads(rendered.stdout)
    assert plist["ProgramArguments"][-4:] == [str(entry), "--owner-mode", "natural", "daemon"]
    assert plist["Label"] == plist["EnvironmentVariables"]["V4_PLAN_NATIVE_LAUNCH_LABEL"]
    assert len(plist["StartCalendarInterval"]) == 38
    assert all(set(value) == {"Hour", "Minute"} for value in plist["StartCalendarInterval"])
    inspected = run("--owner-mode", "natural", "inventory")
    assert inspected.returncode == 0, inspected.stderr.decode()
    capability = json.loads(inspected.stdout)
    assert capability["stage_sdk"] == capability["preopen_browser"] == "BLOCKED"
    assert capability["fixed_clock_count"] == 38 and len(capability["dynamic_event_families"]) == 4
    owners = {(row["time"], row["task"]): row for row in capability["fixed_owner_rows"]}
    unbound = {
        ("17:20", "hk_ingest"),
        ("17:30", "hk_cache_write"), ("18:00", "hk_cache_read"),
    }
    for key in unbound:
        assert (owners[key]["binding"], owners[key]["reason"]) == ("BLOCKED", "NATIVE_OWNER_ADAPTER_UNBOUND")
    preopen_owner = owners[("07:00", "preopen_research")]
    assert (preopen_owner["binding"], preopen_owner["reason"]) == ("BLOCKED", "PREOPEN_BROWSER_CAPABILITY_UNBOUND")
    assert capability["preopen_gate_receipt"] == "NATURAL_ATTEMPT_BOUND_FAIL_CLOSED"
    assert capability["preopen_browser_evidence_scope"] == "SEALED_NATURAL_ATTEMPT"
    assert capability["external_io_evidence"]["launcher_python_audit_denials"] is None
    assert capability["network"] == capability["external_process"] == "DENY"
    assert "DESCENDANT_NEGATIVE_EGRESS_AND_HTTP_GET_ONLY_UNATTESTED" in capability["preopen_browser_capability_gaps"]
    admitted = {
        ("01:00", "overnight_materials"), ("02:00", "overnight_industry_mapping"),
        ("06:30", "preopen_cross_check"), ("08:00", "preopen_market_inputs"), ("08:30", "preopen_market_context"),
        ("11:30", "native_workflow"), ("15:30", "a_daily_preflight"), ("15:40", "a_daily_primary"),
        ("16:10", "a_daily_retry"), ("16:10", "manager_workbench"), ("16:30", "native_workflow"),
    }
    for key in admitted:
        assert owners[key]["binding"] == "EXACT_ADMITTED_OWNER"
    refused = run("--owner-mode", "natural", "daemon")
    assert refused.returncode != 0 and b"PLAN_NATURAL_OWNER_SUPERVISOR_UNBOUND" in refused.stderr

    home = workspace / "plan_candidate_home"
    home.mkdir(mode=0o700)
    marker = home / ".v4-native-capture-scope.json"
    wire(marker, {"schema": "v4.native_capture_scope.v1", "purpose": "ISOLATED_NATIVE_CAPTURE",
                  "workspace": str(workspace), "home": str(home), "production_allowed": False})
    marker.chmod(0o600)
    day, current, role = "2026-12-01", "2026-12-01T22:00:00+08:00", "research/2200"
    preopen = run("--owner-mode", "admitted", "tick", "--at", f"{day}T07:00:00+08:00")
    assert preopen.returncode == 0, preopen.stderr.decode()
    assert json.loads(preopen.stdout)["events"][f"{day}/fixed:0700:preopen_research"]["reason"] == (
        "BLOCKED:PREOPEN_BROWSER_CAPABILITY_UNBOUND")
    stage = home / "data" / "native_inputs" / day / "staged"
    source = wire(stage / "research-source.json", {
        "trade_date": day, "role": role, "capture_mode": REAL_CAPTURE, "status": "READY",
        "observed_at": current, "source_timestamp": current, "source_rows": [], "stock_master": {}, **SAFE,
    })
    raw = json.dumps({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                      "capture_owner": "controlled-test-owner",
                      "sources": {role: {"path": "research-source.json", "sha256": source}}, **SAFE},
                     ensure_ascii=False, sort_keys=True).encode()
    (stage / f"{sha256(raw).hexdigest()}.json").write_bytes(raw)
    accepted = run("--owner-mode", "admitted", "tick", "--at", current)
    assert accepted.returncode == 0, accepted.stderr.decode()
    receipt = json.loads(accepted.stdout)
    row = receipt["events"][f"{day}/fixed:2200:hourly_research"]
    assert receipt["origin"] == "CONTROLLED_ADMITTED_OWNER" and receipt["history_calls"] == 0
    assert receipt["history_calls_basis"] == "DENY_POLICY_NOT_A_RUNTIME_COUNT"
    assert type(receipt["external_io_evidence"]["launcher_python_audit_denials"]) is int
    assert receipt["external_io_evidence"]["runtime_telemetry"]["futu_history_calls"] is None
    assert row["status"] == "PARTIAL", row
    assert row["refs"][0].startswith("native:research/2200:")
    assert (home / "logs" / "plan_ledger" / day / "plan.json").is_file()
    assert not (workspace / "plan_natural_admitted_home").exists()



def test_bundle_refuses_direct_browser_opt_in_before_reading_the_pin(tmp_path, bundle_input):
    output = tmp_path / "candidate-would-not-be-written"
    with pytest.raises(ValueError, match="PREOPEN_CHROME_CRASHPAD_PROCESS_UNADMITTED"):
        BUILDER["build_bundle"](output=output, browser_runtime_manifest=tmp_path / "missing-browser.json",
                                  browser_runtime_sha256="b" * 64, **bundle_input)
    assert not output.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires isolated macOS Seatbelt")
def test_sealed_scratch_api_reads_publication_from_the_plan_home(tmp_path, bundle_input):
    from http.client import HTTPConnection
    import os
    import select
    import socket

    workspace = tmp_path / "fake-home" / ".codex" / "isolated-runs" / "fixture"
    rollout = workspace / "rollout"
    rollout.mkdir(parents=True)
    home = workspace / "plan_candidate_home"
    home.mkdir(mode=0o700)
    marker = home / ".v4-native-capture-scope.json"
    wire(marker, {"schema": "v4.native_capture_scope.v1", "purpose": "ISOLATED_NATIVE_CAPTURE",
                  "workspace": str(workspace), "home": str(home), "production_allowed": False})
    marker.chmod(0o600)
    (home / "logs").mkdir()
    (home / "data" / "bars").mkdir(parents=True)
    day, at, role = "2026-12-01", "2026-12-01T22:00:00+08:00", "research/2200"
    stage = home / "data" / "native_inputs" / day / "staged"
    source = wire(stage / "scratch_research.json", {
        "trade_date": day, "role": role, "capture_mode": REAL_CAPTURE, "status": "READY",
        "observed_at": at, "source_timestamp": at, "source_rows": [], "stock_master": {}, **SAFE,
    })
    raw = json.dumps({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                      "capture_owner": "controlled-owner-shared-home",
                      "sources": {role: {"path": "scratch_research.json", "sha256": source}}, **SAFE},
                     ensure_ascii=False, sort_keys=True).encode()
    (stage / f"{sha256(raw).hexdigest()}.json").write_bytes(raw)
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    assert port >= 49152
    api_spec = tmp_path / "api.json"
    api_pin = wire(api_spec, {"schema": "v4.plan_scratch_api.v1", "home": str(home), "port": port,
                             "frontend_script": "/assets/plan-fixture.js"})
    api_deps = tmp_path / "api-dependencies.json"
    pin_dependencies = runpy.run_path(str(ROOT / "launch" / "pin_runtime_dependencies.py"))
    api_dep_pin = wire(api_deps, pin_dependencies["runtime_pins"](api=True))
    output = rollout / "runtime_source"
    release = BUILDER["build_bundle"](output=output, scratch_api_manifest=api_spec, scratch_api_sha256=api_pin,
                                      api_runtime_dependency_manifest=api_deps, api_runtime_dependency_sha256=api_dep_pin,
                                      **bundle_input)
    entry = output / "launch" / "plan_tick.py"
    env = {"V4_RELEASE_MANIFEST_SHA256": release["release_manifest_sha256"],
           "V4_CANDIDATE_COMMIT_SHA": bundle_input["commit"], "HOME": str(workspace.parent.parent.parent)}
    command = [sys.executable, "-IBS", str(entry), "--owner-mode", "admitted"]
    tick = subprocess.run([*command, "tick", "--at", at], env=env, cwd=output, capture_output=True,
                          text=True, timeout=12)
    assert tick.returncode == 0, tick.stderr
    row = json.loads(tick.stdout)["events"][f"{day}/fixed:2200:hourly_research"]
    assert row["status"] == "PARTIAL" and row["refs"][0].startswith("native:research/2200:")

    def request(method, path):
        connection = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    with subprocess.Popen([*command, "scratch-api"], cwd=output, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as api:
        try:
            assert select.select([api.stdout], [], [], 10)[0], "scratch API readiness timeout"
            line = api.stdout.readline()
            if not line:
                _, errors = api.communicate(timeout=4)
                pytest.fail(errors[-4200:])
            identity = json.loads(line)
            assert identity["listener"] == ["127.0.0.1", port] and identity["native_home"] == str(home)
            status, result = request("GET", f"/api/v4/research/hourly?archive_date={day}&slot=2200")
            assert status == 200, result[:300]
            hourly = json.loads(result)
            assert hourly["source_publication_id"] == row["refs"][0].rsplit(":", 1)[1]
            assert hourly["archive_date"] == day and hourly["slot"] == "2200"
            status, result = request("GET", "/api/v4/runtime-graph/frontend-build")
            assert status == 200, result[:300]
            frontend = json.loads(result)
            assert frontend["status"] == "VERIFIED" and frontend["api_manifest_sha256"] == release["release_manifest_sha256"]
            assert frontend["bundle_sha256"] == sha256(b"const fixture = true;").hexdigest()
            assert request("POST", "/api/v4/runtime-graph/frontend-build")[0] == 405
        finally:
            if api.poll() is None:
                api.terminate()
            _, errors = api.communicate(timeout=5)
        assert api.returncode in {0, -15}, errors[-2000:]
    if location := os.environ.get("V4_G11_SCRATCH_API_EVIDENCE"):
        with Path(location).open("x") as evidence:
            json.dump({"scope": "CONTROLLED_SEALED_SAME_HOME_SCRATCH", "startup": identity,
                       "verified_frontend_build": frontend, "same_home_research_publication_ref": row["refs"][0],
                       "source_publication_id": hourly["source_publication_id"], "post_status": 405,
                       "api_distribution_count": len(pin_dependencies["API_DISTRIBUTIONS"]),
                       "api_process_exit": api.returncode, "live_change": False}, evidence, sort_keys=True)
