"""Managed headless observer for the exact already-running natural 07:00 attempt."""
from datetime import datetime
from hashlib import file_digest, sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from time import monotonic, sleep
from zoneinfo import ZoneInfo
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile


_LABEL = "com.lexi.v4core.r21-preopen-natural-renderer"
_ZONE = ZoneInfo("Asia/Shanghai")
_SCHEMA = "v4.preopen_natural_renderer_policy.v1"
_ENTRY = "plan_preopen_natural_renderer.py"
_EVENT = "fixed:0700:preopen_research"
_GATE = "v4_core/runner/preopen_board_gate.py"
_SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
_HEX = re.compile("[a-f0-9]{64}")
_ID = re.compile("[a-zA-Z0-9_-]{1,100}")
_NODE = r"""
const Module=require('node:module');
const [source, playwright, browserPath, day]=process.argv.slice(1);
const loaded=new Module('sealed_preopen_board_gate.cjs');
loaded._compile(Buffer.from(source, 'base64').toString('utf8'), loaded.filename ?? 'sealed_preopen_board_gate.cjs');
const {createPipeTransport, verifyBrowser}=loaded.exports;
const {chromium}=require(playwright);
(async () => {
  const broker=createPipeTransport();
  let browser;
  process.once('SIGTERM',async()=>{try {if(browser)await browser.close();} finally{process.exit(2);}});
  try {
    browser=await chromium.launch({executablePath:browserPath,headless:true,timeout:9000,
      args:['--no-first-run','--disable-background-networking','--disable-breakpad','--proxy-server=http://127.0.0.1:1']});
    const result=await verifyBrowser(day,browser,broker.read);
    console.log(JSON.stringify({type:'result',result}));
  } finally { broker.close(); if(browser)await browser.close(); }
})().catch(()=> {process.exitCode=2;});
"""


def _member(path, pin, *, limit, keep=True):
    if not isinstance(pin, str) or _HEX.fullmatch(pin) is None or path.resolve() != path:
        raise ValueError("PREOPEN_RENDERER_MEMBER_SCOPE_UNBOUND")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        meta = os.fstat(handle.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
                or meta.st_mode & 0o022 or not 0 < meta.st_size <= limit):
            raise ValueError("PREOPEN_RENDERER_MEMBER_INVALID")
        if not keep:
            actual = file_digest(handle, "sha256").hexdigest()
            if actual != pin:
                raise ValueError("PREOPEN_RENDERER_MEMBER_SHA_MISMATCH")
            return None
        raw = handle.read(limit + 1)
    if len(raw) != meta.st_size or sha256(raw).hexdigest() != pin:
        raise ValueError("PREOPEN_RENDERER_MEMBER_SHA_MISMATCH")
    return raw


def _module(name, path, raw):
    value = module_from_spec(spec_from_file_location(name, path))
    exec(compile(raw, str(path), "exec", dont_inherit=True), value.__dict__)
    return value


