from hashlib import sha256
import json
from types import ModuleType, SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ops.review_core_selector_contract import (
    LOGICAL_MAGIC,
    OWNER_SCHEMA,
    QFQ_METADATA,
    SAFETY,
    SelectorContractError,
    publish_selector_contract,
    read_selector_exact,
    validate_selector_contract,
)


def authority(path, proof):
    document = {
        "schema": OWNER_SCHEMA,
        "status": "READY",
        "final_status": "PASS_QFQ_FULL_HISTORY",
        "asof_date": proof["source_date"],
        "target_trade_date": proof["target_trade_date"],
        "cutoff": proof["cutoff"],
        "generation_id": proof["generation_id"],
        "authority": {"generation_id": proof["generation_id"]},
        "selector": proof["selector_path"],
        "candidate_sha256": {"selector": proof["selector_sha256"]},
        "pit_certified": proof["pit_certified"],
        "logical_reader_sha256": proof.get("logical_reader_sha256"),
        **SAFETY,
    }
    raw = json.dumps(document).encode()
    path.write_bytes(raw)
    return {"authority_manifest": path, "authority_sha256": sha256(raw).hexdigest()}


@pytest.fixture
def selector(tmp_path):
    artifact = tmp_path / "selector.parquet"
    pq.write_table(pa.table({"trade_date": [20261207, 20261208], "ts_code": ["000001.SZ", "000001.SZ"]}), artifact)
    pointer = tmp_path / "CURRENT_SELECTOR_READY_PANEL.txt"
    pointer.write_text(f"{artifact}\n")
    proof = {
        "source_date": "20261208",
        "target_trade_date": "20261209",
        "cutoff": "2026-12-08T15:00:00+08:00",
        "generation_id": "1" * 64,
        "selector_path": str(artifact),
        "selector_sha256": sha256(artifact.read_bytes()).hexdigest(),
        "pit_certified": True,
    }
    expected = {key: proof[key] for key in ("source_date", "target_trade_date", "cutoff", "generation_id")}
    return pointer, proof, expected


def test_publish_atomically_through_exact_plain_pointer_projection(selector):
    pointer, proof, expected = selector
    approved = authority(pointer.parent / "meta.json", proof)
    original = pointer.read_bytes()
    path = publish_selector_contract(pointer, **approved, **expected)
    assert path == pointer.with_suffix(".json")
    assert pointer.read_bytes() == original
    contract = json.loads(path.read_bytes())
    assert contract["schema_version"] == "review_core.selector_pointer.v1"
    assert contract["status"] == "SELECTOR_READY"
    assert contract["pit_safe"] is True
    assert contract["selector_sha256"] == proof["selector_sha256"]
    assert contract["production_allowed"] is contract["orders_sent"] is contract["buy_gate_updated"] is False
    assert validate_selector_contract(pointer, **approved, **expected) == contract


@pytest.mark.parametrize(
    ("delta", "reason"),
    [
        ({"source_date": "20261207"}, "SELECTOR_SOURCE_DATE_MISMATCH"),
        ({"target_trade_date": "20261210"}, "SELECTOR_TARGET_TRADE_DATE_MISMATCH"),
        ({"cutoff": "2026-12-08T14:59:59+08:00"}, "SELECTOR_CUTOFF_MISMATCH"),
        ({"cutoff": "2026-12-08T15:00:00"}, "SELECTOR_CUTOFF_INVALID"),
        ({"generation_id": "2" * 64}, "SELECTOR_GENERATION_MISMATCH"),
        ({"selector_sha256": "3" * 64}, "SELECTOR_SHA_MISMATCH"),
        ({"pit_certified": False}, "SELECTOR_PIT_UNVERIFIED"),
    ],
)
def test_invalid_metadata_cannot_replace_previous_contract(selector, delta, reason):
    pointer, proof, expected = selector
    owner = pointer.parent / "meta.json"
    path = publish_selector_contract(pointer, **authority(owner, proof), **expected)
    previous = path.read_bytes()
    with pytest.raises(SelectorContractError, match=reason):
        publish_selector_contract(pointer, **authority(owner, {**proof, **delta}), **expected)
    assert path.read_bytes() == previous


def test_reader_fail_closed_on_missing_content_and_pointer_change(selector):
    pointer, proof, expected = selector
    approved = authority(pointer.parent / "meta.json", proof)
    with pytest.raises(SelectorContractError, match="SELECTOR_CONTRACT_UNAVAILABLE"):
        validate_selector_contract(pointer, **approved, **expected)
    path = publish_selector_contract(pointer, **approved, **expected)
    pointer.write_text(f"{pointer.parent / 'another.parquet'}\n")
    with pytest.raises(SelectorContractError, match="SELECTOR_POINTER_PATH_MISMATCH"):
        validate_selector_contract(pointer, **approved, **expected)
    assert path.is_file()


