"""Original panel's explicit Arrow block reader; no collector or global patch.

Ordinary Parquet remains unchanged. Logical anchors fail in unadapted Parquet
readers instead of masquerading as an empty successful panel.
"""
import base64
import hashlib
import io
import json
import os
import re
import stat
from contextlib import closing, contextmanager
from datetime import date, datetime
from numbers import Integral
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as physical

MAGIC = b'V4_LOGICAL_PANEL_V1\n'
SCHEMA = 'v4.original_panel.arrow_blocks.v1'
BOUNDED_PARTITION_SCHEMA = 'v4.research_panel.pre_open_partitions.v1'
AUTHORIZED_PROXY_BASIS = 'OWNER_AUTHORIZED_QFQ_ASOF_20261204_PRAGMATIC_PROXY'
AUTHORIZED_PROXY_ANCHOR = date(2026, 12, 4)
AUTHORIZED_PROXY_CUTOFF = date(2024, 12, 31)
AUTHORIZED_PROXY_AUTHORITY = {
    'pair_id': 'ca261673ef530969364a981d768e550c688d9694d8dd3e6baf16030248a60353',
    'pair_manifest_sha256': 'c67348b4aa8aa35e3a81ec52d6aa6df041f5d52eb29635bc39815ae8e4f6f045',
    'generation_id': 'fedc61d47d5f09e5d2a31c3f469d9fe8dfcd967317c3d96afc4af234f750c2c2',
    'source_selector_manifest_sha256': 'a1704e0434034570ae56bbaf908e6a927f915a273935abdb6f9350561e00a0dc',
}
KEYS = ['ts_code', 'trade_date']
META = b'a_share_qfq_contract_v1'
DISPLAY = {
    'user_v1_hold_yesterday_keyline_display_asof': ['user_v1_hold_yesterday_keyline_daily'],
    'user_v1_break_yesterday_keyline_display_asof': ['user_v1_break_yesterday_keyline_daily'],
    'user_v1_sell_signal_display_asof': ['user_v1_break_yesterday_keyline_daily',
        'user_v1_white_yellow_death_cross', 'user_v1_break_prev_low'],
}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stamp(path):
    p = Path(path)
    if not p.is_absolute() or '..' in p.parts or p.resolve() != p or p.is_symlink():
        raise ValueError('LOGICAL_UNSAFE_SOURCE:' + str(p))
    return _file_identity(p.stat())


def _file_identity(s):
    return dict(device=s.st_dev, inode=s.st_ino, size=s.st_size, mtime_ns=s.st_mtime_ns)


def is_logical(path):
    if not isinstance(path, (str, Path)):
        return False
    with Path(path).open('rb') as stream:
        return stream.read(len(MAGIC)) == MAGIC


def anchor_bytes(schema, blocks, *, rows, excluded_symbols=(), projection=None):
    value = dict(schema_version=SCHEMA, arrow_schema=base64.b64encode(schema.serialize()).decode(),
        blocks=blocks, rows=rows, excluded_symbols=sorted(excluded_symbols), projection=projection or {})
    return MAGIC + json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode() + b'\n'


def descriptor(path, *, sha256=None, symbols=None, key_rows=None):
    path = Path(path)
    result = dict(path=str(path), sha256=sha256 or digest(path), stat=stamp(path),
                  rows=physical.ParquetFile(path).metadata.num_rows,
                  row_groups=physical.ParquetFile(path).num_row_groups)
    if symbols is not None:
        result['symbols'] = sorted(symbols)
    if key_rows is not None:
        result['key_rows'] = key_rows
    meta = (physical.read_schema(path).metadata or {}).get(META)
    if meta:
        contract = json.loads(meta)
        result['metadata_refs'] = [dict(path=contract['generation_manifest_path'],
            sha256=digest(contract['generation_manifest_path']))]
        if contract.get('adjustment_snapshot'):
            result['metadata_refs'].append(contract['adjustment_snapshot'])
    return result


def closure(path):
    if not is_logical(path):
        return []
    return LogicalFile(path).blocks


def _key_filters(filters):
    if filters is None or isinstance(filters, ds.Expression):
        return None
    groups = filters if filters and isinstance(filters[0], list) else [filters]
    # Only keys can be pushed ahead of UPSERT resolution. A revised value can
    # fail a business predicate while its superseded old value passes it.
    selected = [[term for term in group if term[0] in KEYS] for group in groups]
    return selected if all(selected) else None


def _keys(table):
    return list(zip(table['ts_code'].to_pylist(), table['trade_date'].to_pylist()))


class StrictDateBoundaryError(ValueError):
    """A requested date range cannot be proven by the selected Reader."""


def _calendar_day(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, Integral) and not isinstance(value, bool):
        value = str(value)
    if isinstance(value, str) and value.isascii():
        if len(value) == 8 and value.isdecimal():
            value = f'{value[:4]}-{value[4:6]}-{value[6:]}'
        if len(value) == 10:
            try:
                day = date.fromisoformat(value)
                if value == day.isoformat():
                    return day
            except ValueError:
                pass
    raise StrictDateBoundaryError(f'STRICT_INVALID_DATE:{value!r}')