def _bootstrap(policy_file, policy_sha):
    policy = json.loads(_member(policy_file, policy_sha, limit=16 * 1024))
    if (policy.get("schema") != _SCHEMA or policy.get("origin") != "NATURAL_DELEGATED_OBSERVER"
            or policy.get("label") != _LABEL or any(policy.get(k) is not v for k, v in _SAFE.items())):
        raise ValueError("PREOPEN_RENDERER_POLICY_UNBOUND")
    entry = Path(__file__).absolute()
    if entry.name != _ENTRY or policy_file.parent != entry.parent:
        raise ValueError("PREOPEN_RENDERER_ENTRY_UNBOUND")
    _member(entry, policy["helper_sha256"], limit=128 * 1024)
    base = Path(policy["base_root"])
    base_pin = policy["owner_release_sha256"]
    root_release = json.loads(_member(base / "release_manifest.json", base_pin, limit=8 * 1024 * 1024))
    files = root_release["files"]
    lazy = Path(policy["lazy_entry"])
    lazy_mod = _module("_preopen_exact_facade", lazy, _member(lazy, policy["lazy_entry_sha256"], limit=128 * 1024))
    lazy_pins = json.loads(_member(lazy.with_name("timed_context_addon_manifest.json"),
                                  policy["lazy_manifest_sha256"], limit=64 * 1024))
    if (lazy_pins["original_release_sha256"] != base_pin
            or lazy_pins["original_commit"] != root_release["candidate_commit_sha"]):
        raise ValueError("PREOPEN_RENDERER_FACADE_BASE_UNBOUND")
    mods = lazy_mod.approved_modules(base, lazy.parent, files, lazy_pins["modules"])
    gate_path = entry.with_name("preopen_board_gate.py")
    _member(base / _GATE, files[_GATE], limit=256 * 1024)
    owner_addon = json.loads(_member(Path(policy["owner_addon_manifest"]), policy["owner_addon_manifest_sha256"],
                                    limit=64 * 1024))
    owner_gate = owner_addon.get("modules", {}).get("v4_core.runner.preopen_board_gate", {})
    if (owner_addon.get("schema") != "v4.r21_dynamic_d1_research_with_natural_preopen.v1"
            or owner_addon.get("base_release_sha256") != base_pin
            or owner_gate != {"prior_sha256": files[_GATE], "sha256": policy["broker_sha256"]}):
        raise ValueError("PREOPEN_RENDERER_OWNER_ADDON_UNBOUND")
    mods["v4_core.runner.preopen_board_gate"] = base / _GATE, _member(
        gate_path, policy["broker_sha256"], limit=256 * 1024)
    lazy_mod.register_modules(mods)
    sys.path.insert(0, str(base))
    plan_path = base / "launch/plan_tick.py"
    _member(plan_path, files["launch/plan_tick.py"], limit=256 * 1024)
    from launch.plan_tick import pin_release
    from v4_core.runner import preopen_board_gate as gate

    release = pin_release(base, base_pin, root_release["candidate_commit_sha"])
    logs = Path(policy["logs"])
    ledger = Path(policy["ledger"])
    managed = gate.natural_renderer_policy(policy_file, policy_sha, logs=logs, ledger=ledger, release_seal=base_pin)
    if (not logs.is_absolute() or ledger != logs / "plan_ledger" or logs.resolve() != logs
            or not logs.is_dir() or any(logs.is_relative_to(Path(path)) for path in release["protected_roots"])):
        raise ValueError("PREOPEN_RENDERER_LOG_SCOPE_UNBOUND")
    return managed, release, gate


def _runtime(policy, package_dir):
    raw = _member(package_dir / "renderer-runtime.json", policy["runtime_manifest_sha256"], limit=256 * 1024)
    inventory = json.loads(raw)
    required = {"node", "playwright", "browser", "members"}
    if set(inventory) != required:
        raise ValueError("PREOPEN_RENDERER_RUNTIME_POLICY_UNBOUND")
    node, playwright, browser = (Path(inventory[k]) for k in ("node", "playwright", "browser"))
    packages = (playwright, playwright.with_name("playwright-core"), browser.parent)
    expected = inventory["members"]
    if (node.name != "node" or playwright.name != "playwright" or browser.name != "chrome-headless-shell"
            or len(expected) > 512 or str(node) not in expected or str(browser) not in expected
            or any(not path.is_absolute() or path.resolve() != path for path in (node, *packages))
            or any(path not in packages and path != node and not any(path.is_relative_to(p) for p in packages)
                   for path in map(Path, expected))):
        raise ValueError("PREOPEN_RENDERER_RUNTIME_SCOPE_UNBOUND")
    actual = {str(node)}
    for root in packages:
        for folder, subfolders, files in os.walk(root, followlinks=False):
            if any((Path(folder) / item).is_symlink() for item in (*subfolders, *files)):
                raise ValueError("PREOPEN_RENDERER_RUNTIME_SYMLINK_DENIED")
            actual.update(str(Path(folder) / name) for name in files)
            if len(actual) > 512:
                raise ValueError("PREOPEN_RENDERER_RUNTIME_MEMBER_LIMIT")
    if actual != set(expected):
        raise ValueError("PREOPEN_RENDERER_RUNTIME_MEMBERS_UNBOUND")
    for member, pin in expected.items():
        _member(Path(member), pin, limit=192 * 1024 * 1024, keep=False)
    return node, playwright, browser


