import hashlib
import json
import struct
import zipfile
from pathlib import Path

import pytest
import pyarrow as pa
import pyarrow.parquet as pq

from ops import research_panel_qfq as q
from ops import research_panel_logical as logical


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@pytest.fixture
def authority(tmp_path, monkeypatch):
    root = tmp_path / "Library/Application Support/com.lexi.v4.local/state/research_panel_daily/a_history_authority"
    root.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("V4_QFQ_RETENTION_BASELINE_PATH", "V4_QFQ_RETENTION_BASELINE_SHA256",
                 "V4_QFQ_RETENTION_SUCCESSOR_PATH", "V4_QFQ_RETENTION_SUCCESSOR_SHA256"):
        monkeypatch.delenv(name, raising=False)
    code = "600000.SH"
    day_row = struct.pack("<I28s", 20261201, b"x" * 28)
    package = root / "hsjday.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("sh/lday/sh600000.day", day_row)
    with zipfile.ZipFile(package) as archive:
        member_index_sha = _canonical(sorted(archive.namelist()))
    source = {"source_resolution": q.HISTORY_RESOLUTION, "stocks": [{"code": code, "sources": [
        {"name": "archive", "kind": "archive_member", "path": str(package),
         "member": "sh/lday/sh600000.day", "member_sha256": hashlib.sha256(day_row).hexdigest()}
    ]}]}
    source_path = root / "source.json"
    source_path.write_text(json.dumps(source), encoding="utf-8")
    policy = {"name": q.HISTORY_RESOLUTION, "selection_unit": "COMPLETE_SOURCE_BAR",
              "price_or_volume_conversion": "NONE"}
    policy_path = root / "policy.json"
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    source_ref = {"path": str(source_path), "sha256": _sha(source_path)}
    policy_ref = {"path": str(policy_path), "sha256": _sha(policy_path)}
    archive_ref = {"path": str(package), "sha256": _sha(package)}
    external = tmp_path / "legacy-originals"
    external.mkdir()
    prior_source = external / "source.json"
    prior_source.write_text(json.dumps(source), encoding="utf-8")
    prior_policy = external / "policy.json"
    prior_policy.write_text(json.dumps(policy), encoding="utf-8")
    prior_source_ref = {"path": str(prior_source), "sha256": _sha(prior_source)}
    prior_policy_ref = {"path": str(prior_policy), "sha256": _sha(prior_policy)}
    old_evidence = []
    migration_payloads = {prior_source_ref["path"]: prior_source.read_bytes(),
                          prior_policy_ref["path"]: prior_policy.read_bytes(),
                          str(external / "hsjday.zip"): package.read_bytes()}
    for i in range(30):
        original = external / f"process-{i}.json"
        payload = json.dumps({"historical": i}, sort_keys=True).encode()
        if i >= 6:
            original.write_bytes(payload)
        ref = {"path": str(original), "sha256": hashlib.sha256(payload).hexdigest()}
        old_evidence.append(ref)
        migration_payloads[ref["path"]] = payload
    prior_package_ref = {"path": str(external / "hsjday.zip"), "sha256": _sha(package)}
    old = {"source_config": prior_source_ref, "source_policy": prior_policy_ref,
           "archive_refs": [prior_package_ref], "accepted_evidence": old_evidence}
    predecessor = {"generation_id": "gen-20261201", "asof_date": 20261201,
                   "history_retention_binding": old, "history_binding_sha256": _canonical(old)}

    prior_absence_path = root / "prior-absence.json"
    prior_absence_path.write_text(json.dumps({"schema": "v4_a_history_prior_missing_refs_v1", "status": "CAPTURED",
        "predecessor_generation_id": predecessor["generation_id"], "predecessor_asof_date": predecessor["asof_date"],
        "predecessor_history_binding_sha256": predecessor["history_binding_sha256"], "missing_refs": old_evidence[:6]},
        sort_keys=True), encoding="utf-8")
    prior_absence_ref = {"path": str(prior_absence_path), "sha256": _sha(prior_absence_path)}
    migration_ledger = []
    for old_path, payload in migration_payloads.items():
        old_ref_sha = hashlib.sha256(payload).hexdigest()
        if old_path == prior_package_ref["path"]:
            managed_copy = package
        else:
            managed_copy = root / "migration-ledger" / Path(old_path).name
            managed_copy.parent.mkdir(parents=True, exist_ok=True)
            managed_copy.write_bytes(payload)
        migration_ledger.append({"old_path": old_path, "old_sha256": old_ref_sha,
            "managed_ref": {"path": str(managed_copy), "sha256": _sha(managed_copy)}})
    ledger_by_path = {row["old_path"]: row for row in migration_ledger}
    restored_entries = []
    for ref in old_evidence[:6]:
        ledger_row = ledger_by_path[ref["path"]]
        restored_entries.append({"old_path": ref["path"], "old_sha256": ref["sha256"],
            "status": "RESTORED_SHA_MATCH", "managed_ref": ledger_row["managed_ref"]})

    snapshot_path = root / "predecessor-snapshot.json"
    snapshot_path.write_text(json.dumps({"asof_date": predecessor["asof_date"],
        "history_retention_binding": old}), encoding="utf-8")
    snapshot_ref = {"path": str(snapshot_path), "sha256": _sha(snapshot_path)}
    block_path = root / "selector-base.parquet"
    pq.write_table(pa.table({"ts_code": [code], "trade_date": [20261201]}), block_path)
    block_ref = logical.descriptor(block_path, key_rows={code: [0]})
    generation_manifest_path = root / "generation" / "candidate_receipt.json"
    generation_manifest_path.parent.mkdir(parents=True)
    pointers = {role: tmp_path / f"{role}.current" for role in ("selector", "backtest")}
    outputs = {role: tmp_path / f"{role}.logical" for role in pointers}
    generation_id = predecessor["generation_id"]
    for role in pointers:
        columns = [pa.field("ts_code", pa.string()), pa.field("trade_date", pa.int64())]
        meta = {"schema": "a_share_qfq_panel_v1", "generation_id": generation_id,
                "asof_date": predecessor["asof_date"], "history_retention_binding": old,
                "generation_manifest_path": str(generation_manifest_path), "adjustment_snapshot": snapshot_ref}
        schema = pa.schema(columns, metadata={q.META_KEY: json.dumps(meta, sort_keys=True).encode()})
        payload = logical.anchor_bytes(schema, [block_ref], rows=1)
        outputs[role].write_bytes(payload)
        pointers[role].write_text(str(outputs[role]), encoding="utf-8")
    receipt = {"status": "CANDIDATE_READY", "target_date": predecessor["asof_date"],
        "generation_id": generation_id, "candidates": {r: str(p) for r, p in outputs.items()},
        "candidate_sha256": {r: _sha(p) for r, p in outputs.items()},
        "history_retention_binding": old}
    generation_manifest_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    role_bindings = {}
    for role in pointers:
        role_bindings[role] = {"pointer_path": str(pointers[role]), "pointer_sha256": _sha(pointers[role]),
            "output_path": str(outputs[role]), "output_sha256": _sha(outputs[role]),
            "generation_id": generation_id, "asof_date": predecessor["asof_date"],
            "history_binding_sha256": predecessor["history_binding_sha256"],
            "generation_manifest_path": str(generation_manifest_path),
            "generation_manifest_sha256": _sha(generation_manifest_path),
            "adjustment_snapshot": snapshot_ref,
            "logical_blocks_sha256": _canonical([{"path": block_ref["path"], "sha256": block_ref["sha256"]}])}
    evidence_path = root / "authority-attestation.json"
    evidence_path.write_text(json.dumps({"schema": "v4_a_history_authority_attestation_v1",
        "status": "ATTESTED_READY", "target_date": 20261202, "codes_sha256": _canonical([code]),
        "package_sha256": _sha(package), "predecessor_generation_id": predecessor["generation_id"],
        "predecessor_history_binding_sha256": predecessor["history_binding_sha256"],
        "prior_absence_receipt_sha256": prior_absence_ref["sha256"]}, sort_keys=True), encoding="utf-8")
    evidence_ref = {"path": str(evidence_path), "sha256": _sha(evidence_path)}
    binding = {"source_config": source_ref, "source_policy": policy_ref,
        "archive_refs": [archive_ref], "accepted_evidence": [prior_absence_ref, evidence_ref]}

    metadata = [{"role": "source_config", **source_ref}, {"role": "source_policy", **policy_ref},
                {"role": "attestation", **evidence_ref}]
    for role in ("selector", "backtest"):
        attestation_path = root / f"{role}-output.json"
        attestation_path.write_text(json.dumps({"schema": "v4_a_history_paired_output_attestation_v1",
            "status": "VERIFIED", "role": role, **role_bindings[role]}, sort_keys=True), encoding="utf-8")
        metadata.append({"role": "paired_output", "path": str(attestation_path), "sha256": _sha(attestation_path)})

    manifest = {
        "schema": "v4_a_history_authority_v1", "status": "ATTESTED_READY", "managed_root": str(root),
        "predecessor": predecessor,
        "roles": role_bindings,
        "approved_package": {"name": "hsjday.zip", "path": str(package), "sha256": _sha(package),
                             "member_index_sha256": member_index_sha},
        "retention_binding": binding,
        "scope": {"market": "A", "target_date": 20261202, "codes": [code], "code_count": 1,
                  "codes_sha256": _canonical([code]), "history_calls": 0, "RESEARCH_ONLY": True,
                  "FIT": 0, "orders_sent": False},
        "prior_absence_receipt": prior_absence_ref,
        "migration_ledger": migration_ledger,
        "replaced_process_references": restored_entries,
        "metadata_refs": metadata,
    }
    manifest_path = root / "authority.json"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("V4_A_HISTORY_AUTHORITY_MANIFEST_PATH", str(manifest_path))
    monkeypatch.setenv("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256", _sha(manifest_path))

    def write_successor(generation_id, asof_date, next_binding):
        snapshot_path.write_text(json.dumps({"asof_date": asof_date,
            "history_retention_binding": next_binding}), encoding="utf-8")
        current_snapshot_ref = {"path": str(snapshot_path), "sha256": _sha(snapshot_path)}
        schema_meta = {}
        for role in pointers:
            meta = {"schema": "a_share_qfq_panel_v1", "generation_id": generation_id,
                    "asof_date": asof_date, "history_retention_binding": next_binding,
                    "generation_manifest_path": str(generation_manifest_path),
                    "adjustment_snapshot": current_snapshot_ref}
            schema = pa.schema([pa.field("ts_code", pa.string()), pa.field("trade_date", pa.int64())],
                metadata={q.META_KEY: json.dumps(meta, sort_keys=True).encode()})
            outputs[role].write_bytes(logical.anchor_bytes(schema, [block_ref], rows=1))
            schema_meta[role] = meta
        next_receipt = {"status": "CANDIDATE_READY", "target_date": asof_date,
            "generation_id": generation_id, "candidates": {r: str(p) for r, p in outputs.items()},
            "candidate_sha256": {r: _sha(p) for r, p in outputs.items()},
            "history_retention_binding": next_binding}
        generation_manifest_path.write_text(json.dumps(next_receipt, sort_keys=True), encoding="utf-8")
    return {"root": root, "manifest": manifest, "manifest_path": manifest_path, "pointers": pointers,
            "outputs": outputs, "binding": binding, "old": old,
            "predecessor": predecessor, "block_path": block_path, "monkeypatch": monkeypatch,
            "write_successor": write_successor}