def _is_text_date(dtype):
    return pa.types.is_string(dtype) or pa.types.is_large_string(dtype)


def _physical_date(day, dtype, *, compact_text=True):
    iso = day.isoformat()
    if pa.types.is_integer(dtype):
        value = int(iso.replace('-', ''))
    elif pa.types.is_date(dtype):
        value = day
    elif _is_text_date(dtype):
        value = iso.replace('-', '') if compact_text else iso
    else:
        raise StrictDateBoundaryError(f'STRICT_UNSUPPORTED_DATE_TYPE:{dtype}')
    try:
        return pa.scalar(value, type=dtype).as_py()
    except (OverflowError, pa.ArrowException) as exc:
        raise StrictDateBoundaryError(f'STRICT_DATE_TYPE_MISMATCH:{dtype}:{iso}') from exc


@contextmanager
def _strict_source(path, expected):
    with Path(path).open('rb', buffering=0) as stream:
        if _file_identity(os.fstat(stream.fileno())) != expected:
            raise StrictDateBoundaryError('STRICT_SOURCE_CHANGED_BEFORE_READ')
        yield stream
        if _file_identity(os.fstat(stream.fileno())) != expected or stamp(path) != expected:
            raise StrictDateBoundaryError('STRICT_SOURCE_CHANGED_DURING_READ')


def _read_strict_footer(stream, size):
    # Arrow may prefetch the tail of an ordinary Parquet file, including
    # nearby column chunks. Expose only the length-delimited footer for
    # planning, then use the same metadata to open the admitted payload.
    if size < 12 or stream.read(4) != b'PAR1':
        raise StrictDateBoundaryError('STRICT_INVALID_PARQUET_HEADER')
    stream.seek(-8, 2)
    trailer = stream.read(8)
    length = int.from_bytes(trailer[:4], 'little')
    if trailer[4:] != b'PAR1' or not 0 < length <= size - 12:
        raise StrictDateBoundaryError('STRICT_INVALID_PARQUET_FOOTER')
    stream.seek(-8 - length, 2)
    footer = stream.read(length)
    if len(footer) != length:
        raise StrictDateBoundaryError('STRICT_TRUNCATED_PARQUET_FOOTER')
    return physical.read_metadata(pa.BufferReader(b'PAR1' + footer + trailer))


def _strict_footer(path, expected):
    with _strict_source(path, expected) as stream:
        return _read_strict_footer(stream, expected['size'])


def _strict_row_groups(metadata, start, as_of, *, expected_type=None):
    schema = metadata.schema.to_arrow_schema()
    column_index = schema.get_field_index('trade_date')
    if column_index < 0:
        raise StrictDateBoundaryError('STRICT_MISSING_OR_AMBIGUOUS_TRADE_DATE')
    dtype = schema.field(column_index).type
    if expected_type is not None and dtype != expected_type:
        raise StrictDateBoundaryError(f'STRICT_BLOCK_DATE_TYPE_MISMATCH:{expected_type}:{dtype}')
    upper = _physical_date(as_of, dtype)
    lower = _physical_date(start, dtype) if start is not None else None
    leaves = [
        index for index in range(metadata.num_columns)
        if metadata.schema.column(index).path == 'trade_date'
    ]
    if len(leaves) != 1:
        raise StrictDateBoundaryError('STRICT_MISSING_OR_AMBIGUOUS_TRADE_DATE_LEAF')
    groups = []
    for index in range(metadata.num_row_groups):
        group = metadata.row_group(index)
        if not group.num_rows:
            continue
        stats = group.column(leaves[0]).statistics
        if (stats is None or not stats.has_min_max or not stats.has_null_count
                or stats.null_count != 0 or stats.num_values != group.num_rows):
            raise StrictDateBoundaryError(f'STRICT_UNVERIFIED_DATE_STATS:row_group={index}')
        minimum, maximum = stats.min, stats.max
        if _is_text_date(dtype):
            # A textual interval covering more than one year can conceal a mix
            # of compact and ISO dates. The footer cannot prove such an interval.
            if (not isinstance(minimum, str) or not isinstance(maximum, str)
                    or len(minimum) != len(maximum) or minimum[:4] != maximum[:4]):
                raise StrictDateBoundaryError(f'STRICT_UNVERIFIED_TEXT_DATE_RANGE:row_group={index}')
            compact = len(minimum) == 8
            upper = _physical_date(as_of, dtype, compact_text=compact)
            lower = _physical_date(start, dtype, compact_text=compact) if start is not None else None
        else:
            compact = True
        if (minimum != _physical_date(_calendar_day(minimum), dtype, compact_text=compact)
                or maximum != _physical_date(_calendar_day(maximum), dtype, compact_text=compact)
                or minimum > maximum):
            raise StrictDateBoundaryError(f'STRICT_INVALID_DATE_STATS:row_group={index}')
        if minimum > upper or (lower is not None and maximum < lower):
            continue
        if maximum > upper or (lower is not None and minimum < lower):
            raise StrictDateBoundaryError(f'STRICT_MIXED_DATE_ROW_GROUP:row_group={index}')
        groups.append(index)
    return groups


