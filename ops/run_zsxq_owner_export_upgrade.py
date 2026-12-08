"""Bind the reviewed exporter update to the existing dedicated launchd job."""

from hashlib import sha256
from importlib.util import spec_from_file_location
import json
import os
from pathlib import Path
import sys


BASE_RELEASE = (Path.home() / "Library/Application Support/com.lexi.v4.local/candidates"
                / "v4-core-act032p-09cf224049bf-live-20261203")
BASE_ROOT = BASE_RELEASE / "runtime_source"
BASE_SUPERVISOR = BASE_RELEASE / "ops_helpers/run_zsxq_owner_export_calendar.py"
BASE_SUPERVISOR_SHA256 = "7ba89bdcb1ba745152ec949adff6d7d52de647bfe98dd199e53f6046148999c5"
BASE_RELEASE_COMMIT = "72908f033257b86114c6119a6b6d4946d6eb7d2c"
BASE_RELEASE_SHA256 = "5ac3828fed372ff3b6203f42614e2fbadd8f3ce1e0e34aca205f6caa069c6aab"
BASE_EXPORTER_SHA256 = "5329678eb41ae67982581c8629f69101806a534584c6115acfdffa3e8e32c993"
EXPORTER = "v4_core.runner.zsxq_owner_export"
MARKER = "v4_core/runner/zsxq_owner_export.py"
DELTA_COMMIT = "45005e00301a370281ba7c3b95d4aa2a45816109"
DELTA_SHA256 = "84043c84b9407188e087411cdca42ffa565e3c2aab8cdec53718135296440461"


def bound_bytes(path: Path, expected: str) -> bytes:
    if path.resolve() != path or not path.is_file():
        raise ValueError("ZSXQ_EXPORT_UPGRADE_PATH_UNBOUND")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("ZSXQ_EXPORT_UPGRADE_SHA_MISMATCH")
    return raw


class OwnerDeltaFinder:
    def __init__(self, base_finder, source: Path):
        bound_bytes(source, DELTA_SHA256)
        self.base_finder = base_finder
        self.source = source

    def find_spec(self, fullname, path=None, target=None):
        if fullname != EXPORTER:
            return None
        original = self.base_finder.find_spec(fullname, path, target)
        if (original is None or original.origin != str(BASE_ROOT / MARKER)
                or getattr(original.loader, "digest", None) != BASE_EXPORTER_SHA256):
            raise ImportError("ZSXQ_EXPORT_UPGRADE_BASE_MODULE_UNBOUND")
        bound_bytes(self.source, DELTA_SHA256)
        loader = type(original.loader)(fullname, str(self.source), DELTA_SHA256)
        return spec_from_file_location(fullname, self.source, loader=loader)


def supervisor(source: Path) -> dict:
    program = bound_bytes(BASE_SUPERVISOR, BASE_SUPERVISOR_SHA256)
    namespace = {"__name__": "_zsxq_original_supervisor", "__file__": str(BASE_SUPERVISOR)}
    exec(compile(program, str(BASE_SUPERVISOR), "exec", dont_inherit=True), namespace)
    pinned_exporter = namespace["pinned_exporter"]

    def pin_both_releases():
        if (os.environ.get("V4_CANDIDATE_COMMIT_SHA") != BASE_RELEASE_COMMIT
                or os.environ.get("V4_RELEASE_MANIFEST_SHA256") != BASE_RELEASE_SHA256):
            raise ValueError("ZSXQ_EXPORT_UPGRADE_BASE_RELEASE_UNBOUND")
        prior_finders = sys.meta_path[:]
        commit, seal, calendar_path, calendar_sha = pinned_exporter()
        if (commit != BASE_RELEASE_COMMIT or seal != BASE_RELEASE_SHA256
                or sys.meta_path[1:] != prior_finders or EXPORTER in sys.modules):
            raise ValueError("ZSXQ_EXPORT_UPGRADE_BASE_RELEASE_UNBOUND")
        sys.meta_path.insert(0, OwnerDeltaFinder(sys.meta_path[0], source))
        return commit, seal, calendar_path, calendar_sha

    namespace["pinned_exporter"] = pin_both_releases
    return namespace


def main():
    script = Path(__file__).absolute()
    if script.resolve() != script:
        raise ValueError("ZSXQ_EXPORT_UPGRADE_PATH_UNBOUND")
    base = supervisor(script.with_name("zsxq_owner_export.py"))
    try:
        result = base["run"]()
    except Exception as error:
        result = {"status": "CANNOT_CONFIRM", "reason": type(error).__name__}
    if "io_python_audit" in result:
        result.update(owner_export_commit_sha=DELTA_COMMIT, owner_export_source_sha256=DELTA_SHA256)
    print(json.dumps({**result, **base["SAFE"]}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
