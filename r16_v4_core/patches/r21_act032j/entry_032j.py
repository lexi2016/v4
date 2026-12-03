"""SHA-pinned launcher for the three exact ACT-032J isolation labels."""
from datetime import datetime
from hashlib import sha256
import json
import os
import re
import subprocess
from pathlib import Path
import sys
from urllib.request import ProxyHandler, build_opener
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CORE = HERE / "runtime_source"
BASE = ROOT.parent / "act032h_20261201"
DEPS = BASE / "runtime_deps"
HOME = ROOT / "release_home"
HOST = "127.0.0.1"
PORT = 18874
ZONE = ZoneInfo("Asia/Shanghai")
SCHEDULERS = {
    "com.lexi.v4core.r21-d30-native-dispatch": "dispatch",
    "com.lexi.v4core.r21-d30-admission-observer": "observer",
}
STARTED_AT = datetime.now(ZONE).isoformat(timespec="seconds")
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
_TIMED_CONTEXT_SLOTS = ("0800-context", "us-close")
_TIMED_CONTEXT_CALENDAR = "rollout/native-session-calendar.json"


def sha(path):
    with path.open("rb") as handle:
        return __import__("hashlib").file_digest(handle, "sha256").hexdigest()


def pin():
    path = ROOT / "release_manifest.json"
    seal = os.environ["V4_RELEASE_MANIFEST_SHA256"]
    if path.resolve() != path or sha(path) != seal:
        raise SystemExit("ACT032J_RELEASE_SEAL_MISMATCH")
    release = json.loads(path.read_bytes())
    if (release["candidate_commit_sha"] != os.environ["V4_CANDIDATE_COMMIT_SHA"]
            or release["home"] != str(HOME) or release["production_switch"] != "NO_GO"
            or release["production_allowed"] is not False
            or release["track"] != "r21_isolated_readonly_18874"):
        raise SystemExit("ACT032J_RELEASE_SCOPE_MISMATCH")
    for name, expected in release["files"].items():
        item = ROOT / name
        if not item.is_relative_to(ROOT) or item.resolve() != item or sha(item) != expected:
            raise SystemExit(f"ACT032J_RELEASE_MEMBER_MISMATCH:{name}")
    baseline = BASE / "release_manifest.json"
    if (sha(baseline) != release["dependency_manifest_sha256"]
            or baseline.resolve() != baseline):
        raise SystemExit("ACT032J_DEPENDENCY_MANIFEST_MISMATCH")
    for name, expected in json.loads(baseline.read_bytes())["files"].items():
        if name.startswith("runtime_deps/"):
            item = BASE / name
            if not item.is_relative_to(DEPS) or item.resolve() != item or sha(item) != expected:
                raise SystemExit(f"ACT032J_DEPENDENCY_MISMATCH:{name}")
    return seal, release


