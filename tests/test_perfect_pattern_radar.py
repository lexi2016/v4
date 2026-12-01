from __future__ import annotations

import ast
import builtins
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from infrastructure import perfect_pattern_radar as radar
from infrastructure.owned_io import SafeRoot


DAY = '20261201'
NEXT = '20261202'
GENERATION = 'a' * 64
INPUT_SHA = 'b' * 64


@pytest.fixture
def artifacts(monkeypatch):
    raw_script = b'# fixture radar program\n'
    script_sha = hashlib.sha256(raw_script).hexdigest()
    monkeypatch.setattr(radar, 'SCRIPT_SHA', script_sha)
    row = {
        'code': '600173.SH', 'name': '卧龙新能', 'risk_status': 'CLEAR', 'tier': 'CORE_LE35',
        'close': 4.43, 'close_change': .0023, 'close_rank_500': .04, 'amplitude_60': .23,
        'cap_k_date': '20261120', 'cap_k_change': .045, 'cap_k_low': 4.1,
        'distance_over_cap_low': .08, 'volume_ratio': .43, 'kdj_j': 47.3, 'white_vs_yellow': 'W>Y',
    }
    result = {
        **radar.FLAGS, 'task': 'ACT084-05', 'status': 'PARTIAL', 'used_date': DAY,
        'requested_date': DAY, 'date_fallback': False, 'script_sha256': script_sha,
        'frozen_backtest_sha256': radar.BASE_SHA,
        'source': {'date': DAY, 'generation_id': GENERATION, 'input_sha256': INPUT_SHA,
                   'receipt_status': 'PARTIAL', 'next_trading_session': NEXT},
        'risk_evidence': {'status': 'BOUND', 'status_date': NEXT, 'close_date': DAY, 'basis': 'NEXT_SESSION_RISK'},
        'coverage': {'risk_cleared': 1, 'risk_unknown': 1, 'risk_excluded': 1, 'matches_core': 1,
                     'matches_reserve': 0, 'exact_date_sh_sz_stocks': 5},
        'groups': {'matches': [row],
                   'unknown': [{**row, 'code': '000001.SZ', 'risk_status': 'UNKNOWN'}],
                   'excluded': [{'code': '000002.SZ', 'risk_status': 'EXCLUDE'}]},
    }
    return {'report': '# 完美图形\n'.encode(), 'script': raw_script, 'result': radar._encode(result)}


def patch_payload(artifacts, **updates):
    return {**artifacts, 'result': radar._encode({**json.loads(artifacts['result']), **updates})}


@pytest.fixture
def roots(tmp_path, monkeypatch):
    base = tmp_path / 'daily'
    product = base / 'daily_products/a_share'
    source = tmp_path / 'runner'
    product.mkdir(parents=True)
    source.mkdir()
    _bind_numeric(product)
    monkeypatch.setenv('V4_A_SHARE_DAILY_PRODUCT_ROOT', str(base))
    monkeypatch.setenv('V4_PERFECT_PATTERN_SOURCE_DIR', str(source))
    monkeypatch.setenv('V4_PERFECT_PATTERN_READER_APP_ROOT', str(tmp_path))
    return product, source


def _bind_numeric(root, generation=GENERATION):
    payload = {'data_date': DAY, 'status': 'PARTIAL_WITH_ROWS', 'source_generation': generation, 'input_sha256': INPUT_SHA}
    raw = radar._encode(payload)
    file = root / 'manifest.json'
    file.write_bytes(raw)
    (root / 'index.json').write_bytes(radar._encode({'dates': {DAY: {'path': str(file), 'sha256': radar._sha(raw)}}}))


def _client(root):
    app = FastAPI()
    app.include_router(radar.create_perfect_pattern_router(root), prefix='/api/v4/research/workbench')
    return TestClient(app)