def _admitted_column_intervals(footer, allowed_groups, file_size):
    """Build verified compressed-chunk byte ranges from the admitted Footer."""
    allowed = set(allowed_groups)
    ranges = []
    end_of_data = file_size - 8 - footer.serialized_size
    for row_number in range(footer.num_row_groups):
        group = footer.row_group(row_number)
        for column_number in range(group.num_columns):
            column = group.column(column_number)
            start = column.dictionary_page_offset if column.has_dictionary_page else column.data_page_offset
            end = start + column.total_compressed_size if isinstance(start, int) else None
            if (not isinstance(start, int) or end is None or not 4 <= start < end <= end_of_data
                    or column.file_path):
                raise StrictDateBoundaryError('BOUNDED_UNVERIFIED_COLUMN_OFFSETS')
            ranges.append((start, end, row_number in allowed))
    intervals = []
    previous_end = 0
    for start, end, admitted in sorted(ranges):
        if start < previous_end:
            raise StrictDateBoundaryError('BOUNDED_OVERLAPPING_COLUMN_OFFSETS')
        previous_end = end
        if admitted:
            if intervals and intervals[-1][1] == start:
                intervals[-1] = (intervals[-1][0], end)
            else:
                intervals.append((start, end))
    return intervals


class _AdmittedParquetStream(io.RawIOBase):
    """Reject any read outside admitted compressed chunks before source I/O."""

    def __init__(self, source, intervals):
        self.source = source
        self.intervals = intervals

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.source.tell()

    def seek(self, offset, origin=os.SEEK_SET):
        return self.source.seek(offset, origin)

    def _check(self, length):
        start = self.tell()
        if length != 0 and (length < 0 or not any(
                stop >= start + length and lower <= start for lower, stop in self.intervals)):
            raise StrictDateBoundaryError('BOUNDED_READ_OUTSIDE_ADMITTED_CHUNKS')

    def read(self, size=-1):
        self._check(size)
        return self.source.read(size)

    def readinto(self, buffer):
        self._check(len(buffer))
        return self.source.readinto(buffer)


