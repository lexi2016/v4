"""Tests for V4-037 Track 4: Storage retention retired relocation guard & F10 source identity decoupling."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

WT_ROOT = Path(__file__).resolve().parents[1]
if str(WT_ROOT) not in sys.path:
    sys.path.insert(0, str(WT_ROOT))

from ops import research_panel_f10 as f10
from ops import research_storage_retention as ret


def test_f10_source_identity_matches_relocated_proof_triplet_and_rejects_tamper():
    base = {
        "input_sha256": "a" * 64,
        "selector_artifact_sha256": "b" * 64,
        "reader_provenance": {
            "mode": "logical",
            "transport_equivalence": {
                "before_source_snapshot": {"path": "/orig/run/before.json", "sha256": "c" * 64},
                "equivalence_proof": {"path": "/orig/run/equiv.json", "sha256": "d" * 64},
                "oracle": {"path": "/orig/run/oracle.json", "sha256": "e" * 64},
            },
        },
    }
    relocated = json.loads(json.dumps(base))
    for k in ("before_source_snapshot", "equivalence_proof", "oracle"):
        name = Path(relocated["reader_provenance"]["transport_equivalence"][k]["path"]).name
        relocated["reader_provenance"]["transport_equivalence"][k]["path"] = f"/relocated/archive/{name}"
    assert f10._source_identity_matches(base, relocated) is True

    bad_sha = json.loads(json.dumps(relocated))
    bad_sha["reader_provenance"]["transport_equivalence"]["oracle"]["sha256"] = "0" * 64
    assert f10._source_identity_matches(base, bad_sha) is False

    bad_name = json.loads(json.dumps(relocated))
    bad_name["reader_provenance"]["transport_equivalence"]["oracle"]["path"] = "/relocated/archive/other.json"
    assert f10._source_identity_matches(base, bad_name) is False


def test_storage_retention_ignores_retired_relocation_missing_manifest_and_blocks_existing(tmp_path):
    fake_desktop = tmp_path / "Desktop"
    quar = fake_desktop / "待删除文件夹" / "f10_quar"
    quar.mkdir(parents=True)
    data = tmp_path / "data"
    runs = tmp_path / "runs"
    data.mkdir()
    runs.mkdir()

    pin_inv = tmp_path / "pins.json"
    pin_inv.write_bytes(b'{"pins":[]}')
    pin_sha = hashlib.sha256(pin_inv.read_bytes()).hexdigest()

    pointers = {}
    formal_roots = {}
    for role in ret.ROLES:
        p = tmp_path / f"ptr_{role}.txt"
        p.write_text("dummy\n", encoding="utf-8")
        pointers[role] = str(p)
        fr = data / role
        fr.mkdir(parents=True, exist_ok=True)
        formal_roots[role] = str(fr)

    first_role = sorted(ret.ROLES)[0]
    retired_orig = Path(formal_roots[first_role]) / "retired_panel"
    retired_arch = data / "_待删除_面板归档_20261101" / "retired_panel"
    retired_man = retired_arch / "MANIFEST.json"

    policy = {
        "schema": ret.SCHEMA,
        "keep_completed": 2,
        "data_root": str(data),
        "run_root": str(runs),
        "quarantine_root": str(quar),
        "pointers": pointers,
        "formal_roots": formal_roots,
        "max_managed_bytes": 10**9,
        "max_quarantine_bytes": 10**9,
        "reserve_bytes": 10**7,
        "minimum_build_bytes": 10**6,
        "managed_pin_inventory": {"path": str(pin_inv), "sha256": pin_sha},
        "formal_relocations": [
            {
                "original_path": str(retired_orig),
                "archived_path": str(retired_arch),
                "manifest": {"path": str(retired_man), "sha256": "0" * 64},
            }
        ],
    }
    pol_path = tmp_path / "policy.json"
    pol_path.write_text(json.dumps(policy), encoding="utf-8")

    # Retired relocation where neither original nor archived dir exists must pass
    loaded = ret.load_policy(pol_path, data_root=data, run_root=runs)
    assert len(loaded["formal_relocations"]) == 1

    # Existing archived dir WITHOUT MANIFEST.json must still fail closed
    retired_arch.mkdir(parents=True)
    try:
        ret.load_policy(pol_path, data_root=data, run_root=runs)
        raise AssertionError("Expected RetentionError MISSING_PATH when archived_path exists without MANIFEST.json")
    except ret.RetentionError as exc:
        assert "MISSING_PATH" in str(exc)
