"""Supervise the existing A-share close reader for the isolated 18874 intake."""
import argparse
from datetime import datetime
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import sys
from time import sleep
from zoneinfo import ZoneInfo

_ENTRY = "launch/plan_a_workbench_export.py"
_LABEL = "com.lexi.v4core.r21-plan-a-workbench-export"
_HK_BINDING = "launch/plan_hk_export.py"
_ZONE = ZoneInfo("Asia/Shanghai")
_SAFE = {"production_switch": "NO_GO", "RESEARCH_ONLY": True, "production_allowed": False,
         "buy_gate_updated": False, "orders_sent": False}


def _bind_release(root):
    seal = os.environ["V4_RELEASE_MANIFEST_SHA256"]
    manifest = root / "release_manifest.json"
    if manifest.resolve() != manifest or manifest.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("A_WORKBENCH_EXPORT_RELEASE_UNBOUND")
    raw = manifest.read_bytes()
    if sha256(raw).hexdigest() != seal:
        raise ValueError("A_WORKBENCH_EXPORT_RELEASE_UNBOUND")
    files = json.loads(raw)["files"]
    for name in (_ENTRY, _HK_BINDING):
        path = root / name
        if path.resolve() != path or sha256(path.read_bytes()).hexdigest() != files.get(name):
            raise ValueError("A_WORKBENCH_EXPORT_ENTRY_UNBOUND")
    sys.path.insert(0, str(root))
    from launch.plan_hk_export import _bind_release as bind
    from launch.plan_tick import _runtime_pins

    home, release = bind(root)
    runtime, _ = _runtime_pins(root, release)
    sys.path.insert(1, str(runtime))
    return home, release


def audit_hook(write_dirs, owner_reads, protected, legacy):
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    parents = {parent for root in write_dirs for parent in root.parents}

    def allowed(value, *, write=False, mkdir=False):
        if isinstance(value, int):
            return True
        path = Path(os.path.abspath(os.fsdecode(value)))
        if path.resolve() != path:
            return False
        if write:
            return any(path.is_relative_to(root) for root in write_dirs) or mkdir and path in parents
        return path not in legacy and (not any(path.is_relative_to(root) for root in protected)
                                       or any(path.is_relative_to(root) for root in owner_reads))

    def check(event, args):
        denied = (event.startswith(("socket.", "subprocess.", "sqlite3.", "urllib.", "os.exec", "os.spawn"))
                  or event in {"os.system", "os.fork", "os.forkpty", "os.posix_spawn", "os.kill",
                               "os.symlink", "os.link", "pty.spawn", "webbrowser.open"})
        if event == "open":
            denied = not allowed(args[0], write=bool(args[2] & write_flags))
        elif event in {"os.listdir", "os.scandir"}:
            denied = not allowed(args[0])
        elif event == "os.mkdir":
            denied = not allowed(args[0], write=True, mkdir=True)
        elif event in {"os.remove", "os.unlink", "os.rmdir", "os.chmod", "os.chown", "os.truncate"}:
            denied = not allowed(args[0], write=True)
        elif event == "os.rename":
            denied = not all(allowed(value, write=True) for value in args[:2])
        if denied:
            raise PermissionError("A_WORKBENCH_ORIGINAL_OWNER_IO_DENIED")

    return check


def _load_reader(path, expected_sha):
    if path.resolve() != path:
        raise ValueError("A_WORKBENCH_ORIGINAL_READER_PATH_UNBOUND")
    with path.open("rb") as source:
        raw = source.read(128 * 1024)
    if sha256(raw).hexdigest() != expected_sha:
        raise ValueError("A_WORKBENCH_ORIGINAL_READER_SHA_UNBOUND")
    spec = importlib.util.spec_from_file_location("_a_workbench_logical_reader", path)
    module = importlib.util.module_from_spec(spec)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module



def _wait_for_completion(attempt, clock, deadline, wait=sleep):
    from v4_core.runner.a_workbench_original_owner import OwnerPending
    from v4_core.runner.native_capture import bounded_error_reason
    from v4_core.runner.state import WriterBusy

    reason = "A_WORKBENCH_OWNER_COMPLETION_NOT_READY"
    while (now := clock()) < deadline:
        try:
            return attempt(now)
        except (OwnerPending, FileNotFoundError, WriterBusy) as exc:
            reason = bounded_error_reason(exc)
        except (OSError, TypeError, ValueError, KeyError, ImportError) as exc:
            return {"status": "CANNOT_CONFIRM", "reason": bounded_error_reason(exc)}
        wait(15)
    return {"status": "NOT_READY", "reason": reason}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    entry = Path(__file__).absolute()
    root = entry.parents[1]
    if entry != root / _ENTRY:
        raise ValueError("A_WORKBENCH_EXPORT_ENTRY_UNBOUND")
    home, release = _bind_release(root)
    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.contracts.workbench import ROLE
    from v4_core.read_models.perfect_pattern import ROOT_SUFFIX
    from v4_core.runner.a_workbench_original_owner import (
        READER, owner_read_scope, owner_window, stage_original_workbench,
    )
    from v4_core.runner.native_capture_scope import require_capture_home

    clock = lambda: datetime.now(_ZONE)
    now = clock()
    day = now.date().isoformat()
    calendar_member = release["session_calendar"]
    calendar = SessionCalendar.load(root / calendar_member, release["files"][calendar_member], require_v2=True)
    if args.inspect:
        require_capture_home(home, day, roles=frozenset({ROLE}))
        print(json.dumps({"status": "SEALED_OWNER_POLICY", "role": ROLE, "trade_date": day, "owner_started": False,
                          "candidate_commit_sha": release["candidate_commit_sha"], **_SAFE}))
        return
    if (os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != _LABEL
            or os.environ.get("V4_A_WORKBENCH_EXPORT_LABEL") != _LABEL):
        raise ValueError("A_WORKBENCH_EXPORT_SUPERVISOR_UNBOUND")
    start, deadline = owner_window(now)
    if calendar.session("A", day) is None or not start <= now < deadline:
        print(json.dumps({"status": "NOT_RUN", "trade_date": day, "reason": "A_OWNER_WINDOW_CLOSED", **_SAFE}))
        return
    require_capture_home(home, day, roles=frozenset({ROLE}))
    config = V4Config(home, home / "data", home / "data" / "v4_state.sqlite3",
                      home / "data" / "bars", home / "logs", api_port=18874, enable_native_workflows=True)
    writes = (config.data_dir / "native_inputs" / day,
              config.data_dir.joinpath(*ROOT_SUFFIX) / day.replace("-", ""))
    original_home = Path.home()
    sys.addaudithook(audit_hook(writes, owner_read_scope(original_home, day),
                               tuple(map(Path, release["protected_roots"])), frozenset(map(Path, release["legacy_paths"]))))
    def attempt(at):
        return stage_original_workbench(config, original_home, calendar, at,
                                        lambda digest: _load_reader(original_home / READER, digest), clock=clock)

    result = _wait_for_completion(attempt, clock, deadline)
    print(json.dumps({**result, "role": ROLE, "trade_date": day, **_SAFE}, sort_keys=True), flush=True)



if __name__ == "__main__":
    main()
