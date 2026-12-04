"""Sealed, non-trading candidate entry for the recurring research plan."""
from __future__ import annotations

import argparse
from collections import Counter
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
WEB_LABEL = "com.lexi.v4core.r21-isolated-18874"
WEB_ROLE = "LIVE_READONLY_18874"
WEB_SCHEMA = "v4.plan_live_web_api.v1"
PROFILE = "v4.plan_candidate_operations.v1"
SEAL_ENV = "V4_RELEASE_MANIFEST_SHA256"
COMMIT_ENV = "V4_CANDIDATE_COMMIT_SHA"
STATE_DIR = "plan_dry_run_state"
_PREOPEN_SCRIPT = "v4_core/runner/preopen_board_gate.cjs"
_BROWSER_RUNTIME = "pins/controlled-browser.json"
_FUTU_WORKER_PIN = "pins/futu-stage-worker.json"
_CAPTURE_ROLES_PIN = "pins/native-capture-roles.json"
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
_API_RUNTIME_PACKAGES = _RUNTIME_PACKAGES | {
    "annotated_doc", "annotated_types", "anyio", "click", "fastapi", "h11", "idna", "pydantic",
    "pydantic_core", "starlette", "typing_extensions", "typing_inspection", "uvicorn",
}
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
                 "runtime_dependency_manifest", "scratch_api", "live_api", "api_runtime_dependency_manifest",
                 "futu_stage_worker", "native_capture_roles"):
        if release.get(role) is not None and release[role] not in files:
            raise ValueError("PLAN_RELEASE_CONFIG_NOT_PINNED")
    if (release.get("futu_stage_worker") not in (None, _FUTU_WORKER_PIN)
            or release.get("native_capture_roles") not in (None, _CAPTURE_ROLES_PIN)
            or release.get("futu_stage_worker") and not release.get("native_capture_roles")):
        raise ValueError("PLAN_NATIVE_CAPTURE_CAPABILITY_UNBOUND")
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
    candidates = Path.home() / "Library/Application Support/com.lexi.v4.local/candidates"
    role = release.get("native_capture_roles") if natural else None
    if root.name != "runtime_source":
        raise ValueError("PLAN_ADMITTED_OWNER_WORKSPACE_LAYOUT_INVALID")
    if root.parent.name == "rollout":
        home = root.parent.parent / ("plan_natural_admitted_home" if natural else "plan_candidate_home")
    elif role and root.parent.parent == candidates:
        home = root.parent / "home"
    else:
        raise ValueError("PLAN_ADMITTED_OWNER_WORKSPACE_LAYOUT_INVALID")
    protected = frozenset(Path(value) for value in release["protected_roots"])
    if home.resolve() != home or not home.is_dir() or _within(home, protected):
        raise ValueError("PLAN_ADMITTED_OWNER_HOME_UNBOUND")
    if role:
        policy = json.loads(_content(_bound_member(root, role), release["files"][role]))
        if (not isinstance(policy, dict) or policy.get("schema") != "v4.native_capture_roles.v1"
                or policy.get("production_switch") != "NO_GO" or policy.get("home") != str(home)):
            raise ValueError("PLAN_ADMITTED_OWNER_HOME_UNBOUND")
    return home


