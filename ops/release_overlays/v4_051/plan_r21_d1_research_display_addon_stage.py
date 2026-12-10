"""Bind the existing R21 owner to the exact-date research display intake."""
from datetime import datetime
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys


_MODULES = {
    "v4_core.runner.native_capture",
    "v4_core.runner.workflow_owner",
    "v4_core.runner.plan_native_owner",
}
_MANAGER_MODULES = {
    "v4_core.runner.plan", "v4_core.runner.plan_dispatch", "v4_core.runner.plan_ledger",
}
_HOURLY_MODULE = "v4_core.runner.formal_hourly_archive"
_STAGE_MODULE = "v4_core.runner.stage_a_shared_handoff"
_MODES = (["--native-plan", "--inspect"], ["--native-plan", "--owner-mode", "natural", "daemon"],
          ["--recover-display-revision"])


def _read(path, pin, limit):
    if not isinstance(pin, str) or re.fullmatch(r"[a-f0-9]{64}", pin) is None:
        raise ValueError("R21_DYNAMIC_D1_ADDON_SHA_INVALID")
    info = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022 or not 0 < info.st_size <= limit):
        raise ValueError("R21_DYNAMIC_D1_ADDON_PATH_UNBOUND")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) != info.st_size or sha256(raw).hexdigest() != pin:
        raise ValueError("R21_DYNAMIC_D1_ADDON_SHA_MISMATCH")
    return raw


def _load(name, path, raw):
    mod = module_from_spec(spec_from_file_location(name, path))
    sys.modules[name] = mod
    exec(compile(raw, str(path), "exec"), mod.__dict__)
    return mod


def _recover(old, previous, root):
    env = os.environ
    original, v49_modules, profile, _member, _index = old._approved(previous.parents[1], root, env)
    files = original["files"]
    r03_path = Path(env["V4_R21_D1_PREVIOUS_R03_ENTRY"])
    r03 = _load("_v50_effective_r03", r03_path, _read(r03_path, env["V4_R03_HK_ENTRY_SHA256"], 512 * 1024))
    early_path = Path(env["V4_R03_PREVIOUS_A_ADDON_ENTRY"])
    early = _load("_v50_effective_a_early", early_path, _read(early_path, env["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"], 512 * 1024))
    approved_early = early._verified_addon(early_path.parents[1], env["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"],
        env["V4_RELEASE_MANIFEST_SHA256"], files, early._NATIVE_PLAN_FILES)
    approved_r03 = r03.approved_files(r03_path.parents[1], files)
    finder = r03.extend_finder(old._extend(early._finder, v49_modules), approved_r03)
    env["V4_R21_D1_DISPLAY_PINS"] = old._canonical(profile).decode()
    sys.path.insert(0, str(root))
    plan_path = root / "launch/plan_tick.py"
    plan = _load("launch.plan_tick", plan_path, _read(plan_path, files["launch/plan_tick.py"], 512 * 1024))
    plan._PinnedFinder = finder(plan._PinnedFinder, plan._PinnedLoader, root, approved_early)
    release = plan.pin_release(root, env["V4_RELEASE_MANIFEST_SHA256"], env["V4_CANDIDATE_COMMIT_SHA"])
    if plan._sealed_operations(root, release).get("allow_natural_admitted_owner") is not True:
        raise ValueError("R21_DYNAMIC_D1_RECOVERY_OWNER_UNBOUND")
    home = plan._admitted_home(root, release, natural=True)
    runtime = plan._runtime_pins(root, release)
    if runtime[0] is None:
        raise ValueError("R21_DYNAMIC_D1_RECOVERY_RUNTIME_UNBOUND")
    plan.install_fence(root, release, writable_state=home, runtime=runtime)
    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.contracts.workflows import SAFE, ZONE
    from v4_core.runner.workflow_owner import WorkflowOwner

    calendar_path = plan._bound_member(root, release["session_calendar"])
    calendar = SessionCalendar.load(calendar_path, files[release["session_calendar"]], require_v2=True)
    cfg = V4Config(home, home / "data", home / "data/v4_state.sqlite3", home / "data/bars", home / "logs",
                   api_port=18874, enable_native_workflows=True)
    now = datetime.now(ZONE)
    run_id = f"d1-display-recovery-{now.strftime('%Y%m%dT%H%M%S%f')}"
    outcome = WorkflowOwner(cfg).publish_d1_research_display(now.date().isoformat(), cutoff=now, asof=now,
        calendar=calendar, run_id=run_id)
    status = "NO_VERIFIED_CHANGE"
    if outcome is not None:
        newly_published = outcome["run_id"] == run_id and bool(outcome.get("composite_publication_id"))
        status = "PUBLISHED" if newly_published else "ALREADY_PUBLISHED"
    print(json.dumps({"status": status, "origin": "OPERATOR_RECOVERY",
        "publication_id": outcome["publication_id"] if outcome else None,
        "row_count": len(outcome["payload"]["group"]["rows"]) if outcome else 0,
        "addon_manifest_sha256": env["V4_DYNAMIC_D1_ADDON_MANIFEST_SHA256"], **SAFE}, sort_keys=True), flush=True)