class LogicalFile:
    def __init__(self, path):
        self.path = Path(path)
        self.anchor_stat = stamp(self.path)
        with self.path.open('rb', buffering=0) as stream:
            if stream.read(len(MAGIC)) != MAGIC:
                raise ValueError('LOGICAL_MAGIC_REQUIRED')
            self.value = json.loads(stream.read())
        if self.value.get('schema_version') != SCHEMA:
            raise ValueError('LOGICAL_SCHEMA_UNKNOWN')
        self.schema_arrow = pa.ipc.read_schema(pa.BufferReader(base64.b64decode(self.value['arrow_schema'])))
        self.blocks = self.value['blocks']
        if not self.blocks or len({b['path'] for b in self.blocks}) != len(self.blocks):
            raise ValueError('LOGICAL_BLOCK_SCOPE_INVALID')
        self._files = {}
        self.groups = []
        for index, block in enumerate(self.blocks):
            self.groups.extend((index, group) for group in range(block['row_groups']))
        self.num_row_groups = len(self.groups)
        self.metadata = SimpleNamespace(num_rows=self.value['rows'], num_row_groups=self.num_row_groups,
            metadata=self.schema_arrow.metadata,
            row_group=self._row_group_metadata)
        self.schema = self.schema_arrow

    def _check(self, block):
        if stamp(block['path']) != block['stat'] or stamp(self.path) != self.anchor_stat:
            raise ValueError('LOGICAL_BLOCK_CHANGED:' + block['path'])

    @contextmanager
    def _file(self,index, *, date_footer=None, admitted_intervals=None):
        # A request owns this handle. Never cache handles across blocks or
        # close another thread's reader through a shared LRU.
        self._check(self.blocks[index])
        block = self.blocks[index]
        try:
            if date_footer is None:
                with closing(physical.ParquetFile(block['path'])) as handle:
                    yield handle
            else:
                with _strict_source(block['path'], block['stat']) as stream:
                    source = stream if admitted_intervals is None else _AdmittedParquetStream(
                        stream, admitted_intervals)
                    with closing(physical.ParquetFile(source, metadata=date_footer, pre_buffer=False)) as handle:
                        yield handle
        finally:
            self._check(block)

    def _row_group_metadata(self,index):
        block,group=self.groups[index]
        with self._file(block) as handle:
            return handle.metadata.row_group(group)

    def _align(self,table,names):
        fields=[self.schema_arrow.field(name) for name in names]
        arrays=[table[name].cast(field.type) if name in table.column_names else pa.nulls(len(table),type=field.type)
                for name,field in zip(names,fields)]
        return pa.Table.from_arrays(arrays,schema=pa.schema(fields,metadata=self.schema_arrow.metadata))

    def _project(self, table):
        schema = self.schema_arrow
        target = self.value.get('projection', {}).get('asof_date')
        if target is not None:
            codes = table['ts_code'].to_pylist()
            dates = table['trade_date'].to_pylist()
            for name, deps in DISPLAY.items():
                if name not in table.column_names or not all(dep in table.column_names for dep in deps):
                    continue
                old = table[name].to_pylist()
                data = {dep: table[dep].to_pylist() for dep in deps}
                values = []
                for i, (code, day) in enumerate(zip(codes, dates)):
                    if (not isinstance(code, str) or not (len(code) == 9 and code[-2:] in {'SZ','SH','BJ'})
                            or code in self.value.get('projection', {}).get('skip_symbols', [])):
                        values.append(old[i]); continue
                    today = int(day) == int(target)
                    first = data[deps[0]][i] == 1
                    value = today and first
                    if name == 'user_v1_sell_signal_display_asof':
                        value = value or data[deps[1]][i] == 1 or data[deps[2]][i] == 1
                    values.append(int(value))
                table = table.set_column(table.schema.get_field_index(name), schema.field(name), pa.array(values, type=schema.field(name).type))
            lineage = self.value.get('projection', {}).get('raw_lineage', {})
            if 'raw_source_ref_sha256' in table.column_names and 'raw_source_role' in table.column_names:
                values = [lineage.get(c, {}).get(r, previous) for c, r, previous in zip(codes,
                    table['raw_source_role'].to_pylist(), table['raw_source_ref_sha256'].to_pylist())]
                name = 'raw_source_ref_sha256'
                table = table.set_column(table.schema.get_field_index(name), schema.field(name), pa.array(values, type=schema.field(name).type))
        return table.replace_schema_metadata(schema.metadata)

    @staticmethod
    def _scope(table, block):
        # symbols is already the block's advertised key scope for pruning.
        # Enforce the same scope for unfiltered and streaming reads as well.
        if block.get('symbols') is not None:
            codes = table['ts_code']
            if pa.types.is_dictionary(codes.type):
                codes = pc.cast(codes, codes.type.value_type)
            table = table.filter(pc.is_in(codes, value_set=pa.array(block['symbols'], type=codes.type)))
        return table

    def _columns(self, columns, filters):
        selected = list(self.schema_arrow.names if columns is None else columns)
        needed = list(dict.fromkeys([*KEYS, *selected]))
        for name in selected:
            needed.extend(d for d in DISPLAY.get(name, []) if d in self.schema_arrow.names and d not in needed)
        if 'raw_source_ref_sha256' in selected and 'raw_source_role' in self.schema_arrow.names:
            needed.append('raw_source_role')
        if filters is not None and not isinstance(filters, ds.Expression):
            groups = filters if isinstance(filters[0], list) else [filters]
            needed.extend(term[0] for group in groups for term in group)
        elif isinstance(filters, ds.Expression):
            # Arrow Expressions do not expose their referenced fields. Explicit
            # consumer projections should use DNF filters to retain pruning.
            needed = list(self.schema_arrow.names)
        for name in list(needed):
            needed.extend(d for d in DISPLAY.get(name, []) if d in self.schema_arrow.names and d not in needed)
        return selected, list(dict.fromkeys(needed))

    def read(self, columns=None, filters=None, **kwargs):
        return self._read(columns, filters)

    def _read_strict(self, columns, start, as_of, *, enforce_byte_ranges=False):
        date_index = self.schema_arrow.get_field_index('trade_date')
        if date_index < 0:
            raise StrictDateBoundaryError('STRICT_MISSING_OR_AMBIGUOUS_LOGICAL_TRADE_DATE')
        date_type = self.schema_arrow.field(date_index).type
        row_group_plan = {}
        # Finish footer checks across the entire logical panel before reading
        # any block payload, including an earlier otherwise eligible block.
        for index, block in enumerate(self.blocks):
            self._check(block)
            footer = _strict_footer(block['path'], block['stat'])
            groups = _strict_row_groups(footer, start, as_of, expected_type=date_type)
            if groups:
                intervals = _admitted_column_intervals(footer, groups, block['stat']['size']) if (
                    enforce_byte_ranges) else None
                row_group_plan[index] = (groups, footer, intervals)
        return self._read(columns, None, row_group_plan=row_group_plan)

    def _read(self, columns, filters, *, row_group_plan=None):
        if isinstance(filters,list) and not filters:filters=None
        selected, needed = self._columns(columns, filters)
        key_filters = _key_filters(filters)
        key_expression = physical.filters_to_expression(key_filters) if key_filters else None
        excluded = set(self.value.get('excluded_symbols', []))
        tables, seen = [], set()
        requested_symbols = None
        if key_filters and len(key_filters) == 1:
            for key, op, value in key_filters[0]:
                if key == 'ts_code' and op in ('=', '==', 'in'):
                    requested_symbols = {value} if op != 'in' else set(value)
        for index in range(len(self.blocks) - 1, -1, -1):
            block = self.blocks[index]
            if requested_symbols is not None and block.get('symbols') is not None and not requested_symbols.intersection(block['symbols']):
                continue
            self._check(block)
            group_ids = date_footer = intervals = None
            if row_group_plan is not None:
                if index not in row_group_plan:
                    continue
                group_ids, date_footer, intervals = row_group_plan[index]
            elif requested_symbols is not None and block.get('key_rows'):
                group_ids = sorted({g for c in requested_symbols for g in block['key_rows'].get(c, [])})
            file_args = {} if intervals is None else {'admitted_intervals': intervals}
            with self._file(index, date_footer=date_footer, **file_args) as f:
                table = f.read_row_groups(group_ids, columns=needed) if group_ids is not None else f.read(columns=needed)
            table = self._scope(self._align(table,needed), block)
            if key_expression is not None:
                table = table.filter(key_expression)
            keys = _keys(table)
            keep = [key not in seen and key[0] not in excluded for key in keys]
            if len(keys) != len(set(keys)):
                raise ValueError('LOGICAL_DUPLICATE_KEYS_IN_BLOCK:' + block['path'])
            seen.update(keys)
            table = table.filter(pa.array(keep, type=pa.bool_()))
            tables.append(self._project(table))
            self._check(block)
        if not tables:
            return pa.Table.from_batches([], schema=pa.schema([self.schema_arrow.field(c) for c in selected], metadata=self.schema_arrow.metadata))
        table = pa.concat_tables(list(reversed(tables)))
        if filters is not None:
            table = table.filter(physical.filters_to_expression(filters))
        return table.select(selected).replace_schema_metadata(self.schema_arrow.metadata)

    def iter_batches(self, batch_size=65536, columns=None, **kwargs):
        selected, needed = self._columns(columns, None)
        latest = {}
        # Only overlay keys are indexed. The full historical base is streamed
        # once, never reread once per stock or assembled into a full DataFrame.
        for index in range(1,len(self.blocks)):
            with self._file(index) as handle:
                for batch in handle.iter_batches(columns=KEYS,batch_size=batch_size):
                    table=self._scope(pa.Table.from_batches([batch]),self.blocks[index])
                    latest.update((key,index)for key in _keys(table))
        excluded=set(self.value.get('excluded_symbols',[]))
        for index in range(len(self.blocks)):
            with self._file(index) as handle:
                for batch in handle.iter_batches(columns=needed,batch_size=batch_size):
                    table=self._scope(self._align(pa.Table.from_batches([batch]),needed),self.blocks[index])
                    keep=[latest.get(key,index)==index and key[0]not in excluded for key in _keys(table)]
                    table=self._project(table.filter(pa.array(keep,type=pa.bool_()))).select(selected)
                    yield from table.to_batches(max_chunksize=batch_size)


