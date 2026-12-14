import json
from datetime import date,datetime,timedelta
import unittest
from unittest.mock import patch
import v5_hk_catalyst_sources as s

class Pages(unittest.TestCase):
    def setUp(self):
        self.day=date(2026,12,14)
        self.calls=0
        self.replies=[]
        self.mutate=lambda i,m,r:None

    def provider(self,url,*,params,**kwargs):
        i=params['PAGENO']
        self.calls+=1
        self.replies.append(params['random'])
        m=dict(catalogid='SGT_GGTBDQD',tabkey='tab1',subname=str(self.day),pagecount=36,
               pageno=i,recordcount=709,pagesize=20)
        rows=[dict(zqdm=f'{j:05d}',zqjc='測',zqywjc='test') for j in range((i-1)*20+1,min(709,i*20)+1)]
        self.mutate(i,m,rows)
        return json.dumps([dict(metadata=m,data=rows)]).encode()

    def run_read(self, deadline=None):
        with patch.object(s,'get_bytes',self.provider),patch('time.sleep'):
            return s._szse(self.day,deadline)
    def test_ok(self):
        result,seals=self.run_read()
        self.assertEqual((len(result),len(seals),len(s.parse_szse(result,self.day))),(36,36,709))
        self.assertEqual(len(set(self.replies)),38)
    def test_transient_last(self):
        def stale(i,m,r):
            if i==36 and self.calls<=36:m['subname']='2026-12-11'
        self.mutate=stale
        self.assertEqual(len(self.run_read()[0][-1]['data']),9)
        self.assertGreater(self.calls,70)
    def test_permanent(self):
        for bad in [lambda m,r:r.pop(),lambda m,r:m.update(pageno=35),lambda m,r:m.update(tabkey='tab2'),
                    lambda m,r:m.update(recordcount=708),lambda m,r:r[0].update(zqdm='00001')]:
            self.mutate=lambda i,m,r:bad(m,r) if i==36 else None
            with self.assertRaises(s.Fail):self.run_read()
    def test_edge(self):
        def drift(i,m,r):
            if i==36 and self.calls%38==0:r[-1]['zqjc']='異'
        self.mutate=drift
        with self.assertRaisesRegex(s.Fail,'PAGE_CHANGED'):self.run_read()
    def test_deadline(self):
        with self.assertRaisesRegex(s.Fail,'DEADLINE'):
            self.run_read(datetime.now(s.HKT)-timedelta(seconds=1))
    def test_calendar(self):
        self.assertIsNone(s.window_for(date(2026,12,13)))
        self.assertEqual(s.window_for(date(2026,12,15)).previous,self.day)
if __name__=='__main__':unittest.main()
