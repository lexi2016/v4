from provision import *
import unittest
from unittest.mock import patch
from fuyao import fetch
from dot import *
class Rules(unittest.TestCase):
    def test_a_only(self):
        for t in ['000001.SH','00700.HK','123456.SZ','600001.BJ','']:
            with self.assertRaises(ValueError):code(t)
        self.assertEqual(code('920876'),'920876.BJ')
    def test_scope(self):
        with self.assertRaises(ValueError):safe('/test/hkc/quotes')
    def test_research(self):
        clean(FLAGS)
        for k in ('production_allowed','orders_sent','buy_gate_updated','FIT'):
            with self.assertRaises(ValueError):clean({k:True})
    def test_agent(self):
        s=spec();self.assertFalse(s['KeepAlive'] or s['RunAtLoad'])
        self.assertEqual([(t['Weekday'],t['Hour'],t['Minute']) for t in s['StartCalendarInterval']],[(i,16,30) for i in range(1,6)])
        self.assertNotIn('daily.close',s['Label'])
    def classify(self,at='',known=False,scope=True):
        k='600001.SH';title='重大项目合同签订公告'
        rows=[dict(codes=[k[:6]],available_0830=True,title=title,display_at=at)] if known else []
        doc=({k} if scope else set(),dict(rows=rows),dict(notices_rows=[]))
        fl={k:[dict(published_at=at,source_title=title,fact_status_enum=next(iter(HIGH)))]}
        return classify(k,'20261217','20261216',{k},doc,dict(counts={k:1},events=fl),{})
    def test_scope_first(self):self.assertEqual(self.classify('2026-12-17T08:00:00+08:00',scope=False)['dot_class'],CATS[3])
    def test_missing_clock(self):self.assertEqual(self.classify('2026-12-17')['dot_class'],CATS[0])
    def test_pre(self):self.assertEqual(self.classify('2026-12-17T08:30:00+08:00')['dot_class'],CATS[2])
    def test_late(self):self.assertEqual(self.classify('2026-12-17T08:30:01+08:00')['dot_class'],CATS[1])
    def test_known(self):self.assertNotEqual(self.classify('2026-12-17T08:25:00+08:00',True)['dot_class'],CATS[2])
    def test_future(self):self.assertEqual(self.classify('2026-12-18T08:05:00+08:00')['dot_class'],CATS[0])
    def test_wrong_day(self):
        with self.assertRaisesRegex(ValueError,'CURRENT_DAY'):fetch({'cli':'unused'},'20000101',[],None)
    def test_batch(self):
        with self.assertRaisesRegex(ValueError,'REQUEST_CODES'):fetch({'cli':'unused'},now().strftime('%Y%m%d'),['600001.SH']*200,None)
    def test_day_no_clobber(self):
        with self.assertRaisesRegex(ValueError,'IMMUTABLE'):save(Path(__file__),b'not the same')
    def test_drive_mismatch(self):
        item=dict(name='test.csv',parents=[FOLDER],id='1'*33,size='124',sha256Checksum='a'*64)
        pin=dict(name='test.csv',bytes=124,sha256='a'*64)
        self.assertTrue(verified(item,pin)['sha256_match'])
        for k,v in dict(name='x',size='123',parents=['other'],sha256Checksum='c'*64,id='').items():
            with self.assertRaises(ValueError):verified({**item,k:v},pin)
    def test_csv(self):
        self.assertIn("'=1",csv_bytes([dict(title='=1')]).decode())
    def test_aggregate_ties(self):
        a=dict(ts_code='600001.SH',union_hit=0,B1_gate_distance=.01,B1_reason='',avg_amount20_yi=.45,
               V4_review_edge=.08,review_text='',HT_edge=None,HT_gates='',body_pct=1)
        self.assertEqual(len(edge_table([a])),1)
        self.assertFalse(edge_table([{**a,'union_hit':1}]))
if __name__=='__main__':unittest.main()