def _reseal(authority):
    return q.accepted_history_retention(authority["pointers"])


def test_both_roles_admit_only_exact_current_predecessor(authority):
    assert _reseal(authority) == authority["binding"]
    selected = q.selected_history_retention(_reseal(authority), target=20261202)
    assert selected == authority["binding"]


def test_normal_snapshot_input_consumer_reuses_only_exact_bound_source(authority, tmp_path):
    from ops.research_panel_adjustment_inputs import history_raw_bindings

    accepted = _reseal(authority)
    bindings = history_raw_bindings(accepted, tmp_path / "qfq_raw_history_binding.json", None, 20261202)
    row = bindings["600000.SH"]["raw_files"][0]
    payload = Path(row["path"]).read_bytes()
    assert payload == struct.pack("<I28s", 20261201, b"x" * 28)
    assert row["sha256"] == hashlib.sha256(payload).hexdigest()


def test_first_admission_reads_33_managed_copies_not_legacy_paths(authority):
    for row in authority["manifest"]["migration_ledger"]:
        original = Path(row["old_path"])
        if original.exists():
            original.unlink()
    assert _reseal(authority) == authority["binding"]


def test_new_binding_persists_as_paired_later_generation(authority):
    assert _reseal(authority) == authority["binding"]
    authority["write_successor"]("gen-20261202", 20261202, authority["binding"])
    assert _reseal(authority) == authority["binding"]
    authority["monkeypatch"].setenv("V4_QFQ_RETENTION_BASELINE_PATH", "/stale/d10/baseline.json")
    authority["monkeypatch"].setenv("V4_QFQ_RETENTION_BASELINE_SHA256", "0" * 64)
    authority["monkeypatch"].setenv("V4_QFQ_RETENTION_SUCCESSOR_PATH", "/stale/d10/successor.json")
    authority["monkeypatch"].setenv("V4_QFQ_RETENTION_SUCCESSOR_SHA256", "0" * 64)
    assert q.selected_history_retention(authority["binding"], target=20261203) == authority["binding"]


