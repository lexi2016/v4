import unittest, os, sys
from unittest.mock import patch
from pathlib import Path
import bounded,quotes
sys.path.insert(0,os.environ['CLOCK'])
import p1
class TestBounded(unittest.TestCase):
    def test_fences(self):
        with patch('requests.Session.send') as send:
            for args in [('99999',),('03310','2025-12-31'),('03310','2026-01-01','2026-12-14'),('SH.12345',)]:
                with self.assertRaises(ValueError):bounded.request(*args)
            with self.assertRaises(RuntimeError):quotes.get({},'')
            send.assert_not_called()
    def test_all_params(self):
        for k in bounded.CODES:
            symbol,req=bounded.request(k)
            self.assertEqual(symbol,f'{int(k):04d}.HK')
            self.assertIn('period1=1767196800&period2=1797004800',req.url)
            self.assertIn('includeAdjustedClose=true',req.url)
    def test_locked_clock(self):p1.test_p1()
    def test_disallow_extra(self):
        import types
        reply=types.SimpleNamespace(status_code=200,content=b'fixture',raise_for_status=lambda:None,
          json=lambda:{'chart':{'result':[{'timestamp':[1767110400,1767196800]}]}})
        with patch('requests.Session.send',return_value=reply):
            with self.assertRaisesRegex(RuntimeError,'outside window'):bounded.get('03310',{})
if __name__=='__main__':unittest.main()
