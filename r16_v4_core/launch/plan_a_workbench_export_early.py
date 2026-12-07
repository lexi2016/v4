"""Add a sealed A-only handoff to the two existing 18874 research owners."""
from __future__ import annotations

from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys


_EXPORT_ENTRY = "launch/plan_a_workbench_export.py"
_PLAN_ENTRY = "launch/plan_tick.py"
_RUNNER = "v4_core/runner/"
_OWNER_MODULE = "v4_core.runner.a_workbench_original_owner"
_NATIVE_EXPORT_FILES = frozenset({"a_workbench_original_owner", "native_capture"})
_NATIVE_PLAN_FILES = frozenset({"plan", "plan_native_owner", "native_capture", "workflow_owner"})
_ALL_FILES = _NATIVE_EXPORT_FILES | _NATIVE_PLAN_FILES
_DIGEST = re.compile(r"[a-f0-9]{64}")


def _sealed_bytes(path, expected, limit):
    info = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022 or not 0 < info.st_size <= limit
            or not isinstance(expected, str) or not _DIGEST.fullmatch(expected)):
        raise ValueError("A_EARLY_EXPORT_FILE_UNBOUND:" + str(path))
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) != info.st_size or sha256(raw).hexdigest() != expected:
        raise ValueError("A_EARLY_EXPORT_SHA_UNBOUND:" + str(path))
    return raw


def _verified_module(name, path, expected):
    raw = _sealed_bytes(path, expected, 512 * 1024)
    module = module_from_spec(spec_from_file_location(name, path))
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def _verified_addon(addon, manifest_sha, original_release_sha, original_files, selected):
    manifest = json.loads(_sealed_bytes(addon / "addon_manifest.json", manifest_sha, 64 * 1024))
    if (manifest.get("schema") != "v4.a_workbench_early_addon.v1"
            or manifest.get("original_release_sha256") != original_release_sha
            or set(manifest.get("runner_files", {})) != _ALL_FILES):
        raise ValueError("A_EARLY_EXPORT_ADDON_SCOPE_UNBOUND")
    result = {}
    for module in selected:
        relative = f"{_RUNNER}{module}.py"
        binding = manifest["runner_files"][module]
        if set(binding) != {"original_sha256", "sha256"} or binding["original_sha256"] != original_files.get(relative):
            raise ValueError("A_EARLY_EXPORT_ADDON_PREIMAGE_UNBOUND:" + module)
        path = addon / relative
        raw = _sealed_bytes(path, binding["sha256"], 512 * 1024)
        result[f"v4_core.runner.{module}"] = (relative, raw)
    return result


def _finder(base, loader, root, approved):
    class AddonLoader(loader):
        def __init__(self, fullname, path, digest, raw):
            super().__init__(fullname, path, digest)
            self.raw = raw

        def get_code(self, fullname):
            # Preserve the original module origin and all original runtime-root
            # permissions. The replacement bytes were verified before audit setup.
            return compile(self.raw, self.path, "exec", dont_inherit=True)

    class AddonFinder(base):
        def find_spec(self, fullname, path=None, target=None):
            original = super().find_spec(fullname, path, target)
            if fullname not in approved:
                return original
            relative, raw = approved[fullname]
            if self.root != root or getattr(original, "origin", None) != str(root / relative):
                raise ImportError("A_EARLY_EXPORT_ADDON_ORIGIN_UNBOUND")
            original.loader = AddonLoader(fullname, original.origin, self.files[relative], raw)
            return original

    return AddonFinder


def main():
    entry = Path(__file__).absolute()
    _sealed_bytes(entry, os.environ["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"], 512 * 1024)
    root = Path(os.environ["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"])
    release_sha = os.environ["V4_RELEASE_MANIFEST_SHA256"]
    raw = _sealed_bytes(root / "release_manifest.json", release_sha, 8 * 1024 * 1024)
    files = json.loads(raw)["files"]
    native_plan = sys.argv[1:2] == ["--native-plan"]
    if native_plan:
        del sys.argv[1]
        if sys.argv[1:] == ["--inspect"]:
            sys.argv[1:] = ["--owner-mode", "natural", "inventory"]
        elif sys.argv[1:] != ["--owner-mode", "natural", "daemon"]:
            raise ValueError("A_EARLY_EXPORT_NATURAL_PLAN_ARGUMENTS_UNBOUND")
    approved = _verified_addon(entry.parents[1], os.environ["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"],
                               release_sha, files, _NATIVE_PLAN_FILES if native_plan else _NATIVE_EXPORT_FILES)
    sys.path.insert(0, str(root))
    plan = _verified_module("launch.plan_tick", root / _PLAN_ENTRY, files[_PLAN_ENTRY])
    sys.modules["launch.plan_tick"] = plan
    if set(approved) & sys.modules.keys():
        raise ValueError("A_EARLY_EXPORT_RUNNER_ALREADY_LOADED")
    plan._PinnedFinder = _finder(plan._PinnedFinder, plan._PinnedLoader, root, approved)
    if native_plan:
        plan.main()
    else:
        export = _verified_module("_sealed_a_workbench_export", root / _EXPORT_ENTRY, files[_EXPORT_ENTRY])
        export.main()


if __name__ == "__main__":
    main()
