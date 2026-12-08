from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from evidence import digest, pinned, write
from runner import paired_date, register_calendar, schedule_2026, within_window
from settlement import account_plans, release_dates, settle
from shadow import BASELINE, ARM, ZONE, append, clock_status, inspect_chain, market_clock


class ShadowClockTests(unittest.TestCase):
    day = date(2026, 12, 9)
    prior = date(2026, 12, 8)

    def check(self, stamped):
        return clock_status(stamped, self.day, self.prior)

    def test_clock_before_after_and_exact_boundary(self):
        auction, entry = market_clock(self.day)
        self.assertEqual(self.check(auction-timedelta(microseconds=1)), "FROZEN_PROSPECTIVE")
        for when in (auction, entry, entry+timedelta(hours=5)):
            self.assertEqual(self.check(when), "CLOCK_VIOLATION_INVALID")

    def test_previous_close(self):
        close = datetime(2026, 12, 8, 15, tzinfo=ZONE)
        self.assertEqual(self.check(close), "FROZEN_PROSPECTIVE")
        self.assertEqual(self.check(close-timedelta(microseconds=1)), "CLOCK_VIOLATION_INVALID")

    def test_weekend_holiday_previous_session(self):
        self.assertEqual(paired_date({}, date(2026, 12, 7)), date(2026, 12, 4))
        self.assertNotIn(date(2026, 10, 5), schedule_2026())
        self.assertFalse(within_window({}, date(2026, 12, 8)))
        self.assertTrue(within_window({}, self.day))
        with self.assertRaisesRegex(ValueError, "MARKET_SESSION_NOT_VERIFIED"):
            paired_date({}, date(2027, 1, 4))

    def test_future_calendar_and_scheduled_h10_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test-calendar.json"
            start = date(2027, 1, 4)
            days = [str(start+timedelta(days=x)) for x in range(140)
                    if (start+timedelta(days=x)).weekday() < 5]
            write(path, {"official_source": "https://www.sse.com.cn/", "calendar_evidence_sha256": "0"*64,
                         "scheduled_sessions": days})
            cfg = {"official_calendar_extension": {"path": str(path), "sha256": digest(path)}}
            self.assertEqual(release_dates({}, datetime(2028, 1, 1, tzinfo=ZONE))[1],
                             "NOOP_OFFICIAL_CALENDAR_INCOMPLETE")
            ((planned, maturity), status) = release_dates(cfg, datetime(2028, 1, 1, tzinfo=ZONE))
            self.assertEqual(len(planned), 60)
            self.assertEqual(status, "READY")
            self.assertGreater(maturity, planned[-1])
            self.assertEqual(release_dates(cfg, datetime.combine(maturity, datetime.min.time(), ZONE))[1],
                             "NOOP_H10_EXIT_NOT_OBSERVABLE")


