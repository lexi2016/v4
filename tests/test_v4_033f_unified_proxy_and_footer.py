import hashlib
import io
import json
from contextlib import contextmanager
from datetime import date

import pyarrow as pa
import pytest

from ops import research_panel_logical as reader
from ops.vendor.DATA_LAYER_INTERFACE import load_selector_ready_bounded


def _proxy_case(root):
    authorities = dict(reader.AUTHORIZED_PROXY_AUTHORITY, price_basis='QFQ_ASOF', run_id='custody')
    entries = []
    for day in ('2024-12-31', '2025-01-02'):
        source = root / f'{day}.parquet'
        reader.physical.write_table(pa.table({
            'trade_date': [date.fromisoformat(day)], 'ts_code': ['000001.SZ'], 'close': [12.0],
        }), source)
        entries.append(dict(path=source.name, min_trade_date=day, max_trade_date=day,
                            sha256=reader.digest(source)))
    manifest = root / 'manifest.json'
    manifest.write_text(json.dumps(dict(
        authorities, schema_version=reader.BOUNDED_PARTITION_SCHEMA,
        price_adjustment_asof='2026-12-04', partitions=entries,
    )))
    settings = dict(max_trade_date='2024-12-31', expected_manifest_sha256=reader.digest(manifest),
                    expected_authority=authorities)
    return manifest, settings


def _enabled():
    return dict(allow_authorized_proxy_anchor=True, authorized_proxy_basis=reader.AUTHORIZED_PROXY_BASIS)


def test_late_anchor_rejected_without_explicit_authority(tmp_path, monkeypatch):
    manifest, settings = _proxy_case(tmp_path.resolve())
    monkeypatch.setattr(reader, '_open_bounded_partition', lambda *a: pytest.fail('market I/O'))
    with pytest.raises(reader.StrictDateBoundaryError, match='BOUNDED_ADJUSTMENT_AFTER_CUTOFF'):
        reader.read_bounded_table(manifest, **settings)
    with pytest.raises(reader.StrictDateBoundaryError, match='BOUNDED_UNSUPPORTED_PRICE_BASIS'):
        reader.read_bounded_table(manifest, **settings, authorized_proxy_basis=reader.AUTHORIZED_PROXY_BASIS)


def test_explicit_exact_authority_admits_and_labels_proxy(tmp_path):
    manifest, settings = _proxy_case(tmp_path.resolve())
    table = reader.read_bounded_table(manifest, **settings, **_enabled())
    assert table.schema.metadata == {
        b'POOL_AND_PRICE_BASIS': reader.AUTHORIZED_PROXY_BASIS.encode(), b'qfq_anchor_date': b'2026-12-04',
        b'pit_certified': b'false', b'historical_st': b'SNAPSHOT_NON_ST_DISCLOSED',
    }
    frame = load_selector_ready_bounded(manifest_path=manifest, **settings, **_enabled())
    assert frame.attrs['panel_metadata']['pit_certified'] is False
    assert frame.attrs['panel_metadata']['historical_st'] == 'SNAPSHOT_NON_ST_DISCLOSED'


def test_proxy_rejects_a_mismatched_pair_before_a_market_open(tmp_path, monkeypatch):
    manifest, settings = _proxy_case(tmp_path.resolve())
    settings['expected_authority']['pair_id'] = 'another_pair'
    monkeypatch.setattr(reader, '_open_bounded_partition', lambda *a: pytest.fail('market I/O'))
    with pytest.raises(reader.StrictDateBoundaryError, match='BOUNDED_AUTHORIZED_PROXY_AUTHORITY_MISMATCH'):
        reader.read_bounded_table(manifest, **settings, **_enabled())


def _logical_case(root, dates, group_size):
    path = root / 'prices.parquet'
    anchor_dir = root / 'anchors'
    anchor_dir.mkdir()
    source_table = pa.table({'trade_date': pa.array(dates), 'ts_code': ['000001.SZ'] * len(dates),
                             'close': [12.0, 99.0]})
    reader.physical.write_table(source_table, path, row_group_size=group_size)
    anchor = anchor_dir / 'selector.parquet'
    anchor.write_bytes(reader.anchor_bytes(source_table.schema, [reader.descriptor(path)], rows=2))
    pair = root / 'pair.json'
    pair.write_text(json.dumps({
        'schema': 'v4.immutable_pair.v1', 'id': 'dummy-pair',
        'identity': {'generation_id': 'dummy-gen', 'market_basis': {'A': {'price_basis': 'RAW_VERIFIED'}}},
        'roles': {'selector': {'sha256': reader.digest(anchor), 'path': str(anchor)}},
    }))
    sha = reader.digest(anchor)
    return anchor, dict(max_trade_date='2024-12-31', expected_manifest_sha256=sha, expected_authority={
        'pair_id': 'dummy-pair', 'generation_id': 'dummy-gen', 'pair_manifest_path': str(pair),
        'pair_manifest_sha256': reader.digest(pair), 'source_selector_manifest_sha256': sha,
    })


