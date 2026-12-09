"""Bind the original R21 owner to one separately sealed D1 display admission."""
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys


_CAPTURE = "v4_core.runner.native_capture"
_OWNER = "v4_core.runner.workflow_owner"
_PROFILE = "V4_R21_D1_DISPLAY_PINS"
_MODULES = {_CAPTURE, _OWNER}
_RUN = ["--native-plan", "--owner-mode", "natural", "daemon"]
_INSPECT = ["--native-plan", "--inspect"]
_RECOVERY = ["--recover-registered-d1"]


def _sealed(path, digest, limit):
    if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
        raise ValueError("R21_D1_ADDON_SHA_UNBOUND")
    meta = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid() or meta.st_mode & 0o022 or not 0 < meta.st_size <= limit):
        raise ValueError("R21_D1_ADDON_MEMBER_PATH_UNBOUND")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) != meta.st_size or sha256(raw).hexdigest() != digest:
        raise ValueError("R21_D1_ADDON_MEMBER_SHA_MISMATCH")
    return raw


def _load(name, path, raw):
    module = module_from_spec(spec_from_file_location(name, path))
    sys.modules[name] = module
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def _extend(original, approved):
    def build(base, loader, root, previous):
        merged = dict(previous)
        for name, (relative, raw, prior_sha) in approved.items():
            old = merged.get(name)
            if old is None or old[0] != relative or sha256(old[1]).hexdigest() != prior_sha:
                raise ValueError("R21_D1_ADDON_EFFECTIVE_PREDECESSOR_UNBOUND")
            merged[name] = relative, raw
        return original(base, loader, root, merged)

    return build


def _approved(addon, root, env):
    pins = json.loads(_sealed(addon / "addon_manifest.json", env["V4_R21_D1_ADDON_MANIFEST_SHA256"], 32 * 1024))
    expected = {
        "schema": "v4.r21_registered_d1_display_addon.v1",
        "original_release_sha256": env["V4_RELEASE_MANIFEST_SHA256"],
        "r03_entry_sha256": env["V4_R03_HK_ENTRY_SHA256"],
        "r03_manifest_sha256": env["V4_R03_HK_MANIFEST_SHA256"],
        "a_early_entry_sha256": env["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"],
        "a_early_manifest_sha256": env["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"],
        "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
    }
    if any(pins.get(key) != value for key, value in expected.items()) or set(pins.get("modules", {})) != _MODULES:
        raise ValueError("R21_D1_ADDON_RELEASE_OR_SCOPE_UNBOUND")
    release = json.loads(_sealed(root / "release_manifest.json", pins["original_release_sha256"], 8 * 1024 * 1024))
    calendar = release["session_calendar"]
    if release["files"][calendar] != pins["calendar_sha256"] or release["candidate_commit_sha"] != env["V4_CANDIDATE_COMMIT_SHA"]:
        raise ValueError("R21_D1_ADDON_CALENDAR_OR_COMMIT_UNBOUND")
    modules = {}
    for name, binding in pins["modules"].items():
        relative = name.replace(".", "/") + ".py"
        if set(binding) != {"prior_sha256", "sha256"} or relative not in release["files"]:
            raise ValueError("R21_D1_ADDON_MODULE_NOT_IN_ORIGINAL_RELEASE")
        modules[name] = relative, _sealed(addon / relative, binding["sha256"], 512 * 1024), binding["prior_sha256"]
    scope = pins["profile"]
    if set(scope) != {"target_date", "signal_date", "prior_member_sha256", "member_sha256", "staged_index_sha256",
                     "original_refs_sha256", "refs_count", "display_sha256"}:
        raise ValueError("R21_D1_ADDON_PROFILE_UNBOUND")
    member = _sealed(addon / "assets/d1_member.json", scope["member_sha256"], 2 * 1024 * 1024)
    staged_index = _sealed(addon / "assets/d1_staged_index.json", scope["staged_index_sha256"], 32 * 1024)
    projection = json.loads(member)["shared_display_admission"]
    proof = projection["proof"]["records"]
    if (scope["refs_count"] != len(proof)
            or scope["original_refs_sha256"] != sha256(_canonical(proof)).hexdigest()
            or scope["display_sha256"] != sha256(_canonical(projection["display"])).hexdigest()
            or scope["prior_member_sha256"] != projection["prior_member_sha256"]):
        raise ValueError("R21_D1_ADDON_CAPTURE_OR_REFERENCES_UNBOUND")
    return release, modules, scope, member, staged_index


