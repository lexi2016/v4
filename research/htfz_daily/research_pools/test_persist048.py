"""Synthetic tests. No real market access."""
import unittest
import numpy as np
from persist048_cash import Bar,lots,simulate,paired

class Replay(unittest.TestCase):
    def replay(self,bars,protect=True):
        days=list(range(len(bars)))
        return simulate(days,[{'600000.SH':b} if b else {} for b in bars],[['600000.SH']],5,protect,0)
    def test_stop_delay(self):
        b=Bar(10,9,10,10,11,9)
        flat=Bar(10,9.5,10,10,11,9)
        fall=Bar(10,9,9.3,10,11,9)
        locked=Bar(8.37,8.37,8.37,9.3,10.23,8.37)
        end=Bar(8.5,8,9,8.37,9.21,7.53)
        v,o,s,k=self.replay([b,flat,fall,locked,None,end])
        self.assertEqual((o[0]['breach'],o[0]['exit_day'],k['blocked']),(2,5,2))
        self.assertAlmostEqual(v[-1],.98425)
    def test_nonstop_and_action(self):
        b=Bar(10,9,10,10,11,9)
        half=Bar(5,4.7,5,5,5.5,4.5)
        v,o,s,k=self.replay([b,b,half,half,half,half])
        self.assertAlmostEqual(v[-1],.99925)
        self.assertEqual(o[0]['reason'],'maturity')
    def test_unbuyable_and_lots(self):
        b=Bar(11,10,11,10,11,9)
        self.assertEqual(self.replay([b]*6)[3]['open_limit_up'],1)
        self.assertEqual([lots('688001.SH',n,1) for n in (199,200,201)],[0,200,201])
        self.assertEqual(lots('600000.SH',299,1),200)
    def test_holm(self):
        diff,ci,p,adj=paired(np.ones((5,103)))
        self.assertTrue((adj==1).all() and (ci==0).all())
    def test_deferred(self):
        b=Bar(10,9,10,10,11,9)
        v,o,_,k=self.replay([b]*5+[None,b],False)
        self.assertEqual((k['blocked'],o[0]['reason'],o[0]['exit_day']),(1,'deferred',6))

if __name__=='__main__':
    unittest.main()
