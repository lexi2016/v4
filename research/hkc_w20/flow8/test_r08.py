import sys
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch, Mock
import numpy as np
import backup
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'flow7'))
import sop22

class Shadow(unittest.TestCase):
    def test_boundaries(self):
        for a,b in [(30e6,None),(None,30e6),(20e6,40e6)]:
            self.assertTrue(sop22.liquid(a,b,1,True))
        self.assertFalse(sop22.liquid(40e6,40e6,1,False))
        self.assertFalse(sop22.liquid(40e6,40e6,.99,True))
        self.assertFalse(sop22.liquid(29999999,29999999,2,True))
    def test_accel(self):
        o=np.full(7,100.)
        v=np.array([100]*5+[168,90])
        c=o.copy();c[-1]=104
        self.assertTrue(sop22.b2(o,c,v))
        for qty,today,pct in [(167,90,104),(168,168,104),(168,70,103.9)]:
            v[-2:]=qty,today
            c[-1]=pct
            self.assertFalse(sop22.b2(o,c,v))
    def test_low(self):
        for n,proxy in [(29,'INSUFFICIENT'),(30,'MA20'),(59,'MA20'),(60,'MA60'),(113,'MA60'),(114,'Y114'),(125,'Y114')]:
            c=np.linspace(20,10,n);c[-1]=12.
            v=np.full(n,100.);v[-1]=126
            b=np.stack((c-.1,c+1,c-1,c,v,c*v))
            b[0,-2]=c[-2]
            r=sop22.features(b,0,None)
            self.assertEqual(r['proxy'],proxy)
            if n>=30:self.assertIn('LOW_START',r['shadow_tags'])
            if n==114:self.assertGreater(r['yellow'],c[-1])
            b[4,-1]=100
            self.assertFalse(sop22.low_setup(b)[0])
    def test_veto(self):
        r=dict(code='HK.00001',price=2,adv5=32e6,close=2,rank=333,is_stock=True,
               shadow_tags=['B2'],reasons=['J80','LIQUIDITY'])
        self.assertEqual(len(sop22.choices(dict(rows=[r]),[],'positive')[0]),1)
        r['reasons'].append('S1')
        self.assertFalse(sop22.choices(dict(rows=[r]),[],'positive')[0])

class Archive(unittest.TestCase):
    def test_retry(self):
        with tempfile.TemporaryDirectory() as base:
            out=Path(base).resolve()
            p=out/'local.csv';p.write_bytes(b'abc')
            seal=backup.live.source_seal(p.read_bytes())
            d=Mock()
            d.publish.side_effect=[OSError('401'),{p.name:dict(seal,id='abcdefghijk')}]
            with self.assertRaises(OSError):backup.archive(out,[(p,seal)],d)
            self.assertEqual(p.read_bytes(),b'abc')
            self.assertFalse(list(out.glob('*.ack.json')))
            for _ in range(2):backup.archive(out,[(p,seal)],d)
            self.assertEqual(d.publish.call_count,2)
            p.write_bytes(b'abd')
            with self.assertRaises(AssertionError):backup.archive(out,[(p,seal)],d)
    def test_archive_scope(self):
        with patch.object(backup,'approved') as checked:
            with patch.object(backup.daily,'now',return_value=backup.daily.datetime(2026,12,16,8,39)):
                self.assertEqual(backup.main(Path('/')),'NOOP_OUTSIDE_SLOT')
            checked.assert_not_called()

if __name__=='__main__':unittest.main()