def fence(actor, release):
    endpoints = {(HOST, PORT)} if actor in {"dispatch", "observer"} else set()
    futu_stage_enabled = actor == "dispatch" and release.get("futu_stage_snapshot") is True
    protected = tuple(Path(path) for path in release["protected_roots"])
    legacy = frozenset(Path(path) for path in release["legacy_paths"])

    def check(event, args):
        if event == "socket.connect":
            address = args[1]
            endpoint = tuple(address[:2]) if isinstance(address, tuple) and len(address) >= 2 else None
            if endpoint == ("127.0.0.1", 11111) and futu_stage_enabled:
                capture = sys.modules.get("v4_core.runner.native_capture")
                if capture is not None and capture.futu_stage_socket_allowed():
                    return
            if actor == "public-source":
                capture = sys.modules.get("v4_core.runner.native_source_capture")
                if capture is not None and capture.public_source_socket_allowed(address):
                    return
            if endpoint not in endpoints:
                raise PermissionError("ACT032J_OUTBOUND_SOCKET_DENIED")
        if event == "socket.getaddrinfo" and actor == "public-source":
            capture = sys.modules.get("v4_core.runner.native_source_capture")
            if capture is None or args[0] not in capture.PUBLIC_SOURCE_HOSTS or args[1] != 443:
                raise PermissionError("ACT032J_PUBLIC_SOURCE_DNS_DENIED")
        if event == "import" and (args[0].startswith("content_projection")
                                  or args[0] in ("ops","domains","services","scripts","contracts","apps")):
            raise ImportError("ACT032J_LEGACY_IMPORT_DENIED")
        access = {"open", "sqlite3.connect", "os.scandir", "os.listdir"}
        if event in access and isinstance(args[0], (str, bytes)):
            name = os.fsdecode(args[0])
            if name == ":memory:":
                return
            if name.startswith("file:"):
                from urllib.parse import unquote

                name = unquote(name[5:].partition("?")[0])
            logical = Path(os.path.abspath(name))
            if logical in legacy or (logical.name and logical.with_suffix(".py") in legacy):
                raise PermissionError("ACT032J_LEGACY_PATH_DENIED")
            if any(logical == root or logical.is_relative_to(root) for root in protected):
                raise PermissionError("ACT032J_PROTECTED_ROOT_DENIED")
            target = logical.resolve()
            original = (target.parent.parent / (target.name.split(".")[0] + ".py")
                        if target.suffix == ".pyc" and target.parent.name == "__pycache__" else target)
            if ("content_projection" in target.parts or original in legacy
                    or (original.name and original.with_suffix(".py") in legacy)):
                raise PermissionError("ACT032J_LEGACY_PATH_DENIED")
            if any(target == root or target.is_relative_to(root) for root in protected):
                raise PermissionError("ACT032J_PROTECTED_ROOT_DENIED")
    sys.addaudithook(check)


def safety_canary(release):
    fence("self-check", release)
    root_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    os.close(root_fd)

    def rejected(event, *args, expected=PermissionError):
        try:
            sys.audit(event, *args)
        except expected:
            return True
        raise SystemExit(f"ACT032J_SAFETY_CANARY_NOT_REJECTED:{event}")

    legacy = sum(rejected("open", name, "r", 0) for name in release["legacy_paths"])
    reads = sum(rejected("open", name, "r", 0) for name in release["protected_roots"])
    sockets = sum(rejected("socket.connect", None, address)
                  for address in (("127.0.0.1", 8873), ("::1", 8873, 0, 0)))
    opend = rejected("socket.connect", None, ("127.0.0.1", 11111))
    projection = rejected("import", "content_projection.synthetic", expected=ImportError)
    return {"root_directory_descriptor_open": True, "legacy_path_guards":legacy,"protected_root_guards":reads,
            "blocked_8873_socket_canaries":sockets,"opend_outside_stage_blocked":opend,"projection_import_blocked":projection,
            "actual_protected_opens":0,"actual_8873_connects":0}


