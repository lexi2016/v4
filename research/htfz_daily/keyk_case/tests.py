from .signals import tape,one_per_day,lock
from .hindsight import forward,runs
from .source import bar
import unittest


def series():
    return [bar(str(i),[10,11,9,10],100) for i in range(100)]


class Examples(unittest.TestCase):
    def test_small_body_multiple_keys(self):
        a=series()
        a[20]=bar('20',[10.1,10.7,10,10.11],150)
        a[21]=bar('21',[10.3,10.8,10.2,10.5],190)
        a[22]=bar('22',[10.4,10.5,10,10.3],108)
        daily,k,p=tape(a)
        self.assertEqual([x['state'] for x in p[:2]],['HOLD','BREAK'])
        self.assertEqual(one_per_day(p)[0]['anchor'],'21')
        self.assertEqual(k[0]['pull'],'22')
        self.assertEqual(daily[22]['grade'],'X')
        self.assertEqual(daily[:23],tape(a[:23])[0])

    def test_missing_and_action(self):
        a=series()
        a[25]=bar('25',[1,2,1,2],200,True)
        self.assertEqual(tape(a)[1],[])
        self.assertIsNone(forward(a,20)[0])
        a[25]=bar('25',[],None)
        self.assertIsNone(forward(a,20)[0])

    def test_boundary(self):
        a=series()
        a[60]['h']=15
        self.assertEqual(forward(a,0)[1],'YES')
        self.assertEqual(forward(a,40)[1],'END')
        self.assertEqual([x['i'] for x in lock([dict(i=i) for i in (0,59,60)],60)],[0,60])
        a[1]['c']=15
        self.assertEqual(runs(a,50,20)[0]['end'],'2')

    def test_key_width(self):
        import numpy as np
        i=np.array([340,3],dtype=np.int16)
        d=np.array([521,731],dtype=np.int16)
        self.assertEqual((i*3890+d).tolist(),[12401,12401])
        self.assertEqual((i.astype(np.int64)*3890+d).tolist(),[1323121,12401])


if __name__=='__main__':
    unittest.main()
