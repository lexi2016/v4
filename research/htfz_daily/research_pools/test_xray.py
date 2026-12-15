"""Synthetic, offline regression tests for 044. Frozen function tests require the method capsule."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from xray_lock import project, store
from xray_features import ordinary, wave_state, methods
from xray_outcomes import path
from xray_summary import rank_probability, discrimination


class Tests(unittest.TestCase):

    def test_unknown(self):
        frame = pd.DataFrame(dict(vol=[5000]*5, float_share=[10,10,0,10,10],
                                  turnover_rate=[5,4,5,5,np.nan],
                                  arithmetic_warning=[False]*3+[True,False]))
        self.assertEqual(ordinary(frame).notna().tolist(), [True]+[False]*4)

    def test_single_window(self):
        from xray_window import at_peak
        x=pd.DataFrame(dict(vol=[1.]*41, close=[11.]*41, pre_close=10.))
        x.loc[30,['vol','close']]=[80.,9.]
        x.loc[39,'vol']=100.
        x.loc[40,['vol','close']]=[999.,8.]
        self.assertFalse(at_peak(x).iat[40])
        x.loc[30,'vol']=100.
        self.assertTrue(at_peak(x).iat[40])
        self.assertTrue(at_peak(x).iloc[:20].isna().all())

    def test_wave(self):
        n,t = wave_state([0,1,1,1,0,3,1], [True]*7, [10,17,11,0,1,3,np.nan])
        self.assertEqual(n.tolist(), [1,2,3,3,1,0,1])
        self.assertEqual((t<38).tolist(), [True,True,False,False,True,False,False])
        self.assertTrue(np.isnan(t[-1]))

    def test_clock(self):
        x = pd.DataFrame(dict(open=100.,close=100.,pre_close=100.,W=95.,
                              Y=85.,adj_factor=1.,on=True,s1=False,r60=.1),index=range(20))
        x.loc[0,'pre_close'] = 80.
        x.loc[1:,'open'] = 90.
        x.loc[1:,'close'] = 85.
        x.loc[2:,'pre_close'] = 85.
        x.loc[2:,'open'] = 85.
        x.loc[2,'on'] = False
        v = path(x)
        self.assertEqual((v['first_cata'],v['first_white'],v['first_white2'],v['first_bad']),(2,2,3,3))
        self.assertFalse(v['y20'])
        self.assertAlmostEqual(v['overnight'],-10)
        self.assertAlmostEqual(v['intraday'],-5)
        self.assertAlmostEqual(v['day20'],-15.75)
        self.assertAlmostEqual(v['day1'],-.75)

    def test_weight(self):
        a = pd.DataFrame(dict(trade_date=[1,1,2],ts_code=['a','b','b'],x=[1,2,3]))
        b = pd.DataFrame(dict(trade_date=[1,2],ts_code=['a','c'],x=[1,4]))
        res = discrimination(a,b,'x')
        self.assertEqual(res['daily'],37.5)
        self.assertEqual(res['unique'],0.)
        self.assertEqual(rank_probability(a.x,a.x),50.)
        self.assertIsNone(rank_probability(a.x,pd.Series(dtype=float)))

    def test_projection(self):
        with self.assertRaises(AssertionError):
            project("def f(): return open('ignored')",['f'])
        with self.assertRaises(AssertionError):
            project("def f(): return pd.read_csv('ignored')",['f'])

    def test_exclusive(self):
        with tempfile.TemporaryDirectory(dir=os.environ['J']) as tmp:
            f = Path(tmp)/'fixture'
            store(f,'ok')
            self.assertFalse(f.stat().st_mode & 0o222)
            with self.assertRaises(FileExistsError):
                store(f,'bad')

    def test_lamp_prefix(self):
        op = methods(Path(os.environ['J']))
        n = 243
        c = 15+np.sin(np.arange(n)/10)+np.arange(n)*.01
        df = pd.DataFrame(dict(date=pd.bdate_range('2025-01-01',periods=n).strftime('%Y%m%d'),
                               ts_code='SYNTH',raw_open=c-.01,raw_high=c+.05,raw_low=c-.05,
                               raw_close=c,ref_prev_close=np.r_[c[0],c[:-1]],volume=1e6,amount=2e7,
                               LIM=.1))
        def evaluate(data):
            seg = op.split_causal_segments(op.to_causal_hfq(data),op)[0][0]
            return op.identify(seg)
        result, lock = evaluate(df)
        for end in (114,120,176,211):
            color, bound = evaluate(df.iloc[:end].copy())
            np.testing.assert_array_equal(result[:end],color)
            np.testing.assert_array_equal(lock[:end],bound)
        self.assertEqual(set(map(int,op.COLORS)),{-1,0,1,2,3})


if __name__=='__main__':
    unittest.main()
