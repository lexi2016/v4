from concurrent.futures import Future
from types import SimpleNamespace

import pandas as pd
import pytest

from ops import research_daily_product_parallel as parallel
from ops import research_panel_daily_product as product
from ops.research_daily_capacity import CapacityProofError


def test_shard_uses_one_bounded_reader_call_and_preserves_old_per_stock_prefix(monkeypatch):
    first, second, absent = '000001.SZ', '600000.SH', '920001.BJ'
    rows = pd.DataFrame([
        [first, '20261204', 'SZ name', 'A_SHARE', 'SZ', 2, 3, 1, 2, 200],
        [second, '20261204', 'SH name', 'A_SHARE', 'SH', 2, 3, 1, 2, 200],
        [first, '20261203', 'old name', 'A_SHARE', 'SZ', 1, 2, 1, 1, 100],
    ], columns=product.STOCK_FRAME_COLUMNS)
    calls = []

    def read(*, columns, filters, panel_path, profile):
        calls.append(filters)
        _, op, value = filters[0]
        keep = rows.ts_code.eq(value) if op == '=' else rows.ts_code.isin(value)
        return rows.loc[keep, list(columns)]

    context = product.SourceContext.__new__(product.SourceContext)
    context.reader = SimpleNamespace(load_selector_ready=read)
    context.panel, context.generation, context.target = 'panel', 'generation', 20261204
    context.d30_projection, context._timing_enabled = None, False
    context._stock_scope = frozenset((first, second, absent))
    monkeypatch.setattr(context, 'unchanged', lambda: None)

    expected = {symbol: context.read(symbol) for symbol in (first, second, absent)}
    calls.clear()
    seeds = context.read_stock_frames((first, second, absent))
    assert calls == [[('ts_code', 'in', [first, second, absent]), ('trade_date', '<=', '20261204')]]
    context._stock_frame_seeds = dict(seeds)
    for symbol in seeds:
        assert context.read(symbol) == expected[symbol]
    assert len(calls) == 1
    assert context._stock_frame_seeds == {}

    context._stock_frame_seeds = {first: (first, 'another-generation', context.target, rows)}
    assert context.read(first) == expected[first]
    assert calls[-1][0] == ('ts_code', '=', first)
    context._stock_frame_seeds = {first: (first, context.generation, context.target, rows)}
    assert context.read(first) == expected[first]
    assert len(calls) == 3
    for invalid in ((), (first, first), ('not-in-scope',), (first,) * 9):
        with pytest.raises(ValueError, match='DAILY_STOCK_SHARD_INPUT_SCOPE_CONFLICT'):
            context.read_stock_frames(invalid)
    assert len(calls) == 3
    future_rows = rows.loc[rows.ts_code.eq(first)].assign(trade_date='20261207')
    context._stock_frame_seeds = {first: (first, context.generation, context.target, future_rows)}
    assert context.read(first) == expected[first]
    assert calls[-1][0] == ('ts_code', '=', first)

    context.d30_projection = SimpleNamespace(read=lambda symbol, columns: SimpleNamespace(
        to_pandas=lambda: rows.loc[rows.ts_code.eq(symbol), columns]))
    assert context.read_stock_frames((first,)) == {}
    assert context.read(first) == expected[first]


def test_shard_failure_retains_old_individual_tasks_but_source_drift_stops_them():
    symbols = ['000001.SZ', '000002.SZ']

    def failing_read(_):
        raise OSError('synthetic shard read failure')

    context = SimpleNamespace(read_stock_frames=failing_read, unchanged=lambda: None,
                              _timing_enabled=False)
    product.SourceContext.prefetch_stock_frames(context, symbols)
    assert context._stock_frame_seeds == {}

    def moved_source():
        raise ValueError('DAILY_GENERATION_CHANGED_DURING_PROJECTION')

    context.unchanged = moved_source
    with pytest.raises(ValueError, match='DAILY_GENERATION_CHANGED_DURING_PROJECTION'):
        product.SourceContext.prefetch_stock_frames(context, symbols)

    def quota_failure(_):
        raise CapacityProofError('EXISTING_CAPACITY_DENIAL')

    context.read_stock_frames = quota_failure
    with pytest.raises(CapacityProofError, match='EXISTING_CAPACITY_DENIAL'):
        product.SourceContext.prefetch_stock_frames(context, symbols)


