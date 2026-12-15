"""Offline synthetic timing and price-boundary tests."""
import unittest
import numpy as np
import pandas as pd
from ledger import exit_plan,holm,rematch,benchmarks

class Check(unittest.TestCase):
    def setUp(self):
        self.days=list(range(24))
        self.x={k:np.ones((24,1),bool) for k in ('buy','ok','bm','sell_o','sell_c')}
        self.x.update(o=np.full((24,1),10.),c=np.full((24,1),10.))
    def exit(self,p):
        return exit_plan(self.x,self.days,0,1,20,9.,p)
    def test_timing(self):
        self.assertEqual(self.exit('E2'),(4,10.,'E+2',3))
        self.x['c'][3]=11
        self.assertEqual(self.exit('E2'),(11,10.,'10th_close',10))
    def test_locked(self):
        self.x['c'][1]=8
        self.x['sell_o'][2:5]=False
        self.assertEqual(self.exit('E1'),(5,10.,'support',1))
    def test_buffer(self):
        self.x['c'][1]=9.
        self.assertEqual(self.exit('E1')[2],'maturity')
    def test_due(self):
        self.x['sell_c'][20]=False
        self.x['c'][21]=11
        bm,s=benchmarks(self.x,self.days)
        self.assertEqual(s[20,0],21)
        self.assertAlmostEqual(bm.loc[0,'bm'],9.25)
    def test_multiple(self):
        np.testing.assert_allclose(holm([.18,.03]),[.18,.06])
    def test_lock(self):
        v=pd.DataFrame({'code':['a']*3,'position':1,'day':[0,19,20],'i':[0,19,20],'E0':[10.,20.,-5.]})
        self.assertEqual(rematch(v,pd.DataFrame({'bm':np.zeros(21)}))['dedup_n'],2)

if __name__=='__main__':
    unittest.main()
