"""Sealed, non-trading candidate entry for the recurring research plan."""
from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime
from hashlib import file_digest, sha256
import importlib.abc
import importlib.machinery
import json
import os
from pathlib import Path
import plistlib
import re
import sys
from threading import Lock
from time import sleep
from zoneinfo import ZoneInfo


SCHEMA = "v4.plan_launcher_dry_run.v1"
BUNDLE_SCHEMA = "v4.plan_candidate_bundle.v1"
LABEL = "com.lexi.v4core.r21-plan-dry-run"
NATIVE_LABEL = "com.lexi.v4core.r21-plan-admitted"
PROFILE = "v4.plan_candidate_operations.v1"
SEAL_ENV = "V4_RELEASE_MANIFEST_SHA256"
COMMIT_ENV = "V4_CANDIDATE_COMMIT_SHA"
STATE_DIR = "plan_dry_run_state"
_PREOPEN_SCRIPT = "v4_core/runner/preopen_board_gate.cjs"
_BROWSER_RUNTIME = "pins/controlled-browser.json"
_DIRECT_CHROME_BLOCK_REASON = "PREOPEN_CHROME_CRASHPAD_PROCESS_UNADMITTED"
_PREOPEN_BROWSER_GAPS = (
    "EXACT_SUBPROCESS_AND_SUPERVISED_KILL_CAPABILITY_UNBOUND",
    "NODE_EXECUTABLE_SHA_UNBOUND",
    "SANDBOX_EXECUTABLE_SHA_UNBOUND",
    "PLAYWRIGHT_ENTRY_AND_DEPENDENCY_CLOSURE_UNBOUND",
    "CHROME_EXECUTABLE_AND_DESCENDANT_RUNTIME_UNATTESTED",
    "DESCENDANT_NEGATIVE_EGRESS_AND_HTTP_GET_ONLY_UNATTESTED",
)
_SHA = re.compile(r"[a-f0-9]{64}")
_LEGACY_IMPORTS = {"content_projection", "ops", "domains", "services", "scripts", "contracts", "apps"}
_RUNTIME_PACKAGES = frozenset({"numpy", "pandas", "dateutil", "six"})
_RUNTIME_SCOPE_LIMIT = 192 * 1024 * 1024
_SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def _bound_member(root: Path, name: str) -> Path:
    relative = Path(name)
    path = root / relative
    if relative.is_absolute() or ".." in relative.parts or path.resolve() != path or not path.is_file():
        raise ValueError("PLAN_RELEASE_MEMBER_OUT_OF_SCOPE")
    return path


def _content(path: Path, expected: str) -> bytes:
    body = path.read_bytes()
    if not _SHA.fullmatch(expected) or sha256(body).hexdigest() != expected:
        raise ValueError("PLAN_RELEASE_MEMBER_SHA_MISMATCH")
    return body


def _absolute_list(values, *, count: int | None = None) -> frozenset[Path]:
    if (not isinstance(values, list) or not values
            or (count is not None and len(values) != count)
            or any(not isinstance(value, str) or os.path.abspath(value) != value for value in values)
            or len(set(values)) != len(values)):
        raise ValueError("PLAN_RELEASE_PATH_ALLOWLIST_INVALID")
    return frozenset(Path(value) for value in values)


