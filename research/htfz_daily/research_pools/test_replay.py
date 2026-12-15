import unittest
from types import SimpleNamespace
import numpy as np
import astra


class FilterTests(unittest.TestCase):
    def test_astra_uses_strictly_earlier_days(self):
        env = dict(vars(astra), N=5)
        astra.formulas(env)
        data=[(0,"s",0,[.5,.5]),(2,"p",1,[.1,.1]),(2,"q",1,[.4,.4]),(3,"r",2,[.41,.41])]
        env["candidates"]=lambda ss,start,cut:[r for r in data if start<=r[0]<cut]
        complete=env["selections"]({},2,5)[0]
        self.assertEqual(complete[:2],env["selections"]({},2,3)[0])
        self.assertEqual([r["prior"] for r in complete],[1,1,3])
        self.assertEqual([r["astra"] for r in complete],[False,False,True])

    def test_hard_rs_and_first_pullback(self):
        env=dict(vars(astra),N=6)
        astra.formulas(env)
        a=np.ones(6)
        z=SimpleNamespace(fires=np.array([[True,False,False,False,False,False]]),
            o=a,c=a,l=a,live=a,ok=a,filters=np.array([[1,0,1,1,1,1]]),
            v=np.array([3,1,1,1,1,1]),vm=a*2,amp=np.array([2,1,1,1,1,1]),am=a*2)
        self.assertEqual(env["events"](z,0,0,6)[0],[(0,2)])
        self.assertFalse(env["events"](z,0,0,2)[0])


class PatternTests(unittest.TestCase):
    def test_only_prelaunch(self):
        import patterns as pat
        refs=pat.reference()
        self.assertEqual(len(refs),8)
        for d,g in refs.items():
            self.assertEqual(g.shape,(20,5))
            self.assertEqual(pat.match(g,refs)[0],2)
            self.assertEqual(pat.match(g,refs)[3],d)
            constant=g.copy()
            constant[:,4]=1
            self.assertEqual(pat.match(constant,refs)[0],-1)

    def test_white_turn_and_stale_data(self):
        import patterns as pat
        import pandas as pd
        days=sorted(pat.PACK)[-30:]
        x=pd.DataFrame(dict(day=days,h=10.5,l=9.5,c=10.,o=9.7,prev=9.9,
            code="T",ret=4.,s1=False,breaks=False))
        r=SimpleNamespace(W=9.95,Y=10.1,close=10.,r20=-1)
        w={("T",d):dict(close=10.,zge_white_line=10.1) for d in days[-6:-1]}
        self.assertFalse(pat.repair(r,x,w,days)[0])
        w["T",days[-2]]["zge_white_line"]=9.91
        self.assertTrue(pat.repair(r,x,w,days)[0])
        w["T",days[-2]]["close"]=9
        self.assertIsNone(pat.repair(r,x,w,days)[0])


class CoverageTests(unittest.TestCase):
    def test_comparison_is_within_eligible(self):
        import evaluate
        f=evaluate.frames()[astra.DATES[0]]
        evaluate.outcome(f)
        a=evaluate.stats(f)
        for k in ["primary","full"]:
            paired=a[a.route==k]
            self.assertEqual(paired.n.sum(),int(f.all_valid.sum()))
            self.assertEqual(paired.hit.sum(),int(f.loc[f.all_valid,"hit"].sum()))
            self.assertEqual(paired.iloc[0].n,int((f.all_valid&f[k]).sum()))
        self.assertTrue((a.priced==a.up+a.nonpositive).all())
