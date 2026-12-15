"""No network, no market fixtures. Invoke from research_pools with the signed 038 config."""
import unittest
from types import SimpleNamespace as Row

import numpy as np
import pandas as pd

from second import GATES, inspect, rank
from second_eval import returns


class ReplayChecks(unittest.TestCase):
    def setUp(self):
        self.d = pd.bdate_range('2026-01-01',periods=40).strftime('%Y%m%d').tolist()
        self.x = pd.DataFrame(dict(day=self.d,o=10.,h=11.,l=9.,c=10.,prev=10.,v=50.,
                                  vr5=.85,vr=.90,ret=0.,key=False,s1=False,breaks=False))
        self.x.loc[19,['v','key','c','ret','vr']]=[150.,True,11.,10.,2.]
        self.r = Row(signal_date=self.d[34],close=10.,W=10.,Y=10.,vr5=.85,vr20=.9)

    def check_signal(self):
        return inspect(self.r,self.x,self.d)

    def test_window_and_future(self):
        f = self.check_signal()
        self.assertTrue(all(f[g] for g in GATES))
        self.assertTrue(f['vr_first'])
        self.assertEqual(f['days_from_key'],15)
        self.x.loc[35:,['s1','key','c']]=[True,True,1.]
        self.assertEqual(f,self.check_signal())

    def test_same_day_and_expired(self):
        self.x.loc[19,'key']=False
        self.x.loc[[18,34],'key']=True
        self.assertFalse(self.check_signal()['has_key'])

    def test_no_anchor_switch(self):
        self.x.loc[25,['key','l','c','v']]=[True,10.2,11.,130.]
        f=self.check_signal()
        self.assertEqual(f['key_day'],self.d[25])
        self.assertFalse(f['support'])

    def test_wick_vs_close(self):
        self.x.loc[22,['c','l']]=[9.,8.7]
        self.assertTrue(self.check_signal()['support'])
        self.assertTrue(self.check_signal()['wick_below'])

    def test_s1_boundaries(self):
        self.x.loc[18,'s1']=True
        self.assertTrue(self.check_signal()['no_s1'])
        for pos in (19,34):
            self.x.loc[pos,'s1']=True
            self.assertFalse(self.check_signal()['no_s1'])
            self.x.loc[pos,'s1']=False

    def test_action_and_gap(self):
        self.x.loc[1,'breaks']=True
        self.assertFalse(self.check_signal()['valid'])
        self.x=self.x.drop(1)
        self.assertFalse(self.check_signal()['valid'])

    def test_stage(self):
        self.assertEqual(self.check_signal()['priority'],0)
        self.r.Y=9.
        self.assertEqual(self.check_signal()['priority'],1)
        self.r.W=11.
        self.assertEqual(self.check_signal()['priority'],2)
        self.r.Y=10.1
        self.assertFalse(self.check_signal()['above_y'])

    def test_equal_volume(self):
        self.x.loc[34,'v']=150.
        self.assertFalse(self.check_signal()['shrunk'])

    def test_quantity_and_tie(self):
        t = pd.DataFrame([dict(self.check_signal(),ts_code=str(i).zfill(6),signal_date='a',
                               corr_p=.91,corr_v=.66,vr5=.85) for i in reversed(range(12))])
        t.loc[t.ts_code=='000000','vr_first']=False
        s=rank(t)
        self.assertEqual(s.chosen.sum(),10)
        self.assertEqual(s.iloc[0].ts_code,'000001')
        self.assertEqual(s.equal_k.sum(),10)
        t.loc[:,'valid']=False
        self.assertFalse(rank(t).chosen.any())
        self.assertFalse(rank(t).equal_k.any())

    def test_clock(self):
        c=list('abcde')
        p={('a','s'):Row(o=10.,prev=8.,c=11.,h=11.,l=10.),
           ('b','s'):Row(c=6.,prev=5.5),('c','s'):Row(c=6.,prev=6.)}
        r=Row(trade_date='a',ts_code='s')
        f=returns(c,p,r)
        self.assertAlmostEqual(f['net1'],9.25)
        self.assertAlmostEqual(f['net3'],19.25)
        self.assertTrue(np.isnan(f['net5']))
        self.assertEqual(f['status5'],'行情缺失')
        self.assertEqual(returns(c[:3],p,r)['status5'],'未到期')
        p['a','s'].l=11.
        self.assertTrue(np.isnan(returns(c,p,r)['net1']))


if __name__=='__main__':
    unittest.main()
