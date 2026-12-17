"""Offline category 3 replay protocol checks. Pass candidate source root, then Main."""
import sys,unittest
from decimal import Decimal as D
from unittest.mock import patch
sys.path[:0]=sys.argv[1:3]; del sys.argv[1:3]
from ops import research_panel_local_events as ev
code='600000.SH'
day=20261217
pin='538ea8b7c73136882aa4981826e1349acc1350b4b5e06bb624129f801cc82121'
class Capital(unittest.TestCase):
 def run_case(self,total='12',after='11',price='4.42',kind=3,term=None,sha=pin,duplicate=False,policy=True):
  row=(code,day,kind,D(10),D(12),D(after),D(total))
  by={day:{'current_detector':{'category_policy':{'sha256':sha}}},day-1:{}}
  def quotes(d):return d-1,{code:(D(price),D('4.42'))},str(d)
  cat='CAPITAL_SNAPSHOT_RETAINED_NOT_PRICE_ACTION_IN_THIS_CONVENTION'
  with patch.object(ev,'load',return_value={'category_policy':{'3':cat if policy else 'INVALID'}}):
   return ev._replay(code,day-1,day,[],[row]*(1+duplicate),by,quotes,term or {})
 def test_valid(self):
  events,proof,records=self.run_case()
  self.assertEqual((events,proof),([],[]));self.assertEqual(records[0]['category'],3)
 def test_reject(self):
  for args in [dict(total='13'),dict(after='14'),dict(after='9'),dict(price='4.41'),dict(kind=77),dict(term={code+'@20261217':{'kind':'cash'}}),dict(sha='0'*64),dict(duplicate=True),dict(policy=False),dict(after='NaN')]:
   with self.subTest(args=args), self.assertRaises(ev.Gap):self.run_case(**args)
 def test_cash(self):
  self.assertEqual(ev.adjustment((code,day,1,D(1),0,0,0),D(10),D('9.90'),{}),dict(a=1.,b=-.1,ex_date=day,volume_a=1.))
if __name__=='__main__':unittest.main(verbosity=2)
