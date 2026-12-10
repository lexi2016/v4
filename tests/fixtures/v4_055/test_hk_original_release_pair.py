"""17:20 owner refuses a one-sided change to its producer release identity."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest


@pytest.fixture
def owner(monkeypatch):
    base = os.environ.get("V4_NATIVE_BASE_APP")
    overlay = os.environ.get("V4_HK_ORIGINAL_OWNER_MODULE")
    if not base or not overlay:
        pytest.skip("requires the sealed native baseline and HK owner module")
    monkeypatch.syspath_prepend(base)
    module_path = Path(overlay)
    spec = importlib.util.spec_from_file_location("v4_055_hk_owner_fixture", module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def release(tmp_path, monkeypatch):
    old_id = "v4-main-fixture-1"
    manifest = (tmp_path / "Library/Application Support/com.lexi.v4.local/candidates"
                / old_id / "startup-manifest.json")
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"release_id": old_id, "RESEARCH_ONLY": True,
        "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
        "production_switch": "NO_GO"}))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("V4_HK_MAIN_RELEASE_ID", old_id)
    monkeypatch.setenv("V4_HK_MAIN_STARTUP_MANIFEST_SHA256", hashlib.sha256(manifest.read_bytes()).hexdigest())
    return manifest, old_id


def test_hk_original_release_requires_exact_pair_and_manifest(owner, tmp_path, monkeypatch):
    manifest, release_id = release(tmp_path, monkeypatch)
    assert owner.verified_dispatch_release({"release_id": release_id}, "2026-12-10")
    assert not owner.verified_dispatch_release({"release_id": "v4-main-fixture-2"}, "2026-12-10")
    assert not owner.verified_dispatch_release({"release_id": "v4-r2-20261201-workbench-perfect-pattern-scheduler-r1"}, "2026-12-10")
    manifest.write_text(manifest.read_text() + "\n")
    assert not owner.verified_dispatch_release({"release_id": release_id}, "2026-12-10")


def test_hk_original_release_rejects_partial_pin(owner, tmp_path, monkeypatch):
    _, release_id = release(tmp_path, monkeypatch)
    monkeypatch.delenv("V4_HK_MAIN_STARTUP_MANIFEST_SHA256")
    with pytest.raises(ValueError, match="HK_ORIGINAL_1720_MAIN_RELEASE_PAIR_UNBOUND"):
        owner.verified_dispatch_release({"release_id": release_id}, "2026-12-10")
