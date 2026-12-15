"""Synthetic boundary tests, including causal truncation and matched expectations."""
import unittest

import numpy as np
import pandas as pd

from archetypes import TAGS, build, features, push, tag, turn
from archetype_eval import aggregate, byday, ledger


class Structures(unittest.TestCase):
    def setUp(self):
        self.bars=pd.DataFrame(dict(trade_date=pd.bdate_range('2025-01-01',periods=130).strftime('%Y%m%d'),
            open=10.,high=10.5,low=9.9,close=10.,pre_close=10.,vol=100.,adj_factor=1.))
        self.x=features(self.bars)
        self.x['Y']=9.
        self.x['W']=9.8
        self.x['ma5']=9.9

    def test_failed_break_reclaims(self):
        x=self.x
        x.loc[123,['key','low']]=[True,9.7]
        x.loc[128,'close']=9.5
        x.loc[129,['open','low']]=[9.6,9.55]
        self.assertEqual(turn(x,129)[1]['reclaim_line'],'关键低')
        x.loc[129,'close']=9.65
        self.assertFalse(turn(x,129)[0])

    def test_multiple_days_below_same_latest_key(self):
        # Reclaim can occur after several closes below the same support.
        # The time limit is on the reclaim, not the initial loss.
        x=self.x
        x.loc[121,['key','low']]=[True,9.85]
        x.loc[123,['key','low']]=[True,9.70]
        x.loc[126:128,['open','low','close']]=[9.6,9.2,9.5]
        x.loc[129,['open','low','close']]=[9.55,9.4,9.75]
        ok,detail=turn(x,129)
        self.assertTrue(ok)
        self.assertEqual(detail['spring_key'],x.trade_date.iat[123])
        self.assertEqual(detail['reclaim_day'],x.trade_date.iat[129])

    def test_recent_and_still_held(self):
        x=self.x
        x.loc[128,['low','open']]=[8.6,9.7]
        self.assertTrue(turn(x,129)[0])
        x.loc[129,['close','low']]=[8.7,8.5]
        self.assertFalse(turn(x,129)[0])

    def test_only_latest_key(self):
        x=self.x
        x.loc[[120,123],'key']=True
        x.loc[120,'low']=9.8
        x.loc[123,'low']=9.1
        x.loc[129,['open','low']]=[9.9,9.5]
        self.assertFalse(turn(x,129)[0])

    def test_active_volume_allowed(self):
        x=self.x
        x.loc[124,'brk']=True
        x.loc[128,'s1']=True
        x.loc[129,['ma5','v5']]=[10.,1.4]
        self.assertTrue(push(x,129)[0])
        x.loc[128,'end_s1']=True
        self.assertFalse(push(x,129)[0])

    def test_s1_50_boundary(self):
        b=self.bars
        b.loc[129,['high','open','close','pre_close','low','vol']]=[17.,16.,15.,16.,14.,400.]
        self.assertTrue(features(b).end_s1.iat[-1])
        b.loc[129,'close']=14.99
        y=features(b)
        self.assertTrue(y.s1.iat[-1])
        self.assertFalse(y.end_s1.iat[-1])

    def test_wave_no_key(self):
        x=self.x
        x.loc[122:126,'vol']=130.
        x.loc[122:126,'open']=9.96
        x.loc[126,'close']=10.2
        self.assertFalse(x.key.any())
        self.assertTrue(build(x,129)[0])
        x.loc[129,'vol']=130.
        self.assertFalse(build(x,129)[0])

    def test_precedence_and_unknown(self):
        x=self.x
        x.loc[125,'brk']=True
        x.loc[129,['ma5','open','low']]=[10.,9.5,8.9]
        out=tag(x,129)
        self.assertEqual(out['raw_tags'],'1|2')
        self.assertEqual(out['group'],TAGS[1])
        self.assertEqual(tag(x,84)['group'],TAGS[4])

    def test_future_price_shock(self):
        a=features(self.bars.iloc[:122])
        self.bars.loc[122:,'close']=999.
        self.bars.loc[122:,'adj_factor']=3.
        b=features(self.bars)
        pd.testing.assert_frame_equal(a,b.iloc[:122],check_exact=True)


class Ledger(unittest.TestCase):
    def setUp(self):
        self.d=[str(i).zfill(2) for i in range(21)]
        self.p={'00':['a','b','c']}
        self.q=pd.DataFrame([(d,c,10.,12.,9.,10.,10.) for d in self.d[1:] for c in ['a','b','c']],
                            columns='trade_date ts_code open high low close pre_close'.split())
        self.q.loc[0,['pre_close','close']]=[8.,11.]
        self.q.loc[12,['pre_close','close']]=[5.,6.]

    def test_skip_gap_and_multiply(self):
        w=ledger(self.q,self.d,self.p)
        self.assertAlmostEqual(w.net1.iat[0],9.25)
        self.assertAlmostEqual(w.net5.iat[0],31.25)
        self.assertAlmostEqual(w.net20.iat[0],31.25)
        self.assertEqual(w.end20.iat[0],'20')
        self.assertEqual(w.board_rank.tolist(),[1,2,3])

    def test_missing_and_locked(self):
        self.q.loc[0,['high','low','open']]=11.
        self.q.loc[58,['high','low','close','open']]=9.
        w=ledger(self.q.drop(14),self.d,self.p)
        self.assertTrue(w.top200.all())
        self.assertTrue(w.net20.isna().all())
        self.assertEqual(w.status20.tolist(),['首日一价上涨','到期一价下跌','窗口缺价'])
        self.assertTrue(np.isfinite(w.net1.iat[2]))

    def test_expectations(self):
        w=ledger(self.q,self.d,self.p)
        w['group']=[TAGS[1],TAGS[0],None]
        w['top200']=[True,False,False]
        s=aggregate(byday(w)).set_index('group')
        self.assertEqual(s.at[TAGS[1],'c_hit'],.5)
        self.assertAlmostEqual(s.at[TAGS[1],'rand_hit'],1/3)
        self.assertAlmostEqual(s.at[TAGS[1],'c_mean1'],4.25)


if __name__=='__main__':
    unittest.main()
