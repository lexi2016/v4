import hashlib
import json
import os
from pathlib import Path

import pyarrow as pa
import pytest

from ops import research_panel_logical as reader
from ops.vendor import DATA_LAYER_INTERFACE as selector


IDENTITY = {
    "generation_id": "test-pair",
    "run_id": "test-run",
    "price_basis": "RAW_VERIFIED",
}


def _write(root, name, dates, *, day_tag):
    path = root / f"trade_date={day_tag}" / name
    path.parent.mkdir(exist_ok=True)
    reader.physical.write_table(pa.table({
        "trade_date": dates,
        "ts_code": ["000001.SZ"] * len(dates),
        "close": [12.0] * len(dates),
    }), path, row_group_size=1)
    return path


def _partition(root, path, first, last=None):
    return {
        "path": path.relative_to(root).as_posix(),
        "min_trade_date": first,
        "max_trade_date": last or first,
        "sha256": reader.digest(path),
    }


def _manifest(root, partitions, **overrides):
    path = root / "manifest.json"
    value = {
        "schema_version": reader.BOUNDED_PARTITION_SCHEMA,
        **IDENTITY,
        "partitions": partitions,
        **overrides,
    }
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _query(path, **overrides):
    limits = {
        "max_trade_date": "2024-07-12",
        "expected_manifest_sha256": reader.digest(path),
        "expected_generation": IDENTITY["generation_id"],
        "expected_run_id": IDENTITY["run_id"],
        "expected_price_basis": IDENTITY["price_basis"],
        **overrides,
    }
    return selector.load_selector_ready_bounded(manifest_path=path, **limits)


@pytest.fixture
def parts(tmp_path):
    root = tmp_path.resolve()
    dev = _write(root, "dev.parquet", [20240712], day_tag="2024-07-12")
    future = _write(root, "future.parquet", [20250102], day_tag="2025-01-02")
    later = _write(root, "later.parquet", [20261204], day_tag="2026-12-04")
    manifest = _manifest(root, [
        _partition(root, dev, "2024-07-12"),
        _partition(root, future, "2025-01-02"),
        _partition(root, later, "2026-12-04"),
    ])
    return manifest, dev, future, later


@pytest.fixture
def open_count(monkeypatch, parts):
    hits = []
    real_os_open = os.open
    real_path_open = Path.open

    def spy_open(path, flags, *args, **kwargs):
        filename = Path(path)
        if filename.suffix == ".parquet":
            hits.append(filename.name)
        return real_os_open(path, flags, *args, **kwargs)

    def spy_path_open(path, *args, **kwargs):
        if path.suffix == ".parquet":
            hits.append(path.name)
        return real_path_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(Path, "open", spy_path_open)
    monkeypatch.setattr(selector, "_canonical_basis", lambda *args: pytest.fail("legacy basis opens the live panel"))
    return hits


def _ipc_sha(frame):
    arrow = pa.Table.from_pandas(frame)
    buffer = pa.BufferOutputStream()
    with pa.ipc.new_stream(buffer, arrow.schema) as stream:
        stream.write_table(arrow)
    return hashlib.sha256(buffer.getvalue().to_pybytes()).hexdigest()


def test_pre_open_boundary_protects_both_future_partitions_and_output_hash(parts, open_count, monkeypatch):
    manifest, dev, future, later = parts
    real_stat = Path.stat

    def spy_stat(path, *args, **kwargs):
        if path in {future, later}:
            pytest.fail("pre-open exclusion did not exclude future metadata")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", spy_stat)
    result = _query(manifest, columns=["close"], ts_codes=["000001.SZ"])
    assert result[["trade_date", "close"]].values.tolist() == [[20240712, 12.0]]
    assert result.attrs["panel_metadata"]["historical_pit_certified"] is False
    fingerprint = _ipc_sha(result)
    assert open_count == [dev.name, dev.name]
    future.write_bytes(b"damaged future fixture")
    later.unlink()
    open_count.clear()
    assert _ipc_sha(_query(manifest, columns=["close"], ts_codes=["000001.SZ"])) == fingerprint
    assert open_count == [dev.name, dev.name]
    assert sum(hit in {future.name, later.name} for hit in open_count) == 0


