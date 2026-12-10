"""A hard crash through the stock pointer writer and exact paired recovery."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


OVERLAYS = Path(__file__).resolve().parents[3] / "ops/release_overlays/v4_056"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, OVERLAYS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def replay(root, action, app, candidate, baseline_source):
    sys.path.insert(0, str(app))
    load("ops.a_qfq_recovery", "a_recovery.py")
    tx = load("ops.a_qfq_recovery_publish", "a_recovery_publish.py")
    from ops import research_panel_qfq as qfq, research_storage_pair as pair, selector_pointer_contract as contracts

    old = json.loads(baseline_source.read_bytes())
    current_candidate = json.loads(candidate.read_bytes())
    roles = ("selector", "backtest")
    old_paths = {role: Path(old["roles"][role]["target_path"]) for role in roles}
    sources = {role: Path(current_candidate["candidates"][role]) for role in roles}
    pointers = pair.pointers(root)
    cache = root / "runtime/cache/data_layer_daily_formula_increment_update_v1"
    pair_root = root / "managed"
    owner = SimpleNamespace(qfq=qfq, pair=pair, pointers=pointers, target=current_candidate["target_date"],
        journal_path=cache / "qfq_publication.json", snapshot_path=cache / "qfq_adjustment_input.json")
    controls = {**pointers, "contract": contracts.canonical_contract_path(pointers["selector"]),
                "journal": owner.journal_path, "baseline": cache / "qfq_expected_current.json",
                "readiness": cache / "qfq_readiness.json", "managed": pair_root / "current.json"}
    call = root / "fixture-prepared.json"
    os.environ.update(V4_STORAGE_PAIR_ROOT=str(pair_root), V4_STORAGE_PAIR_DATA_ROOT=str(root))
    # Read-only, tight scope. The original candidate and baseline Parquet
    # artefacts remain at their immutable paths and are consumed by stock code.
    if action == "init":
        qfq._json(controls["journal"], {"status": "COMMITTED"})
        for role in roles:
            qfq._write(pointers[role], (str(old_paths[role]) + "\n").encode())
        qfq._json(controls["baseline"], qfq.baseline_binding(pointers))
        qfq._json(controls["readiness"], {"fixture": "PREVIOUS"})
        qfq._json(controls["contract"], {"fixture": "PREVIOUS"})
        pair.publish_configured(old_paths)
        before = {key: path.read_bytes() for key, path in controls.items()}
        owner_pair = json.loads(before["managed"])
        new_pair = pair.describe(sources)
        new_pair_path = pair_root / "generations" / (new_pair["id"] + ".json")
        body = {"schema": pair.SCHEMA, "current": {
            "path": str(new_pair_path), "sha256": hashlib.sha256(tx._bytes(new_pair)).hexdigest(),
            "id": new_pair["id"]}, "rollback": owner_pair["current"]}
        contract = qfq._default_selector_contract(sources["selector"], source_manifest_path=candidate)
        contract.update(signal="RECOVERY_RESEARCH_ONLY", pit_safe=False, temporal_cutoff_safe=False,
                        published_at=None, cutoff=None, cutoff_at=None)
        journal = tx._journal(before, sources, controls)
        after = {role: journal["after"][role].encode() for role in roles}
        after.update(contract=tx._bytes(contract), journal=tx._bytes({**journal, "status": "COMMITTED"}),
                     baseline=b'{"generation":"target"}\n', readiness=b'{"generation":"target"}\n', managed=tx._bytes(body))
        prepared = {"before": {key: tx._encoded(raw) for key, raw in before.items()},
                    "after": {key: tx._encoded(raw) for key, raw in after.items()}, "selector_contract": contract}
        call.write_bytes(tx._bytes(prepared))
        return

    transaction = json.loads(call.read_bytes())
    qfq.pointer_ready = lambda *args: True  # Truthful readiness data separate from this pointer-writer fixture.
    if action == "crash":
        original = qfq._write
        def kill_after_sidecar(path, raw):
            original(path, raw)
            if Path(path) == controls["contract"]:
                os._exit(77)
        qfq._write = kill_after_sidecar
    with qfq.publication_lock(root):
        tx._advance(owner, sources, controls, transaction)
    # Real managed pair produces one atomic current selection and old rollback.
    assert json.loads(controls["managed"].read_bytes())["rollback"]["id"] == json.loads(
        base64.b64decode(transaction["before"]["managed"]))["current"]["id"]
    sidecar = json.loads(controls["contract"].read_bytes())
    assert sidecar["pit_safe"] is sidecar["temporal_cutoff_safe"] is False
    assert sidecar["published_at"] is None
    historical = contracts.validate_selector_pointer_contract(pointers["selector"])
    assert not historical["ready"]


def current_candidate_sha(path):
    # The parent also snapshots the expected historical bytes over the entire subprocess series.
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_process_death_after_real_sidecar_write_recovers_pair(tmp_path):
    names = ("V4_V056_RECOVERY_BASE_APP", "V4_V056_HISTORICAL_CANDIDATE", "V4_V056_HISTORICAL_BASELINE")
    values = [os.environ.get(name) for name in names]
    if not all(values):
        pytest.skip("requires admitted Main app and original dated read-only artefacts")
    candidate = Path(values[1])
    original_sha = current_candidate_sha(candidate)
    argv = [sys.executable, "-B", str(Path(__file__).resolve()), str(tmp_path)]
    def child(mode):
        return subprocess.run([*argv, mode, *values], capture_output=True, text=True, timeout=60)
    init = child("init")
    assert init.returncode == 0, init.stderr
    crashed = child("crash")
    assert crashed.returncode == 77, crashed.stderr
    prepared = json.loads((tmp_path / "fixture-prepared.json").read_bytes())
    managed = tmp_path / "managed/current.json"
    assert managed.read_bytes() == base64.b64decode(prepared["before"]["managed"])
    resumed = child("resume")
    assert resumed.returncode == 0, resumed.stderr
    again = child("resume")
    assert again.returncode == 0, again.stderr
    assert current_candidate_sha(candidate) == original_sha


if __name__ == "__main__":
    replay(Path(sys.argv[1]), sys.argv[2], *map(Path, sys.argv[3:]))
