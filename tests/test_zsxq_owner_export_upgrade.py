from hashlib import sha256
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_loader

import pytest

from ops import run_zsxq_owner_export_upgrade as upgrade


@pytest.mark.parametrize("mismatch", ["V4_CANDIDATE_COMMIT_SHA", "V4_RELEASE_MANIFEST_SHA256"])
def test_wrong_environment_pin_stops_before_original_release_loader(tmp_path, monkeypatch, mismatch):
    base = tmp_path / "supervisor.py"
    raw = b"def pinned_exporter():\n    raise AssertionError('original loader was called')\n"
    base.write_bytes(raw)
    monkeypatch.setattr(upgrade, "BASE_SUPERVISOR", base)
    monkeypatch.setattr(upgrade, "BASE_SUPERVISOR_SHA256", sha256(raw).hexdigest())
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", upgrade.BASE_RELEASE_COMMIT)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", upgrade.BASE_RELEASE_SHA256)
    monkeypatch.setenv(mismatch, "invalid")

    wrapper = upgrade.supervisor(tmp_path / "unused.py")
    with pytest.raises(ValueError, match="ZSXQ_EXPORT_UPGRADE_BASE_RELEASE_UNBOUND"):
        wrapper["pinned_exporter"]()


def test_upgrade_binds_only_exporter_and_rechecks_delta_on_import(tmp_path, monkeypatch):
    base = tmp_path / upgrade.MARKER
    delta = tmp_path / "delta.py"
    raw = b"UPGRADED = True\n"
    delta.write_bytes(raw)
    monkeypatch.setattr(upgrade, "BASE_ROOT", tmp_path)
    monkeypatch.setattr(upgrade, "DELTA_SHA256", sha256(raw).hexdigest())

    class BaseLoader(SourceFileLoader):
        def __init__(self, name, path, digest):
            super().__init__(name, path)
            self.digest = digest

        def get_code(self, fullname):
            path = delta if self.path == str(delta) else base
            return compile(upgrade.bound_bytes(path, self.digest), self.path, "exec")

    class BaseFinder:
        def find_spec(self, fullname, path, target):
            assert fullname == upgrade.EXPORTER
            return spec_from_loader(fullname, BaseLoader(fullname, str(base), upgrade.BASE_EXPORTER_SHA256))

    finder = upgrade.OwnerDeltaFinder(BaseFinder(), delta)
    assert finder.find_spec("v4_core.publications") is None
    spec = finder.find_spec(upgrade.EXPORTER)
    assert spec.origin == str(delta)
    module = {}
    exec(spec.loader.get_code(upgrade.EXPORTER), module)
    assert module["UPGRADED"] is True
    delta.write_bytes(b"UPGRADED = False\n")
    with pytest.raises(ValueError, match="ZSXQ_EXPORT_UPGRADE_SHA_MISMATCH"):
        spec.loader.get_code(upgrade.EXPORTER)


def test_upgrade_rejects_wrong_base_origin_or_linked_delta(tmp_path, monkeypatch):
    raw = b"UPGRADED = True\n"
    delta = tmp_path / "delta.py"
    delta.write_bytes(raw)
    alias = tmp_path / "alias.py"
    alias.symlink_to(delta)
    monkeypatch.setattr(upgrade, "BASE_ROOT", tmp_path)
    monkeypatch.setattr(upgrade, "DELTA_SHA256", sha256(raw).hexdigest())

    class WrongBaseFinder:
        def find_spec(self, fullname, path, target):
            return spec_from_loader(fullname, SourceFileLoader(fullname, str(delta)))

    with pytest.raises(ValueError, match="ZSXQ_EXPORT_UPGRADE_PATH_UNBOUND"):
        upgrade.OwnerDeltaFinder(WrongBaseFinder(), alias)
    finder = upgrade.OwnerDeltaFinder(WrongBaseFinder(), delta)
    with pytest.raises(ImportError, match="ZSXQ_EXPORT_UPGRADE_BASE_MODULE_UNBOUND"):
        finder.find_spec(upgrade.EXPORTER)
