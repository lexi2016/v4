#!/usr/bin/env python3
"""Standalone research-only True-192 candidate and frozen C07 tree forward inference."""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ProcessPoolExecutor
import ctypes
from datetime import date, datetime, timedelta
from hashlib import file_digest
import importlib.util
import json
import multiprocessing as mp
import os
from pathlib import Path
import pickle
import re
import resource
import sys
from time import monotonic
import warnings
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

DATA_BASIS = 'PROPORTIONAL_QFQ_SH_SZ_RESEARCH'
MODEL_SHA = 'a3c7d1e66b3674ceda81f70bd5724c30ace6c0a40e29eda931932734b76adaa1'
BASE_SHA = '31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868'
INITIAL_INCREMENT_PINS = {
    '2026-12-07': {
        'base': 'd28dc71d21f2abeabd25bf58a7e0417d0c2b31a2a6062a5625e9a22c6709064c',
        'bridge': '4b67165f11b9497860a395f361028b9436c895f69ed0014cab7fef5dfaec8772',
    },
    '2026-12-08': {
        'base': 'acac3baf87ce90f76d56c237c520458e5d87e80eddedf61f4eede57868dffbf5',
        'bridge': '2d374a25835b810dedca0c7898ca5b4bcca3885d0a8e9f5b9c1be33854721ce5',
    },
    '2026-12-09': {
        'base': 'f86556859c955c0f2063621a9563e445aba6e06084733512aa1fe82eea04fa33',
        'bridge': '71229574f2f1ce17a5a57c2ce953ffcc0cdeb549967896165049253659539610',
    },
}
WORKER_LIBRARY_SOURCE = '/working_dir/c_641c44c8d5dd910b/work/fast_loops.so'
ACTIVE_FEATURES = (
    'vol_std_20d', 'm193_pct0_margin', 'dist_yellow_pct', 'cs_amount_rank_pct_d',
    'amp_mean_20d', 'log_amount_d', 'm193_upsh_margin',
)
PRICE_COLUMNS = ['open', 'high', 'low', 'close']
BAR_COLUMNS = ['trade_date', 'ts_code', *PRICE_COLUMNS, 'raw_close', 'volume', 'amount']
BUY_ROLE = 'TEST_ONLY_BUY_CANDIDATE'
SYMBOL = re.compile(r'[0-9]{6}\.(?:SH|SZ)')
CST = ZoneInfo('Asia/Shanghai')
CONTROL = dict(RESEARCH_ONLY=True, FIT=0, FIT_193=0, production_allowed=False,
               orders_sent=False, buy_gate_updated=False, port_8873_calls=0,
               port_18874_calls=0, hub_writes=0, VAL12_reads=0, VAULT_reads=0,
               v5_writes=0, non_a_rows=0, mixed_market_parquet_blocks_opened=0)
SCOPE = dict(
    data_basis=DATA_BASIS, exchanges=['SH', 'SZ'], bj_excluded=True, pit_certified=False,
)
_CANDIDATE_FRAME = None
_ORACLES = None


def enforce_offline(event, args):
    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system'):
        raise PermissionError(f'OFFLINE_ONLY {event}')
    if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
        if re.search(r'(?i)(?:^|[/_. -])(?:val12|vault)(?:$|[/_. -])', os.fsdecode(args[0])):
            raise PermissionError('SEALED_INPUT_DENIED')


