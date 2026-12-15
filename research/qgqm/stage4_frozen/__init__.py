"""Pinned four-stage classifier for a single chronological stock history."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

__all__ = ['recognize', 'STAGES']
STAGES = ('底部潜伏', '上升推进', '高位派发', '下降阴跌')
_LOCK = 'a02abe02238a3e4437e73eebb8e25e13ad8734ba69771d1b083b9611877cbe1e'


def _read_checked(root, name, expected):
    path = root / name
    data = path.read_bytes()
    if path.is_symlink() or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('frozen digest mismatch: ' + name)
    return data


def _params(root):
    lock = json.loads(_read_checked(root, 'baseline.json', _LOCK))
    _read_checked(root, '_v3.py', lock['core_sha256'])
    p = lock['params']
    return tuple(p['pooled_rms']), p['wyk_chand_k'][0], p['wyk_gamma'][0]


_ROOT = Path(__file__).resolve().parent
_params(_ROOT)
from . import _v3
_v3.M_CW.setflags(write=False)


def recognize(frame: pd.DataFrame) -> pd.Series:
    """Return -1 during each segment's 79-row warmup, then 0 yellow, 1 green, 2 orange or 3 red."""
    rms, chand, gamma = _params(_ROOT)
    fields = ['date', 'open', 'high', 'low', 'close', 'volume']
    if not frame.columns.is_unique or not set(fields).issubset(frame):
        raise ValueError('expected unique date and OHLCV columns')
    for key in ('ts_code', 'code', 'symbol'):
        if key in frame and (frame[key].isna().any() or frame[key].nunique() > 1):
            raise ValueError('expected one stock')
    dates = frame.date.astype(str)
    if not dates.str.fullmatch(r'\d{4}-\d{2}-\d{2}').all():
        raise ValueError('expected ISO daily dates')
    dates = pd.to_datetime(dates, format='%Y-%m-%d')
    if not dates.is_monotonic_increasing or not dates.is_unique:
        raise ValueError('dates must strictly increase')
    df = frame[fields].reset_index(drop=True).copy()
    df['date'] = dates.dt.strftime('%Y-%m-%d').to_numpy()
    values = df[fields[1:]].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError('expected finite positive prices and active volume')
    op, hi, lo, cl, _ = values.T
    if (hi < np.maximum(op, cl)).any() or (lo > np.minimum(op, cl)).any():
        raise ValueError('invalid OHLC bounds')
    stages = np.full(len(df), -1, dtype=np.int64)
    if len(df):
        parts, _ = _v3.split_suspension_segments(df)
        for seg in parts:
            if len(seg['dates']) <= _v3.WARMUP_DP:
                continue
            feats = _v3.compute_dualclock_9feats(seg)[_v3.WARMUP_DP:]
            cost = _v3.build_wyckoff_costs(feats, np.asarray(rms), chand_k=chand)
            path, _ = _v3.decode_4state_online(cost, [gamma], [len(feats)], return_probs=True)
            stages[seg['start_row'] + _v3.WARMUP_DP:seg['end_row']] = path
    return pd.Series(stages, index=frame.index, name='stage')