def test_exact_observation_api_preserves_originals_and_risk_partition(roots, artifacts, monkeypatch):
    product, _ = roots
    monkeypatch.setattr(radar, '_run_original', lambda *args: artifacts)
    assert radar.complete_daily_perfect_pattern(DAY)['status'] == 'PUBLISHED'
    with _client(product) as api:
        url = '/api/v4/research/workbench/perfect-pattern'
        out = api.get(url, params={'observation_date': '2026-12-02'}).json()
        assert out['status'] == 'PARTIAL'
        assert (out['close_date'], out['observation_date'], out['risk_basis']) == ('2026-12-01', '2026-12-02', 'NEXT_SESSION_RISK')
        assert out['counts'] == {'scanned': 5, 'core': 1, 'reserve': 0, 'trend_up': 1, 'risk_unknown': 1, 'risk_excluded': 1}
        assert [r['symbol'] for r in out['rows']] == ['600173.SH']
        assert [r['symbol'] for r in out['unknown_rows']] == ['000001.SZ']
        assert out['rows'][0]['close'] == 4.43
        for key, original in artifacts.items():
            response = api.get(f'{url}/2026-12-01/original/{key}', params={'sha256': out['files'][key]['sha256']})
            assert response.content == original
            assert response.headers['content-disposition'].startswith('attachment;')
            assert out['files'][key]['sha256'] == radar._sha(original)
        assert api.get(url, params={'close_date': '2026-11-27'}).json()['status'] == 'CANNOT_CONFIRM'
        assert api.get(url, params={'close_date': '2026-12-01', 'observation_date': '2026-12-02'}).status_code == 422


def test_frozen_drive_links_only_use_allowed_environment_file_ids(roots, artifacts, monkeypatch):
    product, _ = roots
    monkeypatch.setattr(radar, 'FROZEN_DATE', DAY)
    monkeypatch.setattr(radar, 'FROZEN_HASHES', {kind: radar._sha(raw) for kind, raw in artifacts.items()})
    for kind in artifacts:
        monkeypatch.delenv(f'V4_PERFECT_PATTERN_FROZEN_{kind.upper()}_DRIVE_ID', raising=False)
    radar._publish(SafeRoot(product / 'perfect_pattern'), DAY, artifacts, radar._validate(DAY, artifacts),
                   origin='FROZEN_ORIGINALS', input_key=None)
    url = '/api/v4/research/workbench/perfect-pattern'
    with _client(product) as api:
        view = api.get(url, params={'close_date': DAY}).json()
        assert view['origin'] == 'FROZEN_ORIGINALS' and 'drive_originals' not in view
        for kind, raw in artifacts.items():
            response = api.get(f'{url}/{DAY}/original/{kind}', params={'sha256': view['files'][kind]['sha256']})
            assert response.content == raw
        report_id = 'test-report-fixture_0123456789'
        monkeypatch.setenv('V4_PERFECT_PATTERN_FROZEN_REPORT_DRIVE_ID', report_id)
        monkeypatch.setenv('V4_PERFECT_PATTERN_FROZEN_RESULT_DRIVE_ID', 'https://example.org/fixture-direct-url')
        monkeypatch.setenv('V4_PERFECT_PATTERN_FROZEN_SCRIPT_DRIVE_ID', 'test-script-id?other=invalid')
        assert api.get(url, params={'close_date': DAY}).json()['drive_originals'] == {
            'report': f'https://drive.google.com/file/d/{report_id}/view'}


def test_only_valid_unique_exact_daily_inputs_run(roots, artifacts, monkeypatch):
    _, source = roots
    seen = []

    def run(_owner, day, risks, app):
        seen.append((day, list(risks), app))
        return artifacts if not risks else patch_payload(artifacts, date_fallback=True)

    monkeypatch.setattr(radar, '_run_original', run)
    assert radar.complete_daily_perfect_pattern('20261130')['status'] == 'CANNOT_CONFIRM'
    assert seen == []
    assert radar.complete_daily_perfect_pattern(DAY)['status'] == 'PUBLISHED'
    assert radar.complete_daily_perfect_pattern(DAY)['status'] == 'ALREADY_PUBLISHED'
    assert len(seen) == 1
    (source / f'RISK_STATUS_{DAY}.json').write_bytes(b'{}')
    assert radar.complete_daily_perfect_pattern(DAY) == {
        'status': 'CANNOT_CONFIRM', 'reason': 'PERFECT_PATTERN_RESULT_IDENTITY_INVALID'}
    assert seen[-1][1] == [f'RISK_STATUS_{DAY}.json']


