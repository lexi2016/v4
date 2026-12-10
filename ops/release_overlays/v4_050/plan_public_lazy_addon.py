"""Start the existing timed-source owner with its sealed lightweight package facade."""
from hashlib import sha256
from importlib.machinery import PathFinder, SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import sys


_ORIGINAL_ENTRY = "launch/plan_public_source.py"
_MODULES = {
    "v4_core.runner": "v4_core/runner/__init__.py",
    "v4_core.contracts.workbench": "v4_core/contracts/workbench.py",
    "v4_core.runner.native_source_capture": "v4_core/runner/native_source_capture.py",
    "v4_core.runner.native_market_context": "v4_core/runner/native_market_context.py",
    "v4_core.runner.native_workbench": "v4_core/runner/native_workbench.py",
}


def sealed_member(path, digest, limit):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("TIMED_CONTEXT_ADDON_SHA_INVALID")
    meta = path.lstat()
    if (not path.is_absolute() or path.resolve() != path or not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid() or meta.st_mode & 0o022 or not 0 < meta.st_size <= limit):
        raise ValueError("TIMED_CONTEXT_ADDON_FILE_UNBOUND")
    with path.open("rb") as member:
        raw = member.read(limit + 1)
    if len(raw) != meta.st_size or sha256(raw).hexdigest() != digest:
        raise ValueError("TIMED_CONTEXT_ADDON_FILE_SHA_MISMATCH")
    return raw


def register_modules(replacements):
    class AddonLoader(SourceFileLoader):
        def __init__(self, name, path, raw):
            super().__init__(name, path)
            self.raw = raw

        def get_code(self, name):
            return compile(self.raw, self.path, "exec", dont_inherit=True)

    class ExactModuleFinder:
        def find_spec(self, fullname, path=None, target=None):
            if fullname not in replacements:
                return None
            original_path, raw = replacements[fullname]
            spec = PathFinder.find_spec(fullname, path, target)
            if spec is None or spec.origin != str(original_path):
                raise ImportError("TIMED_CONTEXT_ADDON_MODULE_ORIGIN_UNBOUND")
            if original_path.name == "__init__.py" and (
                    list(spec.submodule_search_locations or ()) != [str(original_path.parent)]):
                raise ImportError("TIMED_CONTEXT_ADDON_PACKAGE_SCOPE_UNBOUND")
            spec.loader = AddonLoader(fullname, spec.origin, raw)
            return spec

    if set(replacements) & sys.modules.keys():
        raise ImportError("TIMED_CONTEXT_ADDON_MODULE_ALREADY_LOADED")
    sys.meta_path.insert(0, ExactModuleFinder())


def approved_modules(base_root, addon, files, pins):
    if set(pins) != set(_MODULES):
        raise ValueError("TIMED_CONTEXT_ADDON_MODULE_SCOPE_UNBOUND")
    verified = {}
    for module, relative in _MODULES.items():
        original, binding = base_root / relative, pins[module]
        if set(binding) != {"original_sha256", "sha256"} or files[relative] != binding["original_sha256"]:
            raise ValueError("TIMED_CONTEXT_ADDON_PREIMAGE_UNBOUND")
        sealed_member(original, files[relative], 256 * 1024)
        verified[module] = original, sealed_member(addon / relative, binding["sha256"], 256 * 1024)
    return verified


def main():
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or len(sys.argv) != 2 or sys.argv[1] not in {"us-close", "0800-context", "inspect"}):
        raise ValueError("TIMED_CONTEXT_ADDON_INVOCATION_UNBOUND")
    environment = os.environ
    addon_entry = Path(__file__).absolute()
    if addon_entry.name != "plan_public_lazy_addon.py":
        raise ValueError("TIMED_CONTEXT_ADDON_ENTRY_UNBOUND")
    sealed_member(addon_entry, environment["V4_TIMED_CONTEXT_ADDON_ENTRY_SHA256"], 64 * 1024)
    addon = addon_entry.parent
    pins = json.loads(sealed_member(addon / "timed_context_addon_manifest.json",
                                   environment["V4_TIMED_CONTEXT_ADDON_MANIFEST_SHA256"], 16 * 1024))
    base_root = Path(environment["V4_TIMED_CONTEXT_BASE_ROOT"])
    release_sha = environment["V4_RELEASE_MANIFEST_SHA256"]
    if (pins.get("schema") != "v4.timed_context_lazy_facade_addon.v1"
            or pins.get("original_release_sha256") != release_sha
            or pins.get("original_commit") != environment["V4_CANDIDATE_COMMIT_SHA"]):
        raise ValueError("TIMED_CONTEXT_ADDON_RELEASE_UNBOUND")
    release = json.loads(sealed_member(base_root / "release_manifest.json", release_sha, 8 * 1024 * 1024))
    files = release["files"]
    if files[_ORIGINAL_ENTRY] != pins["original_entry_sha256"]:
        raise ValueError("TIMED_CONTEXT_ADDON_PREIMAGE_UNBOUND")
    replacements = approved_modules(base_root, addon, files, pins["modules"])
    entry = base_root / _ORIGINAL_ENTRY
    entry_bytes = sealed_member(entry, files[_ORIGINAL_ENTRY], 64 * 1024)
    register_modules(replacements)
    # Keep the original root, release verification, time windows and kernel audit policy.
    spec = spec_from_file_location("_v50_original_timed_context", entry)
    original = module_from_spec(spec)
    exec(compile(entry_bytes, str(entry), "exec", dont_inherit=True), original.__dict__)
    original.main()


if __name__ == "__main__":
    main()
