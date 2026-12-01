"""Synthetic-only checks. No Reader, market prices or legacy historical runner are called."""
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import unittest

import numpy as np
import pandas as pd

from build_act086_forward_snapshot import dependencies, features
from run_act086_forward_paper_recorder import (
    ARMS, CORE, STRICT, LOCAL, database, gate_rows, physical_evidence, record, runtime, session_guard, step_book,
)

HERE = Path(__file__).resolve().parent
DATES = [int(d.strftime("%Y%m%d")) for i in range(30)
         if (d := date(2026, 12, 2) + timedelta(days=i)).weekday() < 5]
FREEZE = {"first_complete_trade_date": DATES[0], "frozen_at_shanghai": "2026-12-01T18:00:00+08:00", "sessions": DATES}
SOURCE = {"pins": {"manifest": "a"*64}, "kind": "SYNTHETIC_TEST_NOT_MARKET"}
CANONICAL_LO = {"bucket": 0, "fraction": 0.1}
FUNCTIONS = runtime(HERE.parents[1])


def now(when, clock="16:00:00"):
    return datetime.fromisoformat(f"{date.fromisoformat(str(when))}T{clock}+08:00").astimezone(LOCAL)


def sample(code, flag, j=0., amount=100_000_000., bucket=0, d=DATES[0]):
    flags = [0]*11
    flags[flag] = 1
    chart = pd.DataFrame({"trade_date": [(date.fromisoformat(str(d))-timedelta(days=i)).strftime("%Y%m%d")
                                         for i in reversed(range(60))]})
    for c in ("open", "high", "low", "close", "volume", "J", "zge_white_line", "zge_yellow_line"):
        chart[c] = 10.0
    return {"code": code, "D": d, "amount20": amount, "daily_J": j, "daily_wy_state": 1,
            "stock_bucket": bucket, "flags": flags, "tightness": 0.04, "_review_group": chart}


def authoritative_fixture(session, codes, active=True):
    return {"quotes": {c: {"state": "KNOWN", "session": session, "active": active, "one": False,
                            "corporate": False, "open": 10., "close": 11., "raw_open": 9.,
                            "raw_close": 10., "prior_close": 10., "stable_adjusted_basis_id": "synthetic-stable-1"}
                       for c in codes},
            "physical_review_evidence": {}, "input_sha256": "b"*64, "observed_at": now(session, "15:30:00").isoformat()}