class _Parquet:
    def __init__(self):
        self.cache = {}
    def __getattr__(self, name):
        return getattr(physical, name)
    def ParquetFile(self, source, *args, **kwargs):
        if not is_logical(source):
            return physical.ParquetFile(source, *args, **kwargs)
        path = str(source)
        old = self.cache.get(path)
        if old is None or stamp(source) != old.anchor_stat:
            if len(self.cache) >= 4:
                self.cache.pop(next(iter(self.cache)))
            self.cache[path] = LogicalFile(source)
        return self.cache[path]
    def read_table(self, source, *, columns=None, filters=None, **kwargs):
        if is_logical(source):
            return self.ParquetFile(source).read(columns=columns, filters=filters, **kwargs)
        return physical.read_table(source, columns=columns, filters=filters, **kwargs)
    def read_schema(self, source, **kwargs):
        return self.ParquetFile(source).schema_arrow
    def read_metadata(self, source, **kwargs):
        return self.ParquetFile(source).metadata


parquet = _Parquet()


def read_frame(path, **kwargs):
    if kwargs.get('filters') == []: kwargs['filters'] = None
    return parquet.read_table(path, **kwargs).to_pandas()


def read_strict_pit_table(source, *, as_of_date, start_date=None, columns=None):
    """Read only whole row groups within [start_date, as_of_date], inclusive.

    Omit the start date for a historical prefix. This checks the physical date
    boundary only. The caller must verify source provenance and PIT eligibility.
    """
    as_of = _calendar_day(as_of_date)
    start = _calendar_day(start_date) if start_date is not None else None
    if start is not None and start > as_of:
        raise StrictDateBoundaryError('STRICT_INVERTED_DATE_RANGE')
    path = Path(source).absolute()
    before = stamp(path)
    with _strict_source(path, before) as stream:
        # Do not sample bytes past the four-byte Parquet signature.
        prefix = stream.read(4)
    if prefix == MAGIC[:4]:
        return LogicalFile(path)._read_strict(columns, start, as_of)
    if prefix != b'PAR1':
        raise StrictDateBoundaryError('STRICT_UNKNOWN_FILE_FORMAT')
    footer = _strict_footer(path, before)
    groups = _strict_row_groups(footer, start, as_of)
    if not groups:
        schema = footer.schema.to_arrow_schema()
        if columns is not None:
            schema = pa.schema([schema.field(name) for name in columns], metadata=schema.metadata)
        return pa.Table.from_batches([], schema=schema)
    with _strict_source(path, before) as stream:
        with closing(physical.ParquetFile(stream, metadata=footer)) as handle:
            return handle.read_row_groups(groups, columns=columns)


