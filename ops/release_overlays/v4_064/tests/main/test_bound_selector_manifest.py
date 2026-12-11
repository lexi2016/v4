from hashlib import sha256
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ops import research_panel_logical as logical
from ops import research_panel_qfq as qfq
from ops import selector_pointer_contract as contract


DATE = "20261214"
GENERATION = "a" * 64
PRODUCER = "ops.research_panel_qfq.publish_pair"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def prepare(root, storage, reference_mode):
    selector = root / "selector.parquet"
    backtest = root / "backtest.parquet"
    receipt = root / "candidate_receipt.json"
    receipt.write_text(json.dumps({"fixture": True}))
    reference = str(receipt)
    if reference_mode == "mapping":
        reference = {"path": reference, "sha256": digest(receipt)}
    elif reference_mode == "mapping_missing_sha":
        reference = {"path": reference}
    elif reference_mode == "missing":
        reference = None
    footer = dict(schema="a_share_qfq_panel_v1", generation_id=GENERATION, asof_date=int(DATE),
                  pit_certified=False, generation_manifest_path=reference)
    table = pa.table(dict(ts_code=["000001.SZ"], trade_date=[int(DATE)]))
    if storage == "logical":
        block = root / "synthetic_a.parquet"
        pq.write_table(table, block)
        schema = table.schema.with_metadata({logical.META: json.dumps(footer).encode()})
        for artifact in (selector, backtest):
            artifact.write_bytes(logical.anchor_bytes(schema, [logical.descriptor(block)], rows=1))
    else:
        for artifact in (selector, backtest):
            pq.write_table(table.replace_schema_metadata({logical.META: json.dumps(footer).encode()}), artifact)
    if reference_mode != "mapping":
        receipt.write_text(json.dumps(dict(schema="a_share_qfq_panel_v1", generation_id=GENERATION,
                             asof_date=int(DATE), candidates={"selector": str(selector)},
                             candidate_sha256={"selector": digest(selector)}, status="CANDIDATE_READY",
                             pit_certified=False)))
    pointers = {"selector": root/"CURRENT_SELECTOR_READY_PANEL.txt",
                "backtest": root/"CURRENT_BACKTEST_BASE_PANEL.txt"}
    old = {}
    for role, pointer in pointers.items():
        old[role] = f"{root}/old_{role}.parquet\n".encode()
        pointer.write_bytes(old[role])
    return selector, backtest, receipt, pointers, old


@pytest.mark.parametrize("storage", ["physical", "logical"])
@pytest.mark.parametrize("reference_mode", ["string", "mapping"])
def test_normal_qfq_publish_pair_binds_exact_source_manifest(tmp_path, storage, reference_mode):
    selector, backtest, receipt, pointers, old = prepare(tmp_path, storage, reference_mode)
    qfq.publish_pair(pointers, dict(selector=selector, backtest=backtest), old, tmp_path/"journal.json")
    path = contract.canonical_contract_path(pointers["selector"])
    document = json.loads(path.read_bytes())
    assert document["source_manifest_path"] == str(receipt)
    assert document["source_manifest_sha256"] == digest(receipt)
    assert qfq.panel_contract(selector)["pit_certified"] is False
    assert contract.validate_selector_pointer_contract(pointers["selector"])["ready"] is True
    sealed_side = path.read_bytes()
    receipt.write_bytes(receipt.read_bytes() + b"\n")
    assert contract.validate_selector_pointer_contract(pointers["selector"])["reason"] == "SELECTOR_SOURCE_MANIFEST_SHA_MISMATCH"
    with pytest.raises(contract.SelectorContractError, match="SELECTOR_SOURCE_MANIFEST_SHA_MISMATCH"):
        contract.write_selector_pointer_contract_atomic(pointers["selector"], selector, document)
    assert path.read_bytes() == sealed_side


@pytest.mark.parametrize(("mode","expected"), [
    ("missing", "SELECTOR_BOUND_SOURCE_MANIFEST_MISSING"),
    ("mapping_missing_sha", "SELECTOR_BOUND_SOURCE_MANIFEST_SHA_MISSING"),
    ("missing_file", "SELECTOR_SOURCE_MANIFEST_MISSING"),
    ("mapping_tampered", "SELECTOR_SOURCE_MANIFEST_SHA_MISMATCH"),
    ("string_wrong_owner", "SELECTOR_BOUND_SOURCE_MANIFEST_INVALID"),
    ("explicit_wrong_path", "SELECTOR_BOUND_SOURCE_MANIFEST_PATH_MISMATCH"),
])
def test_normal_publish_refuses_bad_qfq_manifest_without_pointer_mutation(tmp_path, mode, expected):
    selector, backtest, receipt, pointers, old = prepare(tmp_path, "logical", "mapping" if mode == "mapping_tampered" else mode)
    explicit = None
    if mode == "missing_file":
        receipt.unlink()
    elif mode == "mapping_tampered":
        receipt.write_text('{"fixture":false}')
    elif mode == "string_wrong_owner":
        proof = json.loads(receipt.read_text())
        proof["candidate_sha256"]["selector"] = "9" * 64
        receipt.write_text(json.dumps(proof))
    elif mode == "explicit_wrong_path":
        explicit = tmp_path/"wrong_source.json"
        explicit.write_bytes(receipt.read_bytes())
    with pytest.raises(contract.SelectorContractError, match=expected):
        if explicit is None:
            qfq.publish_pair(pointers, dict(selector=selector, backtest=backtest), old, tmp_path/"journal.json")
        else:
            qfq._default_selector_contract(selector, source_manifest_path=explicit)
    assert not contract.canonical_contract_path(pointers["selector"]).exists()
    assert {r:p.read_bytes() for r,p in pointers.items()} == old


def test_existing_manifestless_sidecar_read_uses_legacy_temporal_contract(tmp_path):
    selector, _, _, pointers, _ = prepare(tmp_path, "physical", "missing")
    sidecar = contract.build_selector_pointer_contract(selector_path=selector, producer="fixture_legacy_contract",
        source_date=DATE, target_trade_date="20261215", cutoff="2026-12-14T17:30:00+08:00", generation=GENERATION)
    contract.write_selector_pointer_contract_atomic(pointers["selector"], selector, sidecar)
    path = contract.canonical_contract_path(pointers["selector"])
    body = json.loads(path.read_text())
    body["producer"] = PRODUCER
    path.write_text(json.dumps(body))
    assert contract.validate_selector_pointer_contract(pointers["selector"])["ready"] is True
    assert qfq.panel_contract(selector)["pit_certified"] is False