def registered_schedule(seal, release):
    windows = sorted((h, m) for h, m in release["native_windows"])
    trade_date = datetime.fromisoformat(release["trade_date"])
    actual = []
    for label, role in SCHEDULERS.items():
        try:
            result = subprocess.run(
                ["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"],
                capture_output=True, text=True, timeout=5, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        text = result.stdout
        if (f"gui/{os.getuid()}/{label} = {{" not in text
                or f"\n\t\t{Path(__file__).resolve()}\n\t\t{role}\n" not in text
                or f"V4_RELEASE_MANIFEST_SHA256 => {seal}" not in text
                or f'V4_CANDIDATE_COMMIT_SHA => {release["candidate_commit_sha"]}' not in text):
            continue
        registered = []
        for event in text.split("stream = com.apple.launchd.calendarinterval")[1:]:
            fields = {key: int(value) for key, value in re.findall(
                r'"(Hour|Minute|Day|Month)" => (\d+)', event.split("}", 1)[0])}
            if set(fields) != {"Hour", "Minute", "Day", "Month"}:
                break
            if fields["Day"] != trade_date.day or fields["Month"] != trade_date.month:
                break
            registered.append((fields["Hour"], fields["Minute"]))
        if sorted(registered) != windows:
            continue
        actual.append({"label": label, "windows": [f"{h:02d}:{m:02d}" for h, m in windows]})
    status = "VERIFIED" if len(actual) == len(SCHEDULERS) else "CANNOT_CONFIRM"
    return {"status": status, "jobs": actual,
            "verified_at": datetime.now(ZONE).isoformat(timespec="seconds")}


def web_app(seal, release):
    from v4_core.api.app import create_app
    from v4_core.config import V4Config
    from v4_core.read_models.perfect_pattern import ROOT_ENV, root_path

    cfg = V4Config.from_env(HOME, api_port=PORT, enable_native_workflows=True)
    if cfg.api_host!=HOST or not cfg.native_workflows:
        raise SystemExit("ACT032J_WEB_SCOPE_MISMATCH")
    os.environ.pop(ROOT_ENV, None)
    if "shared_perfect_pattern_root" in release:
        root = root_path(release["shared_perfect_pattern_root"])
        if root is None or any(root.is_relative_to(path) for path in release["protected_roots"]):
            raise SystemExit("ACT032J_SHARED_PERFECT_PATTERN_ROOT_INVALID")
        os.environ[ROOT_ENV] = str(root)
    runtime_identity = {
        "status": "MANIFEST_EXECUTION_FILES_VERIFIED",
        "release_id": release["candidate_commit_sha"][:12],
        "process_status": "RUNNING",
        "pid": os.getpid(),
        "candidate_commit_sha": release["candidate_commit_sha"],
        "release_manifest_sha256": seal,
        "started_at": STARTED_AT,
    }
    app = create_app(
        config=cfg, web_dist=HERE/"dist", sop_root=HERE/"docs",
        research_panel_root=HERE/"research-panel", default_ui_compat=True,
        runtime_identity=runtime_identity, scheduler_registration=registered_schedule(seal, release),
    )
    endpoint = "/api/v4/runtime-graph/frontend-build"
    def paths(router):
        for route in router.routes:
            nested = getattr(route, "original_router", None)
            if nested is not None:
                yield from paths(nested)
            else:
                yield getattr(route, "path", "")

    route_paths = tuple(paths(app.router))
    if route_paths.count(endpoint) != 1 or any(path.startswith("/api/v3") for path in route_paths):
        raise SystemExit("ACT032J_WEB_ROUTE_SCOPE_MISMATCH")

    @app.get(endpoint)
    def build_identity():
        exposed = {"status":"VERIFIED","mode":"default","version":"4.0.0",
                   "script_path":"/assets/main-DC3ix247.js",
                   "bundle_sha256":release["files"]["rollout/dist/assets/main-DC3ix247.js"],
                   "api_manifest_sha256":seal,"api_release_id":release["candidate_commit_sha"][:12],
                   "ui_contract_frozen":True,"process_started_at":STARTED_AT,"api_namespace":"/api/v4","pid":os.getpid(),
                   "candidate_commit_sha":release["candidate_commit_sha"],
                   "release_manifest_sha256":seal,"production_switch":"NO_GO",
                   "content_projection":sum(name.startswith("content_projection") for name in sys.modules)}
        return {**exposed,**SAFE}
    app.router.routes.insert(0, app.router.routes.pop())
    return app


def serve(seal, release):
    import uvicorn

    uvicorn.run(web_app(seal, release), host=HOST, port=PORT, access_log=False,
                log_level="warning", proxy_headers=False)


def observe(seal,release,local):
    opener=build_opener(ProxyHandler({}))
    target=f"http://{HOST}:{PORT}/api/v4/runtime-graph/frontend-build"
    with opener.open(target,timeout=8) as response:
        result=json.loads(response.read(16384))
        if (response.status != 200 or result.get("status") != "VERIFIED"
                or result.get("release_manifest_sha256") != seal or not isinstance(result.get("pid"), int)):
            raise SystemExit("ACT032J_OBSERVER_WEB_IDENTITY_UNVERIFIED")
    if result.get("candidate_commit_sha") != release["candidate_commit_sha"] or result.get("production_allowed") is not False:
        raise SystemExit("ACT032J_OBSERVER_RELEASE_SCOPE_MISMATCH")
    folder=HOME/"logs/act032j_admission_observer"
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (folder/f"{local:%Y%m%dT%H%M%S%f}.json").open("x") as f:
        json.dump({"observed_at":local.isoformat(),"web":result,**SAFE},f,ensure_ascii=False)
    start = local.replace(hour=7, minute=0, second=0, microsecond=0)
    if 0 <= (local - start).total_seconds() <= 119:
        from v4_core.runner.preopen_board_gate import run_gate

        run_gate(HOME / "logs", release["trade_date"], release.get("preopen_browser", {}),
                 release_seal=seal, commit=release["candidate_commit_sha"],
                 protected_roots=release["protected_roots"])


def public_source_schedule(release, day, window, home, local):
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.runner.native_source_capture import SOURCE_WINDOWS
    from v4_core.runner.plan_dynamic_events import US_CLOSE_BUFFER

    if day != release["trade_date"] or local.date().isoformat() != day or home != str(HOME):
        raise SystemExit("ACT032J_PUBLIC_SOURCE_SCOPE_MISMATCH")
    if window in SOURCE_WINDOWS:
        hour, minute = int(window[:2]), int(window[2:])
        bound = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if [hour, minute] not in release["native_windows"] or not 0 <= (local - bound).total_seconds() <= 119:
            raise SystemExit("ACT032J_PUBLIC_SOURCE_OUTSIDE_BOUND_WINDOW")
        return bound, None
    if window not in _TIMED_CONTEXT_SLOTS:
        raise SystemExit("ACT032J_PUBLIC_SOURCE_SCOPE_MISMATCH")
    capability = release.get("timed_public_context")
    if (not isinstance(capability, dict) or set(capability) != {"schema", "slots", "calendar", "calendar_sha256"}
            or capability["schema"] != "v4.timed_public_context_capability.v1"
            or capability["slots"] != list(_TIMED_CONTEXT_SLOTS)
            or capability["calendar"] != _TIMED_CONTEXT_CALENDAR
            or not re.fullmatch(r"[0-9a-f]{64}", str(capability["calendar_sha256"]))
            or release["files"].get(_TIMED_CONTEXT_CALENDAR) != capability["calendar_sha256"]):
        raise SystemExit("ACT032J_TIMED_CONTEXT_CAPABILITY_UNSEALED")
    calendar = SessionCalendar.load(ROOT / _TIMED_CONTEXT_CALENDAR, capability["calendar_sha256"], require_v2=True)
    if window == "us-close":
        bound = (calendar.latest_completed("US", local).close_at + US_CLOSE_BUFFER).astimezone(ZONE)
    else:
        bound = local.replace(hour=8, minute=0, second=0, microsecond=0)
        if [8, 0] not in release["native_windows"]:
            raise SystemExit("ACT032J_TIMED_CONTEXT_ASIA_SLOT_UNSEALED")
    if bound.date().isoformat() != day or not 0 <= (local - bound).total_seconds() < 120:
        raise SystemExit("ACT032J_PUBLIC_SOURCE_OUTSIDE_BOUND_WINDOW")
    return bound, calendar


def main():
    roles = {"web", "dispatch", "observer", "self-check", "public-source"}
    if len(sys.argv) < 2 or sys.argv[1] not in roles or len(sys.argv) != (5 if sys.argv[1] == "public-source" else 2):
        raise SystemExit("ACT032J_ACTOR_UNRECOGNIZED")
    actor = sys.argv[1]
    seal, release = pin()
    if actor == "self-check":
        print(json.dumps({"status": "VERIFIED", "sha256": seal, "candidate_commit_sha": release["candidate_commit_sha"],
                          "trade_date": release["trade_date"], "futu_stage_snapshot": release.get("futu_stage_snapshot"),
                          "native_window_count": len(release["native_windows"]),
                          "scheduler_registration": registered_schedule(seal, release),
                          "safety_canary": safety_canary(release)}))
        return
    sys.path[:0] = [str(CORE), str(DEPS)]
    os.environ.update(V4_CORE_HOME=str(HOME), V4_API_HOST=HOST, V4_API_PORT=str(PORT),
                      V4_ACT032_NATIVE_MODE="1", V4_WEB_DIST=str(HERE/"dist"), V4_SOP_ROOT=str(HERE/"docs"))
    os.environ.pop("V4_NATIVE_ZSXQ_CONFIG_SHA256", None)
    os.environ.pop("V4_NATIVE_FUTU_STAGE_SNAPSHOT", None)
    os.environ.pop("V4_SHARED_PERFECT_PATTERN_ROOT", None)
    os.environ.pop("V4_NATIVE_STAGE7_CALENDAR", None)
    os.environ.pop("V4_NATIVE_STAGE7_CALENDAR_SHA256", None)
    if actor == "dispatch" and release.get("futu_stage_snapshot") is True:
        os.environ["V4_NATIVE_FUTU_STAGE_SNAPSHOT"] = "1"
    if actor == "dispatch" and release.get("stage7_calendar"):
        calendar = "rollout/stage7-a-calendar.json"
        if release["files"].get(calendar) != release["stage7_calendar"]:
            raise SystemExit("ACT032J_STAGE7_CALENDAR_UNSEALED")
        os.environ["V4_NATIVE_STAGE7_CALENDAR"] = str(ROOT / calendar)
        os.environ["V4_NATIVE_STAGE7_CALENDAR_SHA256"] = release["stage7_calendar"]
    if actor == "dispatch" and release.get("zsxq_config_sha256"):
        config = "release_home/data/native_inputs/zsxq-collector.json"
        if release["files"].get(config) != release["zsxq_config_sha256"]:
            raise SystemExit("ACT032J_COLLECTOR_CONFIG_UNSEALED")
        os.environ["V4_NATIVE_ZSXQ_CONFIG_SHA256"] = release["zsxq_config_sha256"]
    fence(actor, release)
    from v4_core.runner.cli import NATIVE_WORKFLOW_WINDOWS
    if release.get("native_windows") != [list(point) for point in NATIVE_WORKFLOW_WINDOWS]:
        raise SystemExit("ACT032J_SCHEDULE_SCOPE_MISMATCH")
    if actor == "web":
        serve(seal, release)
        return
    local = datetime.now(ZONE)
    if actor == "public-source":
        from v4_core.runner import native_source_capture

        day, window, home = sys.argv[2:]
        bound, calendar = public_source_schedule(release, day, window, home, local)
        if calendar is not None:
            role = native_source_capture.US_CLOSE_ROLE if window == "us-close" else native_source_capture.ASIA_OPEN_ROLE
            try:
                result = native_source_capture.capture_timed_context(HOME, role, bound, calendar=calendar)
            except (KeyError, OSError, TypeError, ValueError) as exc:
                result = {"status": "CANNOT_CONFIRM", "reason": native_source_capture._bounded(exc)}
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return
        sys.argv = [sys.argv[0], day, window, home]
        raise SystemExit(native_source_capture.main())
    due = any(0 <= (local - local.replace(hour=h, minute=m, second=0, microsecond=0)).total_seconds() <= 119
              for h, m in release["native_windows"])
    if local.date().isoformat() != release["trade_date"] or not due:
        print("ACT032J_SCHEDULER_OUTSIDE_BOUND_WINDOW", flush=True)
        return
    if actor == "observer":
        observe(seal, release, local)
    else:
        from v4_core.runner.cli import main as cli

        sys.argv = ["v4_core", "run-slot", "--scheduled", "--home", str(HOME)]
        raise SystemExit(cli())


if __name__ == "__main__":
    main()