def _within(path: Path, roots: frozenset[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def pin_release(root: Path, seal: str, commit: str) -> dict:
    if root.resolve() != root:
        raise ValueError("PLAN_RELEASE_SCOPE_MISMATCH")
    manifest = _bound_member(root, "release_manifest.json")
    release = json.loads(_content(manifest, seal))
    if (not isinstance(release, dict) or release.get("schema") not in {SCHEMA, BUNDLE_SCHEMA}
            or release.get("production_switch") != "NO_GO"
            or any(release.get(key) is not value for key, value in _SAFE.items())
            or release.get("candidate_commit_sha") != commit or not re.fullmatch(r"[a-f0-9]{40}", commit)
            or {"trade_date", "next_trade_date"} & release.keys()):
        raise ValueError("PLAN_RELEASE_SCOPE_MISMATCH")
    if (release["schema"] == SCHEMA and release.get("isolated_root") != str(root)
            or release["schema"] == BUNDLE_SCHEMA and release.get("track") != "r21_isolated_readonly_18874"):
        raise ValueError("PLAN_RELEASE_SCOPE_MISMATCH")
    legacy = _absolute_list(release.get("legacy_paths"), count=41)
    protected = _absolute_list(release.get("protected_roots"))
    if _within(root, protected) or (root / STATE_DIR).resolve() != root / STATE_DIR:
        raise ValueError("PLAN_RELEASE_SCOPE_MISMATCH")
    files = release.get("files")
    if not isinstance(files, dict) or not {"launch/plan_tick.py", "v4_core/runner/plan_dispatch.py"} <= files.keys():
        raise ValueError("PLAN_RELEASE_FILE_ALLOWLIST_INVALID")
    for name, digest in files.items():
        path = _bound_member(root, name)
        if path in legacy or _within(path, protected) or path.is_relative_to(root / STATE_DIR):
            raise ValueError("PLAN_RELEASE_MEMBER_OUT_OF_SCOPE")
        _content(path, digest)
    for role in ("scenario", "session_calendar", "operation_policy", "dependency_manifest",
                 "runtime_dependency_manifest"):
        if release.get(role) is not None and release[role] not in files:
            raise ValueError("PLAN_RELEASE_CONFIG_NOT_PINNED")
    # A controlled capability cannot be incorporated into a natural attempt.
    capability = release.get("preopen_browser_capability")
    expected = {"status": "BLOCKED", "script": _PREOPEN_SCRIPT, "script_sha256": files.get(_PREOPEN_SCRIPT)}
    if isinstance(capability, dict) and capability.get("status") == "CONTROLLED_ONLY" and _BROWSER_RUNTIME in files:
        expected = {**expected, "status": "CONTROLLED_ONLY", "runtime_manifest": _BROWSER_RUNTIME}
    if release.get("preopen_browser") is not None or (capability is not None and (
        _PREOPEN_SCRIPT not in files or capability != expected
    )):
        raise ValueError("PLAN_PREOPEN_BROWSER_CAPABILITY_UNATTESTED")
    return release


def _sealed_operations(root: Path, release: dict) -> dict:
    name = release.get("operation_policy")
    if not name:
        return {}
    config = json.loads(_content(_bound_member(root, name), release["files"][name]))
    if (not isinstance(config, dict) or config.get("schema") != PROFILE or config.get("network") != "DENY"
            or config.get("external_process") != "DENY" or config.get("worker_capacity") != release.get("worker_capacity")):
        raise ValueError("PLAN_OPERATION_POLICY_INVALID")
    return config


def _admitted_home(root: Path, release: dict, *, natural: bool) -> Path:
    if root.name != "runtime_source" or root.parent.name != "rollout":
        raise ValueError("PLAN_ADMITTED_OWNER_WORKSPACE_LAYOUT_INVALID")
    home = root.parent.parent / ("plan_natural_admitted_home" if natural else "plan_candidate_home")
    protected = frozenset(Path(value) for value in release["protected_roots"])
    if home.resolve() != home or not home.is_dir() or _within(home, protected):
        raise ValueError("PLAN_ADMITTED_OWNER_HOME_UNBOUND")
    return home


def _file_sha(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _runtime_pins(root: Path, release: dict) -> tuple[Path, dict] | tuple[None, dict]:
    role = release.get("runtime_dependency_manifest")
    if role is None:
        return None, {}
    packet = json.loads(_content(_bound_member(root, role), release["files"][role]))
    if (not isinstance(packet, dict) or packet.get("schema") != "v4.plan_runtime_dependencies.v1"
            or packet.get("packages") != sorted(_RUNTIME_PACKAGES)
            or packet.get("python_version") != list(sys.version_info[:3])
            or packet.get("python_sha256") != _file_sha(Path(sys.executable).resolve())
            or not isinstance(packet.get("files"), dict) or not packet["files"]):
        raise ValueError("PLAN_RUNTIME_DEPENDENCIES_IDENTITY_UNBOUND")
    source = Path(packet.get("root", ""))
    protected = frozenset(Path(value) for value in release["protected_roots"])
    if (not source.is_absolute() or source.name != "site-packages" or source.resolve() != source
            or _within(source, protected)):
        raise ValueError("PLAN_RUNTIME_DEPENDENCY_ROOT_UNBOUND")
    total = 0
    for name, pin in packet["files"].items():
        path = _bound_member(source, name)
        if _within(path, protected) or not isinstance(pin, str) or not _SHA.fullmatch(pin):
            raise ValueError("PLAN_RUNTIME_DEPENDENCY_PROTECTED")
        total += path.stat().st_size
        if total > _RUNTIME_SCOPE_LIMIT or _file_sha(path) != pin:
            raise ValueError("PLAN_RUNTIME_DEPENDENCY_SHA_MISMATCH")
    if total != packet.get("total_bytes"):
        raise ValueError("PLAN_RUNTIME_DEPENDENCY_SIZE_MISMATCH")
    return source, packet["files"]


class _PinnedLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, name: str, path: Path, digest: str):
        super().__init__(name, str(path))
        self.digest = digest

    def get_code(self, fullname):
        return compile(_content(Path(self.path), self.digest), self.path, "exec", dont_inherit=True)


class _PinnedFinder(importlib.abc.MetaPathFinder):
    def __init__(self, root: Path, files: dict, runtime: tuple[Path | None, dict]):
        self.root, self.files, self.runtime = root, files, runtime

    def find_spec(self, fullname, path=None, target=None):
        top = fullname.split(".", 1)[0]
        if (fullname == "six.moves" or fullname.startswith("six.moves.")) and self.runtime[0] is not None:
            six = sys.modules.get("six")
            if (six is None or not isinstance(getattr(six, "__loader__", None), _PinnedLoader)
                    or not (virtual := six._importer.find_spec(fullname, path, target))):
                raise ImportError("PLAN_UNSEALED_VIRTUAL_DEPENDENCY")
            return virtual
        if top == "v4_core":
            root, files = self.root, self.files
        elif top in _RUNTIME_PACKAGES and self.runtime[0] is not None:
            root, files = self.runtime
        else:
            return None
        package = root / top
        resolved = importlib.machinery.PathFinder.find_spec(fullname, [str(root)] if path is None else path)
        if resolved is None:
            raise ImportError("PLAN_UNSEALED_MODULE")
        if resolved.origin is None and resolved.submodule_search_locations:
            if all(Path(item).resolve() == Path(item) and Path(item).is_relative_to(package)
                   for item in resolved.submodule_search_locations):
                return resolved
        elif resolved.origin:
            origin = Path(resolved.origin)
            if origin.resolve() == origin and (origin.is_relative_to(package) or origin == package.with_suffix(".py")):
                pin = files.get(origin.relative_to(root).as_posix())
                if pin and origin.suffix == ".py":
                    resolved.loader = _PinnedLoader(fullname, origin, pin)
                    return resolved
                if pin and root != self.root and isinstance(resolved.loader, importlib.machinery.ExtensionFileLoader):
                    if _file_sha(origin) == pin:
                        return resolved
        raise ImportError("PLAN_UNSEALED_MODULE")


def install_fence(root: Path, release: dict, *, writable_state: Path | None = None,
                  runtime: tuple[Path | None, dict] = (None, {})) -> Callable[[], int]:
    state = writable_state if writable_state is not None else root / STATE_DIR
    legacy = frozenset(Path(value) for value in release["legacy_paths"])
    protected = frozenset(Path(value) for value in release["protected_roots"])
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    audit_lock = Lock()
    denied_events = 0

    def bound_path(value, *, write=False):
        if not isinstance(value, (str, bytes)):
            return
        logical = Path(os.path.abspath(os.fsdecode(value)))
        target = logical.resolve()
        for path in (logical, target):
            if path in legacy or _within(path, protected) or "content_projection" in path.parts:
                raise PermissionError("PLAN_PROTECTED_PATH_DENIED")
            if write and not path.is_relative_to(state):
                raise PermissionError("PLAN_WRITE_OUTSIDE_CANDIDATE_STATE")

    def check(event, args):
        nonlocal denied_events
        if (event.startswith(("socket.", "subprocess.", "ctypes.", "sqlite3.connect", "os.exec"))
                or event in {"os.system", "os.posix_spawn", "os.fork", "os.forkpty", "os.kill", "os.killpg"}):
            with audit_lock:
                denied_events += 1
            raise PermissionError("PLAN_DRY_RUN_EXTERNAL_IO_DENIED")
        if event == "import":
            package = args[0].split(".", 1)[0]
            if package in _LEGACY_IMPORTS:
                raise ImportError("PLAN_LEGACY_IMPORT_DENIED")
            local_packages = _RUNTIME_PACKAGES if runtime[0] is not None else frozenset()
            if (writable_state is not None and package != "v4_core"
                    and package not in sys.stdlib_module_names and package not in local_packages):
                raise ImportError("PLAN_UNVERIFIED_RUNTIME_DEPENDENCY")
        if event == "open":
            bound_path(args[0], write=bool(args[2] & write_flags))
        elif event in {"os.scandir", "os.listdir"}:
            bound_path(args[0])
        elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.chown", "os.truncate"}:
            bound_path(args[0], write=True)
        elif event in {"os.rename", "os.symlink", "os.link"}:
            bound_path(args[0], write=True)
            bound_path(args[1], write=True)

    def audit_denials() -> int:
        with audit_lock:
            return denied_events

    sys.addaudithook(check)
    sys.meta_path.insert(0, _PinnedFinder(root, release["files"], runtime))
    return audit_denials


def _io_report(audit_denials: int | None) -> dict:
    return {
        "history_calls": 0,
        "history_calls_basis": "DENY_POLICY_NOT_A_RUNTIME_COUNT",
        "external_io_evidence": {
            "policy": {"network": "DENY", "external_process": "DENY", "futu_history": "DENY"},
            "launcher_python_audit_denials": audit_denials,
            "runtime_telemetry": {
                "status": "UNAVAILABLE",
                "futu_history_calls": None,
                "network_connections": None,
                "descendant_processes": None,
            },
        },
    }


def render_recurring_plist(root: Path, *, seal: str, commit: str, windows, natural: bool = False) -> bytes:
    owner_mode = "natural" if natural else "synthetic"
    env = {SEAL_ENV: seal, COMMIT_ENV: commit}
    if natural:
        env["V4_PLAN_NATIVE_LAUNCH_LABEL"] = NATIVE_LABEL
    return plistlib.dumps({
        "Label": NATIVE_LABEL if natural else LABEL,
        "ProgramArguments": [sys.executable, "-IBS" if natural else "-IB", str(root / "launch" / "plan_tick.py"),
                             "--owner-mode", owner_mode, "daemon"],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": env,
        "StartCalendarInterval": [{"Hour": hour, "Minute": minute} for hour, minute in windows],
        "RunAtLoad": True,
        "KeepAlive": True,
    })


def _bind_preopen_gate(bindings, *, logs: Path, ledger, release: dict, seal: str, commit: str,
                       natural: bool):
    from v4_core.runner.plan_dispatch import SourceDecision, TaskResult

    owners = dict(bindings.tasks)
    if natural:
        # The launcher is still deny-all for subprocesses. The exact owner
        # records its admitted attempt as BLOCKED before any browser is started.
        from v4_core.runner.preopen_board_gate import make_preopen_gate_owner

        owners["preopen_research"] = make_preopen_gate_owner(
            logs, plan=ledger, config=None, release_seal=seal, commit=commit,
            protected_roots=tuple(release["protected_roots"]),
        )
    else:
        owners["preopen_research"] = lambda _: TaskResult("FAILED", reason="PREOPEN_BROWSER_CAPABILITY_UNBOUND")

    def resolve(spec, at, mode):
        if spec["task"] != "preopen_research":
            return bindings.resolve_source(spec, at, mode)
        if natural and mode == "NATURAL":
            return SourceDecision("READY", "NATIVE_PREOPEN_GATE_RECEIPT_ADMISSION")
        return SourceDecision("BLOCKED", "PREOPEN_BROWSER_CAPABILITY_UNBOUND")

    return owners, resolve


def _inventory(root: Path, calendar, release: dict) -> dict:
    from v4_core.config import V4Config
    from v4_core.runner.plan import DYNAMIC_EVENT_TYPES, fixed_windows, plan_for_date
    from v4_core.runner.plan_native_owner import NativePlanOwners

    if calendar is None:
        raise ValueError("PLAN_CALENDAR_PIN_REQUIRED_FOR_INVENTORY")
    config = V4Config(root, root / "data", root / "data" / "unopened.sqlite3", root / "data" / "bars",
                      root / "logs", api_port=18874, enable_native_workflows=True)
    adapter = NativePlanOwners(config, calendar=calendar, clock=lambda: datetime.now(ZoneInfo("Asia/Shanghai")))
    actual = frozenset(adapter.tasks)
    fixed = [
        {"time": event.scheduled_for.strftime("%H:%M"), "task": event.task,
         "binding": ("EXACT_ADMITTED_OWNER" if event.task in actual else "BLOCKED"),
         **({"reason": "PREOPEN_BROWSER_CAPABILITY_UNBOUND" if event.task == "preopen_research"
             else "NATIVE_OWNER_ADAPTER_UNBOUND"} if event.task not in actual else {})}
        for event in plan_for_date("2000-01-01") if event.trigger == "fixed"
    ]
    return {"schema": "v4.plan_candidate_owner_inventory.v1", "fixed_clock_count": len(fixed_windows()),
            "fixed_owner_rows": fixed, "dynamic_event_families": {
                family: {task: "EXACT_ADMITTED_OWNER" if task in actual else (
                    "DEFERRED_USER" if task == "chart_review_deferred" else "BLOCKED")
                    for task in tasks}
                for family, tasks in DYNAMIC_EVENT_TYPES.items()
            }, "worker_capacity": release.get("worker_capacity"),
            "network": "DENY", "external_process": "DENY", "stage_sdk": "BLOCKED",
            "preopen_browser": "BLOCKED", "preopen_gate_receipt": "NATURAL_ATTEMPT_BOUND_FAIL_CLOSED",
            "preopen_browser_script_sha256": release["files"].get(_PREOPEN_SCRIPT),
            "preopen_browser_capability_gaps": _PREOPEN_BROWSER_GAPS,
            "preopen_browser_evidence_scope": "SEALED_NATURAL_ATTEMPT",
            "controlled_preopen_browser": "BLOCKED",
            "controlled_preopen_browser_reason": _DIRECT_CHROME_BLOCK_REASON,
            **_io_report(None), **_SAFE}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["tick", "daemon", "render-plist", "inventory", "verify-preopen"])
    parser.add_argument("--observation-date", help="Exact date for a sealed controlled browser rehearsal")
    parser.add_argument("--at", help="A timezone-bearing clock for a candidate dry-run")
    parser.add_argument("--owner-mode", choices=["synthetic", "admitted", "natural"], default="synthetic")
    args = parser.parse_args()
    if args.at and args.action != "tick":
        parser.error("--at is only available for a controlled tick")
    if args.owner_mode == "admitted" and args.action not in {"tick", "verify-preopen"}:
        parser.error("controlled admitted owners require a one-shot action")
    if args.owner_mode == "natural" and args.action == "tick":
        parser.error("native natural owner is not available for controlled ticks")
    verify_preopen = args.action == "verify-preopen"
    if verify_preopen != (args.observation_date is not None) or (verify_preopen and args.owner_mode != "admitted"):
        parser.error("verify-preopen requires controlled admitted mode and --observation-date")
    if verify_preopen:
        # Reject even historical controlled seals before reading or hashing runtime dependencies.
        print(json.dumps({"status": "BLOCKED", "reason": _DIRECT_CHROME_BLOCK_REASON,
                          "observation_date": args.observation_date, "origin": "CONTROLLED_REHEARSAL_REJECTED",
                          "seal_verified": False, "browser_started": False, **_SAFE}, sort_keys=True))
        raise SystemExit(1)
    root = Path(__file__).absolute().parent.parent
    seal, commit = os.environ[SEAL_ENV], os.environ[COMMIT_ENV]
    release = pin_release(root, seal, commit)
    natural = args.owner_mode == "natural"
    home = None
    if args.owner_mode != "synthetic":
        ops = _sealed_operations(root, release)
        permission = "allow_natural_admitted_owner" if natural else "allow_local_admitted_owner"
        if release["schema"] != BUNDLE_SCHEMA or ops.get(permission) is not True or not release.get("session_calendar"):
            raise ValueError("PLAN_ADMITTED_OWNER_POLICY_UNBOUND")
        if args.action == "daemon" or args.owner_mode == "admitted":
            if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
                raise ValueError("PLAN_ADMITTED_OWNER_PYTHON_ISOLATION_REQUIRED")
            if natural and (os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != NATIVE_LABEL
                            or os.environ.get("V4_PLAN_NATIVE_LAUNCH_LABEL") != NATIVE_LABEL):
                raise ValueError("PLAN_NATURAL_OWNER_SUPERVISOR_UNBOUND")
            home = _admitted_home(root, release, natural=natural)
    runtime = _runtime_pins(root, release)
    if release["schema"] == BUNDLE_SCHEMA and runtime[0] is None:
        raise ValueError("PLAN_RUNTIME_DEPENDENCIES_PIN_REQUIRED")
    audit_denials = install_fence(root, release, writable_state=home, runtime=runtime)
    from v4_core.runner.plan import beijing_time, fixed_windows
    from v4_core.runner.plan_dispatch import PlanDispatcher, PlanWorkers, SourceDecision, TaskResult
    from v4_core.runner.plan_dynamic_events import CalendarPlanEvents
    from v4_core.runner.plan_ledger import PlanLedger

    if args.action == "render-plist":
        sys.stdout.buffer.write(render_recurring_plist(root, seal=seal, commit=commit,
                                                        windows=fixed_windows(), natural=natural))
        return

    selected_clock = datetime.fromisoformat(args.at) if args.at else None
    scenario = {}
    if name := release.get("scenario"):
        scenario = json.loads(_content(_bound_member(root, name), release["files"][name]))
    calendar_store = None
    if name := release.get("session_calendar"):
        from v4_core.contracts.session_calendar import SessionCalendar
        calendar = _bound_member(root, name)
        calendar_store = SessionCalendar.load(calendar, release["files"][name])
        os.environ["V4_NATIVE_SESSION_CALENDAR"] = str(calendar)
        os.environ["V4_NATIVE_SESSION_CALENDAR_SHA256"] = release["files"][name]
    if args.action == "inventory":
        print(json.dumps(_inventory(root, calendar_store, release), sort_keys=True))
        return
    owners = {task: (lambda context: TaskResult("DONE", (f"dry-run:{context.event_key}",)))
              for task in scenario.get("simulate_tasks", ())}
    origin = "CANDIDATE_DRY_RUN"
    clock = lambda: selected_clock or datetime.now(ZoneInfo("Asia/Shanghai"))
    resolver = lambda *_: SourceDecision("READY", "CANDIDATE_FIXTURE")
    ledger = PlanLedger(root / STATE_DIR, origin=origin)
    if home is not None:
        from v4_core.config import V4Config
        from v4_core.runner.native_capture_scope import require_capture_config
        from v4_core.runner.plan_native_owner import NativePlanOwners

        origin = "NATURAL_ADMITTED_OWNER" if natural else "CONTROLLED_ADMITTED_OWNER"
        config = V4Config(home, home / "data", home / "data" / "v4_state.sqlite3",
                          home / "data" / "bars", home / "logs", api_port=18874, enable_native_workflows=True)
        require_capture_config(config, beijing_time(clock()).date().isoformat(), roles=frozenset())
        ledger = PlanLedger(config.logs_dir / "plan_ledger", origin=origin)
        bindings = NativePlanOwners(config, calendar=calendar_store, clock=clock, ledger=ledger)
        owners, resolver = _bind_preopen_gate(
            bindings, logs=config.logs_dir, ledger=ledger, release=release, seal=seal, commit=commit, natural=natural,
        )
    dispatch = PlanDispatcher(
        ledger, clock=clock,
        release_sha256=seal, resolve_source=resolver,
        owners=owners, event_source=CalendarPlanEvents(calendar_store) if calendar_store is not None else None,
    )
    def report(outcome):
        print(json.dumps({**outcome, **_SAFE, "origin": origin,
                          "production_switch": "NO_GO", **_io_report(audit_denials())}, sort_keys=True), flush=True)

    if args.action == "tick":
        report(dispatch.tick())
        return
    capacity = release.get("worker_capacity", 4)
    if type(capacity) is not int or not 1 <= capacity <= 16:
        raise ValueError("PLAN_WORKER_CAPACITY_INVALID")
    with PlanWorkers(dispatch, capacity=capacity) as workers:
        previous_issues = {}
        while True:
            outcome = workers.poll()
            if (outcome["events"] or outcome["reconciled"]
                    or outcome["ledger_issues"] != previous_issues):
                report(outcome)
            previous_issues = outcome["ledger_issues"]
            sleep(15)


if __name__ == "__main__":
    main()
