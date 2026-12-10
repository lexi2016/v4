from pathlib import Path
from types import SimpleNamespace

import pytest

from ops.release_overlays.v4_051 import r21_formal_hourly_delivery as delivery


def test_configured_delivery_checks_original_run_before_any_write(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    request = SimpleNamespace(business_date="20261210", slot="1000")
    monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_HOME", str(home))
    monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_SLOTS", "1000,1100")
    monkeypatch.setattr(delivery, "_original", lambda *_args, **_kwargs: (
        {"completion_witness": {"run_id": "old"}}, "a"*64, Path("source")))
    monkeypatch.setattr(delivery, "_now", lambda: "unused-fixture-time")
    with pytest.raises(ValueError, match="ORIGINAL_DISPATCH_RUN_MISMATCH"):
        delivery.deliver_for_completion(request, home / "ledger", home / "source", "actual")
    assert list((home / "data").iterdir()) == []


def test_unconfigured_other_slots_do_not_read_sources(tmp_path, monkeypatch):
    request = SimpleNamespace(business_date="20261210", slot="1030")
    monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_HOME", str(tmp_path))
    monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_SLOTS", "1000,1100")
    monkeypatch.setattr(delivery, "_original", lambda *_args, **_kwargs: pytest.fail("unexpected access"))
    assert delivery.deliver_for_completion(request, tmp_path, tmp_path, "run") is None
