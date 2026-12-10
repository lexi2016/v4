"""Release inventory validation for the exact, sealed, same-day predecessor."""
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os

import pytest


def sealed(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()


def sha(raw):
    return sha256(raw).hexdigest()


@pytest.fixture
def candidate(tmp_path):
    spec = spec_from_file_location("stage_research_attestation_under_test", os.environ["V4_EXACT_STAGE_ATTESTATION"])
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "app"
    root.mkdir()
    member = root / "原件.txt"
    member.write_bytes(b"evidence")
    entries = [{"path": member.name, "kind": "file", "size": 8, "sha256": sha(b"evidence")}]
    manifest = {"schema_version": "v4.runtime_graph_repair_release.v1",
                "app_root": str(root), "release_id": "sealed-prior-release",
                "RESEARCH_ONLY": True, "production_allowed": False,
                "orders_sent": False, "buy_gate_updated": False,
                "application_inventory": {"entry_count": 1, "entries": entries,
                    "aggregate_sha256": sha(json.dumps(entries, ensure_ascii=True, sort_keys=True,
                                                       separators=(",", ":")).encode())}}
    location = tmp_path / "startup-manifest.json"
    raw = sealed(manifest)
    location.write_bytes(raw)
    return module, root, manifest, location, sha(raw)


def test_prior_config_can_select_explicit_legacy_encoding_for_sha_pinned_inventory(candidate):
    module, root, manifest, location, manifest_sha = candidate
    with pytest.raises(module.PublicationError, match="RESEARCH_RELEASE_INVENTORY_INVALID"):
        module._release_manifest(root, manifest["release_id"], manifest_sha, ("原件.txt",), str(location))
    read = module._release_manifest(root, manifest["release_id"], manifest_sha, ("原件.txt",), str(location),
                                    historical=True, inventory_encoding="JSON_ASCII_V1")
    assert read == manifest


def test_legacy_encoding_cannot_bypass_scope_sha_or_sealed_member(candidate):
    module, root, manifest, location, manifest_sha = candidate
    def read(*, historical=True, encoding="JSON_ASCII_V1", pin=manifest_sha):
        return module._release_manifest(root, manifest["release_id"], pin, ("原件.txt",), str(location),
                                        historical=historical, inventory_encoding=encoding)
    with pytest.raises(module.PublicationError, match="RESEARCH_RELEASE_INVENTORY_ENCODING_INVALID"):
        read(historical=False)
    with pytest.raises(module.PublicationError, match="RESEARCH_RELEASE_INVENTORY_ENCODING_INVALID"):
        read(encoding="auto")
    with pytest.raises(module.PublicationError, match="RESEARCH_RELEASE_MANIFEST_SHA_MISMATCH"):
        read(pin="0" * 64)
    (root / "原件.txt").write_bytes(b"tampered")
    with pytest.raises(module.PublicationError, match="RESEARCH_RELEASE_CODE_OR_CONFIG_DRIFT"):
        read()


@pytest.mark.parametrize(("protocol", "physical_slot"), [
    (None, "0830"), ("FETCH_0830_AGGREGATE_0833_V1", "0833"),
])
def test_explicit_pinned_binding_selects_physical_receipt_but_keeps_logical_slot(
        candidate, tmp_path, monkeypatch, protocol, physical_slot):
    from datetime import datetime

    module, root, _, location, manifest_sha = candidate
    requested = []
    class ReceiptReached(Exception):
        pass
    def fail_at_dispatch(_root, date, slot):
        requested.append((date, slot))
        raise ReceiptReached

    monkeypatch.setattr(module, "_dispatch_receipts", fail_at_dispatch)
    with pytest.raises(ReceiptReached):
        module._scheduler_completion_witness({"trade_date": "20261210", "slot": "0830", "mode": "LIVE"},
            data_root=tmp_path, owner_root=root, ledger_root=tmp_path,
            as_of=datetime.fromisoformat("2026-12-10T09:35:00+08:00"),
            owner_manifest_path=str(location), owner_manifest_sha256=manifest_sha, preopen_0830_protocol=protocol)
    assert requested == [("20261210", physical_slot)]


def test_expired_prior_release_is_not_reopened(candidate, tmp_path, monkeypatch):
    from datetime import datetime

    module, root, _, location, manifest_sha = candidate
    cfg = {"research_owner_binding": {"app_root": str(root), "release_id": "current",
                "manifest_sha256": manifest_sha, "manifest_path": str(location)},
           "research_transition_owner_binding": {
               "app_root": str(tmp_path / "removed-after-one-day" / "app"),
               "release_id": "prior", "manifest_sha256": "a" * 64, "trade_date": "20261210"}}
    # The later path has unsealed content. Only the already verified config may be used.
    (root / "stage_center_tick_config.json").write_bytes(sealed({"research_historical_owner_bindings": [{}]}))
    monkeypatch.setattr(module, "_trusted_research_owner", lambda *_: (root, tmp_path, (), cfg))
    class AfterExposure(Exception):
        pass
    def validate_owner(*_args, **_kwargs):
        raise AfterExposure("expired prior files touched")
    monkeypatch.setattr(module, "_release_manifest", validate_owner)
    with pytest.raises(OSError, match="research|No such file"):
        module.read_stage_hourly_attestation(stage_app=root, data_root=tmp_path, date="20261211",
            slot="0830", mode="LIVE", as_of=datetime.fromisoformat("2026-12-11T09:35:00+08:00"))