def test_unobserved_risk_cannot_enter_pass_counts(roots, artifacts, monkeypatch):
    product, _ = roots
    payload = json.loads(artifacts['result'])
    payload['risk_evidence'] = {'status': 'NOT_AVAILABLE'}
    monkeypatch.setattr(radar, '_run_original', lambda *args: patch_payload(artifacts, **payload))
    assert radar.complete_daily_perfect_pattern(DAY)['reason'] == 'PERFECT_PATTERN_RISK_UNBOUND'
    assert not (product / 'perfect_pattern' / DAY / 'latest.json').exists()


def test_originals_fail_if_source_identity_or_artifact_moves(roots, artifacts, monkeypatch):
    product, _ = roots
    monkeypatch.setattr(radar, '_run_original', lambda *args: artifacts)
    assert radar.complete_daily_perfect_pattern(DAY)['status'] == 'PUBLISHED'
    manifest = radar._manifest(SafeRoot(product / 'perfect_pattern'), DAY)
    with _client(product) as api:
        url = '/api/v4/research/workbench/perfect-pattern'
        report = product / 'perfect_pattern' / DAY / manifest['version'] / manifest['files']['report']['name']
        report.write_bytes(b'changed')
        assert api.get(url, params={'close_date': DAY}).json()['status'] == 'CANNOT_CONFIRM'
        assert api.get(f'{url}/{DAY}/original/result', params={'sha256': manifest['files']['result']['sha256']}).status_code == 404
        report.write_bytes(artifacts['report'])
        _bind_numeric(product, generation='f' * 64)
        assert api.get(url, params={'close_date': DAY}).json()['status'] == 'CANNOT_CONFIRM'
        assert api.get(f'{url}/{DAY}/original/result', params={'sha256': manifest['files']['result']['sha256']}).status_code == 404



def test_same_name_republished_original_never_returns_new_bytes_from_old_link(roots, artifacts, monkeypatch):
    product, source = roots
    updated_report = b'# Late risk review\n'
    monkeypatch.setattr(radar, '_run_original', lambda *_args: artifacts)
    assert radar.complete_daily_perfect_pattern(DAY)['status'] == 'PUBLISHED'
    with _client(product) as api:
        url = '/api/v4/research/workbench/perfect-pattern'
        original_route = f'{url}/{DAY}/original/report'
        old = api.get(url, params={'close_date': DAY}).json()['files']['report']
        pinned = {'sha256': old['sha256']}
        assert api.get(original_route, params=pinned).content == artifacts['report']
        (source / f'RISK_STATUS_{NEXT}.json').write_bytes(b'{"version":2}')
        monkeypatch.setattr(radar, '_run_original', lambda *_args: {**artifacts, 'report': updated_report})
        assert radar.complete_daily_perfect_pattern(DAY)['status'] == 'PUBLISHED'
        new = api.get(url, params={'close_date': DAY}).json()['files']['report']
        assert new['name'] == old['name'] and new['sha256'] != old['sha256']
        assert api.get(original_route).status_code == 422
        old_link = api.get(original_route, params=pinned)
        assert old_link.status_code == 412
        assert old_link.json()['detail'] == 'PERFECT_PATTERN_ORIGINAL_VERSION_MOVED'
        assert api.get(original_route, params={'sha256': new['sha256']}).content == updated_report


