from collections import Counter
from pathlib import Path
import json
import os
import tempfile
import unittest
from cases import FIELDS, build, publish, sha
import shadow
import slots

class Contract(unittest.TestCase):
    def test_shadow_52_week_and_issuer(self):
        def row(i, **change):
            base=dict(rank=800+i,adv20=30e6,close=1,depth=252,reasons=['LIQUIDITY'],
                      signal='LOW',range_proxy=.3,age=1,reversal=True,build=True,trend=False,J=110)
            return dict(code=f'HK.{i:05d}',**(base|change))
        r=dict(rows=[row(1),row(2,depth=240),row(3,close=.98),row(4,s1=True),row(5,build=False,reversal=False)])
        choices,missing=shadow.choose(r,[dict(title='內幕消息 正面盈利預告',members=['00005'])])
        self.assertEqual([q['code'] for q in choices],['HK.00005','HK.00001'])
        self.assertEqual(missing,1)
        self.assertTrue(choices[0]['positive_only'])
        self.assertFalse(choices[1]['positive_only'])
    def test_cases_and_receipt(self):
        source=Path(os.environ['W6'])/'flow'
        names=('20261214_result/top20.json','review14.json','20261214_result/card.json')
        rows=build(*(json.loads((source/k).read_bytes()) for k in names),'R06_RETROSPECTIVE')
        counts=Counter(r['lesson_tag'] for r in rows)
        self.assertEqual(counts['TOP150_EXCLUDED']+counts['LIQUIDITY_FLOOR'],17)
        self.assertEqual(len(rows),20)
        self.assertTrue(all(set(x)==FIELDS and x['pos_52w_pct'] is None for x in rows))
        with tempfile.TemporaryDirectory() as t:
            root=Path(t).resolve()
            p=publish(root,'mistakes','2026-12-14',dict(rows=rows),'2026-12-14T17:00:00+08:00')
            rec=json.loads((p/'data.receipt.json').read_bytes())
            b=(p/'data.json').read_bytes()
            self.assertEqual([len(b),sha(b)],[rec['bytes'],rec['sha256']])
            with self.assertRaises(FileExistsError):publish(root,'mistakes','2026-12-14',{},'2026-12-14T17:00:00+08:00')
    def test_unknown_rates(self):
        top=[dict(symbol=f'{n:05d}') for n in range(1,21)]
        cmp=slots.rates(top,None,{'watch':[dict(code='HK.00001')]})
        self.assertIsNone(cmp['main']['hit_count'])
        self.assertEqual(cmp['shadow']['hit_count'],1)
if __name__=='__main__':unittest.main()