def _sha256_text(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _unique_json_keys(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise StrictDateBoundaryError('BOUNDED_DUPLICATE_MANIFEST_KEY')
    return value


def _partition_path(value, first, last):
    if not isinstance(value, str) or '\\' in value:
        raise StrictDateBoundaryError('BOUNDED_UNSAFE_PARTITION_PATH')
    path = Path(value)
    if (path.is_absolute() or value != path.as_posix() or '..' in path.parts
            or path.suffix != '.parquet'):
        raise StrictDateBoundaryError('BOUNDED_UNSAFE_PARTITION_PATH')
    date_pattern = r'\d{4}-\d{2}-\d{2}(?:\.\.\d{4}-\d{2}-\d{2})?'
    tags = [part.removeprefix('trade_date=') for part in path.parts[:-1]
            if part.startswith('trade_date=')]
    if re.fullmatch(date_pattern, path.stem):
        tags.append(path.stem)
    expected = first.isoformat() if first == last else f'{first.isoformat()}..{last.isoformat()}'
    if not tags or any(tag.replace('_to_', '..') != expected for tag in tags):
        raise StrictDateBoundaryError('BOUNDED_PARTITION_PATH_DATE_MISMATCH')
    return path


@contextmanager
def _open_bounded_partition(root, path, expected):
    # Keep the admitted relative path under the manifest's root even if a
    # directory is replaced between metadata validation and a file open.
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, dir_flags)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, dir_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path.name, flags, dir_fd=directory)
        with os.fdopen(fd, 'rb', buffering=0) as stream:
            source_stat = os.fstat(stream.fileno())
            if not stat.S_ISREG(source_stat.st_mode) or _file_identity(source_stat) != expected:
                raise StrictDateBoundaryError('BOUNDED_PARTITION_CHANGED_BEFORE_READ')
            yield stream
            if _file_identity(os.fstat(stream.fileno())) != expected:
                raise StrictDateBoundaryError('BOUNDED_PARTITION_CHANGED_DURING_READ')
    finally:
        os.close(directory)


def _bounded_manifest(path, expected_sha, identity):
    with _strict_source(path, stamp(path)) as stream:
        raw = stream.read()
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise StrictDateBoundaryError('BOUNDED_MANIFEST_SHA_MISMATCH')
    try:
        manifest = json.loads(raw, object_pairs_hook=_unique_json_keys)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise StrictDateBoundaryError('BOUNDED_INVALID_MANIFEST') from exc
    if not isinstance(manifest, dict) or manifest.get('schema_version') != BOUNDED_PARTITION_SCHEMA:
        raise StrictDateBoundaryError('BOUNDED_MANIFEST_SCHEMA_REQUIRED')
    if any(manifest.get(key) != value for key, value in identity.items()):
        raise StrictDateBoundaryError('BOUNDED_AUTHORITY_MISMATCH')
    return manifest


def _bounded_plan(manifest, lower, upper):
    partitions = manifest.get('partitions')
    if not isinstance(partitions, list) or not partitions:
        raise StrictDateBoundaryError('BOUNDED_PARTITIONS_REQUIRED')
    seen, allowed = set(), []
    for item in partitions:
        if not isinstance(item, dict) or not _sha256_text(item.get('sha256')):
            raise StrictDateBoundaryError('BOUNDED_INVALID_PARTITION')
        first = _calendar_day(item.get('min_trade_date'))
        last = _calendar_day(item.get('max_trade_date'))
        path = _partition_path(item.get('path'), first, last)
        if first > last or path in seen:
            raise StrictDateBoundaryError('BOUNDED_INVALID_PARTITION_RANGE_OR_PATH')
        seen.add(path)
        if first > upper or (lower is not None and last < lower):
            continue
        if last > upper or (lower is not None and first < lower):
            raise StrictDateBoundaryError('BOUNDED_MIXED_PARTITION')
        allowed.append((path, first, last, item['sha256']))
    if not allowed:
        raise StrictDateBoundaryError('BOUNDED_NO_ADMITTED_PARTITIONS')
    return allowed