def _file_sha(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _runtime_pins(root: Path, release: dict, *, api: bool = False) -> tuple[Path, dict] | tuple[None, dict]:
    role = release.get("api_runtime_dependency_manifest" if api else "runtime_dependency_manifest")
    packages = _API_RUNTIME_PACKAGES if api else _RUNTIME_PACKAGES
    if role is None:
        return None, {}
    packet = json.loads(_content(_bound_member(root, role), release["files"][role]))
    if (not isinstance(packet, dict) or packet.get("schema") != "v4.plan_runtime_dependencies.v1"
            or packet.get("packages") != sorted(packages)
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
    def __init__(self, root: Path, files: dict, runtime: tuple[Path | None, dict], packages: frozenset):
        self.root, self.files, self.runtime, self.packages = root, files, runtime, packages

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
        elif top in self.packages and self.runtime[0] is not None:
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


def _connection_class(args: tuple) -> str:
    address = args[1] if len(args) == 2 else None
    if (isinstance(address, tuple) and len(address) >= 2 and isinstance(address[0], str)
            and type(address[1]) is int and address[0] in {"127.0.0.1", "::1"}):
        return {8873: "LOOPBACK_8873", 11111: "LOOPBACK_DEFAULT_OPEND_PORT", 18874: "LOOPBACK_18874"}.get(
            address[1], "OTHER_LOOPBACK_PORT",
        )
    return "OTHER_OR_UNPARSEABLE"


def install_fence(root: Path, release: dict, *, writable_state: Path | None = None,
                  runtime: tuple[Path | None, dict] = (None, {}), api_db: Path | None = None,
                  api_listener: tuple[str, int] | None = None,
                  allow_futu_stage_worker: bool = False,
                  allow_hk_ingest_sqlite: bool = False) -> Callable[[], dict]:
    if allow_futu_stage_worker and (writable_state is None or api_db is not None
                                    or release.get("futu_stage_worker") != _FUTU_WORKER_PIN
                                    or release.get("native_capture_roles") != _CAPTURE_ROLES_PIN):
        raise ValueError("PLAN_STAGE_WORKER_NOT_ADMITTED")
    if allow_hk_ingest_sqlite and (writable_state is None or api_db is not None
                                  or release.get("native_capture_roles") != _CAPTURE_ROLES_PIN):
        raise ValueError("PLAN_HK_INGEST_SQLITE_NOT_ADMITTED")
    hk_ingest_db = writable_state / "data" / "v4_state.sqlite3" if allow_hk_ingest_sqlite else None
    state = writable_state if writable_state is not None else root / STATE_DIR
    legacy = frozenset(Path(value) for value in release["legacy_paths"])
    protected = frozenset(Path(value) for value in release["protected_roots"])
    packages = _API_RUNTIME_PACKAGES if api_db is not None else _RUNTIME_PACKAGES
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    audit_lock = Lock()
    denials_by_event = Counter()
    connect_denials_by_target = Counter()
    stage_worker_authorizations = Counter()
    hk_ingest_authorizations = Counter()
    marker = object()
    installed = False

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
        nonlocal installed
        if event == "v4.plan.audit_fence_probe" and args == (marker,):
            installed = True
        if (allow_futu_stage_worker and event == "v4.plan.futu_stage_worker_probe"
                and len(args) == 1 and type(args[0]) is list and not args[0]):
            args[0].append(True)
        if api_db is not None:
            # Native file/network restrictions are already installed by this listener role.
            if event == "sqlite3.connect" and args in {(str(api_db),), (api_db,)}:
                return
            if event == "sqlite3.connect/handle":
                # CPython emits this only after the separate path-bound connect event.
                return
            if event == "socket.__new__" and args[1:3] in {(1, 1), (2, 1)}:
                return
            if event == "socket.sendmsg" and api_listener is not None and args[1] is None:
                # asyncio uses sendmsg when a normal write leaves a buffered tail.
                # Admit only a reply on a connected TCP socket at this listener.
                connection = args[0]
                try:
                    if (connection.family == 2 and connection.type == 1
                            and connection.getsockname() == api_listener
                            and connection.getpeername()[0] == api_listener[0]):
                        return
                except OSError:
                    pass
        if (allow_futu_stage_worker
                and (event in {"subprocess.Popen", "os.kill", "os.killpg"}
                     or (event == "open" and args[0] == "/dev/null"))):
            module = sys.modules.get("v4_core.runner.native_capture")
            if module is not None and module.futu_stage_worker_audit_allowed(event, args):
                with audit_lock:
                    stage_worker_authorizations[event] += 1
                return
        if hk_ingest_db is not None and event in {"sqlite3.connect", "sqlite3.connect/handle"}:
            module = sys.modules.get("v4_core.runner.native_hk_windows")
            if module is not None and module.hk_ingest_sqlite_audit_allowed(event, args, hk_ingest_db):
                bound_path(str(hk_ingest_db), write=True)
                with audit_lock:
                    hk_ingest_authorizations[event] += 1
                return
        if (event.startswith(("socket.", "subprocess.", "ctypes.", "sqlite3.connect", "os.exec"))
                or event in {"os.system", "os.posix_spawn", "os.fork", "os.forkpty", "os.kill", "os.killpg"}):
            with audit_lock:
                denials_by_event[event] += 1
                if event == "socket.connect":
                    connect_denials_by_target[_connection_class(args)] += 1
            raise PermissionError("PLAN_DRY_RUN_EXTERNAL_IO_DENIED")
        if event == "import":
            package = args[0].split(".", 1)[0]
            if package in _LEGACY_IMPORTS:
                raise ImportError("PLAN_LEGACY_IMPORT_DENIED")
            local_packages = packages if runtime[0] is not None else frozenset()
            if (writable_state is not None and package != "v4_core"
                    and package not in sys.stdlib_module_names and package not in local_packages):
                if api_db is not None:
                    # Missing optional ASGI extras must stay missing even if installed ambiently.
                    raise ModuleNotFoundError(f"PLAN_UNVERIFIED_RUNTIME_DEPENDENCY:{package}", name=args[0])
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

    def audit_snapshot() -> dict:
        with audit_lock:
            return {"status": "OBSERVED", "boundary": "CPYTHON_PRE_SYSCALL_AUDIT_ONLY",
                    "denied_attempts": sum(denials_by_event.values()), "denials_by_method": dict(denials_by_event),
                    **({"futu_stage_worker_authorized_events": dict(stage_worker_authorizations)}
                       if allow_futu_stage_worker else {}),
                    **({"hk_ingest_sqlite_authorized_events": dict(hk_ingest_authorizations)}
                       if allow_hk_ingest_sqlite else {}),
                    "connect_denials_by_target": dict(connect_denials_by_target),
                    "completions_of_denied_attempts": 0}

    sys.addaudithook(check)
    sys.audit("v4.plan.audit_fence_probe", marker)
    if not installed:
        raise PermissionError("PLAN_EXTERNAL_IO_AUDIT_NOT_OBSERVED")
    sys.meta_path.insert(0, _PinnedFinder(root, release["files"], runtime, packages))
    return audit_snapshot


def _io_report(audit: dict | None) -> dict:
    return {
        "history_calls": 0,
        "history_calls_basis": "DENY_POLICY_NOT_A_RUNTIME_COUNT",
        "external_io_evidence": {
            "policy": {"network": "DENY", "external_process": "DENY", "futu_history": "DENY"},
            "launcher_python_audit_denials": audit["denied_attempts"] if audit is not None else None,
            "launcher_python_method_evidence": audit,
            "whole_tree_coverage": "UNKNOWN",
            "admitted_executable_descendants": [],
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


def serve_scratch_api(root: Path, release: dict, home: Path, runtime: tuple, seal: str, commit: str) -> None:
    """Rehearse the read-only API on an explicitly sealed high loopback port."""
    if sys.platform != "darwin" or not runtime[0] or not release.get("scratch_api"):
        raise ValueError("PLAN_SCRATCH_API_CAPABILITY_UNBOUND")
    api_role = release["scratch_api"]
    spec = json.loads(_content(_bound_member(root, api_role), release["files"][api_role]))
    if (set(spec) != {"schema", "port", "home", "frontend_script"}
            or spec["schema"] != "v4.plan_scratch_api.v1" or spec["home"] != str(home)
            or type(spec["port"]) is not int or not 49152 <= spec["port"] <= 65535
            or not isinstance(spec["frontend_script"], str)
            or not re.fullmatch(r"/assets/[A-Za-z0-9_.-]+[.]js", spec["frontend_script"])):
        raise ValueError("PLAN_SCRATCH_API_POLICY_INVALID")
    _serve_web_api(root, release, home, runtime, seal, commit, spec)


def _live_web_spec(root: Path, release: dict) -> tuple[Path, dict]:
    if release["schema"] != BUNDLE_SCHEMA or not release.get("live_api"):
        raise ValueError("PLAN_LIVE_WEB_API_CAPABILITY_UNBOUND")
    role = release["live_api"]
    spec = json.loads(_content(_bound_member(root, role), release["files"][role]))
    required = {"schema", "port", "home", "frontend_script", "frontend_files", "candidate_commit_sha"}
    home = root.parent / "home"
    protected = frozenset(Path(path) for path in release["protected_roots"])
    if (not isinstance(spec, dict) or not required <= spec.keys()
            or spec.keys() - required - {"perfect_pattern_root"}
            or root.name != "runtime_source" or spec["home"] != str(home)
            or home.resolve() != home or _within(home, protected)
            or spec["schema"] != WEB_SCHEMA or spec["port"] != 18874
            or spec["candidate_commit_sha"] != release["candidate_commit_sha"]
            or not isinstance(spec["frontend_files"], dict)
            or any(release["files"].get("rollout/dist/" + name) != digest
                   for name, digest in spec["frontend_files"].items())
            or not isinstance(spec["frontend_script"], str)
            or not re.fullmatch(r"/assets/[A-Za-z0-9_.-]+[.]js", spec["frontend_script"])):
        raise ValueError("PLAN_LIVE_WEB_API_POLICY_INVALID")
    if "perfect_pattern_root" in spec:
        raw = spec["perfect_pattern_root"]
        if not isinstance(raw, str):
            raise ValueError("PLAN_LIVE_WEB_PERFECT_PATTERN_ROOT_INVALID")
        path = Path(raw)
        if (not path.is_absolute() or str(path) != raw or path.resolve() != path or not path.is_dir()
                or path.parts[-3:] != ("daily_products", "a_share", "perfect_pattern")
                or _within(path, protected)):
            raise ValueError("PLAN_LIVE_WEB_PERFECT_PATTERN_ROOT_INVALID")
    return home, spec


def _web_plist(root: Path, home: Path, seal: str, commit: str) -> bytes:
    return plistlib.dumps({
        "Label": WEB_LABEL,
        "ProgramArguments": [sys.executable, "-IBS", str(root / "launch" / "plan_tick.py"), "serve-18874"],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {SEAL_ENV: seal, COMMIT_ENV: commit},
        "StandardOutPath": str(home / "logs" / "web_stdout.log"),
        "StandardErrorPath": str(home / "logs" / "web_stderr.log"),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
    })


def _serve_web_api(root: Path, release: dict, home: Path, runtime: tuple, seal: str, commit: str,
                   spec: dict, *, formal: bool = False) -> None:
    dist, panel = root / "rollout" / "dist", root / "rollout" / "research-panel"
    script = (dist / spec["frontend_script"].lstrip("/")).relative_to(root).as_posix()
    required = {script, "rollout/dist/index.html", "rollout/research-panel/workbench.html"}
    if not required <= release["files"].keys():
        raise ValueError("PLAN_SCRATCH_API_STATIC_UNSEALED")
    if formal:
        for directory in (dist, panel):
            for path in directory.rglob("*"):
                if path.is_symlink() or (path.is_file() and path.relative_to(root).as_posix() not in release["files"]):
                    raise ValueError("PLAN_LIVE_WEB_STATIC_MEMBER_UNSEALED")
    data, logs = home / "data", home / "logs"
    bars = data / "bars"
    db = data / "v4_state.sqlite3"
    db_family = (db, *(db.with_name(db.name + suffix) for suffix in ("-wal", "-shm", "-journal")))
    folders = (home, data, logs, bars)
    if (any(path.resolve() != path for path in (*folders, *db_family))
            or not all(path.is_dir() for path in folders)
            or any(path.exists() and (not formal or not path.is_file()) for path in db_family)):
        raise ValueError("PLAN_LIVE_WEB_STATE_UNBOUND" if formal else "PLAN_SCRATCH_API_REQUIRES_FRESH_JOB_DB")
    import ctypes
    import socket

    # Apply a kernel profile only to this process before admitting socket/SQLite methods.
    literal = lambda path: f"(literal {json.dumps(str(path), ensure_ascii=False)})"
    writes = " ".join(literal(path) for path in db_family)
    directory_checks = " ".join(literal(path) for path in folders)
    protected = " ".join(f"(subpath {json.dumps(path, ensure_ascii=False)})" for path in release["protected_roots"])
    legacy = " ".join(literal(path) for path in release["legacy_paths"])
    if formal:
        writes += " " + " ".join(literal(logs / name) for name in ("web_stdout.log", "web_stderr.log"))
    profile = (f'(version 1)(allow default)(deny network*)(deny process-exec)(deny file-write*)'
               f'(allow network-bind network-inbound (local ip "localhost:{spec["port"]}"))'
               f'(allow file-write* {writes})(allow file-write-create {directory_checks})'
               f'(deny file-read* file-write* {protected} {legacy})')
    sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    sandbox.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
    error = ctypes.c_char_p()
    if sandbox.sandbox_init(profile.encode(), 0, ctypes.byref(error)) != 0:
        raise PermissionError("PLAN_LIVE_WEB_OS_PROFILE_REJECTED" if formal else "PLAN_SCRATCH_API_OS_PROFILE_REJECTED")
    os.environ.clear()
    if formal and "perfect_pattern_root" in spec:
        os.environ["V4_SHARED_PERFECT_PATTERN_ROOT"] = spec["perfect_pattern_root"]
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", spec["port"]))
        listener.listen(32)
        install_fence(root, release, writable_state=home, runtime=runtime, api_db=db,
                      api_listener=listener.getsockname())
        import uvicorn
        from v4_core.api.app import create_app
        from v4_core.config import V4Config

        cfg = V4Config(home, data, db, bars, logs, api_port=18874, enable_native_workflows=True)
        identity = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(),
                    "script_path": spec["frontend_script"], "bundle_sha256": release["files"][script],
                    "release_manifest_sha256": seal, "candidate_commit_sha": commit}
        if formal:
            forbidden_imports = {name.split(".", 1)[0] for name in sys.modules} & _LEGACY_IMPORTS
            if forbidden_imports:
                raise ImportError("PLAN_LIVE_WEB_LEGACY_RUNTIME_UNBOUND")
            identity.update(serving_role=WEB_ROLE, process_status="RUNNING",
                            process_started_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                            production_switch="NO_GO", content_projection=0, **_SAFE)
        app = create_app(config=cfg, default_ui_compat=True, web_dist=dist, research_panel_root=panel,
                         runtime_identity=identity, sop_root=root / "rollout" / "docs" if formal else None)
        if formal and app.state.frontend_build_identity() is None:
            raise ValueError("PLAN_LIVE_WEB_FRONTEND_IDENTITY_UNAVAILABLE")

        async def readonly(scope, receive, send):
            if scope["type"] != "http" or scope["method"] not in {"GET", "HEAD"}:
                await send({"type": "http.response.start", "status": 405, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
            await app(scope, receive, send)

        print(json.dumps({"scope": WEB_ROLE if formal else "CONTROLLED_SCRATCH_API",
                          "native_home": str(home), "pid": os.getpid(),
                          "listener": ["127.0.0.1", spec["port"]], "release_manifest_sha256": seal,
                          "sandbox_profile_sha256": sha256(profile.encode()).hexdigest(), **_SAFE}), flush=True)
        server = uvicorn.Server(uvicorn.Config(readonly, loop="asyncio", http="h11", ws="none", lifespan="off",
                                              log_config=None, access_log=False, proxy_headers=False,
                                              timeout_graceful_shutdown=1))
        server.run(sockets=[listener])
    finally:
        listener.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["tick", "daemon", "render-plist", "inventory", "verify-preopen",
                                          "scratch-api", "serve-18874", "render-web-plist"])
    parser.add_argument("--observation-date", help="Exact date for a sealed controlled browser rehearsal")
    parser.add_argument("--at", help="A timezone-bearing clock for a candidate dry-run")
    parser.add_argument("--owner-mode", choices=["synthetic", "admitted", "natural"], default="synthetic")
    args = parser.parse_args()
    if args.at and args.action != "tick":
        parser.error("--at is only available for a controlled tick")
    if args.owner_mode == "admitted" and args.action not in {"tick", "verify-preopen", "scratch-api"}:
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
    scratch_api = args.action == "scratch-api"
    if scratch_api and args.owner_mode != "admitted":
        parser.error("scratch-api requires controlled admitted mode")
    live_api = args.action in {"serve-18874", "render-web-plist"}
    if live_api and args.owner_mode != "synthetic":
        parser.error("live web uses its own sealed serving role")
    root = Path(__file__).absolute().parent.parent
    seal, commit = os.environ[SEAL_ENV], os.environ[COMMIT_ENV]
    release = pin_release(root, seal, commit)
    if live_api:
        home, spec = _live_web_spec(root, release)
        runtime = _runtime_pins(root, release, api=True)
        if sys.platform != "darwin" or not runtime[0]:
            raise ValueError("PLAN_LIVE_WEB_API_RUNTIME_UNBOUND")
        if args.action == "render-web-plist":
            sys.stdout.buffer.write(_web_plist(root, home, seal, commit))
            return
        if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
                or os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != WEB_LABEL):
            raise ValueError("PLAN_LIVE_WEB_SUPERVISOR_UNBOUND")
        _serve_web_api(root, release, home, runtime, seal, commit, spec, formal=True)
        return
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
    runtime = _runtime_pins(root, release, api=scratch_api)
    if scratch_api:
        serve_scratch_api(root, release, home, runtime, seal, commit)
        return
    if release["schema"] == BUNDLE_SCHEMA and runtime[0] is None:
        raise ValueError("PLAN_RUNTIME_DEPENDENCIES_PIN_REQUIRED")
    audit_snapshot = install_fence(root, release, writable_state=home, runtime=runtime,
                                   allow_futu_stage_worker=bool(
                                       natural and args.action == "daemon" and release.get("futu_stage_worker")),
                                   allow_hk_ingest_sqlite=(
                                       natural and args.action == "daemon"
                                       and release.get("native_capture_roles") == _CAPTURE_ROLES_PIN))
    from v4_core.runner.plan import beijing_time, fixed_windows
    from v4_core.runner.plan_dispatch import PlanDispatcher, PlanWorkers, SourceDecision, TaskResult
    from v4_core.runner.plan_dynamic_events import CalendarPlanEvents
    from v4_core.runner.plan_ledger import PlanLedger

    calendar_store = None
    if name := release.get("session_calendar"):
        from v4_core.contracts.session_calendar import SessionCalendar
        calendar = _bound_member(root, name)
        calendar_store = SessionCalendar.load(calendar, release["files"][name],
                                               require_v2=args.owner_mode != "synthetic")

    if args.action == "render-plist":
        sys.stdout.buffer.write(render_recurring_plist(root, seal=seal, commit=commit,
                                                        windows=fixed_windows(), natural=natural))
        return

    selected_clock = datetime.fromisoformat(args.at) if args.at else None
    scenario = {}
    if name := release.get("scenario"):
        scenario = json.loads(_content(_bound_member(root, name), release["files"][name]))
    if calendar_store is not None:
        os.environ["V4_NATIVE_SESSION_CALENDAR"] = str(calendar)
        os.environ["V4_NATIVE_SESSION_CALENDAR_SHA256"] = release["files"][release["session_calendar"]]
    if args.action == "inventory":
        print(json.dumps(_inventory(root, calendar_store, release), sort_keys=True))
        return
    owners = {task: (lambda context: TaskResult("DONE", (f"dry-run:{context.event_key}",)))
              for task in scenario.get("simulate_tasks", ())}
    origin = "CANDIDATE_DRY_RUN"
    recovery_resolver = None
    committed_resolver = None
    dashboard_events = None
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
        recovery_resolver = bindings.resolve_recovery
        committed_resolver = bindings.resolve_committed
        if natural:
            dashboard_events = bindings.post_close_events
        owners, resolver = _bind_preopen_gate(
            bindings, logs=config.logs_dir, ledger=ledger, release=release, seal=seal, commit=commit, natural=natural,
        )
    dispatch = PlanDispatcher(
        ledger, clock=clock,
        release_sha256=seal, resolve_source=resolver,
        owners=owners,
        event_source=CalendarPlanEvents(calendar_store, dashboard_events=dashboard_events)
        if calendar_store is not None else None,
        recovery_resolver=recovery_resolver,
        committed_resolver=committed_resolver,
    )
    def report(outcome):
        print(json.dumps({**outcome, **_SAFE, "origin": origin,
                          "production_switch": "NO_GO", **_io_report(audit_snapshot())}, sort_keys=True), flush=True)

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
