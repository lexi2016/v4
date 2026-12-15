import unittest
from types import SimpleNamespace
import numpy as np
import pandas as pd
from structure import links
from habits import observations,choices
from exit_tests import clock
from inputs import frozen,PRIOR

led=frozen.module('fixture',PRIOR.parent/'w25_01a'/'qgqm_stage_b_portfolio_ledger_v2_3.py')


def path(b1=True,damage=False):
    n=161
    day=np.arange(n)
    c=np.ones(n)*10.
    o=c.copy()
    l=c-.1
    l[132:]=9.7
    h=c+.1
    v=c*10
    v[129]=300
    v[131]=80
    v[132]=240
    j=c*3
    j[131]=3
    r=np.zeros(n)
    c[132:134]=10.5
    h[132:134]=10.6
    r[132]=.05
    bad=(day==130) & damage
    return links(np.array([str(i) for i in day]),c,o,h,l,v,j,r,np.ones(n)*.8,np.ones(n),
            np.ones(n)*9.9,np.ones(n)*9.8,day==129,bad,bad,(day==131)&b1,
            day<0,day<0,day<0,day>=0)


class Tests(unittest.TestCase):
    def test_order(self):
        q=path()
        self.assertEqual(q.loc['133',['b1','b2','b3']].tolist(),['131','132','133'])
        self.assertEqual(q.b3_ok.sum(),1)
        self.assertEqual(q.loc['131','kind'],'b1_near_yl')
        self.assertTrue(q.loc['131','unified'])

    def test_no_parent(self):
        q=path(False)
        self.assertFalse(q.b2_ok.any() or q.b3_ok.any())

    def test_reset(self):
        q=path(True,True)
        self.assertEqual(q.loc['130','invalid'],'supply')
        self.assertFalse(q.b1_ok.any())
        self.assertFalse(q.b3_ok.any())

    def test_expire(self):
        q=path()
        self.assertEqual(q.loc['160','invalid'],'expired')

    def test_fallback(self):
        q=path()
        x=SimpleNamespace(frame=q,kind=q.kind.to_numpy(),raw=q.kind.ne('NONE').to_numpy(),
                          common=q.unified.to_numpy())
        yes,no,_=choices(x,np.zeros((1,1,7)),np.zeros(len(q),int))
        np.testing.assert_array_equal(yes[0],x.common)
        np.testing.assert_array_equal(no,yes)

    def test_maturity(self):
        q=path()
        q['segment']='s'
        q['ca']=10.
        q['la']=9.8
        q['wl']=9.7
        q['vr20']=1.
        q['ret']=0.
        q['s1']=False
        q.loc['131','s1']=True
        self.assertEqual(observations(q.iloc[:136])[0][5],0)
        self.assertEqual(observations(q.iloc[:137])[0][5],1)

    def test_clock(self):
        m=SimpleNamespace(cal=list('abcdefg'),ledger=led)
        sl=led.SleeveInput.create_default('case',7)
        sl.close_adj[:]=9.9
        sl.is_halt[2]=True
        sl.raw_open[5]=8.
        base={'trim_signal':'','final_signal':''}
        d=clock(m,sl,0,np.zeros(7,bool),base)
        self.assertEqual((d['final_signal'],d['exit'],d['deferred']),('e','g',1))
        self.assertEqual(clock(m,sl,0,np.ones(7,bool),base),base)

    def test_native_priority(self):
        m=SimpleNamespace(cal=list('abcdefg'),ledger=led)
        sl=led.SleeveInput.create_default('case',7)
        base={'trim_signal':'d','final_signal':''}
        self.assertEqual(clock(m,sl,0,np.zeros(7,bool),base),base)


if __name__=='__main__':
    unittest.main()