def read_bounded_partition_table(
    manifest_path, *, max_trade_date, expected_manifest_sha256, expected_generation,
    expected_run_id, expected_price_basis, start_date=None, columns=None,
    expected_authority=None, allow_authorized_proxy_anchor=False, authorized_proxy_basis=None,
):
    """Use a separately pinned owner manifest before opening any partition.

    Manifest paths are relative to the manifest directory. A partition path
    must encode its exact day or inclusive ISO date interval, either as a
    `trade_date=...` directory or a date-named Parquet file. A legacy logical
    anchor or a row-group-only date proof is not a partition manifest.
    """
    upper = _calendar_day(max_trade_date)
    lower = _calendar_day(start_date) if start_date is not None else None
    if lower is not None and lower > upper:
        raise StrictDateBoundaryError('BOUNDED_INVERTED_DATE_RANGE')
    identity = dict(generation_id=expected_generation, run_id=expected_run_id,
                    price_basis=expected_price_basis)
    if not _sha256_text(expected_manifest_sha256) or any(
            not isinstance(value, str) or not value.strip() for value in identity.values()):
        raise StrictDateBoundaryError('BOUNDED_EXPECTED_AUTHORITY_REQUIRED')
    if expected_price_basis not in ('RAW_VERIFIED', 'QFQ_ASOF'):
        raise StrictDateBoundaryError('BOUNDED_UNSUPPORTED_PRICE_BASIS')
    path = Path(manifest_path).absolute()
    if path.suffix != '.json':
        raise StrictDateBoundaryError('BOUNDED_JSON_MANIFEST_REQUIRED')
    manifest = _bounded_manifest(path, expected_manifest_sha256, identity)
    root = path.parent
    proxy_metadata = _proxy_disclosure(
        manifest, expected_authority, expected_price_basis, upper,
        allow_authorized_proxy_anchor, authorized_proxy_basis)
    allowed = _bounded_plan(manifest, lower, upper)
    # Validate only the admitted paths. Disjoint future shards are not
    # resolved, stat'ed, hashed or opened and their existence is irrelevant.
    bindings = [(*entry, stamp(root / entry[0])) for entry in allowed]
    planned = []
    for relative, first, last, sha, expected in bindings:
        with _open_bounded_partition(root, relative, expected) as stream:
            footer = _read_strict_footer(stream, expected['size'])
        groups = _strict_row_groups(footer, first, last)
        if not groups or len(groups) != footer.num_row_groups:
            raise StrictDateBoundaryError('BOUNDED_PARTITION_DATES_CONTRADICT_MANIFEST')
        planned.append((relative, sha, expected, footer, groups))
    tables = []
    for relative, sha, expected, footer, groups in planned:
        with _open_bounded_partition(root, relative, expected) as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
                raise StrictDateBoundaryError('BOUNDED_PARTITION_SHA_MISMATCH')
            stream.seek(0)
            with closing(physical.ParquetFile(stream, metadata=footer)) as handle:
                tables.append(handle.read_row_groups(groups, columns=columns))
    return _attach_proxy_disclosure(pa.concat_tables(tables), proxy_metadata)


def _proxy_disclosure(identity, expected_authority, price_basis, upper, enabled, label):
    if enabled is not True and label is not None:
        raise StrictDateBoundaryError('BOUNDED_UNSUPPORTED_PRICE_BASIS')
    anchor = _calendar_day(identity.get('price_adjustment_asof')) if price_basis == 'QFQ_ASOF' else None
    if enabled is not True:
        if anchor is not None and anchor > upper:
            raise StrictDateBoundaryError('BOUNDED_ADJUSTMENT_AFTER_CUTOFF')
        return {}
    if label != AUTHORIZED_PROXY_BASIS:
        raise StrictDateBoundaryError('BOUNDED_UNSUPPORTED_PRICE_BASIS')
    if (price_basis != 'QFQ_ASOF' or anchor != AUTHORIZED_PROXY_ANCHOR
            or upper > AUTHORIZED_PROXY_CUTOFF
            or not isinstance(expected_authority, dict)
            or any(identity.get(key) != value or expected_authority.get(key) != value
                   for key, value in AUTHORIZED_PROXY_AUTHORITY.items())):
        raise StrictDateBoundaryError('BOUNDED_AUTHORIZED_PROXY_AUTHORITY_MISMATCH')
    return {
        b'POOL_AND_PRICE_BASIS': label.encode(),
        b'qfq_anchor_date': anchor.isoformat().encode(),
        b'pit_certified': b'false',
        b'historical_st': b'SNAPSHOT_NON_ST_DISCLOSED',
    }


def _attach_proxy_disclosure(table, disclosure):
    return table.replace_schema_metadata({**(table.schema.metadata or {}), **disclosure}) if disclosure else table