def _admitted_attempt(policy, gate, announced_start, clock):
    from v4_core.runner.plan import CLAIM_WINDOW
    from v4_core.runner.plan_ledger import PlanLedger

    logs = Path(policy["logs"])
    ledger_root = Path(policy["ledger"])
    day = announced_start.date().isoformat()
    ref = {"path": str(ledger_root.relative_to(logs)), "event_key": _EVENT, "origin": "NATURAL_ADMITTED_OWNER"}
    while clock() < announced_start + CLAIM_WINDOW:
        try:
            event = PlanLedger(ledger_root, origin=ref["origin"]).read(day)["events"][_EVENT]
        except (FileNotFoundError, KeyError):
            event = None
        if event and event["state"] == "RUNNING":
            attempt_id = event["attempts"][-1]["attempt_id"]
            if not isinstance(attempt_id, str) or _ID.fullmatch(attempt_id) is None:
                raise ValueError("PREOPEN_RENDERER_PLAN_ATTEMPT_UNBOUND")
            identity = {"observation_date": day, "window": announced_start.strftime("%H%M"),
                        "attempt_id": attempt_id, "release_manifest_sha256": policy["owner_release_sha256"]}
            deadline, _ = gate._bound_plan(logs, ref, identity, running=True)
            return ref, identity, deadline
        if event and event["state"] in {"DONE", "PARTIAL", "FAILED", "MISSED"}:
            break
        sleep(0.25)
    raise ValueError("PREOPEN_RENDERER_RUNNING_ATTEMPT_UNAVAILABLE")


def _fence(args, scratch, proof_root, protected, legacy, deadline, clock):
    marker, enabled = object(), False
    child_pid = None
    write = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

    def path_gate(value, *, mutating=False):
        if not isinstance(value, (str, bytes, os.PathLike)):
            return
        path = Path(os.path.abspath(os.fsdecode(value)))
        for member in (path, path.resolve()):
            if member in legacy or any(member.is_relative_to(root) for root in protected):
                raise PermissionError("PREOPEN_RENDERER_PROTECTED_PATH")
            if mutating and not member.is_relative_to(scratch) and not member.is_relative_to(proof_root):
                raise PermissionError("PREOPEN_RENDERER_WRITE_OUTSIDE_WORKER")

    def check(event, values):
        nonlocal enabled
        if event == "v4.preopen.renderer.audit_probe" and values == (marker,):
            enabled = True
        if (event == "subprocess.Popen" and child_pid is None and len(values) == 4
                and values[0] == args[0] and list(values[1]) == args):
            return
        if (event == "os.kill" and child_pid is not None and values[0] == child_pid
                and values[1] in {signal.SIGTERM, signal.SIGKILL}):
            return
        if event == "socket.getaddrinfo" and values[:2] == ("127.0.0.1", 18874):
            return
        if event == "socket.__new__" and values[1:3] == (socket.AF_INET, socket.SOCK_STREAM):
            return
        if event == "socket.connect" and values[1] == ("127.0.0.1", 18874):
            return
        if event.startswith(("socket.", "subprocess.", "sqlite3.connect", "ctypes.", "os.exec", "os.spawn")) or event in {
            "os.kill", "os.posix_spawn", "os.fork", "os.system",
        }:
            raise PermissionError("PREOPEN_RENDERER_EXTERNAL_IO_DENIED")
        if event == "open":
            path_gate(values[0], mutating=bool(values[2] & write))
        if event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.chown", "os.truncate"}:
            path_gate(values[0], mutating=True)
        if event in {"os.rename", "os.link", "os.symlink"}:
            path_gate(values[0], mutating=True)
            path_gate(values[1], mutating=True)
            if event == "os.link" and clock() >= deadline:
                raise PermissionError("PREOPEN_RENDERER_MAILBOX_AFTER_CLAIM")

    def set_child(pid):
        nonlocal child_pid
        child_pid = pid

    sys.addaudithook(check)
    sys.audit("v4.preopen.renderer.audit_probe", marker)
    if not enabled:
        raise ValueError("PREOPEN_RENDERER_AUDIT_UNAVAILABLE")
    return set_child