class ForwardFixture(unittest.TestCase):
    def test_date_gate_has_no_backfill_or_pre_close(self):
        self.assertEqual(session_guard(FREEZE, DATES[0], now(DATES[0])), 0)
        for submitted, wall in ((20261130, now(DATES[0])), (20261201, now(DATES[0])),
                                (DATES[0], now(DATES[0], "15:29:59")), (DATES[0], now(DATES[1])),
                                (20261205, now(20261205)), (DATES[1], now(DATES[0]))):
            with self.assertRaises(ValueError):
                session_guard(FREEZE, submitted, wall)

    def test_amount_star_tags_j_and_ties(self):
        given = {
            "000001.SZ": sample("000001.SZ", 3, j=55., amount=50_000_000.),
            "000002.SZ": sample("000002.SZ", 3, j=54.999, amount=199_999_999.),
            "000003.SZ": sample("000003.SZ", 3, j=54.99, amount=200_000_000.),
            "000004.SZ": sample("000004.SZ", 3, j=None),
            "300003.SZ": sample("300003.SZ", 9, j=85., bucket=2),
            "300004.SZ": sample("300004.SZ", 9, j=85.001, bucket=2),
            "688001.SH": sample("688001.SH", 3, j=40.),
            "600000.SH": sample("600000.SH", 6, j=40.),
        }
        a, core, charts, diag = gate_rows(given, 0, 0, CORE, FUNCTIONS)
        b, strict, _, stat = gate_rows(given, 0, 0, STRICT, FUNCTIONS)
        self.assertEqual([x[1] for x in core], ["000001.SZ", "000002.SZ", "000004.SZ", "300003.SZ", "600000.SH"])
        self.assertEqual([x[1] for x in strict], ["000002.SZ", "300003.SZ", "600000.SH"])
        self.assertEqual({x["code"]: x["mechanical_status"] for x in b}["000004.SZ"], "UNKNOWN")
        self.assertEqual(charts[0]["chart_status"], "AVAILABLE")
        self.assertEqual(sum(diag["status_counts"].values()), len(given))
        self.assertEqual(sum(stat["status_counts"].values()), len(given))

    def test_book_exact_exit_one_and_r2_open_deferral(self):
        code = "600000.SH"
        first = step_book(CORE, DATES, 0, .2, [(0, code, 8, .01)], None, None, FUNCTIONS)
        self.assertEqual(first["next_open_order_intents"][0][1], code)
        evidence = authoritative_fixture(DATES[1], [code])
        second = step_book(CORE, DATES, 1, .6, [], first, evidence, FUNCTIONS)
        self.assertEqual([x["op"] for x in second["paper_execution_proxy_events"]], ["BUY", "QUEUE"])
        self.assertEqual(second["paper_execution_proxy_events"][1]["reason"], "R2_HIGH_FORCE_EXIT")
        blocked = authoritative_fixture(DATES[2], [code], active=False)
        third = step_book(CORE, DATES, 2, .1, [(2, "000001.SZ", 8, .01)], second, blocked, FUNCTIONS)
        self.assertEqual(third["paper_execution_proxy_events"][0]["op"], "DEFER_SELL")
        self.assertEqual(third["next_open_order_intents"], [])
        reopened = authoritative_fixture(DATES[3], [code])
        fourth = step_book(CORE, DATES, 3, .1, [], third, reopened, FUNCTIONS)
        self.assertEqual(fourth["paper_execution_proxy_events"][0]["op"], "SELL")
        self.assertEqual(fourth["paper_execution_proxy_events"][0]["phase"], "open")
        p = first
        for i in range(1, 11):
            p = step_book(CORE, DATES, i, .2, [], p, authoritative_fixture(DATES[i], [code]), FUNCTIONS)
        self.assertEqual(p["paper_execution_proxy_events"][-1]["phase"], "close")
        self.assertEqual(p["paper_execution_proxy_events"][-1]["reason"], "NOMINAL_EXPIRY_CLOSE")

    def test_unknown_execution_does_not_invent_book(self):
        code = "600000.SH"
        first = step_book(CORE, DATES, 0, .2, [(0, code, 8, .01)], None, None, FUNCTIONS)
        next_day = step_book(CORE, DATES, 1, .2, [], first, None, FUNCTIONS)
        self.assertEqual(next_day["status"], "HOLD_NEEDS_EVIDENCE")
        self.assertEqual(next_day["unconfirmed_legacy_proxy_symbols"], [code])
        self.assertIsNone(next_day["state"])

    def test_raw_price_gap_keeps_candidate_record(self):
        code = "600000.SH"
        release = "e"*64
        for side in ("raw_open", "raw_close"):
            with self.subTest(side=side), closing(database(":memory:", release)) as conn:
                first = sample(code, 3, j=40.)
                with conn:
                    record(conn, release, FREEZE, 0, now(DATES[0]), SOURCE, CANONICAL_LO, {code: first}, None, FUNCTIONS)
                current = sample(code, 3, j=40., d=DATES[1])
                prior_quotes = authoritative_fixture(DATES[1], [code])
                prior_quotes["quotes"][code][side] = None
                with conn:
                    result = record(conn, release, FREEZE, 1, now(DATES[1]), SOURCE, CANONICAL_LO, {code: current},
                                    prior_quotes, FUNCTIONS)
                self.assertEqual(result["status"], "HOLD_NEEDS_EVIDENCE")
                updated = json.loads(conn.execute("SELECT payload FROM mechanical WHERE session=?", (DATES[1],)).fetchone()[0])
                for arm in ARMS:
                    self.assertEqual(updated["arms"][arm]["paper"]["reason"], "RAW_EXECUTION_PRICE_UNKNOWN")
                    self.assertEqual(len(updated["arms"][arm]["cards"]), 1)

    def test_same_auction_price_before_order_and_round_lot(self):
        d = DATES[1]
        code = "000001.SZ"
        facts = {"submit_time": now(d, "09:22:10").isoformat(), "price_known_at": now(d, "09:21:05").isoformat(),
                 "match_observed_at": now(d, "09:25:10").isoformat(), "pre_submit_raw_limit_price": 11.,
                 "submitted_shares": 200, "filled_shares": 100, "available_auction_quantity_shares": 100,
                 "status": "PARTIAL", "evidence_id": "synthetic"}
        records = {f"{CORE}/{code}": facts}
        self.assertEqual(physical_evidence(records, d, [(0, code)], CORE, now(d))[code]["status"], "PARTIAL")
        facts["price_known_at"] = now(d, "09:25:00").isoformat()
        with self.assertRaises(ValueError):
            physical_evidence(records, d, [(0, code)], CORE, now(d))
        facts["price_known_at"] = now(d, "09:21:05").isoformat()
        facts["submitted_shares"] = 150
        with self.assertRaises(ValueError):
            physical_evidence(records, d, [(0, code)], CORE, now(d))

    def test_nested_match_timestamp_cannot_exceed_execution_bundle(self):
        code = "000001.SZ"
        release = "e"*64
        with closing(database(":memory:", release)) as conn:
            with conn:
                record(conn, release, FREEZE, 0, now(DATES[0]), SOURCE, CANONICAL_LO,
                       {code: sample(code, 3, j=40.)}, None, FUNCTIONS)
            d = DATES[1]
            execution = authoritative_fixture(d, [code])
            execution["physical_review_evidence"][f"{CORE}/{code}"] = {
                "submit_time": now(d, "09:22:10").isoformat(), "price_known_at": now(d, "09:21:05").isoformat(),
                "match_observed_at": now(d, "15:45:00").isoformat(), "pre_submit_raw_limit_price": 11.,
                "submitted_shares": 200, "filled_shares": 100, "available_auction_quantity_shares": 100,
                "status": "PARTIAL", "evidence_id": "synthetic",
            }
            with self.assertRaisesRegex(ValueError, "chronology"), conn:
                record(conn, release, FREEZE, 1, now(d), SOURCE, CANONICAL_LO,
                       {code: sample(code, 3, j=40., d=d)}, execution, FUNCTIONS)
            self.assertEqual(conn.execute("SELECT count(*) FROM mechanical").fetchone(), (1,))

    def test_denominator_and_tracker_database_isolation(self):
        code = "000001.SZ"
        release = "e"*64
        with closing(database(":memory:", release)) as conn:
            with self.assertRaises(ValueError):
                record(conn, release, FREEZE, 1, now(DATES[1]), SOURCE, CANONICAL_LO, {}, None, FUNCTIONS)
            for i in range(3):
                close = now(DATES[i])
                facts = sample(code, 3, j=40., d=DATES[i])
                ex = None if i == 0 else authoritative_fixture(DATES[i], [code])
                with conn:
                    output = record(conn, release, FREEZE, i, close, SOURCE, CANONICAL_LO, {code: facts}, ex, FUNCTIONS)
                self.assertEqual(output["status"], "PASS_RECORDING_ONLY")
            latest = json.loads(conn.execute("SELECT payload FROM mechanical WHERE session=?", (DATES[2],)).fetchone()[0])
            for arm in ARMS:
                self.assertEqual([x["age"] for x in latest["arms"][arm]["read_only_tracker"]], [2, 1, 0])
            unchanged = conn.execute("SELECT digest FROM mechanical ORDER BY session").fetchall()
            with conn:
                output = record(conn, release, FREEZE, 2, now(DATES[2]), SOURCE, CANONICAL_LO, {},
                                authoritative_fixture(DATES[2], [code]), FUNCTIONS)
            self.assertEqual(output["status"], "REUSED_IDENTICAL_RECORD")
            self.assertEqual(unchanged, conn.execute("SELECT digest FROM mechanical ORDER BY session").fetchall())

    def test_owner_feature_math_800_window_synthetic(self):
        d = date.fromisoformat(str(DATES[0]))
        days = sorted(day for i in range(1200)
                      if (day := d-timedelta(days=i)).weekday() < 5)[-800:]
        ints = [int(x.strftime("%Y%m%d")) for x in days]
        code = "000001.SZ"
        frame = pd.DataFrame({"trade_date": ints, "ts_code": code, "name": "SYNTHETIC_NOT_A_SIGNAL"})
        for f in ("open", "high", "low", "close", "volume", "BBI", "zge_white_line", "zge_yellow_line", "J",
                  "ma5", "ma10", "ma20", "ma60", "amount"):
            frame[f] = 10.
        frame["BBI"], frame["zge_white_line"], frame["zge_yellow_line"], frame["amount"] = 11., 10., 9., 50_000_000.
        radar, pinned = dependencies(HERE.parents[1])
        rows, breadth = features(frame, {code}, ints, ints[-1], radar, pinned, np)
        self.assertEqual(breadth["denominator"], 1)
        self.assertEqual(rows[code]["p750"], .5)
        self.assertEqual(rows[code]["flags"][0], 1)
        self.assertEqual(rows[code]["amount20"], 50_000_000.)
        self.assertGreaterEqual(rows[code]["weekly"]["rows"], 114)
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
