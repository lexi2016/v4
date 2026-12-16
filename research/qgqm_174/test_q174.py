"""Unit checks plus opt-in V4 reference regression. No fabricated trading result."""
import os
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from q174_inputs import history, original_pool, snapshot, stages, verified
from qgqm_174_live_reconcile_20261216 import (
    defense, gap_test, path_metrics, reconcile, summarize, threshold_table,
)


class Arithmetic(unittest.TestCase):
    def test_thresholds_and_denominators(self):
        t = pd.DataFrame(dict(ret_pre=[1.05-1,1.08-1,.95-1,None,0],
                              tier=['一档','二档A','三档B','一档','三档A']))
        s = threshold_table(t)
        self.assertEqual(s.events.tolist(), [2,1,1])
        self.assertEqual(s.group_events.tolist(), [1,0,1])
        self.assertEqual(s.lift.tolist(), [2,0,2])
        self.assertEqual(s.share.tolist(), [.5,0,1])
        self.assertEqual(s.n.tolist(), [4]*3)
        self.assertEqual(s.remaining_rate.iloc[-1], 0)

    def test_empty_events(self):
        s = threshold_table(pd.DataFrame(dict(ret_pre=[0.0],tier=['一档'])))
        self.assertTrue(s.lift.isna().all() and s.share.isna().all())

    def test_complete_pool(self):
        t = pd.DataFrame(dict(ret_pre=[.10]*3+[0.]*17+[.06]*7+[0.]*307,
                              tier=['一档']*20+['四档']*314))
        r = threshold_table(t)
        self.assertAlmostEqual(r.share.iloc[0],3/10)
        self.assertAlmostEqual(r.lift.iloc[0],(3/20)/(10/334))
        self.assertEqual(r.share.iloc[1],1.)

    def test_flat_floor_and_bad_bar(self):
        d = pd.DataFrame(dict(open_price=[10,0,5,10], high_price=[11,0,5,9],
                              low_price=[8,0,5,7], prev_close_price=[9,1,5,9],
                              last_price=[10,1,5,8]))
        x = path_metrics(d)
        self.assertAlmostEqual(x.mfe_pre[0],11/9-1)
        self.assertAlmostEqual(x.space_odds[0],.5)
        self.assertTrue(pd.isna(x.space_odds[2]) and x.iloc[[1,3]].isna().all().all())

    def test_open_conditions(self):
        x = pd.DataFrame(dict(tier=['一档']*5+['三档B','二档A'],gap=[0,.035,.035001,-.001,.07,.12,np.nan],
                              plan=['09:25平高开']*4+['09:25不低开','防雷','且不低开']))
        y = gap_test(x)
        self.assertEqual(y[:5].tolist(),[True,True,False,False,True])
        self.assertTrue(y[5:].isna().all())

    def test_reference_no_time_substitution(self):
        t = pd.DataFrame(dict(close=[10,9],prev_close_price=[10,10],ret_pre=[0,0],gap=[0,0],
                              ret_open=[0,0],tier=['一档']*2,plan=['09:25不低开']*2,
                              zge_white_line=[11]*2,zge_yellow_line=[9]*2,
                              low_price=[9]*2,didi_line_1455=[10]*2))
        x = defense(t,price1455=[10,10],close=[9.9,11])
        self.assertEqual(x.iloc[0,:4].tolist(),[True,False,True,False])
        self.assertTrue(x.iloc[1,:4].isna().all())
        self.assertTrue(defense(t).held_didi_1455.isna().all())

    def test_scope_guard(self):
        with self.assertRaises(ValueError):
            verified(Path('.'),{'artifact_relative':'../artifact.json'},'artifact','20261216')


@unittest.skipUnless(os.getenv('Q174_REFERENCE')=='1','local V4 inputs required')
class Reference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool,_ = original_pool(Path(os.environ['H']),Path(os.environ['Q'])/'private')
        cls.v = Path(os.environ['VS'])

    def test_20261215_regression(self):
        bars,m = history(self.pool,Path(os.environ['DL']),Path(os.environ['APP']))
        self.assertEqual(len(bars),332)
        self.assertEqual(set(self.pool.ts_code)-set(bars.ts_code),
                         set(self.pool.loc[self.pool.panel_status=='PANEL_MISSING_QUARANTINED','ts_code']))
        t = bars.merge(self.pool[['ts_code','close','pct_chg']],on='ts_code',suffixes=('','_plan'))
        np.testing.assert_allclose(t.close,t.close_plan,rtol=0,atol=1e-8)
        x = path_metrics(t.rename(columns=dict(open='open_price',close='last_price',high='high_price',
                                               low='low_price',pre_close='prev_close_price')))
        np.testing.assert_allclose(x.ret_pre*100,t.pct_chg_plan,rtol=0,atol=.00005)
        for field,oracle in [('mfe_pre',(t.high-t.pre_close)/t.pre_close),
                             ('mfe_open',(t.high-t.open)/t.open),('mae_open',(t.low-t.open)/t.open),
                             ('space_odds',(t.high-t.open)/(t.open-t.low).replace(0,np.nan))]:
            np.testing.assert_allclose(x[field],oracle,atol=1e-12)
        print('V4_20261215 332/332 arithmetic, 2/2 exact quarantine, 334/334 accounted',
              m['selector_sha256'])

    def test_pinned_20261216(self):
        snap,_ = snapshot(self.v,self.pool)
        win,_ = stages(self.v,self.pool)
        t = reconcile(self.pool,snap,win)
        self.assertEqual(len(t),334)
        self.assertEqual(t.ret_pre.count(),289)
        self.assertTrue(t.held_didi_close.isna().all() and t.held_didi_1455.isna().all())
        self.assertEqual(t.sim_open_mark.count(),1)
        self.assertEqual(t.gap_price_pass.count(),16)
        self.assertEqual(threshold_table(t).events.tolist(),[29,7,18])
        self.assertEqual([i['observed'] for i in summarize(t)][:6],[7,9,2,7,16,248])
        with self.assertRaises(pd.errors.MergeError):
            reconcile(self.pool,pd.concat([snap,snap]),win)


if __name__=='__main__':
    unittest.main(verbosity=2)