def _read_bounded_logical(path, expected_authority, expected_selector_sha, upper, lower,
                          columns, allow_authorized_proxy_anchor, authorized_proxy_basis,
                          expected_price_basis):
    if (not isinstance(expected_authority, dict)
            or not _sha256_text(expected_authority.get('pair_manifest_sha256'))
            or not _sha256_text(expected_selector_sha)
            or not isinstance(expected_authority.get('pair_manifest_path'), (str, Path))):
        raise StrictDateBoundaryError('BOUNDED_EXPECTED_AUTHORITY_REQUIRED')
    pair_path = Path(expected_authority['pair_manifest_path']).absolute()
    if pair_path.suffix != '.json':
        raise StrictDateBoundaryError('BOUNDED_JSON_MANIFEST_REQUIRED')
    if allow_authorized_proxy_anchor is True:
        if (any(expected_authority.get(k) != v for k, v in AUTHORIZED_PROXY_AUTHORITY.items())
                or pair_path.name != AUTHORIZED_PROXY_AUTHORITY['pair_id'] + '.json'):
            raise StrictDateBoundaryError('BOUNDED_AUTHORIZED_PROXY_AUTHORITY_MISMATCH')
    with _strict_source(pair_path, stamp(pair_path)) as source:
        prefix = source.read(4)
        if not prefix.lstrip().startswith(b'{'):
            raise StrictDateBoundaryError('BOUNDED_JSON_MANIFEST_REQUIRED')
        pair_raw = prefix + source.read()
    pair_sha = hashlib.sha256(pair_raw).hexdigest()
    if pair_sha != expected_authority['pair_manifest_sha256']:
        raise StrictDateBoundaryError('BOUNDED_MANIFEST_SHA_MISMATCH')
    pair = json.loads(pair_raw, object_pairs_hook=_unique_json_keys)
    role = pair.get('roles', {}).get('selector', {})
    profile = pair.get('identity', {})
    basis = profile.get('market_basis', {}).get('A', {})
    if (pair.get('schema') != 'v4.immutable_pair.v1'
            or pair.get('id') != expected_authority.get('pair_id') or role.get('path') != str(path)
            or role.get('sha256') != expected_selector_sha
            or expected_selector_sha != expected_authority.get('source_selector_manifest_sha256')
            or profile.get('generation_id') != expected_authority.get('generation_id')
            or basis.get('price_basis') not in ('QFQ_ASOF', 'RAW_VERIFIED')
            or (expected_price_basis is not None and basis.get('price_basis') != expected_price_basis)):
        raise StrictDateBoundaryError('BOUNDED_AUTHORITY_MISMATCH')
    declared = dict(pair_id=pair['id'], pair_manifest_sha256=pair_sha,
                    source_selector_manifest_sha256=role['sha256'], generation_id=profile['generation_id'],
                    price_adjustment_asof=basis.get('asof_date'))
    disclosure = _proxy_disclosure(declared, expected_authority, basis['price_basis'], upper,
                                   allow_authorized_proxy_anchor, authorized_proxy_basis)
    observed = stamp(path)
    with _strict_source(path, observed) as source:
        if source.read(4) != MAGIC[:4] or source.read(len(MAGIC) - 4) != MAGIC[4:]:
            raise StrictDateBoundaryError('BOUNDED_MANIFEST_SCHEMA_REQUIRED')
        if hashlib.sha256(MAGIC + source.read()).hexdigest() != expected_selector_sha:
            raise StrictDateBoundaryError('BOUNDED_MANIFEST_SHA_MISMATCH')
    logical = LogicalFile(path)
    if logical.anchor_stat != observed:
        raise StrictDateBoundaryError('BOUNDED_MANIFEST_CHANGED')
    root = path.parent.parent
    if any(not Path(block['path']).is_relative_to(root) for block in logical.blocks):
        raise StrictDateBoundaryError('BOUNDED_UNSAFE_PARTITION_PATH')
    result = logical._read_strict(columns, lower, upper, enforce_byte_ranges=True)
    return _attach_proxy_disclosure(result, disclosure)


def read_bounded_table(
    source, *, max_trade_date, expected_manifest_sha256, expected_authority=None,
    expected_generation=None, expected_run_id=None, expected_price_basis=None, start_date=None,
    columns=None, allow_authorized_proxy_anchor=False, authorized_proxy_basis=None,
):
    """Dispatch by pinned source format, retaining the existing strict default."""
    authority = expected_authority or {}
    if not isinstance(authority, dict):
        raise StrictDateBoundaryError('BOUNDED_EXPECTED_AUTHORITY_REQUIRED')
    explicit = dict(generation_id=expected_generation, run_id=expected_run_id,
                    price_basis=expected_price_basis)
    if any(value is not None and key in authority and value != authority[key]
           for key, value in explicit.items()):
        raise StrictDateBoundaryError('BOUNDED_AUTHORITY_MISMATCH')
    upper = _calendar_day(max_trade_date)
    lower = _calendar_day(start_date) if start_date is not None else None
    if lower is not None and lower > upper:
        raise StrictDateBoundaryError('BOUNDED_INVERTED_DATE_RANGE')
    path = Path(source).absolute()
    if path.suffix != '.json':
        return _read_bounded_logical(path, authority, expected_manifest_sha256, upper, lower, columns,
                                     allow_authorized_proxy_anchor, authorized_proxy_basis,
                                     expected_price_basis or authority.get('price_basis'))
    return read_bounded_partition_table(
        path, max_trade_date=upper, expected_manifest_sha256=expected_manifest_sha256,
        expected_generation=expected_generation or authority.get('generation_id'),
        expected_run_id=expected_run_id or authority.get('run_id'),
        expected_price_basis=expected_price_basis or authority.get('price_basis'),
        start_date=lower, columns=columns, expected_authority=authority,
        allow_authorized_proxy_anchor=allow_authorized_proxy_anchor,
        authorized_proxy_basis=authorized_proxy_basis,
    )


def dataset(source, **kwargs):
    if not is_logical(source):
        return ds.dataset(source, **kwargs)
    file = parquet.ParquetFile(source)
    class View:
        schema = file.schema_arrow
        def to_table(self, columns=None, filter=None, **options):
            return file.read(columns=columns, filters=filter)
        def scanner(self, columns=None, filter=None, **options):
            return SimpleNamespace(to_table=lambda: self.to_table(columns=columns, filter=filter),
                to_batches=lambda: self.to_table(columns=columns, filter=filter).to_batches())
    return View()


def validate_closure(path):
    for block in closure(path):
        if stamp(block['path']) != block['stat']:
            raise ValueError('LOGICAL_BLOCK_CHANGED:' + block['path'])
