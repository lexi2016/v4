"""Tiny synthetic tests and frozen event invariants. No panel access."""
import unittest
import pandas as pd
import numpy as np
from rank046 import Z,digest,read,tier,risk
from rank046_eval import holm,ic,getfile,SEAL
from rank046_nav import mdd

class RankTest(unittest.TestCase):
    def test_tier(self):
        f=pd.DataFrame(dict(score1=[4,3,2,2],risk=[1,np.nan,0,0],code=list('ABDC'),rank0=[1,2,3,4]))
        self.assertEqual(tier(f).rank2.tolist(),[4,2,3,1])

    def test_threshold(self):
        self.assertEqual(risk(38,False,0),1)
        self.assertEqual(risk(37,True,1),0)
        self.assertEqual(risk(np.nan,True,1.001),1)
        self.assertTrue(np.isnan(risk(np.nan,True,1)))

    def test_holm(self):
        np.testing.assert_allclose(holm([.04,.03]),[.06,.06])
        np.testing.assert_allclose(holm([.004,.05]),[.008,.05])

    def test_ic(self):
        self.assertAlmostEqual(ic(pd.DataFrame(dict(rank=[3,2,1],net=[1,3,6]))),1.)
        self.assertTrue(np.isnan(ic(pd.DataFrame(dict(rank=[1,2],net=[1,1])))))

    def test_mdd(self):
        self.assertAlmostEqual(mdd([.9,1.1,.88]),-20.)

    def test_seal(self):
        self.assertEqual(digest(Z/'seal.json'),SEAL)
        for p,h in read(Z/'seal.json')['files'].items():
            self.assertEqual(digest(Z/p),h)

    def test_whole_pool(self):
        f=getfile('signals')
        self.assertFalse(f.duplicated(['trade_date','code']).any())
        self.assertTrue((f.day<f.trade_date).all())
        np.testing.assert_allclose(f.score1,f.strength*f['squeeze']*f.shrink)
        np.testing.assert_allclose(f.score,f.score1/(1+np.minimum(abs(f.wdev),abs(f.ydev))))
        for _,g in f.groupby('trade_date'):
            for j,col in enumerate(['score','score1']):
                a=g.sort_values([col,'code'],ascending=[False,True])
                self.assertEqual(a['rank'+str(j)].tolist(),list(range(1,len(a)+1)))
            a=g.sort_values('rank2')
            self.assertEqual(a.rank2.tolist(),list(range(1,len(a)+1)))
            self.assertTrue((a.risk.notna()|(a.rank1==a.rank2)).all())
            k=a.dropna(subset=['risk'])
            self.assertTrue(k.risk.is_monotonic_increasing)
            for _,v in k.groupby('risk'):
                self.assertTrue(v.rank1.is_monotonic_increasing)

    def test_weights(self):
        n=getfile('nav')
        self.assertGreaterEqual(n.loc[n['mode'].isin(['normal','policy']),'cash'].min(),-1e-10)
        e=n[n['mode']=='equal'].groupby(['h','date'])
        self.assertEqual(e.open_exp.nunique().max(),1)
        self.assertEqual(e.prev_exp.nunique().max(),1)
        for _,v in n.groupby(['h','mode','arm']):
            np.testing.assert_allclose(((1+v.overnight)*(1+v.intraday)).cumprod(),v.nav)

    def test_dates_costs(self):
        e=getfile('events')
        self.assertTrue((e.trade_date<e.entry_day).all())
        self.assertEqual(e.end20.max(),20260602)
        for h in (1,5,20):
            self.assertTrue((e[f'status{h}'].eq('可计')==e[f'net{h}'].notna()).all())
            np.testing.assert_allclose(e[f'net{h}']+.15,e[f'net60bp_{h}'],equal_nan=True)

    def test_winners(self):
        e=getfile('events')
        k=['trade_date','ts_code','rank0','rank1','rank2']
        pd.testing.assert_frame_equal(e[(e.rank0<=10)&(e.net20>=50)][k].reset_index(drop=True),getfile('winners')[k])
