from hashlib import sha256
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from launch import run_zsxq_owner_export_overlay as overlay


BASE_COMMIT = "a" * 40
OVERLAY_COMMIT = "b" * 40
BASE_SEAL = "c" * 64


def write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def owner_release(tmp_path, monkeypatch):
    root = tmp_path / "overlay"
    base = tmp_path / "base-release"
    source_root = base / "runtime_source"
    original_supervisor = base / "ops_helpers/run_zsxq_owner_export_calendar.py"
    supervisor_sha = write(original_supervisor, f"""
from pathlib import Path
import sys

ROOT = Path({str(source_root)!r})
HOME = Path({str(base / "home")!r})
SAFE = {{"RESEARCH_ONLY": True, "orders_sent": False}}

def pinned_exporter():
    sys.meta_path.insert(0, fake_finder)
    return {BASE_COMMIT!r}, {BASE_SEAL!r}, ROOT / "pins/calendar.json", "d" * 64

def run():
    pinned_exporter()
    return {{"status": "STAGED_EXISTING_OWNER_CAPTURE", "io_python_audit": {{}}}}
""".encode())
    pins = {}
    for module in overlay.MODULES:
        name = module.replace(".", "/") + ".py"
        old = write(source_root / name, b"MARKER = 'base'\n")
        new = write(root / "members" / name, b"MARKER = 'independently reviewed'\n")
        pins[module] = {"base_sha256": old, "sha256": new}
        monkeypatch.delitem(sys.modules, module, raising=False)
    manifest = {"schema": overlay.SCHEMA, "base_release": base.name, "base_commit_sha": BASE_COMMIT,
                "base_release_sha256": BASE_SEAL, "base_supervisor_sha256": supervisor_sha,
                "overlay_commit_sha": OVERLAY_COMMIT, "members": pins}
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", BASE_COMMIT)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", BASE_SEAL)
    monkeypatch.setattr(sys, "meta_path", sys.meta_path[:])
    return root, source_root, manifest


def seal(root, manifest):
    return write(root / "owner-overlay.json", json.dumps(manifest).encode())


class PinnedLoader(importlib.machinery.SourceFileLoader):
    def __init__(self, name, member, digest):
        super().__init__(name, str(member))
        self.digest = digest

    def get_code(self, fullname):
        raw = Path(self.path).read_bytes()
        if sha256(raw).hexdigest() != self.digest:
            raise ValueError("test pinned loader detected changed module")
        return compile(raw, self.path, "exec")


class BaseFinder:
    def __init__(self, source, members):
        self.source = source
        self.members = members

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.members:
            return None
        member = self.source / (fullname.replace(".", "/") + ".py")
        loader = PinnedLoader(fullname, member, self.members[fullname]["base_sha256"])
        return importlib.util.spec_from_file_location(fullname, member, loader=loader)


def test_exact_two_members_use_prior_sealed_loader_and_supervisor(owner_release):
    root, source, manifest = owner_release
    namespace, packet = overlay.supervisor(root, seal(root, manifest))
    namespace["fake_finder"] = BaseFinder(source, manifest["members"])
    assert namespace["run"]()["status"] == "STAGED_EXISTING_OWNER_CAPTURE"
    assert packet == manifest
    assert len(sys.meta_path) >= 2
    for module in overlay.MODULES:
        spec = sys.meta_path[0].find_spec(module)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        assert loaded.MARKER == "independently reviewed"
        assert Path(spec.origin).is_relative_to(root / "members")
    assert sys.meta_path[0].find_spec("v4_core.runner.workflow_owner") is None


def test_unbound_manifest_member_and_base_scope_are_rejected(owner_release):
    root, _, manifest = owner_release
    pin = seal(root, manifest)
    with pytest.raises(ValueError, match="SHA_MISMATCH"):
        overlay.supervisor(root, "d" * 64)
    bad = {**manifest, "base_release": "../base-release"}
    with pytest.raises(ValueError, match="BASE_RELEASE_PATH_UNBOUND"):
        overlay.supervisor(root, seal(root, bad))
    bad = {**manifest, "members": {**manifest["members"], "v4_core.runner.workflow_owner": {}}}
    with pytest.raises(ValueError, match="MEMBERS_UNBOUND"):
        overlay.supervisor(root, seal(root, bad))
    seal(root, manifest)
    module = next(iter(overlay.MODULES))
    (root / "members" / (module.replace(".", "/") + ".py")).write_text("tampered")
    with pytest.raises(ValueError, match="SHA_MISMATCH"):
        overlay.supervisor(root, pin)


def test_wrong_loaded_base_identity_cannot_override(owner_release):
    root, source, manifest = owner_release
    namespace, _ = overlay.supervisor(root, seal(root, manifest))
    wrong = {name: {**pins, "base_sha256": "f" * 64} for name, pins in manifest["members"].items()}
    namespace["fake_finder"] = BaseFinder(source, wrong)
    namespace["run"]()
    for module in overlay.MODULES:
        with pytest.raises(ImportError, match="BASE_MODULE_UNBOUND"):
            sys.meta_path[0].find_spec(module)


@pytest.mark.parametrize(("receipt", "disposition", "code"), [
    ({"status": "STAGED_EXISTING_OWNER_CAPTURE"}, "SUCCESS", 0),
    ({"status": "ARCHIVE_VERIFIED_NO_LIVE_PROMOTION"}, "SUCCESS", 0),
    ({"status": "NOT_RUN", "reason": "ZSXQ_EXPORT_CALENDAR_CLOSED"}, "NOOP", 0),
    ({"status": "NOT_RUN", "reason": "ZSXQ_EXPORT_OUTSIDE_EXACT_CLOCK"}, "NOOP", 0),
    ({"status": "NOT_RUN", "reason": "ZSXQ_OWNER_EXPORT_SUPERVISOR_UNBOUND"}, "FAILURE", 1),
    ({"status": "CANNOT_CONFIRM", "reason": "ZSXQ_NATIVE_SLOT_ALREADY_BOUND"}, "FAILURE", 1),
    ({"status": "UNRECOGNIZED"}, "FAILURE", 1),
])
def test_exit_receipt_distinguishes_normal_skips_from_unbound_exits(receipt, disposition, code):
    result, exit_code = overlay.exit_receipt(receipt)
    assert exit_code == code
    assert result["exit_disposition"] == disposition
    assert result["status"] == receipt["status"]
    if "reason" in receipt:
        assert result["reason"] == receipt["reason"]