@pytest.mark.parametrize('failure_symbol', [None, '000001.SZ'])
def test_scheduler_keeps_one_stock_tasks_and_bounded_shard_affinity(monkeypatch, tmp_path, failure_symbol):
    slots = []

    class Pool:
        def __init__(self, *, max_workers, **kwargs):
            assert max_workers == 1
            self.calls = []
            slots.append(self.calls)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def submit(self, function, symbol, **kwargs):
            assert function is parallel.checkpoint and isinstance(symbol, str)
            self.calls.append((symbol, kwargs.get('stock_read_shard', ())))
            result = Future()
            if symbol == failure_symbol:
                result.set_exception(ValueError('first stock failed'))
            else:
                result.set_result(dict(symbol=symbol, ref={'symbol': symbol}, chart_gaps={}))
            return result

    saved = []
    monkeypatch.setattr(parallel, 'ProcessPoolExecutor', Pool)
    monkeypatch.setattr(parallel, 'memory_state', lambda: dict(cumulative_rss_bytes=1, available_bytes=2))
    monkeypatch.setattr(product, 'save', lambda path, body: saved.append(dict(body)))
    monkeypatch.setattr(product, 'checked', lambda ref: ref)
    monkeypatch.setattr(product, 'reference', lambda path: str(path))
    monkeypatch.delenv('V4_DAILY_PRODUCT_TIMING', raising=False)
    context = SimpleNamespace(generation='g', target=20261204, identity={}, config_ref={},
                              data_root=tmp_path, root=tmp_path, unchanged=lambda: None)
    symbols = [f'{i:06d}.SZ' for i in range(8)]
    resources = dict(workers=2, max_pending=4, observed={'cumulative_rss_bytes': 1},
                     memory_guard_bytes=10, reserve_available_bytes=0)
    arguments = dict(original_charts=False, resources=resources, sources={})
    if failure_symbol is None:
        parallel.run_pending(context, tmp_path, symbols, symbols, **arguments)
        assert saved[-1]['completed'] == 8
        assert saved[-1]['status'] == 'CHECKPOINTS_FILLED'
    else:
        with pytest.raises(ValueError, match='first stock failed'):
            parallel.run_pending(context, tmp_path, symbols, symbols, **arguments)
        assert saved[-1]['completed'] == 3
        assert saved[-1]['status'] == 'FAILED_DRAINED'
        assert sum(map(len, slots)) == 4
    for calls in slots:
        for (first, shard), (second, none) in zip(calls[::2], calls[1::2]):
            assert shard == (first, second) and none == ()


def test_census_reuses_only_a_canonical_unchanged_pinned_source(tmp_path):
    path = tmp_path / 'census.py'
    path.write_text('def analyze(answer):\n    return answer, 20261027\n')
    context = SimpleNamespace(config={'census': product.reference(path)}, hash_cache={})
    context.cached_sha = lambda path: product.SourceContext.cached_sha(context, path)
    first = product.SourceContext.census(context, 20261204)
    assert first('same') == ('same', 20261204)
    assert product.SourceContext.census(context, 20261204) is first

    symlink = tmp_path / 'alias.py'
    symlink.symlink_to(path)
    context.config['census'] = {**context.config['census'], 'path': str(symlink)}
    with pytest.raises(ValueError, match='DAILY_SOURCE_PIN_DRIFT'):
        product.SourceContext.census(context, 20261204)

    context.config['census'] = product.reference(path)
    path.write_text('def analyze(answer):\n    return answer, 20261028\n')
    with pytest.raises(ValueError, match='DAILY_REFERENCE_CHANGED'):
        product.SourceContext.census(context, 20261204)
