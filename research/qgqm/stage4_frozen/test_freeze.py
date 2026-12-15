"""Offline regression checks using only synthetic daily series."""
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd

from . import STAGES, recognize, _params, _ROOT


def fixture(seed, gap):
    rng = np.random.default_rng(seed)
    n = 640
    days = pd.date_range('2001-01-01', periods=n)
    if gap:
        days = days[:320].append(days[320:] + pd.Timedelta(days=gap - 1))
    drift = np.tile(np.repeat([.008, -.01, .002, -.001], 80), 2)
    c = 50 * np.exp(np.cumsum(drift + rng.normal(0, .018, n)))
    op = c * np.exp(rng.normal(0, .009, n))
    return pd.DataFrame(dict(date=days.strftime('%Y-%m-%d'), open=op, close=c,
        high=np.maximum(op,c)*1.01, low=np.minimum(op,c)*.99, volume=rng.integers(1,50000,n)))


def fingerprint(values):
    return hashlib.sha256(np.asarray(values, dtype='i1').tobytes()).hexdigest()


class TestFreeze(unittest.TestCase):
    def test_exact_and_prefix(self):
        cases = json.loads((_ROOT/'expected.json').read_text())
        for case in cases:
            frame = fixture(case['seed'], case['gap'])
            full = recognize(frame)
            self.assertEqual(fingerprint(full), case['sha256'])
            self.assertEqual(set(full), {-1,0,1,2,3})
            self.assertEqual(int(full.eq(-1).sum()), 158 if case['gap']>30 else 79)
            for n in (0,1,79,80,249,250,251,319,320,321,399,400,511,639):
                pd.testing.assert_series_equal(recognize(frame.iloc[:n]),full.iloc[:n])
        self.assertEqual(STAGES, ('底部潜伏','上升推进','高位派发','下降阴跌'))

    def test_reject(self):
        df = fixture(1,0)
        for bad in (df.iloc[::-1], df.iloc[[0,0]], df.assign(low=1000000),
                    df.assign(close=np.nan), df.assign(volume=0), df.assign(date='bad'),
                    df.assign(code=np.arange(len(df))), df.drop(columns='open')):
            with self.assertRaises(ValueError):
                recognize(bad)
        with self.assertRaises(TypeError):
            recognize(df, gamma=1)

    def test_tamper(self):
        original = Path.read_bytes
        for target in ('baseline.json','_v3.py'):
            def altered(path):
                return original(path) + (b' ' if path.name==target else b'')
            with patch.object(Path,'read_bytes',altered), self.assertRaises(ValueError):
                _params(_ROOT)
