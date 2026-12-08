"""Apply an independently sealed stock-master verifier to the existing ZSXQ owner job."""

from hashlib import sha256
from importlib.util import spec_from_file_location
import json
import os
from pathlib import Path
import re
import sys


SCHEMA = "v4.zsxq_owner_export_overlay.v1"
SEAL_ENV = "V4_ZSXQ_OWNER_OVERLAY_SHA256"
MODULES = frozenset({"v4_core.runner.zsxq_owner_export", "v4_core.runner.a_daily_verified_backfill"})
BASE_SUPERVISOR = Path("ops_helpers/run_zsxq_owner_export_calendar.py")
BASE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,159}")
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
MAX_MANIFEST_BYTES = 16 * 1024
MAX_CODE_BYTES = 512 * 1024
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
        "orders_sent": False, "production_switch": "NO_GO"}


def _pin(value, pattern=SHA):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _bound_bytes(path: Path, expected: str, limit: int) -> bytes:
    if path.resolve() != path or not path.is_file():
        raise ValueError("ZSXQ_OWNER_OVERLAY_MEMBER_PATH_UNBOUND")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or not _pin(expected) or sha256(raw).hexdigest() != expected:
        raise ValueError("ZSXQ_OWNER_OVERLAY_SHA_MISMATCH")
    return raw


def _member(name: str) -> Path:
    return Path(*name.split(".")).with_suffix(".py")


class OwnerOverlayFinder:
    def __init__(self, base_finder, base_source, root, members):
        self.base_finder = base_finder
        self.base_source = base_source
        self.root = root
        self.members = members

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.members:
            return None
        original = self.base_finder.find_spec(fullname, path, target)
        member = _member(fullname)
        pins = self.members[fullname]
        if (original is None or original.origin != str(self.base_source / member)
                or getattr(original.loader, "digest", None) != pins["base_sha256"]):
            raise ImportError("ZSXQ_OWNER_OVERLAY_BASE_MODULE_UNBOUND")
        source = self.root / "members" / member
        _bound_bytes(source, pins["sha256"], MAX_CODE_BYTES)
        loader = type(original.loader)(fullname, source, pins["sha256"])
        return spec_from_file_location(fullname, source, loader=loader)


def supervisor(root: Path, seal: str) -> tuple[dict, dict]:
    """Bind both approved sources to the original calendar, owner scope and I/O guard."""
    packet = json.loads(_bound_bytes(root / "owner-overlay.json", seal, MAX_MANIFEST_BYTES))
    if (not isinstance(packet, dict)
            or set(packet) != {"schema", "base_release", "base_commit_sha", "base_release_sha256",
                               "base_supervisor_sha256", "overlay_commit_sha", "members"}
            or packet["schema"] != SCHEMA or not _pin(packet["overlay_commit_sha"], COMMIT)
            or not _pin(packet["base_commit_sha"], COMMIT) or not _pin(packet["base_release_sha256"])):
        raise ValueError("ZSXQ_OWNER_OVERLAY_MANIFEST_UNBOUND")
    base_name = packet["base_release"]
    if not _pin(base_name, BASE_NAME) or base_name == root.name:
        raise ValueError("ZSXQ_OWNER_OVERLAY_BASE_RELEASE_PATH_UNBOUND")
    base = root.parent / base_name
    base_source = base / "runtime_source"
    base_supervisor = base / BASE_SUPERVISOR
    members = packet["members"]
    if (not isinstance(members, dict) or set(members) != MODULES
            or any(not isinstance(pins, dict) or set(pins) != {"base_sha256", "sha256"}
                   or any(not _pin(value) for value in pins.values()) for pins in members.values())):
        raise ValueError("ZSXQ_OWNER_OVERLAY_MEMBERS_UNBOUND")
    for name, pins in members.items():
        _bound_bytes(base_source / _member(name), pins["base_sha256"], MAX_CODE_BYTES)
        _bound_bytes(root / "members" / _member(name), pins["sha256"], MAX_CODE_BYTES)
    program = _bound_bytes(base_supervisor, packet["base_supervisor_sha256"], MAX_CODE_BYTES)
    base_program = {"__name__": "_zsxq_owner_base", "__file__": str(base_supervisor)}
    exec(compile(program, str(base_supervisor), "exec", dont_inherit=True), base_program)
    if base_program.get("ROOT") != base_source or base_program.get("HOME") != base / "home":
        raise ValueError("ZSXQ_OWNER_OVERLAY_BASE_RELEASE_PATH_UNBOUND")
    pin_base = base_program["pinned_exporter"]

    def pin_both_releases():
        expected = (packet["base_commit_sha"], packet["base_release_sha256"])
        if (os.environ.get("V4_CANDIDATE_COMMIT_SHA"), os.environ.get("V4_RELEASE_MANIFEST_SHA256")) != expected:
            raise ValueError("ZSXQ_OWNER_OVERLAY_BASE_RELEASE_UNBOUND")
        prior = sys.meta_path[:]
        commit, base_seal, calendar_path, calendar_sha = pin_base()
        if (commit, base_seal) != expected or sys.meta_path[1:] != prior or MODULES.intersection(sys.modules):
            raise ValueError("ZSXQ_OWNER_OVERLAY_BASE_RELEASE_UNBOUND")
        sys.meta_path.insert(0, OwnerOverlayFinder(sys.meta_path[0], base_source, root, members))
        return commit, base_seal, calendar_path, calendar_sha

    base_program["pinned_exporter"] = pin_both_releases
    return base_program, packet


def exit_receipt(result: dict) -> tuple[dict, int]:
    status = result.get("status")
    if status in {"STAGED_EXISTING_OWNER_CAPTURE", "ARCHIVE_VERIFIED_NO_LIVE_PROMOTION"}:
        return {**result, "exit_disposition": "SUCCESS"}, 0
    if status == "NOT_RUN" and result.get("reason") in {
        "ZSXQ_EXPORT_CALENDAR_CLOSED", "ZSXQ_EXPORT_OUTSIDE_EXACT_CLOCK",
    }:
        return {**result, "exit_disposition": "NOOP"}, 0
    return {"reason": "ZSXQ_OWNER_OVERLAY_EXIT_UNRECOGNIZED", **result, "exit_disposition": "FAILURE"}, 1


def main() -> int:
    try:
        entry = Path(__file__).absolute()
        if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode) or entry.resolve() != entry:
            raise ValueError("ZSXQ_OWNER_OVERLAY_LAUNCH_UNBOUND")
        seal = os.environ.get(SEAL_ENV, "")
        base, packet = supervisor(entry.parent, seal)
        result = base["run"]()
        if "io_python_audit" in result:
            result.update(owner_overlay_commit_sha=packet["overlay_commit_sha"], owner_overlay_manifest_sha256=seal,
                          owner_export_source_sha256=packet["members"]["v4_core.runner.zsxq_owner_export"]["sha256"],
                          stock_master_verifier_sha256=packet["members"]["v4_core.runner.a_daily_verified_backfill"]["sha256"])
    except (AttributeError, ImportError, KeyError, OSError, TypeError, ValueError) as error:
        reason = str(error)
        if not reason.startswith("ZSXQ_OWNER_OVERLAY_"):
            reason = type(error).__name__
        result = {"status": "CANNOT_CONFIRM", "reason": reason}
    receipt, code = exit_receipt(result)
    print(json.dumps({**receipt, **SAFE}, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
