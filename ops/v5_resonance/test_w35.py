import unittest
from datetime import timedelta
from global_resonance import (GAP, LOCAL, REGULAR, PENDING, STRONG, annotate, board, confirm,
                              overseas, sector_map, stamp, label_catalyst, verify_watch)
from w35_capture import read_pair
from w35_increment import collect
CUT=stamp("2026-12-18T08:25:00+08:00")
class TestW35(unittest.TestCase):
    def test_optional_media_rule(self):
        from w35_capture import media_keywords
        key="MEDIA_SENTIMENT_SPILLOVER"
        cat={"catalyst_class":key}
        stories=[{"title":"Market headlines"}]
        rules={"EARNINGS_BEAT":["earnings"]}
        self.assertEqual(label_catalyst(cat,stories,media_keywords(rules)),"无硬催化")
        self.assertEqual(label_catalyst(cat,[],media_keywords(rules)),GAP)
        self.assertEqual(label_catalyst(cat,stories,media_keywords({key:["market"]})),"陷阱预警-媒体情绪")
        self.assertNotIn(key,rules)

    def test_snapshot_tamper(self):
        import hashlib,json
        from pathlib import Path
        from unittest.mock import patch
        from w35_capture import check_snapshot,PINS
        for midday in (False,True):
            cut=CUT.replace(hour=11,minute=30) if midday else CUT
            t=cut.isoformat()
            sectors={"X":{"cutoff":t,"tag":STRONG,"am_drift":1}}
            baskets={"X":{k:["x"] for k in ("a_stocks","us","jp","kr","tw")}}
            markets=["a"] if midday else ["us","jp","kr","tw"]
            sectors["X"].update(markets=dict.fromkeys(markets),coverage={m:[0,1]for m in markets})
            body=json.dumps(dict(captured=t,cutoff=t,source_pins=PINS,sectors=sectors,quotes={"x":{"gap":"missing"}})).encode()
            receipt={"cutoff":t,"source_pins":PINS,"sha256":"bad"}
            with patch("w35_capture.now",return_value=cut), patch.object(Path,"read_bytes",side_effect=[json.dumps(receipt).encode(),body]):
                with self.assertRaisesRegex(ValueError,"receipt mismatch"):
                    check_snapshot(Path("snapshot.json"),cut,baskets,midday)
            receipt["sha256"]=hashlib.sha256(body).hexdigest()
            with patch("w35_capture.now",return_value=cut), patch.object(Path,"read_bytes",side_effect=[json.dumps(receipt).encode(),body]):
                with self.assertRaisesRegex(ValueError,"am drift mismatch|overseas tag mismatch"):
                    check_snapshot(Path("snapshot.json"),cut,baskets,midday)

    def test_complete_empty_bj_and_gap(self):
        from w35_market import partition
        code="920087.BJ"
        st=dict(total_watchlist=1,ok_queries=1,failed_codes=[])
        for anns in [{},{code:[]}]:
            self.assertEqual(partition(dict(cninfo_stats=st,sorted_anns=anns),{code},CUT),{code:[]})
        st.update(ok_queries=0,failed_codes=[code])
        with self.assertRaisesRegex(ValueError,"query gap"):
            partition(dict(cninfo_stats=st,sorted_anns={}),{code},CUT)

    def test_stale_bar(self):
        def item(t):
            return dict(dt_bjt=str(t),time_bjt=str(t.time()),date_bjt=str(t.date()),ts=t.timestamp(),close=10)
        rows=[item((CUT-timedelta(days=1)).replace(hour=14)),item(CUT.replace(minute=0))]
        with self.assertRaises(IndexError):
            read_pair(rows,"jp",CUT,CUT)
        rows.append(item(CUT.replace(minute=15)))
        self.assertEqual(read_pair(rows,"jp",CUT,CUT)["value"],0)

    def test_beijing(self):
        from w35_market import normalize
        legacy=lambda s: s if s in {"000001.SZ","600001.SH"} else None
        for s in ["920087.BJ","920087","920087.bj"]:
            self.assertEqual(normalize(s,legacy),"920087.BJ")
        for s in ["920087.SH","00700.HK","12345.BJ"]:
            self.assertIsNone(normalize(s,legacy))
        self.assertEqual(normalize("600001.SH",legacy),"600001.SH")

    def test_strong(self):
        self.assertEqual(overseas(dict(us=.015,jp=.01,kr=.009),["us","jp","kr"]),STRONG)
        self.assertEqual(overseas(dict(us=.012,jp=.012,kr=.009),["us","jp","kr"]),STRONG)
        self.assertNotEqual(overseas(dict(us=.012,jp=.012,kr=-.05),["us","jp","kr"]),STRONG)

    def test_no_fill(self):
        for gap in (None,float("nan")):
            self.assertEqual(overseas(dict(us=.03,kr=.02,tw=gap),["us","kr","tw"]),GAP)
            self.assertEqual(confirm(STRONG,gap),GAP)
        self.assertEqual(confirm(GAP,1),GAP)

    def test_direction(self):
        self.assertEqual(confirm(STRONG,0),"🔥 全球真共振确认")
        self.assertEqual(confirm(STRONG,-.00001),"⚠️ 假补涨防追高")
        self.assertEqual(confirm(LOCAL,None),REGULAR)
        self.assertEqual(confirm("未达强共振",-.3),REGULAR)

    def test_no_leak(self):
        with self.assertRaises(ValueError):
            annotate([dict(ts_code="c")],{"c":("x","W8","k")},{"x":dict(cutoff=CUT.isoformat(),observed=(CUT+timedelta(seconds=1)).isoformat())},CUT)
        with self.assertRaises(ValueError):
            collect(None,CUT-timedelta(days=24),{})

    def test_ambiguous(self):
        m=sector_map({"X":{"a_stocks":["a.SS"]},"Y":{"a_stocks":["b.SZ"]}},
                     {"a.SH":"x","b.SZ":"x","c":"x","d":"z"},["a.SH","c","d","e"])
        self.assertEqual([i[0] for i in m.values()],["X",GAP,LOCAL,GAP])

    def test_catalyst(self):
        cat={"catalyst_class":"MEDIA_SENTIMENT_SPILLOVER"}
        self.assertEqual(label_catalyst(cat,[],[]),GAP)
        self.assertEqual(label_catalyst(cat,[{"title":"news"}],["buzz"]),"无硬催化")
        self.assertEqual(label_catalyst(cat,[{"title":"buzz"}],["buzz"]),"陷阱预警-媒体情绪")

    def test_cutoff(self):
        noon=CUT.replace(hour=11,minute=30)
        def bar(h,m,v):
            d=noon.replace(hour=h,minute=m)
            return dict(dt_bjt=d.isoformat(),date_bjt=str(d.date()),time_bjt=str(d.time()),ts=d.timestamp(),open=100,close=v)
        rows=[bar(9,30,98),bar(11,25,100),bar(11,30,200)]
        self.assertEqual(read_pair(rows,"a",noon,noon)["value"],0)
        with self.assertRaises(KeyError):
            read_pair(rows[1:],"a",noon,noon)

    def test_tiers_board(self):
        r={k:"test" for k in ("tier","ts_code","entity_name","pools","ann_light","zge_pos_bucket","w33_heat_tag",
                              "n19_fact_status","n19_source_batch","verbatim_quote_1sent")}
        r.update(ts_code="000001.SZ",tier_code="RED_ALERT",ann_light="RED",trade_date="2026-12-18",
                 cutoff_bjt=CUT.isoformat(),n19_fact_status="NO_EVIDENCE_TEXT")
        m={r["ts_code"]:("x","W8","k")}
        s={"x":dict(tag=STRONG,observed=CUT.isoformat(),cutoff=CUT.isoformat(),catalyst="真趋势-供需涨价")}
        rows=annotate([r],m,s,CUT)
        self.assertEqual(rows[0]["tier_code"],"RED_ALERT")
        self.assertEqual(rows[0]["midday_resonance_confirm"],PENDING)
        t=["t0_close","t1_close","ret_t1_to_t5_pct","left_tail_le_neg8_t5"]
        b=board(rows,t,{"x":0.0})[0]
        self.assertTrue(all(b[k]=="" for k in t))
        self.assertEqual(b["t0_date"],r["trade_date"])
        self.assertEqual(b["midday_resonance_confirm"],"🔥 全球真共振确认")
        a=dict(total_watchlist_stocks=1,cutoff_bjt=CUT.isoformat(),ann_rules_self_check="8/8",
               cninfo_stats={"ok_queries":1,"total_watchlist":1,"failed_codes":[]},tier_counts={"RED_ALERT":1},executed_at=CUT.isoformat(),dry_run=False)
        verify_watch(rows,a,CUT,True)
        for bad in [dict(a,dry_run=True),dict(a,executed_at=(CUT-timedelta(seconds=1)).isoformat())]:
            with self.assertRaises(ValueError):
                verify_watch(rows,bad,CUT,True)

if __name__=="__main__":
    unittest.main()