def test_reader_rejects_owner_bytes_changed_or_missing(selector):
    pointer, proof, expected = selector
    owner = pointer.parent / "meta.json"
    approved = authority(owner, proof)
    publish_selector_contract(pointer, **approved, **expected)
    owner.write_bytes(owner.read_bytes() + b"\n")
    with pytest.raises(SelectorContractError, match="SELECTOR_OWNER_MANIFEST_SHA_MISMATCH"):
        validate_selector_contract(pointer, **approved, **expected)
    owner.unlink()
    with pytest.raises(SelectorContractError, match="SELECTOR_OWNER_MANIFEST_UNAVAILABLE"):
        validate_selector_contract(pointer, **approved, **expected)


def test_reader_rejects_wrong_sidecar_schema_and_changed_artifact(selector):
    pointer, proof, expected = selector
    approved = authority(pointer.parent / "meta.json", proof)
    path = publish_selector_contract(pointer, **approved, **expected)
    original = path.read_bytes()
    changed = {**json.loads(original), "schema_version": "review_core.selector_pointer.v0"}
    path.write_text(json.dumps(changed))
    with pytest.raises(SelectorContractError, match="SELECTOR_POINTER_SCHEMA_MISMATCH"):
        validate_selector_contract(pointer, **approved, **expected)
    path.write_bytes(original)
    (pointer.parent / "selector.parquet").write_bytes(b"artifact bytes changed")
    with pytest.raises(SelectorContractError, match="SELECTOR_SHA_MISMATCH"):
        validate_selector_contract(pointer, **approved, **expected)


def test_logical_selector_uses_pinned_projection_and_generation(selector):
    pointer, proof, expected = selector
    artifact = pointer.parent / "selector.logical"
    artifact.write_bytes(LOGICAL_MAGIC + b"descriptor")
    pointer.write_text(f"{artifact}\n")
    module_source = pointer.parent / "logical_reader.py"
    module_source.write_text("# pinned fixture implementation\n")
    module = ModuleType("logical_reader")
    module.__file__ = str(module_source)
    generation = proof["generation_id"]
    reader_sha = sha256(module_source.read_bytes()).hexdigest()
    data = pa.table({"trade_date": [20261208], "ts_code": ["000001.SZ"]})
    seen = []
    embedded = {"asof_date": "20261208", "pit_certified": True, "logical_reader_sha256": reader_sha}

    def schema(path):
        assert path == artifact
        return data.schema.with_metadata({QFQ_METADATA: json.dumps({**embedded, "generation_id": generation}).encode()})

    def read(path, *, columns, filters):
        assert path == artifact
        assert filters == [("trade_date", "=", 20261208)]
        seen.append(tuple(columns))
        return data.select(columns)

    module.validate_closure = lambda path: seen.append(path)
    module.parquet = SimpleNamespace(read_schema=schema, read_table=read)
    proof.update(selector_path=str(artifact), selector_sha256=sha256(artifact.read_bytes()).hexdigest(),
                 logical_reader_sha256=reader_sha)
    approved = authority(pointer.parent / "meta.json", proof)
    with pytest.raises(SelectorContractError, match="SELECTOR_LOGICAL_READER_UNBOUND"):
        publish_selector_contract(pointer, **approved, **expected)
    publish_selector_contract(pointer, **approved, **expected, logical_reader=module)
    contract = validate_selector_contract(pointer, **approved, **expected, logical_reader=module)
    projection = read_selector_exact(contract, ("ts_code",), **approved, logical_reader=module)
    assert projection.to_pylist() == [{"ts_code": "000001.SZ"}]
    assert seen == [artifact, ("trade_date",), artifact, ("trade_date",), artifact, ("ts_code",)]

    embedded["pit_certified"] = False
    with pytest.raises(SelectorContractError, match="SELECTOR_PIT_UNVERIFIED"):
        validate_selector_contract(pointer, **approved, **expected, logical_reader=module)
    embedded.update(pit_certified=True, asof_date="20261207")
    with pytest.raises(SelectorContractError, match="SELECTOR_SOURCE_DATE_MISMATCH"):
        validate_selector_contract(pointer, **approved, **expected, logical_reader=module)
    embedded["asof_date"] = "20261208"
    generation = "2" * 64
    with pytest.raises(SelectorContractError, match="SELECTOR_GENERATION_MISMATCH"):
        validate_selector_contract(pointer, **approved, **expected, logical_reader=module)
    module_source.write_text("# changed fixture implementation\n")
    with pytest.raises(SelectorContractError, match="SELECTOR_LOGICAL_READER_UNBOUND"):
        validate_selector_contract(pointer, **approved, **expected, logical_reader=module)