class LedgerTests(unittest.TestCase):
    day = ShadowClockTests.day
    prior = ShadowClockTests.prior

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.record = {"kind": "SNAPSHOT", "entry_day": str(self.day), "legs": {ARM: {}, BASELINE: {}}, "FIT": 0}

    def record_at(self, stamped):
        with patch("shadow.now", return_value=stamped):
            return append(self.path, self.record, snapshot_session=self.day, previous_session=self.prior)

    def test_append_duplicate_and_late_irreversible(self):
        late = self.record_at(market_clock(self.day)[1])
        self.assertEqual(late["status"], "CLOCK_VIOLATION_INVALID")
        self.assertIsNone(late["legs"])
        self.assertIsNone(late["signal_frozen_at"])
        self.assertEqual(self.record_at(market_clock(self.day)[0]-timedelta(seconds=1))["status"],
                         "NOOP_ALREADY_RECORDED")
        self.assertEqual(len(inspect_chain(self.path)), 1)
        with self.assertRaisesRegex(ValueError, "OBSERVATION_REQUIRES_VALID_FREEZE"):
            append(self.path, {"kind": "OBSERVATION", "entry_day": str(self.day),
                               "frozen_record_id": late["record_id"]})

    def test_valid_link_correction_and_tamper_detection(self):
        timely = self.record_at(market_clock(self.day)[0]-timedelta(seconds=1))
        self.assertEqual(timely["status"], "FROZEN_PROSPECTIVE")
        corrections = {"kind": "CORRECTION", "entry_day": str(self.day),
                       "supersedes_record_id": timely["record_id"], "note": "source note"}
        with self.assertRaisesRegex(ValueError, "CORRECTION_IS_ANNOTATION_ONLY"):
            append(self.path, corrections | {"legs": {}})
        after = append(self.path, corrections)
        self.assertEqual(after["prev_sha256"], timely["record_id"])
        original = next(self.path.glob("00000001_*.json"))
        original.write_text(json.dumps(timely | {"status": "wrong"}))
        with self.assertRaisesRegex(ValueError, "SHADOW_CHAIN_INVALID"):
            inspect_chain(self.path)

    def test_reveal_does_not_select_caller_output(self):
        with self.assertRaisesRegex(ValueError, "SETTLEMENT_FIXED_OUTPUT_PATH"):
            settle({}, None, None, {}, "test", self.path, self.path/"alternative.json")

    def test_official_calendar_hash_and_sessions_are_immutable(self):
        path = self.path/"cal-source.json"
        evidence = {"official_source": "https://www.sse.com.cn/", "calendar_evidence_sha256": "f"*64,
                    "scheduled_sessions": ["2027-01-04","2027-01-05"]}
        write(path, evidence)
        config = {"official_calendar_extension":{"path":str(path),"sha256":digest(path)}}
        ledger = self.path/"shadow"
        register_calendar(config, ledger, "test-contract")
        register_calendar(config, ledger, "test-contract")
        self.assertEqual(len(inspect_chain(ledger)), 1)
        with self.assertRaisesRegex(ValueError, "REGISTERED_OFFICIAL_CALENDAR_REQUIRED"):
            register_calendar({}, ledger, "test-contract")
        changed = self.path/"changed.json"
        write(changed, evidence | {"scheduled_sessions":["2027-01-05"]})
        with self.assertRaisesRegex(ValueError, "OFFICIAL_CALENDAR_EXTENSION_DRIFT"):
            register_calendar({"official_calendar_extension":{"path":str(changed),"sha256":digest(changed)}},
                              ledger, "test-contract")

    def test_hash_mismatch_rejected(self):
        path = self.path/"pin.json"
        write(path, {"version": 1})
        expected = digest(path)
        self.assertEqual(pinned(path, expected)["version"], 1)
        path.write_text('{"version": 2}')
        with self.assertRaisesRegex(ValueError, "SHA256_MISMATCH"):
            pinned(path, expected)


class TerminalPlanTests(unittest.TestCase):
    def test_post_window_keeps_buffer_but_no_new_entry(self):
        tape = SimpleNamespace(codes=np.array(["A", "B"]), days=np.array(["2026-12-08", "2026-12-09"]))
        stage = SimpleNamespace(tape=tape, start=0, stop=2)
        legs = {ARM: {"candidate_codes": ["A"], "buffer_top20pct_codes": ["B"]},
                BASELINE: {"B1":{"candidate_codes":["B"],"target_weight_per_ticket":.01},
                           "PFT":{"candidate_codes":[],"target_weight_per_ticket":0.}}}
        rows = {"2026-12-08": {"scope":"ENTRY","legs":legs},
                "2026-12-09": {"scope":"BUFFER_SUPPORT","legs":legs}}
        ranks, plans, weights = account_plans(stage, rows)
        self.assertEqual(ranks, [((0,), frozenset({1})), ((), frozenset({1}))])
        self.assertEqual(plans, [((1,), ()), ((), ())])
        self.assertEqual(weights, [(.01, None), (None, None)])


class FeatureTransparencyTests(unittest.TestCase):
    def test_exact_pullback_states_and_counts(self):
        import sys
        from signed_inputs import OPS
        for path in ("w4_r09_whitebox_path_quality", "w4_r06_whitebox_train_and_surgery/research",
                     "w4_top200_whitebox_rsi_loop/research"):
            sys.path.insert(0, str(OPS / path))
        from transparency import path_states

        arr = np.ones((42, 2))
        op, hi, lo, vol = 10.*arr, 10.*arr, 10.*arr, 100.*arr
        cl = op.copy()
        hi[20] = cl[20] = 10.4
        vol[20] = 210.
        valid = np.ones(cl.shape, dtype=bool)
        valid[21, 1] = False
        status, ratio, counts = path_states(op, hi, lo, cl, vol, valid)
        self.assertEqual(list(status[19, :]), [0,0])
        self.assertEqual(list(status[20, :]), [1,1])
        self.assertEqual(list(status[23, :]), [3,2])
        self.assertEqual(list(status[40, :]), [0,0])
        self.assertAlmostEqual(ratio[23,0], 100/210)
        self.assertEqual(ratio[23,1], 1.)
        self.assertEqual(counts[1][23,1], 23)


if __name__ == "__main__":
    unittest.main()
