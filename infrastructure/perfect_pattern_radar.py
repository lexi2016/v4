"""Bind the original ACT084-05 runner and its exact-date Workbench artifacts."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from contracts.trading_calendar import load_market_calendar, previous_session
from infrastructure.research_workbench_host import next_workbench_session
from infrastructure.owned_io import LockAcquireTimeout, SafeRoot

MAX_BYTES = 9_000_000
SCRIPT_SHA = 'f904fcb0860757bc529fcebbde5c7308c31ca6ede0c229a1d2b06d59e60eb6ff'
BASE_SHA = '14b8cc701c83aa589175a4984de939d8ec567aeec571c7fc951e055f581b3b8e'
FROZEN_DATE = '20261130'
FROZEN_STEM = 'DAILY_RADAR_20261130_FOR_20261201'
FROZEN_HASHES = {
    'report': '1ed6b5c96dd8c6560543a561b7cf78f6330a83d11f8ed5ae0dcc8608071a0184',
    'result': '4b5c5784c09b9db747d9a379b6ab07892d28fac08baeef876b1a74120492ab68',
    'script': SCRIPT_SHA,
}
FLAGS = {
    'RESEARCH_ONLY': True, 'FIT': 0, 'NO_GO': True, 'orders': 0,
    'orders_sent': False, 'production_allowed': False, 'buy_gate_updated': False,
}
ROW_NUMBERS = (
    'close', 'close_change', 'close_rank_500', 'amplitude_60', 'cap_k_change',
    'cap_k_low', 'distance_over_cap_low', 'volume_ratio', 'kdj_j',
)
RISK_GROUPS = {'matches': 'CLEAR', 'unknown': 'UNKNOWN', 'excluded': 'EXCLUDE'}
SCHEMA = 'v4.workbench.perfect_pattern.v1'


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValueError('PERFECT_PATTERN_DATE_INVALID')
    compact = value.replace('-', '')
    date.fromisoformat(f'{compact[:4]}-{compact[4:6]}-{compact[6:8]}')
    return compact


def _iso(day):
    return f'{day[:4]}-{day[4:6]}-{day[6:8]}'


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _sha_identity(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _json(raw):
    return json.loads(raw)


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + '\n').encode()


def _names(day):
    stem = FROZEN_STEM if day == FROZEN_DATE else f'DAILY_RADAR_{day}'
    return {'report': stem + '.md', 'result': stem + '.json', 'script': 'daily_perfect_radar.py'}


def _artifacts(owner, day):
    return {kind: owner.read_bytes(name, max_bytes=MAX_BYTES) for kind, name in _names(day).items()}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _matches(result, day):
    groups = result['groups']
    _require(set(groups) == RISK_GROUPS.keys(), 'PERFECT_PATTERN_RISK_PARTITION_INVALID')
    codes = set()
    projected = {'matches': [], 'unknown': []}
    for group, expected_risk in RISK_GROUPS.items():
        _require(isinstance(groups[group], list), 'PERFECT_PATTERN_RISK_PARTITION_INVALID')
        for row in groups[group]:
            code = row['code']
            _require(isinstance(code, str) and re.fullmatch(r'[0-9]{6}\.(?:SH|SZ)', code)
                     and code not in codes and row['risk_status'] == expected_risk,
                     'PERFECT_PATTERN_RISK_OR_SYMBOL_INVALID')
            codes.add(code)
            if group == 'excluded':
                continue
            _require(all(_number(row[key]) for key in ROW_NUMBERS)
                     and _day(row['cap_k_date']) <= day
                     and row['tier'] in {'CORE_LE35', 'RESERVE_GT35_LE45'}
                     and row['white_vs_yellow'] in {'W>Y', 'W<Y', 'W=Y'},
                     'PERFECT_PATTERN_FIELDS_INVALID')
            name = row.get('name')
            historical = row.get('historical_name')
            _require(all(value is None or isinstance(value, str) for value in (name, historical)),
                     'PERFECT_PATTERN_NAME_INVALID')
            if not name and historical:
                name = historical + '（历史）'
            projected[group].append({
                'symbol': code, 'name': name, 'tier': row['tier'],
                'cap_k_date': _iso(_day(row['cap_k_date'])), 'white_vs_yellow': row['white_vs_yellow'],
                **{key: row[key] for key in ROW_NUMBERS},
            })
    coverage = result['coverage']
    for group, key in (('matches', 'risk_cleared'), ('unknown', 'risk_unknown'), ('excluded', 'risk_excluded')):
        _require(coverage[key] == len(groups[group]), 'PERFECT_PATTERN_COUNT_MISMATCH')
    return projected['matches'], projected['unknown']


def _validate(day, artifacts, expected=None):
    _require(all(0 < len(raw) <= MAX_BYTES for raw in artifacts.values())
             and _sha(artifacts['script']) == SCRIPT_SHA, 'PERFECT_PATTERN_ORIGINAL_IDENTITY_INVALID')
    result = _json(artifacts['result'])
    _require(result['task'] == 'ACT084-05'
             and all(type(result.get(key)) is type(value) and result.get(key) == value for key, value in FLAGS.items())
             and result['status'] in {'READY', 'PARTIAL'}
             and result['used_date'] == result['requested_date'] == day
             and result['date_fallback'] is False
             and result['script_sha256'] == SCRIPT_SHA
             and result['frozen_backtest_sha256'] == BASE_SHA, 'PERFECT_PATTERN_RESULT_IDENTITY_INVALID')
    source = result['source']
    _require(source['date'] == day and _sha_identity(source['generation_id']) and _sha_identity(source['input_sha256']),
             'PERFECT_PATTERN_SOURCE_INVALID')
    if expected is not None:
        _require((source['generation_id'], source['input_sha256']) == expected[:2], 'PERFECT_PATTERN_SOURCE_CHANGED')
    next_day = _day(source['next_trading_session'])
    _require(next_day == next_workbench_session(load_market_calendar(), day),
             'PERFECT_PATTERN_OBSERVATION_DATE_INVALID')
    rows, unknown_rows = _matches(result, day)
    risk = result['risk_evidence']
    _require(risk['status'] == 'BOUND' or not rows, 'PERFECT_PATTERN_RISK_UNBOUND')
    if risk['status'] == 'BOUND':
        risk_day = _day(risk['status_date'])
        _require(_day(risk['close_date']) == day and
                 ((risk['basis'], risk_day) in {('EXACT_CLOSE_RISK', day), ('NEXT_SESSION_RISK', next_day)}),
                 'PERFECT_PATTERN_RISK_DATE_INVALID')
    else:
        risk_day = None
    coverage = result['coverage']
    core_count = sum(row['tier'] == 'CORE_LE35' for row in rows)
    _require(coverage['matches_core'] == core_count and coverage['matches_reserve'] == len(rows) - core_count,
             'PERFECT_PATTERN_TIER_COUNT_INVALID')
    return {
        'schema': SCHEMA, **FLAGS, 'status': result['status'],
        'close_date': _iso(day), 'observation_date': _iso(next_day),
        'source_status': source['receipt_status'], 'source_generation': source['generation_id'],
        'input_sha256': source['input_sha256'],
        'risk_basis': risk.get('basis'), 'risk_status': risk['status'],
        'risk_date': _iso(risk_day) if risk_day else None,
        'counts': {'scanned': coverage['exact_date_sh_sz_stocks'], 'core': core_count,
                   'reserve': len(rows) - core_count, 'trend_up': sum(row['white_vs_yellow'] == 'W>Y' for row in rows),
                   'risk_unknown': coverage['risk_unknown'], 'risk_excluded': coverage['risk_excluded']},
        'rows': rows, 'unknown_rows': unknown_rows,
    }


def _publish(store, day, artifacts, view, *, origin, input_key):
    names = _names(day)
    refs = {key: {'name': names[key], 'bytes': len(raw), 'sha256': _sha(raw)} for key, raw in artifacts.items()}
    version = _sha(_encode(refs))
    for key, row in refs.items():
        relative = f'{day}/{version}/{row["name"]}'
        try:
            store.write_bytes(relative, artifacts[key], require_absent=True)
        except FileExistsError:
            _require(store.read_bytes(relative, max_bytes=MAX_BYTES) == artifacts[key],
                     'PERFECT_PATTERN_IMMUTABLE_DRIFT')
    manifest = {'version': version, 'input_key': input_key, 'origin': origin, 'files': refs, 'view': {k: v for k, v in view.items() if k not in {'rows', 'unknown_rows'}}}
    store.write_bytes(f'{day}/latest.json', _encode(manifest))
    return manifest


def seed_frozen(product_root, source_dir):
    """Explicitly install the identified 11/30 originals without rerunning their scan."""
    artifacts = _artifacts(SafeRoot(source_dir), FROZEN_DATE)
    _require({key: _sha(raw) for key, raw in artifacts.items()} == FROZEN_HASHES, 'PERFECT_PATTERN_FROZEN_SHA_MISMATCH')
    view = _validate(FROZEN_DATE, artifacts)
    _require(view['counts'] == dict(scanned=5221, core=20, reserve=2, trend_up=8, risk_unknown=0, risk_excluded=0),
             'PERFECT_PATTERN_FROZEN_COUNTS_MISMATCH')
    store = SafeRoot(Path(product_root) / 'perfect_pattern')
    with store.kernel_lock(f'{FROZEN_DATE}/publish.lock'):
        return _publish(store, FROZEN_DATE, artifacts, view, origin='FROZEN_ORIGINALS', input_key=None)


def _numeric_source(product_root, day):
    owner = SafeRoot(product_root)
    index = _json(owner.read_bytes('index.json', max_bytes=MAX_BYTES))
    ref = index.get('dates', {}).get(day)
    _require(isinstance(ref, dict) and _sha_identity(ref.get('sha256')), 'PERFECT_PATTERN_DAILY_PRODUCT_PENDING')
    relative = Path(ref['path']).relative_to(Path(product_root).absolute())
    raw = owner.read_bytes(relative.as_posix(), max_bytes=MAX_BYTES)
    _require(_sha(raw) == ref['sha256'], 'PERFECT_PATTERN_DAILY_PRODUCT_DRIFT')
    numeric = _json(raw)
    _require(numeric['data_date'] == day and numeric.get('status') in {'READY', 'PARTIAL_WITH_ROWS'}
             and _sha_identity(numeric['source_generation'])
             and _sha_identity(numeric['input_sha256']), 'PERFECT_PATTERN_DAILY_PRODUCT_IDENTITY_INVALID')
    return numeric['source_generation'], numeric['input_sha256'], ref['sha256']


def _optional_risk(owner, days):
    candidates = {}
    for day in days:
        name = f'RISK_STATUS_{day}.json'
        try:
            candidates[name] = owner.read_bytes(name, max_bytes=MAX_BYTES)
        except FileNotFoundError:
            continue
    return candidates


def _run_original(source, day, risk_files, app_root):
    with TemporaryDirectory(prefix='v4-perfect-pattern-') as directory:
        # macOS exposes the default temp root through the /var symlink.
        scratch = Path(directory).resolve(strict=True)
        for name, expected in (('daily_perfect_radar.py', SCRIPT_SHA), ('backtest.py', BASE_SHA)):
            raw = source.read_bytes(name, max_bytes=MAX_BYTES)
            _require(_sha(raw) == expected, 'PERFECT_PATTERN_RUNNER_SHA_MISMATCH')
            (scratch / name).write_bytes(raw)
        for name, raw in risk_files.items():
            (scratch / name).write_bytes(raw)
        subprocess.run(
            [sys.executable, '-B', str(scratch / 'daily_perfect_radar.py'), '--date', _iso(day),
             '--app-root', str(app_root)],
            check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=600, cwd=scratch,
        )
        return _artifacts(SafeRoot(scratch), day)


def complete_daily_perfect_pattern(value):
    """Post-close supplement, gated by the exact already published numeric day."""
    source_dir = os.environ.get('V4_PERFECT_PATTERN_SOURCE_DIR')
    product_base = os.environ.get('V4_A_SHARE_DAILY_PRODUCT_ROOT')
    reader_app = os.environ.get('V4_PERFECT_PATTERN_READER_APP_ROOT')
    if not source_dir or not product_base or not reader_app:
        return {'status': 'CANNOT_CONFIRM', 'reason': 'PERFECT_PATTERN_SOURCE_NOT_CONFIGURED'}
    try:
        day = _day(value)
        product_root = Path(product_base) / 'daily_products/a_share'
        app_root = Path(reader_app)
        _require(app_root.is_absolute() and app_root.resolve(strict=True) == app_root,
                 'PERFECT_PATTERN_READER_APP_ROOT_INVALID')
        expected = _numeric_source(product_root, day)
        store = SafeRoot(product_root / 'perfect_pattern')
        source = SafeRoot(source_dir)
        next_day = next_workbench_session(load_market_calendar(), day)
        risks = _optional_risk(source, (day, next_day))
        key = _sha(_encode([expected, SCRIPT_SHA, {name: _sha(raw) for name, raw in risks.items()}]))
        with store.kernel_lock(f'{day}/publish.lock', timeout=0):
            try:
                existing = _manifest(store, day)
            except FileNotFoundError:
                existing = None
            if existing and (existing['origin'] == 'FROZEN_ORIGINALS' or existing['input_key'] == key):
                return {'status': 'ALREADY_PUBLISHED', 'close_date': _iso(day), 'result_status': existing['view']['status']}
            artifacts = _run_original(source, day, risks, app_root)
            view = _validate(day, artifacts, expected)
            _require(_numeric_source(product_root, day) == expected, 'PERFECT_PATTERN_DAILY_PRODUCT_MOVED')
            _publish(store, day, artifacts, view, origin='A_DAILY_POST_CLOSE', input_key=key)
        return {'status': 'PUBLISHED', 'close_date': _iso(day), 'result_status': view['status']}
    except LockAcquireTimeout:
        return {'status': 'CANNOT_CONFIRM', 'reason': 'PERFECT_PATTERN_WRITER_ACTIVE'}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        reason = str(error) if isinstance(error, ValueError) and str(error).startswith('PERFECT_PATTERN_') else type(error).__name__
        return {'status': 'CANNOT_CONFIRM', 'reason': reason}


def _manifest(store, day):
    manifest = _json(store.read_bytes(f'{day}/latest.json', max_bytes=MAX_BYTES))
    refs = manifest['files']
    expected_names = _names(day)
    _require(set(refs) == expected_names.keys() and manifest['version'] == _sha(_encode(refs))
             and manifest['origin'] in {'FROZEN_ORIGINALS', 'A_DAILY_POST_CLOSE'}
             and manifest['view']['schema'] == SCHEMA and manifest['view']['close_date'] == _iso(day),
             'PERFECT_PATTERN_MANIFEST_INVALID')
    for key, row in refs.items():
        _require(row['name'] == expected_names[key] and type(row['bytes']) is int
                 and 0 < row['bytes'] <= MAX_BYTES and _sha_identity(row['sha256']),
                 'PERFECT_PATTERN_FILE_BINDING_INVALID')
    if manifest['origin'] == 'FROZEN_ORIGINALS':
        _require(day == FROZEN_DATE and {key: row['sha256'] for key, row in refs.items()} == FROZEN_HASHES,
                 'PERFECT_PATTERN_FROZEN_BINDING_INVALID')
    return manifest


def _frozen_drive_links():
    links = {}
    for kind in FROZEN_HASHES:
        value = os.environ.get(f'V4_PERFECT_PATTERN_FROZEN_{kind.upper()}_DRIVE_ID', '')
        if re.fullmatch(r'[A-Za-z0-9_-]{20,128}', value):
            links[kind] = f'https://drive.google.com/file/d/{value}/view'
    return links


def _read_original(store, day, manifest, kind):
    row = manifest['files'][kind]
    raw = store.read_bytes(f'{day}/{manifest["version"]}/{row["name"]}', max_bytes=MAX_BYTES)
    _require(len(raw) == row['bytes'] and _sha(raw) == row['sha256'], 'PERFECT_PATTERN_ARTIFACT_DRIFT')
    return raw


def create_perfect_pattern_router(product_root):
    from fastapi import APIRouter, HTTPException
    from fastapi.responses import Response

    router = APIRouter()
    store = SafeRoot(Path(product_root) / 'perfect_pattern') if product_root is not None else None

    @router.get('/perfect-pattern')
    def perfect_pattern(close_date: str | None = None, observation_date: str | None = None):
        try:
            _require(bool(close_date) != bool(observation_date), 'PERFECT_PATTERN_EXACT_DATE_REQUIRED')
            observation = _day(observation_date) if observation_date else None
            day = _day(close_date) if close_date else previous_session(load_market_calendar(), observation, market='a_share')
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        try:
            if store is None:
                raise FileNotFoundError
            manifest = _manifest(store, day)
            artifacts = {kind: _read_original(store, day, manifest, kind) for kind in _names(day)}
            view = _validate(day, artifacts)
            _require(observation is None or view['observation_date'] == _iso(observation),
                     'PERFECT_PATTERN_OBSERVATION_DATE_MISMATCH')
            if manifest['origin'] == 'A_DAILY_POST_CLOSE':
                expected = _numeric_source(product_root, day)
                _require((view['source_generation'], view['input_sha256']) == expected[:2],
                         'PERFECT_PATTERN_DAILY_PRODUCT_MOVED')
            result = {**view, 'origin': manifest['origin'], 'files': manifest['files']}
            if manifest['origin'] == 'FROZEN_ORIGINALS':
                links = _frozen_drive_links()
                if links:
                    result['drive_originals'] = links
            return result
        except (OSError, ValueError, TypeError, KeyError):
            return {'schema': SCHEMA, 'status': 'CANNOT_CONFIRM', 'close_date': _iso(day),
                    'reason': 'PERFECT_PATTERN_EXACT_ARTIFACT_UNAVAILABLE', **FLAGS}

    @router.get('/perfect-pattern/{close_date}/original/{kind}')
    def original(close_date: str, kind: str, sha256: str):
        if store is None or kind not in {'report', 'result', 'script'}:
            raise HTTPException(404, 'PERFECT_PATTERN_ORIGINAL_NOT_FOUND')
        if not _sha_identity(sha256):
            raise HTTPException(422, 'PERFECT_PATTERN_ORIGINAL_SHA_INVALID')
        try:
            day = _day(close_date)
            manifest = _manifest(store, day)
            if manifest['files'][kind]['sha256'] != sha256:
                raise HTTPException(412, 'PERFECT_PATTERN_ORIGINAL_VERSION_MOVED')
            if manifest['origin'] == 'A_DAILY_POST_CLOSE':
                expected = _numeric_source(product_root, day)
                view = _validate(day, {file_kind: _read_original(store, day, manifest, file_kind) for file_kind in _names(day)})
                _require((view['source_generation'], view['input_sha256']) == expected[:2],
                         'PERFECT_PATTERN_DAILY_PRODUCT_MOVED')
            raw = _read_original(store, day, manifest, kind)
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise HTTPException(404, 'PERFECT_PATTERN_ORIGINAL_NOT_FOUND') from error
        media_type = 'application/json' if kind == 'result' else 'text/plain'
        return Response(raw, media_type=media_type, headers={
            'Content-Disposition': f'attachment; filename="{manifest["files"][kind]["name"]}"',
            'X-Content-Type-Options': 'nosniff',
        })

    return router


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed-frozen', action='store_true', required=True)
    parser.add_argument('--product-root', type=Path, required=True)
    parser.add_argument('--source-dir', type=Path, required=True)
    args = parser.parse_args()
    m = seed_frozen(args.product_root, args.source_dir)
    print(json.dumps({'status': m['view']['status'], 'counts': m['view']['counts'], 'files': m['files']}))


if __name__ == '__main__':
    main()