def test_legacy_missing_reference_stays_fail_closed_without_override(authority):
    authority["monkeypatch"].delenv("V4_A_HISTORY_AUTHORITY_MANIFEST_PATH")
    authority["monkeypatch"].delenv("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256")
    with pytest.raises(q.QfqGateError, match="SOURCE_BINDING_FAILED"):
        q.accepted_history_retention(authority["pointers"])


@pytest.mark.parametrize("mutation", ["partial_env", "bad_sha", "wrong_generation", "wrong_scope",
                                       "outside_root_ref", "lexical_root_alias", "false_absence",
                                       "wrong_missing_sha", "missing_old_path"])
def test_authority_must_be_explicit_and_fully_bound(authority, mutation):
    if mutation == "partial_env":
        authority["monkeypatch"].delenv("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256")
    elif mutation == "bad_sha":
        authority["monkeypatch"].setenv("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256", "0" * 64)
    else:
        manifest = authority["manifest"]
        if mutation == "wrong_generation":
            manifest["roles"]["backtest"]["generation_id"] = "stale"
        elif mutation == "wrong_scope":
            manifest["scope"]["codes_sha256"] = "0" * 64
        elif mutation == "outside_root_ref":
            ref = manifest["retention_binding"]["accepted_evidence"][0]
            ref["path"] = str(authority["root"].parent / "outside.json")
        elif mutation == "lexical_root_alias":
            manifest["metadata_refs"][0]["path"] = str(authority["root"] / ".." / authority["root"].name / "source.json")
        elif mutation == "false_absence":
            entry = manifest["replaced_process_references"][0]
            entry["status"] = "REBUILT"
        elif mutation == "wrong_missing_sha":
            entry = manifest["replaced_process_references"][0]
            entry["old_sha256"] = "0" * 64
        elif mutation == "missing_old_path":
            entry = manifest["replaced_process_references"][0]
            entry["old_path"] = str(authority["root"] / "attestation.json")
        authority["manifest_path"].write_text(json.dumps(manifest, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        authority["monkeypatch"].setenv("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256", _sha(authority["manifest_path"]))
    with pytest.raises(q.QfqGateError):
        q.accepted_history_retention(authority["pointers"])


@pytest.mark.parametrize("target", ["anchor", "block", "receipt"])
def test_actual_paired_output_bytes_are_rechecked(authority, target):
    assert _reseal(authority) == authority["binding"]
    if target == "anchor":
        path = authority["outputs"]["selector"]
        path.write_bytes(path.read_bytes() + b" ")
    elif target == "block":
        path = authority["block_path"]
        payload = path.read_bytes()
        path.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    else:
        path = Path(authority["manifest"]["roles"]["selector"]["generation_manifest_path"])
        path.write_text("{}", encoding="utf-8")
    with pytest.raises(q.QfqGateError):
        q.accepted_history_retention(authority["pointers"])
