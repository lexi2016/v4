"""Local deterministic checks using the already pinned 01A ledger. No input panels."""
from pathlib import Path
from types import SimpleNamespace
import json
import unittest
import numpy as np
from frozen import HERE,module,cross,sha
from fixed import fourth

name,digest=json.loads((HERE/'pins.json').read_text())['ledger']
path=HERE.parent/'w25_01a'/name
assert sha(path)==digest
led=module('test_native',path)


class ShadowTest(unittest.TestCase):
    def setUp(self):
        self.m=SimpleNamespace(ledger=led,cal=list('abcdefg'))
        self.sl=led.SleeveInput.create_default('X',7)
        s=self.sl
        s.entry_signal[0]=True
        s.white_break=np.zeros(7,bool)
        s.white_break[4]=True
        s.close_adj[:]=s.open_adj[:]=s.mtm_close_adj[:]=10.
        s.open_adj[3]=12.
        s.open_adj[5]=11.
        s.raw_open[:]=s.ref_prev_close[:]=10.
        s.yl[:]=7.
        s.stop_anchor_px[:]=8.
        self.flag=np.arange(7)==2

    def result(self):
        return fourth(self.m,self.sl,0,self.flag,{'base':True})

    def test_split_fee_and_shift(self):
        r=self.result()
        self.assertEqual((r['trim'],r['exit']),('d','f'))
        self.assertAlmostEqual(r['ret'],11.5*.997/10.03-1)

    def test_defer_and_upgrade(self):
        self.sl.is_halt[3]=True
        self.sl.raw_open[4]=8.
        r=self.result()
        self.assertEqual((r['trim'],r['exit'],r['deferred']),('','f',2))
        self.assertAlmostEqual(r['ret'],11*.997/10.03-1)

    def test_no_order_no_delay(self):
        self.sl.is_halt[4]=True
        self.sl.white_break[5]=True
        r=self.result()
        self.assertEqual((r['trim'],r['exit'],r['deferred']),('d','g',0))

    def test_mark(self):
        self.sl.white_break[:]=False
        r=self.result()
        self.assertEqual(r['exit'],'MTM')
        self.assertAlmostEqual(r['ret'],(6*.997+5)/10.03-1)

    def test_hard_first(self):
        self.sl.close_adj[2]=6.
        self.assertTrue(self.result()['base'])

    def test_hard_residual(self):
        self.sl.close_adj[3]=6.
        r=self.result()
        self.assertEqual((r['exit'],r['reason']),('e','STOP_ANCHOR_BREAK'))

    def test_none(self):
        self.flag[:]=False
        self.assertTrue(self.result()['base'])

    def test_cross(self):
        other=led.SleeveInput.create_default('X',7)
        s=cross(self.sl,other)
        self.assertIs(s.entry_signal,self.sl.entry_signal)
        self.assertIs(s.stop_anchor_px,self.sl.stop_anchor_px)
        self.assertIs(s.exit_route,other.exit_route)
        self.assertIs(s.stop_anchor_buf_pct,other.stop_anchor_buf_pct)
        self.assertIs(s.profit_pad_pct,other.profit_pad_pct)


if __name__=='__main__':
    unittest.main()