@pytest.mark.parametrize(("overrides", "error"), [
    ({"max_trade_date": None}, "STRICT_INVALID_DATE"),
    ({"expected_manifest_sha256": None}, "BOUNDED_EXPECTED_AUTHORITY_REQUIRED"),
    ({"expected_manifest_sha256": "0" * 64}, "BOUNDED_MANIFEST_SHA_MISMATCH"),
    ({"expected_generation": "wrong"}, "BOUNDED_AUTHORITY_MISMATCH"),
    ({"expected_run_id": "wrong"}, "BOUNDED_AUTHORITY_MISMATCH"),
    ({"expected_price_basis": "QFQ_ASOF"}, "BOUNDED_AUTHORITY_MISMATCH"),
    ({"start_date": "2024-07-13"}, "BOUNDED_INVERTED_DATE_RANGE"),
])
def test_rejects_invalid_cutoff_or_authority_without_any_parquet_open(parts, open_count, overrides, error):
    with pytest.raises(reader.StrictDateBoundaryError, match=error):
        _query(parts[0], **overrides)
    assert open_count == []


def test_tampered_manifest_has_zero_payload_opens(parts, open_count):
    manifest, *_ = parts
    original = reader.digest(manifest)
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    with pytest.raises(reader.StrictDateBoundaryError, match="BOUNDED_MANIFEST_SHA_MISMATCH"):
        _query(manifest, expected_manifest_sha256=original)
    assert open_count == []


def test_missing_max_trade_date_is_required_before_open(parts, open_count):
    with pytest.raises(TypeError, match="max_trade_date"):
        selector.load_selector_ready_bounded(
            manifest_path=parts[0], expected_manifest_sha256=reader.digest(parts[0]),
            expected_generation="test-pair", expected_run_id="test-run",
            expected_price_basis="RAW_VERIFIED",
        )
    assert open_count == []


def test_mixed_partition_rejected_before_opening_even_admitted_prior_shards(parts, open_count):
    manifest, dev, *_ = parts
    root = manifest.parent
    dates = "2024-07-12..2025-01-02"
    mixed = _write(root, "mixed.parquet", [20240712, 20250102], day_tag=dates)
    partitions = [
        _partition(root, dev, "2024-07-12"),
        _partition(root, mixed, "2024-07-12", "2025-01-02"),
    ]
    open_count.clear()
    with pytest.raises(reader.StrictDateBoundaryError, match="BOUNDED_MIXED_PARTITION"):
        _query(_manifest(root, partitions))
    assert open_count == []


@pytest.mark.parametrize(("mutator", "error"), [
    (lambda p: {**p, "path": "../outside.parquet"}, "BOUNDED_UNSAFE_PARTITION_PATH"),
    (lambda p: {**p, "min_trade_date": "2024-07-10"}, "BOUNDED_PARTITION_PATH_DATE_MISMATCH"),
])
def test_path_escape_or_wrong_path_date_prevents_all_opens(parts, open_count, mutator, error):
    manifest, *_ = parts
    modified = json.loads(manifest.read_text())["partitions"]
    modified[-1] = mutator(modified[-1])
    with pytest.raises(reader.StrictDateBoundaryError, match=error):
        _query(_manifest(manifest.parent, modified))
    assert open_count == []


def test_symlinked_admitted_path_never_opens_target(parts, open_count):
    manifest, dev, future, _ = parts
    dev.unlink()
    dev.symlink_to(future)
    with pytest.raises(ValueError, match="LOGICAL_UNSAFE_SOURCE"):
        _query(manifest)
    assert open_count == []


def test_qfq_anchor_after_cutoff_fails_before_any_partition_open(parts, open_count):
    manifest, *_ = parts
    partitions = json.loads(manifest.read_text())["partitions"]
    future_basis = _manifest(
        manifest.parent, partitions, price_basis="QFQ_ASOF", price_adjustment_asof="2026-12-04",
    )
    with pytest.raises(reader.StrictDateBoundaryError, match="BOUNDED_ADJUSTMENT_AFTER_CUTOFF"):
        _query(future_basis, expected_price_basis="QFQ_ASOF")
    assert open_count == []


def test_admitted_content_sha_is_verified_without_opening_future(parts, open_count):
    manifest, dev, *_ = parts
    existing = json.loads(manifest.read_text())["partitions"]
    existing[0]["sha256"] = "0" * 64
    with pytest.raises(reader.StrictDateBoundaryError, match="BOUNDED_PARTITION_SHA_MISMATCH"):
        _query(_manifest(manifest.parent, existing))
    assert open_count == [dev.name, dev.name]


def test_legacy_manifest_without_allowlist_fails_closed(parts, open_count):
    manifest, *_ = parts
    manifest.write_text(json.dumps({"generation_id": "test-pair", "roles": {}}))
    with pytest.raises(reader.StrictDateBoundaryError, match="BOUNDED_MANIFEST_SCHEMA_REQUIRED"):
        _query(manifest)
    assert open_count == []