def _render(policy, release, gate, ref, identity, deadline, renderer, runtime, clock):
    from base64 import b64encode

    logs = Path(policy["logs"])
    proof_root = logs / gate._RENDERER_FOLDER
    day = identity["observation_date"]
    node, playwright, browser = runtime
    protected = tuple(Path(p) for p in release["protected_roots"])
    legacy = frozenset(Path(p) for p in release["legacy_paths"])
    proof_root.mkdir(mode=0o700, exist_ok=True)
    if proof_root.resolve() != proof_root or proof_root.stat().st_mode & 0o077:
        raise ValueError("PREOPEN_RENDERER_MAILBOX_UNBOUND")
    target = proof_root / day / f"{identity['attempt_id']}.json"
    if target.exists() or target.is_symlink():
        raise ValueError("PREOPEN_RENDERER_ATTEMPT_ALREADY_HAS_RECEIPT")
    scratch = Path(tempfile.mkdtemp(prefix="browser-", dir=proof_root)).resolve()
    try:
        sandbox = gate._sandbox_profile(tuple(map(str, protected)), (str(node), str(browser)))
        sandbox += f'(deny file-write* (require-not (subpath {json.dumps(str(scratch), ensure_ascii=False)})))'
        if legacy:
            paths = " ".join(f"(literal {json.dumps(str(path), ensure_ascii=False)})" for path in sorted(legacy))
            sandbox += f"(deny file-read* file-write* {paths})"
        args = ["/usr/bin/sandbox-exec", "-p", sandbox, str(node), "--no-global-search-paths", "-e", _NODE,
                b64encode(renderer).decode("ascii"), str(playwright), str(browser), day]
        set_child = _fence(args, scratch, proof_root, protected, legacy, deadline, clock)
        gate._bound_plan(logs, ref, identity, running=True)
        started = clock()
        remaining = min(gate._CHROME_TIMEOUT, (deadline - started).total_seconds())
        if remaining < 1:
            raise ValueError("PREOPEN_RENDERER_WINDOW_ELAPSED")
        limit = monotonic() + remaining
        broker = gate._GateReadBroker(day)
        initial = broker.reply({"method": "GET", "url": gate._ORIGIN + gate._HISTORY}, limit)
        if initial.get("status") != 200 or not broker.history or not broker.source or not broker.pin:
            raise ValueError("PREOPEN_RENDERER_COMPOSITE_BASE_UNAVAILABLE")
        history = {"source_date": broker.source, "composite_publication_id": broker.pin,
                   "sha256": sha256(broker.history[2]).hexdigest()}
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=gate._browser_environment(str(scratch)), start_new_session=True) as child:
            set_child(child.pid)
            try:
                result = gate._broker_exchange(child, broker, limit)
                if child.wait(timeout=max(0.01, min(2.0, gate._remaining(limit)))) != 0:
                    raise ValueError("PREOPEN_RENDERER_CHILD_RUN_FAILED")
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=2)
        finished = clock()
        current_deadline, _ = gate._bound_plan(logs, ref, identity, running=True)
        if not started <= finished < min(deadline, current_deadline):
            raise ValueError("PREOPEN_RENDERER_COMPLETED_AFTER_DEADLINE")
        gate._gate_result(result, day)
        stats = {name: getattr(broker, name) for name in ("forwarded", "refused", "responses", "received",
                                                         "redirects", "provenance_rejections")}
        record = {"schema": gate._RENDERER_SCHEMA, "origin": gate._RENDERER_ORIGIN, "plan_ref": ref,
                  **identity, **{k: policy[k] for k in ("policy_sha256", "helper_sha256", "renderer_sha256")},
                  "started_at": started.isoformat(), "finished_at": finished.isoformat(),
                  "result": result, "history": history, "broker": {**stats, "response_bytes": broker.size}, **_SAFE}
        gate.validate_natural_renderer_visual_proof(record, day)
        raw = gate.json_bytes(record)
        if len(raw) > gate._LIMIT:
            raise ValueError("PREOPEN_RENDERER_RECEIPT_TOO_LARGE")
        target.parent.mkdir(mode=0o700, exist_ok=True)
        if target.parent.resolve() != target.parent:
            raise ValueError("PREOPEN_RENDERER_MAILBOX_UNBOUND")
        temp = scratch / "proof.json"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if clock() >= min(deadline, current_deadline):
            raise ValueError("PREOPEN_RENDERER_COMPLETED_AFTER_DEADLINE")
        os.link(temp, target)
        temp.unlink()
        return {"status": result["status"], "attempt_id": identity["attempt_id"],
                "receipt_sha256": sha256(raw).hexdigest(), "finished_at": finished.isoformat()}
    finally:
        for folder, dirs, files in os.walk(scratch, topdown=False, followlinks=False):
            for name in (*files, *dirs):
                item = Path(folder) / name
                if item.is_symlink() or not item.is_dir():
                    item.unlink()
                else:
                    item.rmdir()
        scratch.rmdir()


