from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import unittest

from range20d_q5 import rank_day

FIXTURE = json.loads(Path(__file__).with_name("synthetic_fixture.json").read_text(encoding="utf-8"))
DIGEST = sha256(b"synthetic source bytes").hexdigest()


def inputs():
    signal = date.fromisoformat(FIXTURE["signal"])
    sessions = [date.fromisoformat(day) for day in FIXTURE["sessions"]]
    bars = []
    quals = []
    for ticker, levels in FIXTURE["codes"].items():
        for session in FIXTURE["sessions"]:
            bars.append({
                "session":session, "ticker":ticker, **levels, "low":FIXTURE["default_low"],
                "quote_status":"TRADED", "currency":"HKD", "quote_basis":"VERIFIED_RAW_UNADJUSTED",
                "quote_sha256":DIGEST, "available_at":session+"T16:55:00+08:00",
            })
        quals.append({
            "session":str(signal), "ticker":ticker, "sse_status":"BUY_SELL","szse_status":"NOT_LISTED",
            "rosters_complete":True, "roster_sha256":DIGEST, "asset_class":"ORDINARY_EQUITY",
            "class_authority":"POSITIVE_OFFICIAL", "class_sha256":DIGEST, "sfc_status":"CLEAR",
            "sfc_complete_lookback_days":365, "sfc_sha256":DIGEST,
            "range_comparability":"VERIFIED", "range_comparability_sha256":DIGEST,
            "range_comparability_start":str(sessions[0]), "available_at":str(signal)+"T18:00:00+08:00",
        })
    return signal, sessions, bars, quals


class RangeQ5(unittest.TestCase):
    def test_hard_floor_is_exact_and_tied_names_are_stable(self):
        signal, sessions, bars, quals = inputs()
        result = rank_day(signal, sessions, sessions, bars, quals)
        self.assertEqual(result["hard_pool"],FIXTURE["expected_hard_pool"])
        self.assertEqual(result["Q5"],FIXTURE["expected_Q5"])
        self.assertEqual(result["Top5"],FIXTURE["expected_Q5"])
        self.assertEqual(set(result["rejected"]),{"00006","00007"})
        self.assertEqual(rank_day(signal,sessions,sessions,list(reversed(bars)),list(reversed(quals))),result)

    def test_future_changed_price_and_eligibility_rows_never_change_D(self):
        signal, sessions, bars, quals = inputs()
        expected = rank_day(signal,sessions,sessions,bars,quals)
        future = deepcopy(bars)
        for row in future:
            if row["session"] > str(signal):
                row.update({"quote_status":"SUSPENDED","high":"999999999","amount":"0","ticker":"invalid ticker"})
        quals += [{"ticker":"invalid ticker","session":str(sessions[-1]),"asset_class":"ETF"}]
        self.assertEqual(rank_day(signal,sessions,sessions,future,quals),expected)

    def test_late_D_marks_and_future_qualification_are_not_consumed(self):
        signal, sessions, bars, quals = inputs()
        for quote in bars:
            if quote["session"] == str(signal) and quote["ticker"] == "1":
                quote["available_at"] = str(signal)+"T19:30:01+08:00"
        for row in quals:
            if row["ticker"] == "HK.00002":
                row["available_at"] = str(sessions[-1])+"T15:00:00+08:00"
        result = rank_day(signal,sessions,sessions,bars,quals)
        self.assertEqual(result["hard_pool"],["00003","00004","00005"])
        self.assertEqual(set(result["rejected"]),{"00001","00002","00006","00007"})
        self.assertEqual(result["Q5"],[])

    def test_PIT_ordinary_SFC_connect_and_suspension_fail_closed(self):
        signal, sessions, bars, quals = inputs()
        quals[0]["asset_class"] = "Equity"
        quals[1]["sfc_complete_lookback_days"] = 364
        quals[2]["sse_status"] = "SELL_ONLY"
        quals[3]["sfc_status"] = "CANNOT_CONFIRM"
        for quote in bars:
            if quote["session"] == str(signal) and quote["ticker"] == "5":
                quote["quote_status"] = "SUSPENDED"
        result = rank_day(signal,sessions,sessions,bars,quals)
        self.assertEqual(result["hard_pool"],[])
        self.assertEqual(result["Top5"],[])

    def test_no_bridging_missing_window_or_unknown_raw_comparability(self):
        signal, sessions, bars, quals = inputs()
        stale = [row for row in bars if not (row["ticker"] == "1" and row["session"] == str(sessions[2]))]
        quals[1]["range_comparability"] = "CANNOT_CONFIRM"
        result = rank_day(signal,sessions,sessions,stale,quals)
        self.assertEqual(result["rejected"]["00001"],"RANGE_WINDOW_UNKNOWN")
        self.assertEqual(result["rejected"]["00002"],"RANGE_WINDOW_UNKNOWN")
        self.assertEqual(result["hard_pool"],FIXTURE["expected_hard_pool"])
        self.assertIsNone(result["scores"].get("00001"))

    def test_exact_midrank_80_percent_does_not_enter_Q5(self):
        signal, sessions, bars, quals = inputs()
        for row in bars:
            if row["ticker"] == "HK.00002":
                row["high"] = "3.50"
        result = rank_day(signal,sessions,sessions,bars,quals)
        self.assertEqual(result["Q5"],["00001"])

    def test_old_signals_insufficient_calendar_and_duplicate_keys_fail(self):
        signal, sessions, bars, quals = inputs()
        with self.assertRaisesRegex(ValueError,"predates"):
            rank_day(date(2026,12,4),sessions,sessions,bars,quals)
        with self.assertRaisesRegex(ValueError,"20"):
            rank_day(signal,sessions[1:],sessions,bars,quals)
        with self.assertRaisesRegex(ValueError,"Connect service"):
            rank_day(signal,sessions,sessions[:-2],bars,quals)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            rank_day(signal,sessions,sessions,bars+[bars[0] | {"ticker":"HK.00001"}],quals)


if __name__ == "__main__":
    unittest.main()
