import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import slots


class CloseReceipt(unittest.TestCase):
    def setUp(self):
        self.clock = datetime.fromisoformat("2026-12-15T16:36:00+08:00")
        self.w = SimpleNamespace(target=self.clock.date(), stamp="20261215")
        self.rows = [dict(symbol=f"{i:05d}", changepercent=20-i, lasttrade=1,
                          ticktime="2026/12/15 16:08:50") for i in range(1, 21)]
        self.url = slots.journal.URL+"?page=1&num=20&sort=changepercent&asc=0&node=sgt_hk"

    def check(self, stamp="2026-12-15T16:20:01+08:00", **changes):
        body = slots.raw(self.rows)
        src = dict(url=self.url, received=stamp, sha=slots.sha(body))
        return slots.close_receipt(src | changes, body, self.w, self.clock)

    def test_slot_edges_and_incident(self):
        for t in ("16:10:00", "16:35:00", "16:15:00", "16:19:59", "16:20:01.037963", "16:29:59.999999"):
            self.assertEqual(len(self.check("2026-12-15T"+t+"+08:00")), 20)
        self.assertEqual(len(self.check(server="Tue, 15 Dec 2026 08:20:01 GMT")),20)

    def test_invalid_clocks(self):
        for stamp in ("2026-12-15T16:09:59+08:00", "2026-12-15T16:35:00.000001+08:00",
                      "2026-12-14T16:15:02+08:00", "2026-12-15T16:20:01+00:00",
                      "2026-12-15T16:20:01"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                self.check(stamp)
        self.clock -= timedelta(minutes=19)
        with self.assertRaises(ValueError):
            self.check()

    def test_wrong_source_or_digest(self):
        for change in (dict(sha="bad"), dict(url=self.url+"x"),
                       dict(server="Tue, 15 Dec 2026 07:20:01 GMT")):
            with self.assertRaises(ValueError):
                self.check(**change)

    def test_bad_prices_ticks_duplicates(self):
        for change in (dict(lasttrade="nan"), dict(lasttrade=0),dict(symbol="00002"),
                       dict(ticktime="2026/12/15 16:21:00")):
            with self.subTest(change=change), patch.dict(self.rows[0],change):
                with self.assertRaises((ValueError, AssertionError)):
                    self.check()

    def test_missing_only(self):
        with patch.object(slots.radar,"snapshot",side_effect=ValueError("no same-day receipt 20261215")):
            self.assertEqual(slots.close_bars(self.w,{}),{})
        with patch.object(slots.radar,"snapshot",side_effect=ValueError("bad receipt row")):
            with self.assertRaises(ValueError):
                slots.close_bars(self.w,{})

    def test_nulls_not_zero(self):
        rates=slots.rates(self.rows,None,None)
        for result in rates.values():
            self.assertIsNone(result['hit_rate'])
            self.assertIsNone(result['hit_count'])
        entry=slots.theme({'00175':dict(lasttrade=10, amount=10, changepercent=1, ticktime="16:08")})
        row=entry['sectors']['AUTO']['rows'][0]
        self.assertIsNone(row['from_session_high_pct'])
        self.assertIsNone(row['S1_at_close'])

    def test_run_gate(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        for stamp,legal in [('16:09:59',False),('16:10:00',True),('16:31:00',True),
                            ('16:35:00',True),('16:35:00.000001',False)]:
            instant=datetime.fromisoformat('2026-12-15T'+stamp+'+08:00')
            with TemporaryDirectory() as tmp, patch.object(slots,'now',return_value=instant), patch.object(
                    slots,'window',return_value=self.w),patch.object(slots,'finish',side_effect=ValueError('fixture')) as finish:
                root=Path(tmp).resolve()
                (root/'source'/self.w.stamp/'1615').mkdir(parents=True)
                (root/'home').mkdir()
                if legal:
                    with self.assertRaisesRegex(ValueError,'fixture'):
                        slots.run(root/'home',root/'source','1615')
                    finish.assert_called_once()
                else:
                    slots.run(root/'home',root/'source','1615')
                    finish.assert_not_called()

    def test_shadow_release(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            for i,version in enumerate([None,'invalid',slots.SOP_SHA]):
                stamp='2026121'+str(i+6)
                p=root/stamp/'shadow';p.mkdir(parents=True)
                pin=slots.dump(p/'card.json',dict(kind='SHADOW_V2_2_RESEARCH',day=stamp,watch=[]))
                slots.dump(p/'result.json',dict(status='COMPLETE',freeze=slots.FROZEN,card_sha=pin,sop_sha256=version))
                self.assertEqual(slots.shadow(root,stamp) is not None,i==2)