def main():
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or sys.argv[1:] not in (["inspect"], ["run"])):
        raise ValueError("PREOPEN_RENDERER_INVOCATION_UNBOUND")
    entry = Path(__file__).absolute()
    env = os.environ
    mode = sys.argv[1]
    if mode == "run" and (os.getppid() != 1 or env.get("XPC_SERVICE_NAME") != _LABEL):
        raise ValueError("PREOPEN_RENDERER_SUPERVISOR_UNBOUND")
    manifest = entry.with_name("natural_renderer_policy.json")
    policy, release, gate = _bootstrap(manifest, env["V4_NATURAL_PREOPEN_WORKER_POLICY_SHA256"])
    renderer = _member(entry.with_name("preopen_board_gate.cjs"), policy["renderer_sha256"], limit=128 * 1024)
    runtime = _runtime(policy, entry.parent)
    if mode == "inspect":
        print(json.dumps({"status": "PREOPEN_RENDERER_SEALED", "owner_started": False,
                          "owner_release_sha256": policy["owner_release_sha256"],
                          "eligible_window": "07:00 Asia/Shanghai", **_SAFE}, sort_keys=True))
        return 0
    from v4_core.runner.plan import CLAIM_WINDOW

    clock = lambda: datetime.now(_ZONE)
    now = clock()
    scheduled = now.replace(hour=7, minute=0, second=0, microsecond=0)
    if not scheduled <= now < scheduled + CLAIM_WINDOW:
        raise ValueError("PREOPEN_RENDERER_WINDOW_ELAPSED")
    ref, identity, deadline = _admitted_attempt(policy, gate, scheduled, clock)
    result = _render(policy, release, gate, ref, identity, deadline, renderer, runtime, clock)
    print(json.dumps({**result, **_SAFE}, sort_keys=True))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ImportError, KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        reason = str(error)
        if re.fullmatch("[A-Z0-9_]{4,96}", reason) is None:
            reason = type(error).__name__
        print(json.dumps({"status": "CANNOT_CONFIRM", "reason": reason, **_SAFE}, sort_keys=True))
        raise SystemExit(2)
