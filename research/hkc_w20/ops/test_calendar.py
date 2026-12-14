"""Offline date rollover checks. Use a pinned HK057 securities calendar."""
import json, unittest
from datetime import date,timedelta
from unittest.mock import patch
import hk_sessions
import v5_hk_catalyst_sources as v

class SessionTests(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(v.window_for(date(2026,12,15)).previous,date(2026,12,14))
        sessions=set(hk_sessions.sessions())
        previous=date(2026,12,31)
        count=0
        for i in range(365):
            day=date(2027,1,1)+timedelta(days=i)
            w=v.window_for(day)
            if day not in sessions:
                self.assertIsNone(w)
            else:
                self.assertEqual((w.previous,w.cutoff.strftime('%H%M'),w.deadline.strftime('%H%M')),(previous,'0830','0839'))
                previous=day
                count+=1
        self.assertEqual(count,248)
        with self.assertRaises(v.Fail):v.window_for(date(2028,1,3))
        with self.assertRaises(v.Fail):v.open_day(date(2027,1,4),connect=True)
        with patch.object(hk_sessions,'SHA','bad'),self.assertRaises(v.Fail):v.window_for(date(2027,1,4))

    def test_ambiguous_settlement(self):
        day=date(2027,1,4)
        for title in ("Southbound trading holiday, settlement only",
                      "Stock Connect - no trading / settlement",
                      "South-bound not open for trading; settlement", "港股通休市",
                      "Southbound - settlement is closed", "Southbound - no settlement"):
            event=dict(name=title,startdate=str(day),enddate=str(day))
            raw=("var calendarDataSource = "+repr(json.dumps(dict(monthly=[event]),ensure_ascii=False))+";").encode()
            with self.assertRaises(v.Fail):v.check_events(day,raw)

    def test_connect(self):
        day=date(2027,1,4)
        def blob(rows):
            return ('var calendarDataSource = '+repr(json.dumps(dict(monthly=rows)))+';').encode()
        self.assertEqual(v.check_events(day,blob([]))['url'],v.event_url(day))
        for name in ['Southbound Trading is Closed','Stock Connect uncertainty','']:
            raw=blob([dict(name=name,startdate=str(day),enddate=str(day))])
            with self.assertRaises(v.Fail):v.sources(v.window_for(day),deadline=None,capture=lambda _:raw)
        with self.assertRaises(v.Fail):v.check_events(day,b'bad')
        with self.assertRaises(v.Fail):v.parse_sse(b'v5({"result":[],"pageHelp":{"total":0,"pageCount":1,"pageNo":1}})',day)
        with self.assertRaises(v.Fail):v.parse_szse([],day)
        self.assertNotEqual(v.calendar_refs(day),v.CALENDAR_REFS)
