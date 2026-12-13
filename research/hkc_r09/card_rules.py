"""Offline HK-only rule candidate. Does not source prices or certify input provenance."""
from hashlib import sha256
from pathlib import Path
import importlib.util
import numpy as np
import pandas as pd

RULES = 'ccb1902b58d19ff8aa583b7fc4dc4cc44e5df33027b0caecbf5bb6f3032dcc0b'


def bind(path):
    path = Path(path)
    if sha256(path.read_bytes()).hexdigest() != RULES:
        raise ValueError('HK048 pin mismatch')
    spec = importlib.util.spec_from_file_location('hk048', path)
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    return rules


def features(rules, bars, *, verified_qfq, complete_since_listing, veto):
    """Caller must certify contiguous valid traded sessions, as-of adjustments and age."""
    unknown = dict(mode='UNKNOWN', yellow=None, B1=None, super_B1=None, B3=None)
    if veto is True:
        return dict(unknown, mode='X')
    if verified_qfq is not True or veto is not False:
        return unknown
    o, h, l, c, v = np.asarray(bars, dtype=float)
    n = len(c)
    if n < 60 or (n < 180 and complete_since_listing is not True):
        return unknown
    if not (np.isfinite(bars).all() and np.all((l > 0) & (h >= np.maximum(o, c)) &
            (l <= np.minimum(o, c)) & (v > 0))):
        raise ValueError('invalid OHLCV')
    white, yellow, ma20, v5, _, _, j = rules.indicators(h, l, c, v)
    if complete_since_listing:
        slow = sum(rules.rolling(c, k) for k in (14, 28, 57)) / 3
        yellow[59:113] = slow[59:113]
    flags = rules.key_signals(o, h, l, c, v, white, yellow, ma20, v5)
    anchor = np.logical_or.reduce(flags[:5])
    sb, _, _, b3, *_ = rules.entry_signals(o, h, l, c, v, white, yellow, v5,
                                           j, anchor, *flags[8:])
    ema = lambda span: pd.Series(c).ewm(span=span, adjust=False).mean().iat[-1]
    dif = ema(12) - ema(26)
    strict = (white[-1] >= yellow[-1] and dif > 0 and j[-1] <= 25 and
              -.03-1e-12 <= flags[9][-1] <= .03+1e-12 and c[-1] <= 1.15*yellow[-1]+1e-12)
    return dict(mode='次新降级口径' if n < 114 else '标准黄线',
                yellow=float(yellow[-1]), white=float(white[-1]), J=float(j[-1]),
                DIF=float(dif), B1=bool(strict),
                super_B1=bool(sb[-1] and c[-1] <= o[-1] and j[-1] <= 13),
                B3=bool(b3[-1]))
