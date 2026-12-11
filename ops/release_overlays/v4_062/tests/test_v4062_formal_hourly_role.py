from hashlib import sha256
import json

import pytest

from v4_core.runner import formal_hourly_archive as hourly


def _digest(raw):
    return sha256(raw).hexdigest()


def _wire(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _save(root, relative, raw):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return _digest(raw)


@pytest.fixture
def sealed_owner(tmp_path):
    source, ledger = tmp_path / "owner-data", tmp_path / "owner-ledger"
    release = "v4-test-main-owner"
    day, iso_day, slot = "20261211", "2026-12-11", "2000"
    stage = {"role": "main_formal_hourly_to_native", "version": 1, "role_sha256": "a" * 64,
             "release_id": release, "data_root": str(source), "ledger_root": str(ledger),
             "materializer_sha256": "b" * 64, "publication_writer_sha256": "c" * 64}
    source_manifest = {"trade_date": day, "hourly_slot": slot, "capture_origin": hourly.ORIGIN,
                       "publication_clock_contract": hourly.CLOCK, "pit_cutoff": iso_day + "T20:00:59+08:00",
                       "original_time_capture": True, "natural_execution_verified": False}
    incoming = f"research/incoming/{day}/{slot}.json"
    source_input_sha = _save(source, incoming, _wire({"source_manifest": source_manifest}))
    original_envelope = {"owner_code": {"publication_writer_sha256": stage["publication_writer_sha256"]},
                         "source_manifest_sha256": _digest(_wire(source_manifest))}
    source_input_proof_sha = _save(source, incoming + ".publication.json", _wire(original_envelope))
    artifact = f"research/hourly/live/{day}/{slot}.json"
    receipt = f"receipts/research/hourly/live/{day}/{slot}.json"
    publication = {"artifact_ref": artifact, "receipt_ref": receipt,
                   "artifact_sha256": _save(source, artifact, b'{"rows":[]}\n'),
                   "receipt_sha256": _save(source, receipt, b'{"receipt":"sealed"}\n'),
                   "source_input_sha256": source_input_sha, "input_publication_sha256": source_input_proof_sha,
                   "materializer_sha256": stage["materializer_sha256"]}
    published_relative = f"research/hourly/publication/live/{day}/{slot}.json"
    _save(source, published_relative, _wire(publication))
    run = "3" * 32
    receipt_ref = f"receipts/live/{day}/{slot}/{run}.dispatch-receipt.json"
    dispatch = {
        "schema_version": "v3_5.dispatch.v1", "release_id": release, "mode": "LIVE", "run_id": run,
        "slot": slot, "receipt_path": receipt_ref, "finished_at": iso_day + "T20:00:17+08:00",
        "business_date": day, "scheduled_date": day, "target_date": day, **hourly.SAFE,
        **{key + "_workload_ids": ["hourly_research"] for key in ("selected", "invoked", "started", "succeeded")},
        "workload_results": [{"workload_id": "hourly_research", "status": "SUCCEEDED", "exit_code": 0, **hourly.SAFE,
                             "_authoritative_payload": {"schema_version": "v3_5.hourly_research_run.v1",
                                                        "status": "SUCCEEDED", "capture_origin": hourly.ORIGIN,
                                                        **hourly.SAFE, "hourly_publication": publication,
                                                        "payload_path": artifact, "external_source_sha256": source_input_sha}}],
    }
    dispatch["ledger_sha256"] = _digest(_wire(dispatch)[:-1])
    completion = {"run_id": run, "release_id": release, "receipt_ref": receipt_ref,
                  "finished_at": dispatch["finished_at"], "ledger_sha256": dispatch["ledger_sha256"],
                  "receipt_sha256": _save(ledger, receipt_ref, _wire(dispatch)[:-1])}
    claim = {"trade_date": iso_day, "source_cutoff_at": source_manifest["pit_cutoff"],
             "source_self_reports_natural_verified": source_manifest["natural_execution_verified"],
             "source_original_time_capture": source_manifest["original_time_capture"],
             "source_origin": hourly.ORIGIN, "publication_clock_contract": hourly.CLOCK}
    return stage, claim, {**publication, "completion_witness": completion}, source / published_relative


def test_current_role_and_real_leaf_proofs_never_need_a_main_manifest(sealed_owner, monkeypatch):
    stage, claim, proof, _ = sealed_owner
    scope = {"slots": ["2000"], "owner_manifest_sha256": "d" * 64,
             "effective_at": "2026-12-10T17:00:00+08:00", "historical_handoff_sha256": {},
             "current_owner_effective_at": "2026-12-11T17:00:00+08:00", "current_owner_contract": stage}
    for historical_release_hash in ("d" * 64, "e" * 64):
        monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE",
                           json.dumps({**scope, "owner_manifest_sha256": historical_release_hash}))
        assert hourly.enabled_owner_pin("2026-12-11", "2000") == stage["role_sha256"]
        assert hourly.enabled_owner_pin("2026-12-10", "2000") == historical_release_hash
        hourly._verify_original_publication(stage, claim, proof, "20261211", "2000")


@pytest.mark.parametrize("field,new", [("source_self_reports_natural_verified", True),
                                     ("source_cutoff_at", "2026-12-11T20:00:58+08:00")])
def test_resealed_capsule_cannot_change_bound_original_source_semantics(sealed_owner, field, new):
    stage, claim, proof, _ = sealed_owner
    with pytest.raises(ValueError, match="^FORMAL_HOURLY_ORIGINAL_SOURCE_MANIFEST_UNBOUND$"):
        hourly._verify_original_publication(stage, {**claim, field: new}, proof, "20261211", "2000")


def test_independent_publication_sidecar_must_match_original_wire_bytes(sealed_owner):
    stage, claim, proof, sidecar = sealed_owner
    sidecar.write_bytes(sidecar.read_bytes() + b" ")
    with pytest.raises(ValueError, match="^FORMAL_HOURLY_ORIGINAL_SHA_MISMATCH$"):
        hourly._verify_original_publication(stage, claim, proof, "20261211", "2000")


def test_capsule_witness_cannot_rebind_to_a_different_owner_receipt_sha(sealed_owner):
    stage, claim, proof, _ = sealed_owner
    proof["completion_witness"]["receipt_sha256"] = "e" * 64
    with pytest.raises(ValueError, match="^FORMAL_HOURLY_ORIGINAL_SHA_MISMATCH$"):
        hourly._verify_original_publication(stage, claim, proof, "20261211", "2000")