def _canonical(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n").encode()


def _recover(root, manifest_files, finder, scope, member, index):
    """Use the original R21 fences and one real-time D1 owner admission."""
    plan_path = root / "launch/plan_tick.py"
    sys.path.insert(0, str(root))
    plan = _load("launch.plan_tick", plan_path, _sealed(plan_path, manifest_files["launch/plan_tick.py"], 512 * 1024))
    plan._PinnedFinder = finder(plan._PinnedFinder, plan._PinnedLoader, root, {})
    seal = os.environ["V4_RELEASE_MANIFEST_SHA256"]
    release = plan.pin_release(root, seal, os.environ["V4_CANDIDATE_COMMIT_SHA"])
    ops = plan._sealed_operations(root, release)
    if release["schema"] != plan.BUNDLE_SCHEMA or ops.get("allow_natural_admitted_owner") is not True:
        raise ValueError("R21_D1_RECOVERY_EXISTING_OWNER_NOT_ADMITTED")
    home = plan._admitted_home(root, release, natural=True)
    runtime = plan._runtime_pins(root, release)
    if runtime[0] is None:
        raise ValueError("R21_D1_RECOVERY_RUNTIME_UNBOUND")
    plan.install_fence(root, release, writable_state=home, runtime=runtime)
    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.runner.native_capture import recover_registered_d1

    calendar_path = plan._bound_member(root, release["session_calendar"])
    calendar = SessionCalendar.load(calendar_path, manifest_files[release["session_calendar"]], require_v2=True)
    config = V4Config(home, home / "data", home / "data/v4_state.sqlite3",
                      home / "data/bars", home / "logs", api_port=18874, enable_native_workflows=True)
    report = recover_registered_d1(config, scope, member, index, calendar=calendar)
    print(json.dumps({"origin": "OPERATOR_RECOVERY", "base_release_sha256": seal,
                      "addon_manifest_sha256": os.environ["V4_R21_D1_ADDON_MANIFEST_SHA256"], **report},
                     ensure_ascii=False, sort_keys=True), flush=True)


def main():
    args = sys.argv[1:]
    if args not in (_RUN, _INSPECT, _RECOVERY) or not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise ValueError("R21_D1_ADDON_UNAUTHORIZED_INVOCATION")
    env = os.environ
    entry = Path(__file__).absolute()
    if entry.name != "plan_r21_d1_display_addon.py" or entry.parent.name != "launch":
        raise ValueError("R21_D1_ADDON_ENTRY_PATH_UNBOUND")
    _sealed(entry, env["V4_R21_D1_ADDON_ENTRY_SHA256"], 512 * 1024)
    root = Path(env["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"])
    release, modules, scope, member, index = _approved(entry.parents[1], root, env)
    r03_path = Path(env["V4_R21_D1_PREVIOUS_R03_ENTRY"])
    r03 = _load("_r21_verified_r03", r03_path, _sealed(r03_path, env["V4_R03_HK_ENTRY_SHA256"], 512 * 1024))
    early_path = Path(env["V4_R03_PREVIOUS_A_ADDON_ENTRY"])
    early = _load("_r21_verified_a_early", early_path, _sealed(early_path, env["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"], 512 * 1024))
    r03_approved = r03.approved_files(r03_path.parents[1], release["files"])
    extension = r03.extend_finder(_extend(early._finder, modules), r03_approved)
    env[_PROFILE] = _canonical(scope).decode()
    if args == _RECOVERY:
        early_approved = early._verified_addon(early_path.parents[1], env["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"],
                 env["V4_RELEASE_MANIFEST_SHA256"], release["files"], early._NATIVE_PLAN_FILES)
        def recovery_finder(base, loader, release_root, _empty):
            return extension(base, loader, release_root, early_approved)

        _recover(root, release["files"], recovery_finder, scope, member, index)
    else:
        if args == _RUN and (os.getppid() != 1 or env.get("XPC_SERVICE_NAME") != "com.lexi.v4core.r21-plan-admitted"
                            or env.get("V4_PLAN_NATIVE_LAUNCH_LABEL") != "com.lexi.v4core.r21-plan-admitted"):
            raise ValueError("R21_D1_NATURAL_OWNER_SUPERVISOR_UNBOUND")
        early._finder = extension
        early.main()


if __name__ == "__main__":
    main()
