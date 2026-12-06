import hashlib
from datetime import date, datetime
from pathlib import Path

import pyarrow as pa
import pytest

from ops import research_panel_logical as logical


DAY = date(2024, 7, 12)


def _write(path, days, *, dtype=pa.int32(), closes=None, codes=None, group_size=1, **kwargs):
    table = pa.table({
        'trade_date': pa.array(days, type=dtype),
        'ts_code': codes if codes is not None else ['000001.SZ'] * len(days),
        'close': closes if closes is not None else [10.0 + i for i in range(len(days))],
    })
    logical.physical.write_table(table, path, row_group_size=group_size, **kwargs)
    return table.schema


def _anchor(path, schema, blocks, **kwargs):
    path.write_bytes(logical.anchor_bytes(schema, blocks, rows=sum(x['rows'] for x in blocks), **kwargs))
    return path


@pytest.fixture
def spy_payload(monkeypatch):
    calls = []
    original = logical.physical.ParquetFile

    class SpyParquetFile:
        def __init__(self, source, *args, **kwargs):
            self.source = Path(getattr(source, 'name', source)) if not isinstance(source, pa.BufferReader) else None
            self.handle = original(source, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def read(self, *args, **kwargs):
            calls.append((self.source.name, 'all'))
            return self.handle.read(*args, **kwargs)

        def read_row_groups(self, groups, *args, **kwargs):
            calls.append((self.source.name, tuple(groups)))
            return self.handle.read_row_groups(groups, *args, **kwargs)

    monkeypatch.setattr(logical.physical, 'ParquetFile', SpyParquetFile)
    return calls


def _content_sha(table):
    out = pa.BufferOutputStream()
    with pa.ipc.new_stream(out, table.schema) as writer:
        writer.write_table(table)
    return hashlib.sha256(out.getvalue().to_pybytes()).hexdigest()


@pytest.mark.parametrize(('dtype', 'days'), [
    (pa.int32(), [20240711, 20240712, 20240715]),
    (pa.date32(), [date(2024, 7, 11), DAY, date(2024, 7, 15)]),
    (pa.string(), ['20240711', '20240712', '20240715']),
    (pa.string(), ['2024-07-11', '2024-07-12', '2024-07-15']),
])
@pytest.mark.parametrize('as_logical', [False, True])
def test_date_forms_produce_identical_exact_day_hash_without_future_reads(
    tmp_path, spy_payload, dtype, days, as_logical,
):
    path = tmp_path / 'days.parquet'
    schema = _write(path, days, dtype=dtype)
    source = _anchor(tmp_path / 'days.logical', schema, [logical.descriptor(path)]) if as_logical else path

    tables = [
        logical.read_strict_pit_table(
            source, start_date=value, as_of_date=value, columns=['trade_date', 'close']
        )
        for value in ('2024-07-12', 20240712, DAY)
    ]
    assert {table.num_rows for table in tables} == {1}
    assert len({_content_sha(table) for table in tables}) == 1
    assert tables[0].to_pylist() == [{'trade_date': days[1], 'close': 11.0}]
    assert spy_payload == [('days.parquet', (1,))] * 3


@pytest.mark.parametrize(('days', 'group_size', 'write_statistics', 'start', 'error'), [
    ([20240711, 20240711, 20240712, 20240715], 2, True, None, 'STRICT_MIXED_DATE_ROW_GROUP'),
    ([20240711, 20240712], 2, True, DAY, 'STRICT_MIXED_DATE_ROW_GROUP'),
    ([20240712], 1, False, None, 'STRICT_UNVERIFIED_DATE_STATS'),
    ([20240712, None], 2, True, None, 'STRICT_UNVERIFIED_DATE_STATS'),
])
def test_bad_group_stops_entire_read_before_payload(
    tmp_path, spy_payload, days, group_size, write_statistics, start, error,
):
    path = tmp_path / 'bad.parquet'
    _write(path, days, group_size=group_size, write_statistics=write_statistics)
    with pytest.raises(logical.StrictDateBoundaryError, match=error):
        logical.read_strict_pit_table(path, as_of_date=DAY, start_date=start)
    assert spy_payload == []


@pytest.mark.parametrize('value', ['2024-02-30', '2024-7-12', '20240712junk', True, datetime(2024, 7, 12)])
def test_invalid_input_is_rejected_before_opening_source(tmp_path, value):
    with pytest.raises(logical.StrictDateBoundaryError, match='STRICT_INVALID_DATE'):
        logical.read_strict_pit_table(tmp_path / 'does-not-exist', as_of_date=value)


def test_ambiguous_text_interval_is_not_a_certified_boundary(tmp_path, spy_payload):
    path = tmp_path / 'mixed.parquet'
    _write(path, ['20231231', '20240712', '2024-12-31'], dtype=pa.string(), group_size=3)
    with pytest.raises(logical.StrictDateBoundaryError, match='STRICT_UNVERIFIED_TEXT_DATE_RANGE'):
        logical.read_strict_pit_table(path, as_of_date=DAY)
    assert spy_payload == []


def test_logical_checks_every_footer_before_reading_any_block(tmp_path, spy_payload):
    left = tmp_path / 'uncertain.parquet'
    schema = _write(left, [20240712, 20240715], group_size=2)
    right = tmp_path / 'safe.parquet'
    _write(right, [20240712])
    source = _anchor(tmp_path / 'days.logical', schema, [logical.descriptor(right), logical.descriptor(left)])

    with pytest.raises(logical.StrictDateBoundaryError, match='STRICT_MIXED_DATE_ROW_GROUP'):
        logical.read_strict_pit_table(source, as_of_date=DAY, start_date=DAY)
    assert spy_payload == []


def test_block_date_type_drift_stops_before_payload(tmp_path, spy_payload):
    path = tmp_path / 'days.parquet'
    schema = _write(path, [20240712])
    other_schema = schema.set(0, pa.field('trade_date', pa.int64()))
    source = _anchor(tmp_path / 'days.logical', other_schema, [logical.descriptor(path)])

    with pytest.raises(logical.StrictDateBoundaryError, match='STRICT_BLOCK_DATE_TYPE_MISMATCH'):
        logical.read_strict_pit_table(source, as_of_date=DAY)
    assert spy_payload == []


def test_source_changed_after_footer_is_rejected_before_payload(tmp_path, spy_payload, monkeypatch):
    source, replacement = tmp_path / 'days.parquet', tmp_path / 'replacement.parquet'
    _write(source, [20240712])
    _write(replacement, [20240715])
    original = logical._strict_footer

    def replace_after_footer(path, expected):
        footer = original(path, expected)
        replacement.replace(path)
        return footer

    monkeypatch.setattr(logical, '_strict_footer', replace_after_footer)
    with pytest.raises(logical.StrictDateBoundaryError, match='STRICT_SOURCE_CHANGED_BEFORE_READ'):
        logical.read_strict_pit_table(source, as_of_date=DAY)
    assert spy_payload == []


def test_strict_prefix_preserves_overlay_upserts_scope_and_exclusions(tmp_path, spy_payload):
    base, delta = tmp_path / 'base.parquet', tmp_path / 'delta.parquet'
    schema = _write(base, [20240711, 20240712, 20240712, 20240715],
                    closes=[9., 10., 12., 100.], codes=['A', 'A', 'B', 'A'])
    _write(delta, [20240712, 20240712], closes=[11., 99.], codes=['A', 'C'])
    blocks = [logical.descriptor(base), logical.descriptor(delta, symbols=['A'])]
    source = _anchor(tmp_path / 'days.logical', schema, blocks, excluded_symbols=['B'])

    got = logical.read_strict_pit_table(source, as_of_date=DAY)
    assert got.to_pylist() == [
        {'ts_code': 'A', 'trade_date': 20240711, 'close': 9.},
        {'ts_code': 'A', 'trade_date': 20240712, 'close': 11.},
    ]
    assert spy_payload == [('delta.parquet', (0, 1)), ('base.parquet', (0, 1, 2))]

    legacy = logical.parquet.read_table(source, columns=['trade_date', 'close'])
    assert legacy.to_pylist()[-2:] == [
        {'trade_date': 20240715, 'close': 100.},
        {'trade_date': 20240712, 'close': 11.},
    ]