def file_sha(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def pinned(base_dir, binding, expected=None):
    path = (base_dir / Path(binding['path']).expanduser()).resolve()
    if expected is not None and binding['sha256'] != expected:
        raise ValueError(f'UNEXPECTED_BINDING {path.name}')
    if file_sha(path) != binding['sha256']:
        raise ValueError(f'SHA_MISMATCH {path.name}')
    return path


def require_scope(witness):
    for key, expected in SCOPE.items():
        if witness.get(key) != expected:
            raise ValueError(f'PHYSICAL_SH_SZ_DECLARATION_REQUIRED {key}')
    if witness.get('non_a_rows') != 0:
        raise ValueError('PHYSICAL_SH_SZ_NON_A_ROWS')


def session_open(day, calendars):
    calendar = calendars.get(day.year)
    if calendar is None or calendar['year'] != day.year:
        raise ValueError(f'MISSING_OFFICIAL_CALENDAR_YEAR {day.year}')
    key = day.strftime('%Y%m%d')
    return day.weekday() < 5 and not any(
        h['start'] <= key <= h['end'] for h in calendar['markets']['a_share']['holiday_periods']
    )


def resolve_inputs(root, cfg, signal):
    """Validate owner receipts and physical scope before opening any parquet."""
    base_end = date.fromisoformat(cfg['history_end'])
    calendar = {int(year): load_json(pinned(root, binding)) for year, binding in cfg['calendars'].items()}
    if not session_open(signal, calendar):
        raise ValueError(f'NOT_AN_OPEN_A_SHARE_SESSION {signal}')
    current = base_end
    chain_paths = []
    signed = root / Path(cfg['signed_input_dir']).expanduser()
    # Report missing target input before a multi-hundred-MB history read.
    while current < signal:
        current += timedelta(days=1)
        if session_open(current, calendar):
            signature = signed / f'{current.isoformat()}.json'
            if not signature.is_file():
                raise ValueError(f'SIGNED_INCREMENT_MISSING {current}')
            chain_paths.append((current, signature))
    manifest_path = pinned(root, cfg['history_manifest'])
    manifest = load_json(manifest_path)
    historical = manifest['files']
    # This owner-pinned manifest attests actual physical rows, not a reader-side filter.
    if 'Physically SH/SZ only' not in manifest['common_pool_scope']:
        raise ValueError('HISTORY_PHYSICAL_SCOPE_UNKNOWN')
    if str(manifest['end']) != base_end.strftime('%Y%m%d'):
        raise ValueError('HISTORY_END_MISMATCH')
    base = pinned(root, cfg['history'], BASE_SHA)
    if historical[base.name]['sha256'] != BASE_SHA:
        raise ValueError('HISTORY_MANIFEST_BINDING_MISMATCH')
    prior_generation = manifest['source_generation']
    chain = []
    history_manifest_sha = cfg['history_manifest']['sha256']
    for day, signature in chain_paths:
        binding = load_json(signature)
        if binding['date'] != day.isoformat():
            raise ValueError(f'SIGNED_INCREMENT_DATE_MISMATCH {day}')
        files = binding['files']
        # Historical R15-audited physical SHA pins are part of the admitted input contract.
        # Future owner receipts attest physical scope and bind the day's data hashes.
        owner_path = pinned(root, files['receipt'])
        owner = load_json(owner_path)
        known = INITIAL_INCREMENT_PINS.get(day.isoformat())
        if known is None:
            require_scope(owner.get('physical_scope', {}))
        elif any(files[role]['sha256'] != expected for role,expected in known.items()):
            raise ValueError(f'OWNER_PHYSICAL_PIN_MISMATCH {day}')
        if (owner['date'] != day.isoformat() or type(owner.get('FIT')) is not int or owner['FIT'] != 0
                or not owner['status'].startswith('DATA_APPEND_COMPLETE')
                or owner.get('RESEARCH_ONLY') is not True or owner.get('production_allowed') is not False
                or owner.get('orders_sent') is not False or owner.get('buy_gate_updated') is not False
                or owner['old_generation'] != prior_generation
                or owner['historical_manifest']['sha256'] != history_manifest_sha):
            raise ValueError(f'OWNER_RECEIPT_BINDING_MISMATCH {day}')
        prior_generation = owner['new_generation']
        paths = {}
        for role in ('base', 'bridge'):
            pin = files[role]
            filename = Path(pin['path']).name
            if owner['files'][filename]['sha256'] != pin['sha256']:
                raise ValueError(f'OWNER_INPUT_HASH_MISMATCH {day} {role}')
            paths[role] = pinned(root, pin)
        chain.append((day, paths, files, file_sha(signature)))
    return base, chain


def validate_bars(frame, first, last):
    if frame.empty or not frame.ts_code.str.fullmatch(SYMBOL).all():
        raise ValueError('NON_SH_SZ_OR_EMPTY_PHYSICAL_BARS')
    minimum = int(first.strftime('%Y%m%d'))
    maximum = int(last.strftime('%Y%m%d'))
    if (frame.trade_date.min() < minimum or frame.trade_date.max() != maximum
            or frame.duplicated(['ts_code', 'trade_date']).any()):
        raise ValueError(f'BAR_KEY_OR_DATE_MISMATCH {last}')


def read_bars(path, first, last):
    frame = pq.read_table(
        path, columns=BAR_COLUMNS,
        filters=[('trade_date', '>=', first), ('trade_date', '<=', last)],
        use_threads=False,
    ).to_pandas()
    frame['trade_date'] = pd.to_datetime(frame.trade_date).dt.strftime('%Y%m%d').astype('int64')
    frame['ts_code'] = frame.ts_code.astype(str)
    validate_bars(frame, first, last)
    return frame


def extend_bars(base, chain, first, history_end, signal):
    bars = read_bars(base, first, min(signal, history_end))
    ignored_bj_events = 0
    for day, paths, _, _ in chain:
        bridge = pd.read_csv(paths['bridge'], dtype={'ts_code': str, 'effective_date': str})
        if (not bridge.ts_code.str.fullmatch(r'[0-9]{6}\.(?:SH|SZ|BJ)').all()
                or bridge.ts_code.duplicated().any() or not bridge.effective_date.eq(day.isoformat()).all()):
            raise ValueError(f'BAD_BRIDGE_KEYS_OR_DATE {day}')
        allowed = bridge.ts_code.str.fullmatch(SYMBOL)
        ignored_bj_events += int((~allowed).sum())
        factors = bridge.loc[allowed].set_index('ts_code').old_history_to_new_scale.astype(float)
        if not (np.isfinite(factors).all() and factors.gt(0).all()):
            raise ValueError(f'BAD_BRIDGE_FACTOR {day}')
        affected = bars.ts_code.isin(factors.index)
        if affected.any():
            multiplier = bars.loc[affected, 'ts_code'].map(factors).astype(float)
            bars.loc[affected, PRICE_COLUMNS] = bars.loc[affected, PRICE_COLUMNS].mul(multiplier, axis=0)
        bars = pd.concat((bars, read_bars(paths['base'], day, day)), ignore_index=True)
    validate_bars(bars, first, signal)
    bars.sort_values(['ts_code', 'trade_date'], kind='stable', inplace=True, ignore_index=True)
    return bars, ignored_bj_events


def load_module(module_name, path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'MODULE_LOADER_MISSING {path.name}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def load_candidate_oracles(root, cfg):
    paths = {key: pinned(root, value) for key, value in cfg.items()}
    cdll = ctypes.CDLL

    def redirect_frozen_library(path, *args, **kwargs):
        if path == WORKER_LIBRARY_SOURCE:
            path = str(paths['fast_loops'])
        return cdll(path, *args, **kwargs)

    ctypes.CDLL = redirect_frozen_library
    try:
        builder = load_module('v193_frozen_c_builder', paths['builder'])
    finally:
        ctypes.CDLL = cdll
    feature = load_module('v193_frozen_features', paths['feature'])
    scorer = load_module('v193_frozen_scores', paths['scorer'])
    roles = load_module('v193_frozen_roles', paths['roles'])
    module_tree = ast.parse(paths['step1'].read_text(encoding='utf-8'))
    expected = {'true_entry_pool', 'true_base_fmla04_role'}
    exported_functions = [node for node in module_tree.body if isinstance(node, ast.FunctionDef)
                          and node.name in expected]
    if {node.name for node in exported_functions} != expected:
        raise ValueError('FROZEN_TRUE192_FUNCTIONS_NOT_FOUND')
    namespace = {'pd': pd, 'roles': roles}
    exec(compile(ast.Module(body=exported_functions, type_ignores=[]), str(paths['step1']), 'exec'), namespace)
    return builder, feature, scorer, roles, namespace['true_base_fmla04_role']


def score_candidate_chunk(bounds):
    first, last, day = bounds
    builder, feature, scorer, roles, true_role = _ORACLES
    raw = _CANDIDATE_FRAME.iloc[first:last].reset_index(drop=True)
    signals = scorer.score_multi_head(scorer.score_v19(feature.vector_prepare_features(
        builder.compute_batch_exact(raw)
    )))
    day_mask = signals.date8.astype(str).str.replace('.0', '', regex=False).str[:8].eq(str(day))
    signals = signals.loc[day_mask]
    accepted = true_role(signals).eq(BUY_ROLE)
    legacy = roles.base_fmla04_role(signals).eq(BUY_ROLE)
    if (legacy & ~accepted).any():
        raise ValueError('FROZEN_TRUE192_DOES_NOT_CONTAIN_EPPY')
    return [(code, bool(legacy.loc[index])) for index, code in signals.loc[accepted, 'ts_code'].items()]


def candidate_keys(bars, root, cfg, signal, workers):
    global _CANDIDATE_FRAME, _ORACLES
    _CANDIDATE_FRAME = bars
    _ORACLES = load_candidate_oracles(root, cfg)
    try:
        symbol = bars.ts_code.to_numpy()
        boundaries = np.r_[0, np.flatnonzero(symbol[1:] != symbol[:-1]) + 1, len(symbol)]
        day = int(signal.strftime('%Y%m%d'))
        groups = [(int(boundaries[i]), int(boundaries[min(i + 500, len(boundaries) - 1)]), day)
                  for i in range(0, len(boundaries) - 1, 500)]
        if workers == 1 or len(groups) == 1:
            chunks = list(map(score_candidate_chunk, groups))
        else:
            with ProcessPoolExecutor(max_workers=min(workers, len(groups)), mp_context=mp.get_context('fork')) as pool:
                chunks = list(pool.map(score_candidate_chunk, groups))
    finally:
        _CANDIDATE_FRAME = None
        _ORACLES = None
    result = pd.DataFrame([row for chunk in chunks for row in chunk], columns=['ts_code', 'eppy'])
    result['signal_date'] = day
    result['bkexist_only'] = ~result.eppy
    if result.empty or result.ts_code.duplicated().any():
        raise ValueError('EMPTY_OR_DUPLICATE_TRUE192_CANDIDATES')
    return result


class FastHistGBDT:
    """State-only holder. Inference uses the original frozen split arrays."""


class NumpyRidge:
    """State-only holder for unused archived comparator."""


class FrozenReader(pickle.Unpickler):
    def find_class(self, module, name):
        allowed = {
            ('__main__', 'FastHistGBDT'): FastHistGBDT,
            ('__main__', 'NumpyRidge'): NumpyRidge,
            ('numpy', 'ndarray'): np.ndarray,
            ('numpy', 'dtype'): np.dtype,
            ('numpy._core.multiarray', '_reconstruct'): np._core.multiarray._reconstruct,
            ('numpy._core.multiarray', 'scalar'): np._core.multiarray.scalar,
        }
        if (module, name) not in allowed:
            raise pickle.UnpicklingError(f'UNEXPECTED_FROZEN_CLASS {module}.{name}')
        return allowed[(module, name)]


def frozen_state(path):
    if path.stat().st_size != 73554:
        raise ValueError('FROZEN_193_MODEL_SIZE_MISMATCH')
    with path.open('rb') as stream:
        model = FrozenReader(stream).load()
    prep = model['prep']
    tree = model['selected_model']
    if (model['selected_spec']['spec_id'] != 'C07_TREE_D3_L200' or len(prep['feat_cols']) != 117
            or len(tree.trees_) != 1 or tree.max_depth != 3
            or {prep['feat_cols'][i] for i in tree.trees_[0][0]} != set(ACTIVE_FEATURES)):
        raise ValueError('FROZEN_193_MODEL_IDENTITY_MISMATCH')
    return model


def build_active_features(keys, bars):
    """Reproduce the original R13 Fold6 active-split formulas and tied percentile weights."""
    records = []
    day = keys.signal_date.iat[0]
    calendar = np.sort(bars.trade_date.unique())
    end = np.searchsorted(calendar, day)
    if end < 19 or end == len(calendar) or calendar[end] != day:
        raise ValueError('INSUFFICIENT_DAILY_CALENDAR_HISTORY')
    active = bars.loc[bars.ts_code.isin(keys.ts_code)]
    for code, group in active.groupby('ts_code', sort=False):
        close = group.close.to_numpy()
        previous = group.close.shift(1).to_numpy()
        days = group.trade_date.to_numpy()
        i = np.searchsorted(days, day)
        if i == len(days) or days[i] != day:
            raise ValueError(f'MISSING_CANDIDATE_DAILY_BAR {code}')
        yellow = sum(group.close.rolling(w, min_periods=1).mean() for w in (14, 28, 57, 114)).to_numpy() / 4.0
        with np.errstate(divide='ignore', invalid='ignore'):
            daily_ret = (close / previous - 1.0) * 100.0
            amplitude = (group.high.to_numpy() - group.low.to_numpy()) / previous * 100.0
            upper_shadow = (group.high.to_numpy() - np.maximum(group.open.to_numpy(), close)) / previous * 100.0
            yellow_dist = (close / yellow - 1) * 100.0
        window = slice(np.searchsorted(days, calendar[end - 19]), i + 1)
        valid = np.isfinite(close[window]) & np.isfinite(previous[window]) & (previous[window] > 0)
        amount = group.amount.to_numpy()
        positive = amount[window][np.isfinite(amount[window]) & (amount[window] > 0)]
        records.append(dict(
            ts_code=code, signal_date=int(day), raw_close=float(group.raw_close.iat[i]),
            vol_std_20d=float(daily_ret[window][valid].std()) if valid.sum() >= 2 else 0.0,
            amp_mean_20d=float(amplitude[window][valid].mean()) if valid.sum() >= 2 else 0.0,
            m193_pct0_margin=5.5 - daily_ret[i], m193_upsh_margin=3.0 - upper_shadow[i],
            dist_yellow_pct=yellow_dist[i], log_amount_d=np.log1p(max(0.0, amount[i]) / 1e6),
            ma20_amount_yi=positive.mean() / 1e8 if len(positive) else 0.0,
        ))
    result = pd.DataFrame(records)
    result['cs_amount_rank_pct_d'] = result.ma20_amount_yi.rank(pct=True).fillna(0.5)
    return keys.merge(result, on=['signal_date', 'ts_code'], validate='one_to_one')


def infer(frame, model):
    prep = model['prep']
    tree = model['selected_model']
    split_slots, split_bins, leaves = tree.trees_[0]
    binned = {}
    for slot in set(split_slots):
        values = frame[prep['feat_cols'][slot]].to_numpy()
        values = np.where(np.isnan(values), prep['medians'][slot], values)
        scaled = np.clip((values - prep['means'][slot]) / prep['stds'][slot], -4.0, 4.0)
        binned[slot] = np.searchsorted(tree.bin_edges_[:, slot], scaled, side='right')
    node = np.zeros(len(frame), dtype=int)
    for depth in range(tree.max_depth):
        offset = 2**depth - 1
        go_right = np.zeros(len(frame), dtype=bool)
        for value in np.unique(node):
            mask = node == value
            branch = offset + value
            go_right[mask] = binned[split_slots[branch]][mask] > split_bins[branch]
        node = 2 * node + go_right
    prediction = tree.base_score_ + tree.learning_rate * leaves[node]
    if not np.isfinite(prediction).all():
        raise ValueError('NONFINITE_FROZEN_SCORE')
    return prediction


def regression(root, oracle, ranked, model):
    old = pd.read_csv(pinned(root, oracle['original_features']))
    projection = pd.read_csv(pinned(root, oracle['proportional_projection']))
    projection = projection.loc[projection.signal_date.eq(20261015)].copy()
    if (not old.candidate_common.all() or old.ts_code.duplicated().any() or len(old) != 25
            or set(old.ts_code) != set(ranked.ts_code) or set(projection.ts_code) != set(ranked.ts_code)):
        raise ValueError('REGRESSION_COMMON_DOMAIN_CANDIDATES_MISMATCH')
    original = old[['ts_code', *(f'{col}_old' for col in ACTIVE_FEATURES)]].rename(
        columns={f'{col}_old': col for col in ACTIVE_FEATURES}
    )
    original['old_score'] = infer(original, model)
    comparison = ranked[['ts_code', 'score', 'eppy', 'bkexist_only']].merge(
        original[['ts_code', 'old_score']], on='ts_code', validate='one_to_one'
    ).merge(projection[['ts_code', 'replayed_score', 'eppy', 'bkexist_only']],
            on='ts_code', validate='one_to_one', suffixes=('', '_expected'))
    if not all(comparison[col].eq(comparison[f'{col}_expected']).all() for col in ('eppy', 'bkexist_only')):
        raise ValueError('REGRESSION_ROLE_MISMATCH')
    old_top = original.sort_values(['old_score', 'ts_code'], ascending=[False, True]).head(5).ts_code
    top5 = len(set(ranked.head(5).ts_code) & set(old_top))
    spearman = float(comparison.score.rank().corr(comparison.old_score.rank()))
    frozen_error = float(comparison.score.sub(comparison.replayed_score).abs().max())
    if top5 != 5 or not np.isclose(spearman, 1.0, atol=1e-12, rtol=0) or frozen_error > 1e-13:
        raise ValueError(f'REGRESSION_RANK_MISMATCH top5={top5}, spearman={spearman}, max_error={frozen_error}')
    return dict(status='PASS', common_actual=25, common_expected=25, top5_overlap=top5,
                top5_expected=5, spearman=round(spearman, 12),
                max_abs_score_drift_vs_R14_projection=frozen_error,
                original_feature_sha256=oracle['original_features']['sha256'],
                r14_projection_sha256=oracle['proportional_projection']['sha256'])


def enrich(root, cfg, signal, ranked):
    names = pd.read_csv(pinned(root, cfg['names']), dtype={'ts_code': str}).set_index('ts_code')
    if not names.index.is_unique or not names.index.str.fullmatch(SYMBOL).all():
        raise ValueError('BAD_STATIC_NAME_SCOPE_OR_KEY')
    name_pin = cfg.get('names_by_day', {}).get(signal.isoformat())
    official_names = {}
    if name_pin is not None:
        require_scope(name_pin)
        daily = pd.read_csv(pinned(root, name_pin), dtype=str,
                            usecols=['ts_code', 'trade_date', 'stock_name'])
        if (not daily.trade_date.eq(signal.isoformat()).all() or daily.ts_code.duplicated().any()
                or not daily.ts_code.str.fullmatch(SYMBOL).all()
                or set(ranked.ts_code) - set(daily.ts_code)
                or daily.stock_name.isna().any() or daily.stock_name.str.strip().eq('').any()):
            raise ValueError('DAILY_OFFICIAL_NAME_SCOPE_OR_COVERAGE_MISMATCH')
        official_names = daily.set_index('ts_code').stock_name.str.strip().to_dict()
    cap_cfg = cfg.get('capital')
    shares = {}
    if cap_cfg is not None:
        require_scope(cap_cfg)
        capital = pd.read_csv(pinned(root, cap_cfg), dtype={'ts_code': str}, usecols=[
            'ts_code', 'record_date', 'total_shares_10k',
        ])
        if not capital.ts_code.str.fullmatch(SYMBOL).all():
            raise ValueError('BAD_CAPITAL_PHYSICAL_SCOPE')
        day = int(signal.strftime('%Y%m%d'))
        capital = capital.loc[capital.ts_code.isin(ranked.ts_code) & capital.record_date.le(day)
                              & capital.total_shares_10k.gt(0)]
        if capital.groupby(['ts_code', 'record_date']).total_shares_10k.nunique().gt(1).any():
            raise ValueError('AMBIGUOUS_TOTAL_SHARE_RECORD')
        capital = capital.sort_values('record_date').drop_duplicates('ts_code', keep='last')
        shares = {row.ts_code: (int(row.record_date), float(row.total_shares_10k)) for row in capital.itertuples()}
    rows = []
    for row in ranked.itertuples(index=False):
        snap = names.loc[row.ts_code] if row.ts_code in names.index else None
        name = official_names.get(row.ts_code)
        name_basis = 'OFFICIAL_SH_SZ_DAILY_SECURITY_NAME'
        name_observed_on = signal.isoformat()
        if name is None:
            name = snap['name'] if snap is not None else None
            name_basis = 'STATIC_ASOF_SECURITY_NAME'
            name_observed_on = str(snap.name_observed_on) if snap is not None else None
            if (not isinstance(name, str) or not name.strip() or not name_observed_on
                    or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', name_observed_on)
                    or name_observed_on > signal.isoformat()):
                raise ValueError(f'ASOF_NAME_MISSING {row.ts_code}')
        observed_on = str(snap.st_observed_on) if snap is not None else None
        st = None
        if observed_on and re.fullmatch(r'\d{4}-\d{2}-\d{2}', observed_on) and observed_on <= signal.isoformat():
            if snap.is_st_snapshot in (0, 1):
                st = bool(snap.is_st_snapshot)
        if row.ts_code in official_names and re.match(r'^(?:\*ST|ST)', name, flags=re.IGNORECASE):
            st = True
            observed_on = signal.isoformat()
        total = shares.get(row.ts_code)
        cap = float(row.raw_close * total[1] / 1e4) if total else None
        reasons = []
        if cap is None:
            reasons.append('MISSING_CAP_PROXY')
        elif cap > 200:
            reasons.append('CAP_PROXY_GT_200_YI')
        if row.ma20_amount_yi > 5:
            reasons.append('AMOUNT20_GT_5_YI')
        if st is True:
            reasons.append('ST')
        elif st is None:
            reasons.append('ST_UNKNOWN')
        rows.append(dict(rank=int(row.rank), ts_code=row.ts_code, stock_name=name.strip(),
                         name_observed_on=name_observed_on, name_basis=name_basis,
                         candidate_branch='EPPY' if row.eppy else 'BKEXIST_ONLY',
                         raw_close_yuan=float(row.raw_close), amount20_yi=float(row.ma20_amount_yi),
                         cap_proxy_yi=cap, cap_record_date=total[0] if total else None,
                         score=float(row.score), st=st, st_observed_on=observed_on,
                         large_cap=None if cap is None else cap > 200,
                         high_turnover=bool(row.ma20_amount_yi > 5), observation_exclusion_reasons=reasons))
    return rows


def publish(path, body):
    pending = path.with_name(f'{path.name}.{os.getpid()}.pending')
    pending.write_text(json.dumps(body, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')
    pending.replace(path)


def execute(cfg_path, signal, output_dir, workers, start):
    cfg = load_json(cfg_path)
    root = cfg_path.parent
    first = date.fromisoformat(cfg['history_start'])
    history_end = date.fromisoformat(cfg['history_end'])
    base, chain = resolve_inputs(root, cfg, signal)
    model_path = pinned(root, cfg['model'], MODEL_SHA)
    model = frozen_state(model_path)
    bars, ignored_bj_events = extend_bars(base, chain, first, history_end, signal)
    keys = candidate_keys(bars, root, cfg['oracles'], signal, workers)
    ranked = build_active_features(keys, bars)
    ranked['score'] = infer(ranked, model)
    ranked = ranked.sort_values(['score', 'ts_code'], ascending=[False, True], kind='stable').reset_index(drop=True)
    ranked['rank'] = np.arange(1, len(ranked) + 1)
    counts = dict(total=len(ranked), eppy=int(ranked.eppy.sum()), bkexist_only=int(ranked.bkexist_only.sum()))
    results = dict(status='PASS_RESEARCH_INFERENCE', signal_date=signal.isoformat(), **CONTROL, **SCOPE,
                   model='C07_TREE_D3_L200', model_sha256=MODEL_SHA, active_splits=list(ACTIVE_FEATURES),
                   history_start=first.isoformat(), history_sha256=BASE_SHA, candidate_counts=counts,
                   projected_bar_rows=len(bars), projected_symbols=int(bars.ts_code.nunique()),
                   ignored_bj_bridge_metadata_rows=ignored_bj_events,
                   increments=[dict(date=day.isoformat(), signed_manifest_sha256=binding_sha,
                                    base_sha256=files['base']['sha256'], bridge_sha256=files['bridge']['sha256'],
                                    owner_receipt_sha256=files['receipt']['sha256']) for day, _, files, binding_sha in chain])
    if signal.isoformat() == cfg['regression']['date']:
        results['regression'] = regression(root, cfg['regression'], ranked, model)
    else:
        rows = enrich(root, cfg, signal, ranked)
        observed = [row for row in rows if not row['observation_exclusion_reasons']]
        results.update(raw_top5=rows[:5], raw_top10=rows[:10], observation_top5=observed[:5],
                       observation_top10=observed[:10], raw_ranks=rows,
                       shortlist_counts={'raw_top5':min(5,len(rows)), 'raw_top10':min(10,len(rows)),
                                         'observation_top5':min(5,len(observed)),
                                         'observation_top10':min(10,len(observed))},
                       observation_excluded=[row for row in rows if row['observation_exclusion_reasons']],
                       observation_gate={'max_cap_proxy_yi':200,'max_amount20_yi':5,
                                         'exclude_st':True,'unknown_filtered':True},
                       cap_sha256=cfg.get('capital', {}).get('sha256'), cap_proxy_pit_certified=False,
                       official_daily_names_sha256=cfg.get('names_by_day', {}).get(signal.isoformat(), {}).get('sha256'),
                       raw_close_basis='UNADJUSTED_D_CLOSE', turnover_basis='POSITIVE_AMOUNTS_LAST_20_SESSIONS')
    results.update(wall_seconds=round(monotonic() - start, 6), workers=workers,
                   peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                   peak_one_child_rss_bytes=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                   finished_at=datetime.now(CST).isoformat(timespec='milliseconds'))
    publish(output_dir / 'v193_result.json', results)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path(__file__).with_name('v193_prop_qfq_config.json'))
    parser.add_argument('--date', required=True, type=date.fromisoformat)
    parser.add_argument('--output', type=Path, default=Path(__file__).with_name('v193_runs'))
    parser.add_argument('--workers', type=int, default=min(10, os.cpu_count() or 1), choices=range(1, 17))
    args = parser.parse_args()
    out = args.output.resolve() / args.date.isoformat()
    sys.dont_write_bytecode = True
    warnings.filterwarnings('ignore', category=pd.errors.PerformanceWarning)
    sys.addaudithook(enforce_offline)
    start = monotonic()
    try:
        out.mkdir(parents=True, exist_ok=True)
        result = execute(args.config.resolve(), args.date, out, args.workers, start)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, pickle.UnpicklingError) as error:
        fail = dict(status='FAIL_CLOSED', signal_date=args.date.isoformat(), error=str(error), **CONTROL, **SCOPE)
        print(json.dumps(fail, ensure_ascii=False), file=sys.stderr)
        if out.is_dir():
            publish(out / 'v193_failure.json', fail)
        return 1
    print(json.dumps(dict(status=result['status'], signal_date=result['signal_date'],
                          wall_seconds=result['wall_seconds'], candidate_counts=result['candidate_counts'],
                          regression=result.get('regression'), result=str(out / 'v193_result.json')),
                     ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