def test_runner_reads_from_canonical_private_temp_dir(roots, artifacts, monkeypatch, tmp_path):
    _, source = roots
    (source / 'daily_perfect_radar.py').write_bytes(artifacts['script'])
    frozen = b'# frozen rule fixture'
    (source / 'backtest.py').write_bytes(frozen)
    monkeypatch.setattr(radar, 'BASE_SHA', radar._sha(frozen))
    actual = tmp_path / 'actual-private'
    actual.mkdir()
    alias = tmp_path / 'temp-alias'
    alias.symlink_to(actual, target_is_directory=True)

    class Scratch:
        def __enter__(self):
            return str(alias)

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(radar, 'TemporaryDirectory', lambda **kwargs: Scratch())

    def run(*_args, cwd, **_kwargs):
        assert cwd == actual
        for key, name in radar._names(DAY).items():
            (cwd / name).write_bytes(artifacts[key])

    monkeypatch.setattr(radar.subprocess, 'run', run)
    assert radar._run_original(SafeRoot(source), DAY, {}, tmp_path) == artifacts


def test_existing_scheduler_live_a_success_owns_supplement(monkeypatch):
    # The canonical checkout omits the active release's runtime-graph overlay.
    # Execute the actual registry call method with its unrelated workloads mocked.
    source = Path(__file__).resolve().parents[1] / 'infrastructure/scheduling/executor_registry.py'
    tree = ast.parse(source.read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'FixedExecutorRegistry')
    call = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == '__call__')
    globals_ = {
        'ALLOWED_WORKLOAD_IDS': {'research_panel_daily_a'},
        'MILESTONE_BY_WORKLOAD': {},
        'CLOSE_NODE_BY_WORKLOAD': {},
        '_graph_notify': lambda *args: None,
        'WorkloadDefinition': SimpleNamespace,
        'DispatchRequest': SimpleNamespace,
        'Any': object,
    }
    exec(compile(ast.Module(body=[call], type_ignores=[]), str(source), 'exec'), globals_)

    class Registry:
        def __getattr__(self, name):
            return lambda *args, **kwargs: {'status': 'SUCCEEDED'}

    called = []
    monkeypatch.setattr(radar, 'complete_daily_perfect_pattern',
                        lambda value: called.append(value) or {'status': 'CANNOT_CONFIRM', 'reason': 'EXAMPLE'})
    registry = Registry()
    workload = SimpleNamespace(workload_id='research_panel_daily_a')
    request = SimpleNamespace(business_date=DAY, mode=SimpleNamespace(value='LIVE'))
    out = globals_['__call__'](registry, workload, request)
    assert called == [DAY]
    assert out['status'] == 'SUCCEEDED'
    assert out['perfect_pattern']['status'] == 'CANNOT_CONFIRM'
    request.mode.value = 'REPLAY'
    assert 'perfect_pattern' not in globals_['__call__'](registry, workload, request)
    assert called == [DAY]

    request.mode.value = 'LIVE'

    def fail_runner(_day):
        raise RuntimeError('internal details stay out of receipt')

    monkeypatch.setattr(radar, 'complete_daily_perfect_pattern', fail_runner)
    assert globals_['__call__'](registry, workload, request) == {
        'status': 'SUCCEEDED', 'workload_id': 'research_panel_daily_a', 'production_allowed': False,
        'buy_gate_updated': False, 'orders_sent': False,
        'perfect_pattern': {'status': 'CANNOT_CONFIRM', 'reason': 'PERFECT_PATTERN_SUPPLEMENT_FAILED:RuntimeError'},
    }

    import_ = builtins.__import__

    def fail_import(name, *args, **kwargs):
        if name == 'infrastructure.perfect_pattern_radar':
            raise ImportError('optional supplement unavailable')
        return import_(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fail_import)
    imported = globals_['__call__'](registry, workload, request)
    assert imported['status'] == 'SUCCEEDED'
    assert imported['perfect_pattern'] == {
        'status': 'CANNOT_CONFIRM', 'reason': 'PERFECT_PATTERN_SUPPLEMENT_FAILED:ImportError'}
