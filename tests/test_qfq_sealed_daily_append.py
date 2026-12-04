import hashlib
import json
import struct
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest

from ops import research_panel_delta as delta


CODE = '000001.SZ'
PRIOR = 20261203
TARGET = 20261204
DAY = struct.Struct('<I28x')
RESOLUTION = 'ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2'


def reference(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def write_native(root, payload, dates, frozen):
    digest = hashlib.sha256(payload).hexdigest()
    path = root / f'{CODE}.{digest}.day'
    path.write_bytes(payload)
    receipt = path.with_suffix('.receipt.json')
    lineage = dict(frozen_native=frozen, current_native={'path': '/daily/sz000001.day', 'sha256': digest},
                   added_dates=dates, policy='FROZEN_NATIVE_WHOLE_ROW_THEN_DAILY_MISSING_KEYS_V1')
    receipt.write_text(json.dumps(lineage))
    return dict(**reference(path), source_role='native', original_ref=lineage, native_update_receipt=reference(receipt))


def checked_source(ref, owner):
    path = Path(ref['path'])
    if reference(path) != ref:
        raise ValueError(owner)
    return path


@pytest.fixture
def sources(tmp_path):
    root = tmp_path / 'native_daily_history'
    root.mkdir()
    archive = tmp_path / 'original.day'
    archive.write_bytes(DAY.pack(20261201))
    frozen = reference(archive)
    lineage = dict(history_extension=True, raw_resolution=RESOLUTION, source_config=frozen, source_policy=frozen)
    archive_ref = dict(**frozen, source_role='archive')
    earlier = DAY.pack(PRIOR)
    before = dict(**lineage, history_end_date=PRIOR, raw_files=[archive_ref, write_native(root, earlier, [PRIOR], frozen)])
    after = dict(**lineage, history_end_date=TARGET, raw_files=[archive_ref, write_native(root, earlier + DAY.pack(TARGET), [PRIOR, TARGET], frozen)])
    return root, before, after, {'_source': checked_source, 'HISTORY_RESOLUTION': RESOLUTION}


def test_native_append_proves_the_original_prefix_without_reading_archived_history(sources, monkeypatch):
    _, before, after, q = sources
    archive = Path(before['raw_files'][0]['path'])
    read = Path.read_bytes

    def guarded_read(self):
        assert self != archive
        return read(self)

    monkeypatch.setattr(Path, 'read_bytes', guarded_read)
    assert delta._sealed_native_append(q, CODE, before, after, PRIOR, TARGET, DAY.size)


def test_old_record_revision_cannot_qualify_as_an_append(sources):
    root, before, after, q = sources
    raw = bytearray(DAY.pack(PRIOR) + DAY.pack(TARGET))
    raw[10] = 1
    after['raw_files'][1] = write_native(root, bytes(raw), [PRIOR, TARGET], before['source_config'])
    assert not delta._sealed_native_append(q, CODE, before, after, PRIOR, TARGET, DAY.size)


def test_same_size_old_native_corruption_cannot_qualify(sources):
    _, before, after, q = sources
    old = Path(before['raw_files'][1]['path'])
    raw = bytearray(old.read_bytes())
    raw[10] = 1
    old.write_bytes(raw)
    assert not delta._sealed_native_append(q, CODE, before, after, PRIOR, TARGET, DAY.size)


def test_unsupported_old_native_slice_cannot_qualify(sources):
    _, before, after, q = sources
    before['raw_files'][1]['from_date_exclusive'] = 20261201
    assert not delta._sealed_native_append(q, CODE, before, after, PRIOR, TARGET, DAY.size)


def test_missing_native_receipt_falls_back(sources):
    _, before, after, q = sources
    Path(after['raw_files'][1]['native_update_receipt']['path']).unlink()
    assert not delta._sealed_native_append(q, CODE, before, after, PRIOR, TARGET, DAY.size)


def test_classification_keeps_exact_owner_dependency(sources, monkeypatch):
    _, before, after, q = sources
    original_rows = pd.DataFrame(dict(trade_date=[20261201, PRIOR, TARGET], open=[1., 2., 3.], high=[1., 2., 3.],
                                      low=[1., 2., 3.], close=[1., 2., 3.], vol=[5., 6., 7.], amount=[5., 12., 21.]))
    q.update(resolved_raw_history=lambda code, item, target, driver: original_rows[original_rows.trade_date <= target],
             canonical_sha=lambda value: hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest())
    keys = 'driver_sha256', 'formula_sha256', 'user_formula_sha256', 'field_contract_sha256'
    semantics = dict.fromkeys(keys, 'exact')
    for item in (before, after):
        item.update(events=[], history_start_date=20261201, compute_start_date=20261201)
    old = dict(asof_date=PRIOR, symbols={CODE: before})
    driver = type('Driver', (), {'DAY_STRUCT': DAY})()
    context = dict(target=TARGET, snapshot={'symbols': {CODE: after}}, driver=driver, run_dir=None,
                   currents={'selector': None}, contracts={'selector': semantics}, baseline_hashes={'selector': 'exact'})
    dates = pa.table({'trade_date': [20261201, PRIOR]})
    frames = {'selector': {CODE: dates}}
    schemas = {'selector': dates.schema}
    original_baseline = delta.baseline_raw_history
    baseline_calls = []

    def counted_baseline(*args):
        baseline_calls.append(args[1])
        return original_baseline(*args)

    monkeypatch.setattr(delta, 'baseline_raw_history', counted_baseline)
    fast = delta.classify_delta_stock(q, context, CODE, frames, old, schemas, semantics)
    assert not baseline_calls
    monkeypatch.setattr(delta, '_sealed_native_append', lambda *args: False)
    original = delta.classify_delta_stock(q, context, CODE, frames, old, schemas, semantics)
    assert baseline_calls == [CODE]
    assert fast['raw'].equals(original['raw'])
    assert {k: v for k, v in fast.items() if k != 'raw'} == {k: v for k, v in original.items() if k != 'raw'}
    assert fast['kind'] == 'APPEND'
