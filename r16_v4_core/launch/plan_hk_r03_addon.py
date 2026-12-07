"""Run the existing sealed 18874 owners with the two approved R03 deltas."""
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys


HK_OWNER = "v4_core.runner.hk_original_owner"
PLAN_OWNER = "v4_core.runner.plan_native_owner"
PLAN_ENTRY = "launch/plan_tick.py"
HK_ENTRY = "launch/plan_hk_export.py"


def sealed_bytes(path, digest, limit):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("R03_ADDON_INVALID_SHA")
    meta = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid() or meta.st_mode & 0o022 or not 0 < meta.st_size <= limit):
        raise ValueError("R03_ADDON_UNBOUND_MEMBER")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) != meta.st_size or sha256(raw).hexdigest() != digest:
        raise ValueError("R03_ADDON_MEMBER_SHA_MISMATCH")
    return raw


def load_module(name, path, raw):
    module = module_from_spec(spec_from_file_location(name, path))
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def approved_files(addon, release):
    pins = json.loads(sealed_bytes(addon / "addon_manifest.json", os.environ["V4_R03_HK_MANIFEST_SHA256"], 64 * 1024))
    if (pins.get("schema") != "v4.18874_hk_readiness_addon.v1"
            or pins.get("original_release_sha256") != os.environ["V4_RELEASE_MANIFEST_SHA256"]
            or pins.get("previous_addon_manifest_sha256") != os.environ["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"]
            or pins.get("previous_addon_entry_sha256") != os.environ["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"]
            or set(pins.get("modules", {})) != {HK_OWNER, PLAN_OWNER}):
        raise ValueError("R03_ADDON_SCOPE_UNBOUND")
    result = {}
    for key, hashes in pins["modules"].items():
        relative = key.replace(".", "/") + ".py"
        if set(hashes) != {"original_sha256", "sha256"}:
            raise ValueError("R03_ADDON_MODULE_SCOPE_UNBOUND")
        if key == HK_OWNER and release.get(relative) != hashes["original_sha256"]:
            raise ValueError("R03_HK_ORIGINAL_PREIMAGE_UNBOUND")
        result[key] = (relative, sealed_bytes(addon / relative, hashes["sha256"], 512 * 1024), hashes["original_sha256"])
    return result


def extend_finder(original_finder, approved_changes):
    def build(base_loader, base_reader, root, previous):
        merged = dict(previous)
        for name, (relative, raw, previous_sha) in approved_changes.items():
            old = previous.get(name)
            if name == PLAN_OWNER:
                if not old or old[0] != relative or sha256(old[1]).hexdigest() != previous_sha:
                    raise ValueError("R03_PREVIOUS_A_ADDON_PREIMAGE_UNBOUND")
            elif old is not None:
                raise ValueError("R03_HK_ALREADY_OVERRIDDEN")
            merged[name] = relative, raw
        return original_finder(base_loader, base_reader, root, merged)
    return build


def main():
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise ValueError("R03_ADDON_REQUIRES_IBS")
    entry = Path(__file__).absolute()
    if entry != entry.parents[1] / "launch/plan_hk_r03_addon.py":
        raise ValueError("R03_ADDON_ENTRY_SCOPE_UNBOUND")
    sealed_bytes(entry, os.environ["V4_R03_HK_ENTRY_SHA256"], 512 * 1024)
    root = Path(os.environ["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"])
    release_raw = sealed_bytes(root / "release_manifest.json", os.environ["V4_RELEASE_MANIFEST_SHA256"], 8 * 1024 * 1024)
    release = json.loads(release_raw)["files"]
    approved = approved_files(entry.parents[1], release)
    previous_entry = Path(os.environ["V4_R03_PREVIOUS_A_ADDON_ENTRY"])
    previous = load_module("_r03_verified_previous_a_addon", previous_entry, sealed_bytes(
        previous_entry, os.environ["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"], 512 * 1024))
    args = sys.argv[1:]
    if args in (["--native-plan", "--owner-mode", "natural", "daemon"], ["--native-plan", "--inspect"]):
        previous._finder = extend_finder(previous._finder, approved)
        previous.main()
        return
    if args not in (["--export", "1720"], ["--export", "1720", "--inspect"]):
        raise ValueError("R03_ADDON_ARGUMENTS_SCOPE_UNBOUND")
    sys.argv[:] = [sys.argv[0], *args[1:]]
    sys.path.insert(0, str(root))
    plan = load_module("launch.plan_tick", root / PLAN_ENTRY, sealed_bytes(root / PLAN_ENTRY, release[PLAN_ENTRY], 512 * 1024))
    sys.modules["launch.plan_tick"] = plan
    if HK_OWNER in sys.modules:
        raise ValueError("R03_HK_OWNER_ALREADY_LOADED")
    plan._PinnedFinder = extend_finder(previous._finder, {HK_OWNER: approved[HK_OWNER]})(
        plan._PinnedFinder, plan._PinnedLoader, root, {})
    export = load_module("_r03_verified_hk_export", root / HK_ENTRY,
                         sealed_bytes(root / HK_ENTRY, release[HK_ENTRY], 512 * 1024))
    export.main()


if __name__ == "__main__":
    main()