def main():
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or sys.argv[1:] not in _MODES):
        raise ValueError("R21_DYNAMIC_D1_ADDON_INVOCATION_UNBOUND")
    env = os.environ
    entry = Path(__file__).absolute()
    if entry.name != "plan_r21_d1_research_display_addon.py" or entry.parent.name != "launch":
        raise ValueError("R21_DYNAMIC_D1_ADDON_ENTRY_UNBOUND")
    _read(entry, env["V4_DYNAMIC_D1_ADDON_ENTRY_SHA256"], 256 * 1024)
    addon = entry.parents[1]
    pins = json.loads(_read(addon / "addon_manifest.json", env["V4_DYNAMIC_D1_ADDON_MANIFEST_SHA256"], 64 * 1024))
    scope = _MODULES
    schema = pins.get("schema")
    if schema == "v4.r21_dynamic_d1_research_with_natural_preopen.v1":
        scope = scope | {"v4_core.runner.preopen_board_gate"}
    elif schema != "v4.r21_dynamic_d1_research_display_addon.v1":
        raise ValueError("R21_DYNAMIC_D1_ADDON_SCHEMA_UNBOUND")
    stock_scope = {"v4_core.runner.preopen_board_gate"}
    if pins.get("manager_open_observation") is True:
        scope |= _MANAGER_MODULES
        stock_scope |= _MANAGER_MODULES
    formal = pins.get("formal_hourly_archive")
    if formal is not None:
        if (schema != "v4.r21_dynamic_d1_research_with_natural_preopen.v1"
                or not isinstance(formal, dict)
                or set(formal) != {"module_sha256", "owner_manifest_sha256", "slots", "effective_at"}
                or _HOURLY_MODULE in sys.modules):
            raise ValueError("R21_FORMAL_HOURLY_REGISTRATION_UNBOUND")
        module_path = addon / (_HOURLY_MODULE.replace(".", "/") + ".py")
        enrolled = _load(_HOURLY_MODULE, module_path, _read(module_path, formal["module_sha256"], 128 * 1024))
        formal_profile = {key: value for key, value in formal.items() if key != "module_sha256"}
        enrolled.validate_registration(formal_profile)
        env["V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE"] = json.dumps(formal_profile, sort_keys=True)
    else:
        env.pop("V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE", None)
    stage = pins.get("stage_a_handoff")
    if (schema != "v4.r21_dynamic_d1_research_with_natural_preopen.v1"
            or not isinstance(stage, dict)
            or set(stage) != {"module_sha256", "owner_manifest_sha256", "stages", "effective_at"}
            or _STAGE_MODULE in sys.modules):
        raise ValueError("R21_STAGE_A_REGISTRATION_UNBOUND")
    module_path = addon / (_STAGE_MODULE.replace(".", "/") + ".py")
    enrolled = _load(_STAGE_MODULE, module_path, _read(module_path, stage["module_sha256"], 128 * 1024))
    stage_profile = {key: value for key, value in stage.items() if key != "module_sha256"}
    enrolled.validate_registration(stage_profile)
    env["V4_R21_STAGE_A_SCOPE"] = json.dumps(stage_profile, sort_keys=True)
    if (pins.get("base_release_sha256") != env["V4_RELEASE_MANIFEST_SHA256"]
            or pins.get("v49_manifest_sha256") != env["V4_R21_D1_ADDON_MANIFEST_SHA256"]
            or pins.get("v49_entry_sha256") != env["V4_R21_D1_ADDON_ENTRY_SHA256"]
            or set(pins.get("modules", {})) != scope):
        raise ValueError("R21_DYNAMIC_D1_ADDON_SCOPE_UNBOUND")
    replacements = {}
    for name, hashes in pins["modules"].items():
        relative = name.replace(".", "/") + ".py"
        if set(hashes) != {"prior_sha256", "sha256"}:
            raise ValueError("R21_DYNAMIC_D1_ADDON_MODULE_UNBOUND")
        replacements[name] = relative, _read(addon / relative, hashes["sha256"], 512 * 1024), hashes["prior_sha256"]
    previous = Path(env["V4_DYNAMIC_D1_PREVIOUS_ENTRY"])
    old = _load("_v50_r21_previous_addon", previous, _read(previous, pins["v49_entry_sha256"], 512 * 1024))
    original = old._extend

    def extend(finder, approved):
        apply = original(finder, replacements)
        if schema == "v4.r21_dynamic_d1_research_with_natural_preopen.v1":
            def with_verified_original(base, loader, root, inherited):
                missing = stock_scope - inherited.keys()
                if missing:
                    release = json.loads(_read(root / "release_manifest.json", env["V4_RELEASE_MANIFEST_SHA256"],
                                               8 * 1024 * 1024))
                    inherited = dict(inherited)
                    for module in missing:
                        relative, _, prior_sha = replacements[module]
                        if release["files"].get(relative) != prior_sha:
                            raise ValueError("R21_STOCK_PREIMAGE_UNBOUND")
                        inherited[module] = (relative, _read(root / relative, prior_sha, 512 * 1024))
                return apply(base, loader, root, inherited)

            return original(with_verified_original, approved)
        return original(apply, approved)

    old._extend = extend
    if sys.argv[1:] == ["--recover-display-revision"]:
        _recover(old, previous, Path(env["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"]))
    else:
        old.main()


if __name__ == "__main__":
    main()