@pytest.mark.parametrize('dates', [
    ['20241231', '20250102'], ['2024-12-31', '2025-01-02'], [20241231, 20250102],
    [date(2024, 12, 31), date(2025, 1, 2)],
])
def test_logical_footer_excludes_future_chunks_in_all_date_forms(tmp_path, monkeypatch, dates):
    anchor, settings = _logical_case(tmp_path.resolve(), dates, 1)
    checked = []
    original = reader._AdmittedParquetStream._check

    def counted(self, length):
        original(self, length)
        checked.append((self.tell(), length))

    monkeypatch.setattr(reader._AdmittedParquetStream, '_check', counted)
    assert reader.read_bounded_table(anchor, **settings, columns=['close'])['close'].to_pylist() == [12.]
    footer = reader.physical.ParquetFile((tmp_path / 'prices.parquet')).metadata
    future = footer.row_group(1)
    intervals = []
    for index in range(future.num_columns):
        col = future.column(index)
        start = col.dictionary_page_offset if col.has_dictionary_page else col.data_page_offset
        intervals.append((start, start + col.total_compressed_size))
    assert checked and all(length >= 0 and all(
        stop <= offset or offset + length <= start for start, stop in intervals)
        for offset, length in checked)


def test_mixed_group_is_rejected_before_column_io(tmp_path, monkeypatch):
    anchor, settings = _logical_case(tmp_path.resolve(), [20241231, 20250102], 2)
    monkeypatch.setattr(reader._AdmittedParquetStream, 'read', lambda *a: pytest.fail('market I/O'))
    with pytest.raises(reader.StrictDateBoundaryError, match='STRICT_MIXED_DATE_ROW_GROUP'):
        reader.read_bounded_table(anchor, **settings)


def test_pair_manifest_pointer_must_be_json_before_any_open(tmp_path, monkeypatch):
    anchor, settings = _logical_case(tmp_path.resolve(), [20241231, 20250102], 1)
    settings['expected_authority']['pair_manifest_path'] = str(tmp_path / 'prices.parquet')
    monkeypatch.setattr(reader, '_strict_source', lambda *a: pytest.fail('unexpected file open'))
    with pytest.raises(reader.StrictDateBoundaryError, match='BOUNDED_JSON_MANIFEST_REQUIRED'):
        reader.read_bounded_table(anchor, **settings)


def test_json_named_parquet_rejects_before_payload_read(tmp_path, monkeypatch):
    anchor, settings = _logical_case(tmp_path.resolve(), [20241231, 20250102], 1)
    reads = []

    class MisnamedSource(io.BytesIO):
        def read(self, length=-1):
            reads.append(length)
            return super().read(length)

    @contextmanager
    def misnamed(*args):
        yield MisnamedSource(b'PAR1do not read numeric payload')

    monkeypatch.setattr(reader, '_strict_source', misnamed)
    with pytest.raises(reader.StrictDateBoundaryError, match='BOUNDED_JSON_MANIFEST_REQUIRED'):
        reader.read_bounded_table(anchor, **settings)
    assert reads == [4]


def test_explicit_price_identity_cannot_override_authority(tmp_path, monkeypatch):
    anchor, settings = _logical_case(tmp_path.resolve(), [20241231, 20250102], 1)
    settings['expected_authority']['price_basis'] = 'RAW_VERIFIED'
    monkeypatch.setattr(reader, '_strict_source', lambda *a: pytest.fail('unexpected file open'))
    with pytest.raises(reader.StrictDateBoundaryError, match='BOUNDED_AUTHORITY_MISMATCH'):
        load_selector_ready_bounded(manifest_path=anchor, **settings, expected_price_basis='QFQ_ASOF')


def test_tampered_future_shard_preserves_development_hash(tmp_path, monkeypatch):
    manifest, settings = _proxy_case(tmp_path.resolve())
    paths = []
    original_open = reader._open_bounded_partition

    @contextmanager
    def observed(root, path, expected):
        paths.append(path.name)
        with original_open(root, path, expected) as stream:
            yield stream

    monkeypatch.setattr(reader, '_open_bounded_partition', observed)

    def output_sha():
        table = reader.read_bounded_table(manifest, **settings, **_enabled())
        output = pa.BufferOutputStream()
        with pa.ipc.new_stream(output, table.schema) as stream:
            stream.write_table(table)
        return hashlib.sha256(output.getvalue()).hexdigest()

    initial = output_sha()
    (tmp_path / '2025-01-02.parquet').write_bytes(b'broken future file')
    assert output_sha() == initial and set(paths) == {'2024-12-31.parquet'}
