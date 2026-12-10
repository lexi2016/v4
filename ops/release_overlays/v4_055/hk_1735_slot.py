"""Supervise the independent 17:35 readback of the existing native HK cache owner."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Shanghai")
LABEL = "com.lexi.v4core.r21-hk-cache-attestation.1735"
SCHEMA = "v4.hk_1735_independent_natural_slot.v1"
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
        "orders_sent": False, "production_switch": "NO_GO"}
_SHA = re.compile(r"[0-9a-f]{64}")


def _sealed(path, digest, limit):
    meta = path.lstat()
    if (not _SHA.fullmatch(digest) or not path.is_absolute() or path.resolve() != path
            or not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
            or meta.st_mode & 0o022 or not 0 < meta.st_size <= limit):
        raise ValueError("HK1735_PIN_UNBOUND")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) != meta.st_size or sha256(raw).hexdigest() != digest:
        raise ValueError("HK1735_FILE_SHA_MISMATCH")
    return raw


def binding(entry, env):
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise ValueError("HK1735_ISOLATED_PYTHON_REQUIRED")
    _sealed(entry, env["V4_HK1735_ENTRY_SHA256"], 128 * 1024)
    root = Path(env["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"])
    seal = env["V4_RELEASE_MANIFEST_SHA256"]
    manifest = json.loads(_sealed(root / "release_manifest.json", seal, 8 * 1024 * 1024))
    name = "launch/plan_tick.py"
    path = root / name
    raw = _sealed(path, manifest["files"][name], 512 * 1024)
    plan = module_from_spec(spec_from_file_location("launch.plan_tick", path))
    sys.modules["launch.plan_tick"] = plan
    exec(compile(raw, str(path), "exec"), plan.__dict__)
    release = plan.pin_release(root, seal, env["V4_CANDIDATE_COMMIT_SHA"])
    if plan._sealed_operations(root, release).get("allow_natural_admitted_owner") is not True:
        raise ValueError("HK1735_NATIVE_OWNER_POLICY_UNBOUND")
    home = plan._admitted_home(root, release, natural=True)
    native_manifest = Path(env["V4_HK1735_NATIVE_ADDON_MANIFEST_PATH"])
    native_sha = env["V4_HK1735_NATIVE_ADDON_MANIFEST_SHA256"]
    native = json.loads(_sealed(native_manifest, native_sha, 64 * 1024))
    if native.get("base_release_sha256") != seal:
        raise ValueError("HK1735_NATIVE_GENERATION_UNBOUND")
    return root, home, plan, release


def _slot_start(at):
    return at.astimezone(ZONE).replace(hour=17, minute=35, second=0, microsecond=0)


def _slot_due(at):
    start = _slot_start(at)
    return start <= at < start + timedelta(minutes=1)


def observe(binding_value, now):
    root, home, plan, release = binding_value
    plan.install_fence(root, release, writable_state=None, runtime=plan._runtime_pins(root, release))
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.publications import NativePublications
    from v4_core.runner.native_hk_windows import HkCloseWindows, _HkInputsPending
    from v4_core.runner.plan_ledger import PlanLedger

    day = now.date().isoformat()
    day_base = {"business_date": day, "slot": "1735", "publisher_slot": "1730", **SAFE}
    calendar_name = release["session_calendar"]
    calendar = SessionCalendar.load(plan._bound_member(root, calendar_name), release["files"][calendar_name], require_v2=True)
    session = calendar.session("HK_CONNECT", day)
    if session is None:
        return 0, {**day_base, "status": "NOOP", "reason": "HK_MARKET_CLOSED"}
    if session.close_at >= _slot_start(now):
        return 2, {**day_base, "status": "FAILED", "reason": "HK_SESSION_NOT_CLOSED"}
    target = calendar.next_session("HK_CONNECT", day).date
    ledger = PlanLedger(home / "logs/plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    cache_authority = HkCloseWindows(None, calendar, None, ledger, None, None, None, None)
    owner = SimpleNamespace(publications=NativePublications(home / "data", home / "logs"))
    try:
        record = cache_authority._writer_record(owner, day, target, asof=now)
    except (_HkInputsPending, FileNotFoundError):
        return 3, {**day_base, "status": "NOT_READY", "reason": "EXACT_NATURAL_CACHE_NOT_COMPLETE_ASOF",
                   "target_date": target}
    return 0, {**day_base, "status": "READY", "target_date": target,
               "source_publication_id": record["publication_id"], "source_run_id": record["run_id"],
               "source_observed_at": record["observed_at"], "source_input_sha256": record["input_sha256"]}


def supervise(command, *, env, cwd, started, timeout):
    """Capture the waited child OS exit independently of observer business status."""
    with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True, text=True, encoding="utf-8") as child:
        timed_out = False
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            stdout, stderr = child.communicate()
        code = child.returncode
    try:
        child_result = json.loads(stdout) if not timed_out else {}
    except (TypeError, ValueError):
        child_result = {}
    if not isinstance(child_result, dict):
        child_result = {}
    status = child_result.get("status")
    acceptable = {"READY": 0, "NOOP": 0, "NOT_READY": 3}
    matched_status = (isinstance(status, str) and (acceptable.get(status) == code
                      or (status == "FAILED" and code != 0)))
    natural_scope = (child_result.get("slot") == "1735"
                     and child_result.get("business_date") == started.astimezone(ZONE).date().isoformat())
    if timed_out or not matched_status or (status != "FAILED" and not natural_scope):
        status = "FAILED"
        child_result = {"status": status, "reason": "SLOT_CHILD_TIMEOUT" if timed_out else "SLOT_CHILD_RESULT_UNBOUND"}
    return {"schema": SCHEMA, "slot": "1735", "started_at": started.isoformat(),
            "finished_at": datetime.now(ZONE).isoformat(), "status": status, "child_result": child_result,
            "supervisor_pid": os.getpid(), "slot_os_pid": child.pid, "slot_os_exit_code": code,
            "slot_os_exit_scope": "FULL_1735_READBACK_CHILD", "futu_sdk_process_exit_code": None,
            "futu_sdk_exit_scope": "NOT_INVOKED_READ_ONLY_SLOT", "timed_out": timed_out,
            "child_stderr_sha256": sha256(stderr.encode()).hexdigest(), **SAFE}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"--inspect", "--supervise", "--observe"}:
        print("Choose --inspect, --supervise, or --observe", file=sys.stderr)
        return 2
    mode = sys.argv[1]
    env = dict(os.environ)
    entry = Path(__file__).absolute()
    admitted = binding(entry, env)
    root, home, plan, release = admitted
    if mode == "--inspect":
        print(json.dumps({"status": "SEALED_OWNER_POLICY", "slot": "1735", "label": LABEL,
                          "native_addon_manifest_sha256": env["V4_HK1735_NATIVE_ADDON_MANIFEST_SHA256"], **SAFE}))
        return 0
    now = datetime.now(ZONE)
    if mode == "--observe":
        if env.get("V4_HK1735_SUPERVISOR_PID") != str(os.getppid()) or not _slot_due(now):
            return 2
        try:
            status, observation = observe(admitted, now)
        except (KeyError, LookupError, OSError, TypeError, ValueError, RuntimeError) as error:
            status, observation = 2, {"status": "FAILED", "reason": type(error).__name__ + ":" + str(error)[:160]}
        print(json.dumps(observation, ensure_ascii=False, allow_nan=False, sort_keys=True))
        return status
    if os.getppid() != 1 or env.get("XPC_SERVICE_NAME") != LABEL:
        raise ValueError("HK1735_NATURAL_SUPERVISOR_UNBOUND")
    if not _slot_due(now):
        return 0
    env["V4_HK1735_SUPERVISOR_PID"] = str(os.getpid())
    end = _slot_start(now) + timedelta(minutes=1)
    receipt = supervise([sys.executable, "-IBS", str(entry), "--observe"], env=env, cwd=root,
                        started=now, timeout=max(0.01, (end - datetime.now(ZONE)).total_seconds()))
    receipt.update(business_date=now.date().isoformat(), origin="NATURAL", label=LABEL,
                   native_addon_manifest_sha256=env["V4_HK1735_NATIVE_ADDON_MANIFEST_SHA256"],
                   native_base_release_sha256=env["V4_RELEASE_MANIFEST_SHA256"])
    sys.meta_path.insert(0, plan._PinnedFinder(root, release["files"], plan._runtime_pins(root, release), plan._RUNTIME_PACKAGES))
    from v4_core.runner.state import publish_json
    receipt_path = home / "logs/hk_1735" / receipt["business_date"] / f"{uuid4().hex}.json"
    digest = publish_json(receipt_path, receipt)
    print(json.dumps({"receipt_path": str(receipt_path), "receipt_sha256": digest, **receipt}, sort_keys=True))
    return max(0, receipt["slot_os_exit_code"]) if receipt["status"] in {"READY", "NOOP", "NOT_READY"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
