"""Pure synthetics with pinned V1 test suite; never calls capture or real filesystem data."""
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import run_act086_forward_paper_recorder_v1_1 as r

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
V1 = r.load_v1(REPO)
V1_TEST = "7e11cde159504bdfc76209f1c67cd64b7a7f61bdc05a37279845dd3c161a5be4"
PINS = {"history_market_bytes": 0, "historical_strategy_invocations": 0, "real_ledger_reads": 0,
        "real_ledger_writes": 0, "external_downloads": 0}
original_tests = REPO / "verification/act086_frozen_contract/test_act086_forward_paper.py"
r.checked(original_tests, V1_TEST)
original_spec = importlib.util.spec_from_file_location("frozen_v1_synthetic", original_tests)
orig = importlib.util.module_from_spec(original_spec)
original_spec.loader.exec_module(orig)

BASE = {**orig.FREEZE, "version": 1, "task": "ACT086", "status": "SIGNED_RECORDING_RELEASE",
        "contract_sha256": r.CONTRACT, "engineering_only_first_20_signal_sessions": orig.DATES[:20]}
INITIAL = {"version": r.VERSION, "base_release_sha256": r.BASE_RELEASE,
           "mechanical_contract_sha256": r.CONTRACT, "recorder_sha256": r.current_source_sha(),
           "prev_release_sha256": None, "signed_at": "2026-12-01T22:00:00+08:00",
           "sessions": orig.DATES, "official_calendar": None}
INITIAL_RAW = (r.encoded(INITIAL) + "\n").encode()
INITIAL_SHA = sha256(INITIAL_RAW).hexdigest()
ADD = {"dates": [20270104, 20270105, 20270106, 20270107, 20270108, 20270111, 20270112, 20270113],
       "source_documents": [
           {"url": f"https://{h}/disclosure/SYNTHETIC_NOT_OFFICIAL", "sha256": x * 64,
            "public_available_at": "2026-12-30T20:00:00+08:00"}
           for h, x in (("www.sse.com.cn", "1"), ("www.szse.cn", "2"))],
       "source_explanation": "SYNTHETIC ONLY. No real opening calendar attestation performed."}
NEXT = {**INITIAL, "prev_release_sha256": INITIAL_SHA, "sessions": orig.DATES + ADD["dates"],
        "official_calendar": ADD, "signed_at": "2026-12-31T18:00:00+08:00"}
NEXT_RAW = (r.encoded(NEXT) + "\n").encode()
NEXT_SHA = sha256(NEXT_RAW).hexdigest()
CODE = "000001.SZ"
SECOND = "000002.SZ"
NOW = orig.now
FUN = orig.FUNCTIONS


def state_db():
    conn = r.connection(":memory:")
    r.sql_schema(conn)
    with conn:
        conn.execute("INSERT INTO v11_meta VALUES(1,?,?,?)", (r.VERSION, INITIAL_SHA, INITIAL_RAW.decode()))
    return conn


def date_input(day, codes=(CODE,)):
    return {c: orig.sample(c, 3, j=40., d=day) for c in codes}


def record(conn, idx, codes=(), observation=None, release=INITIAL, release_sha=INITIAL_SHA):
    day = release["sessions"][idx]
    with conn:
        return r.record_day(conn, V1, BASE, release_sha, release, day, NOW(day), orig.SOURCE,
                            orig.CANONICAL_LO, date_input(day, codes), observation, FUN)


def day_payload(conn, i, release=INITIAL):
    return r.read_by_ref(conn, "DAILY", release["sessions"][i])[1]


def write_evidence(path, day, symbols):
    doc = {**orig.authoritative_fixture(day, symbols), "session": day, "source_manifest_sha256": "9"*64,
           "canonical_session_manifest_sha256": orig.SOURCE["pins"]["manifest"],
           "source_kind": "V4_OWNER_ATTESTED_EXECUTION_OBSERVATION", "owner_receipt_id": "SYNTHETIC_EVIDENCE"}
    doc.pop("input_sha256")
    raw = r.encoded(doc).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def request(conn, idx, evidence_sha, late_day):
    day = INITIAL["sessions"][idx]
    return {"target_session_date": day, "original_missing_receipt_id": r.read_by_ref(conn, "DAILY", day)[0],
            "evidence_source_sha256": evidence_sha, "evidence_public_available_ts": NOW(day, "15:40:00").isoformat(),
            "evidence_actual_arrival_ts": NOW(late_day, "11:00:00").isoformat(),
            "evidence_custody_id": "SYNTHETIC_RECEIPT"}


class NewTests(unittest.TestCase):
    def test_T10_persistent_fail_closed(self):
        with closing(state_db()) as conn:
            self.assertEqual(record(conn, 0, (CODE,))["status"], "PASS_RECORDING_ONLY")
            self.assertEqual(record(conn, 1)["status"], "HOLD_NEEDS_EVIDENCE")
            self.assertEqual(record(conn, 2, observation=orig.authoritative_fixture(orig.DATES[2], [CODE]))["status"],
                             "HOLD_NEEDS_EVIDENCE")
            for a in r.ARMS:
                held = day_payload(conn, 2)["arms"][a]
                self.assertEqual(held["paper"]["reason"], "PREVIOUS_SESSION_BOOK_INCOMPLETE")
                self.assertIsNone(held["paper"]["state"])
                self.assertEqual(held["execution_and_exposure"]["opening_orders"], {})
            self.assertEqual(conn.execute("SELECT count(*) FROM recovery_events").fetchone(), (0,))
        with closing(state_db()) as conn:
            record(conn, 0, (CODE,))
            record(conn, 1, observation=orig.authoritative_fixture(orig.DATES[1], [CODE]))
            record(conn, 2)
            record(conn, 3)
            for a in r.ARMS:
                for i in (2, 3):
                    orphan = day_payload(conn, i)["arms"][a]["execution_and_exposure"]["position_exposures"][CODE]
                    self.assertIsNone(orphan["unexited_days"])
                    self.assertEqual(orphan["residual_position"]["basis"], "LAST_KNOWN_LEGACY_FRACTIONAL_PROXY")
                    self.assertGreater(orphan["residual_position"]["shares"], 0)

    def test_T11_append_only_recovery(self):
        with closing(state_db()) as conn, TemporaryDirectory() as folder:
            record(conn, 0, (CODE,))
            record(conn, 1, (SECOND,))
            record(conn, 2)
            exit_holds = conn.execute("SELECT * FROM mechanical WHERE session>?", (orig.DATES[0],)).fetchall()
            temp = Path(folder)
            paths = [temp / f"e{i}.json" for i in (1, 2)]
            late_day = orig.DATES[3]
            one = request(conn, 1, write_evidence(paths[0], orig.DATES[1], [CODE]), late_day)
            two = request(conn, 2, write_evidence(paths[1], orig.DATES[2], [CODE, SECOND]), late_day)
            with self.assertRaisesRegex(ValueError, "preceding incomplete"), conn:
                r.add_recovery(conn, BASE, V1, INITIAL_SHA, NOW(late_day), two, paths[1], FUN)
            with self.assertRaisesRegex(ValueError, "arrival clocks"), conn:
                r.add_recovery(conn, BASE, V1, INITIAL_SHA, NOW(late_day),
                               {**one, "evidence_actual_arrival_ts": NOW(orig.DATES[1], "15:45:00").isoformat()},
                               paths[0], FUN)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"), conn:
                r.add_recovery(conn, BASE, V1, INITIAL_SHA, NOW(late_day), {**one, "evidence_source_sha256": "a"*64},
                               paths[0], FUN)
            for ticket, path in zip((one, two), paths, strict=True):
                with conn:
                    done = r.add_recovery(conn, BASE, V1, INITIAL_SHA, NOW(late_day), ticket, path, FUN)
                    self.assertEqual(done["status"], r.MODE)
            self.assertEqual(exit_holds, conn.execute("SELECT * FROM mechanical WHERE session>?", (orig.DATES[0],)).fetchall())
            for statement in ("UPDATE mechanical SET payload='bad' WHERE session=?",
                              "DELETE FROM mechanical WHERE session=?",
                              "INSERT OR REPLACE INTO mechanical VALUES (?,'different','bad')"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "Append-only"), conn:
                    conn.execute(statement, (orig.DATES[1],))
            event = r.audit(conn, BASE, NOW(late_day))[3][orig.DATES[2]][1]
            for arm in r.ARMS:
                order = event["arms"][arm]["execution_and_exposure"]["opening_orders"][SECOND]
                self.assertIsNone(order["signal_intent_ts"])
                self.assertIsNone(order["first_legal_executable_ts"])
                self.assertIsNone(order["actual_or_simulated_fill_ts"])
                self.assertTrue(order["proxy_ledger_not_real_execution"])
            self.assertEqual(record(conn, 3, observation=orig.authoritative_fixture(late_day, [CODE, SECOND]))["status"],
                             "PASS_RECORDING_ONLY")
            self.assertTrue(day_payload(conn, 3)["has_late_evidence_rebuild"])

    def test_T12_legacy_snapshot_to_cross_year(self):
        with TemporaryDirectory() as folder:
            old_file = Path(folder) / "v1-synthetic.sqlite"
            new_file = Path(folder) / "v11-synthetic.sqlite"
            with closing(V1.database(old_file, r.BASE_RELEASE)) as v1_conn:
                for i, day in enumerate(orig.DATES):
                    features = date_input(day, (CODE,)) if day == 20261229 else (
                        date_input(day, (SECOND,)) if day == 20261231 else {})
                    ex = orig.authoritative_fixture(day, [CODE]) if day >= 20261230 else None
                    with v1_conn:
                        built = V1.record(v1_conn, r.BASE_RELEASE, orig.FREEZE, i, NOW(day), orig.SOURCE,
                                          orig.CANONICAL_LO, features, ex, FUN)
                    self.assertEqual(built["status"], "PASS_RECORDING_ONLY")
            before = old_file.read_bytes()
            old_sha, tail = sha256(before).hexdigest(), built["sha256"]
            r.create_ledger(new_file, INITIAL_RAW, INITIAL_SHA)
            rows = r.legacy_snapshot(old_file, old_sha, tail, orig.DATES)
            with closing(r.existing_ledger(new_file, writable=True)) as conn:
                end = NOW(20261231, "19:00:00")
                with conn:
                    result = r.import_snapshot(conn, INITIAL, INITIAL_SHA, BASE, end, rows, old_sha, tail)
                self.assertEqual(result["original_v1_tail_sha256"], tail)
                old, final_release, originals, effective, parent = r.audit(conn, BASE, end)
                req = r.handover_body("synthetic", old, final_release, NEXT_SHA, NEXT, originals, effective, parent)
                self.assertEqual(req["last_v1_original_record_hash"], tail)
                for a in r.ARMS:
                    self.assertEqual(req["carryover_positions_json"][a][CODE]["opened_session"], 20261230)
                    self.assertEqual(req["carryover_positions_json"][a][CODE]["remaining_holding_sessions"], 8)
                    self.assertEqual(req["carryover_pending_orders_json"][a]["next_open_orders"][0][1], SECOND)
                with conn:
                    done = r.add_handover(conn, BASE, INITIAL_SHA, NEXT_RAW, NEXT_SHA, end, req, r.digest(req))
                self.assertEqual(done["active_release_sha256"], NEXT_SHA)
                active, _, old_records_after, _, handover_hash = r.audit(conn, BASE, end)
                self.assertEqual((active, old_records_after, handover_hash), (NEXT_SHA, originals, done["handover_sha256"]))
                d = NEXT["sessions"][len(orig.DATES)]
                self.assertEqual(record(conn, len(orig.DATES), observation=orig.authoritative_fixture(d, [CODE, SECOND]),
                                        release=NEXT, release_sha=NEXT_SHA)["status"], "PASS_RECORDING_ONLY")
                self.assertEqual(day_payload(conn, len(orig.DATES), NEXT)["prev_record_hash"], handover_hash)
            self.assertEqual(old_file.read_bytes(), before)

    def test_T13_illegal_rollover_fail_closed(self):
        with closing(state_db()) as conn:
            for i in range(len(orig.DATES)):
                record(conn, i)
            wall = NOW(20261231, "19:00:00")
            with self.assertRaisesRegex(ValueError, "another release"), conn:
                record(conn, len(orig.DATES), release=NEXT, release_sha=NEXT_SHA)
            changed = {**NEXT, "mechanical_contract_sha256": "0"*64}
            raw = r.encoded(changed).encode()
            with self.assertRaisesRegex(ValueError, "mechanical contract"), conn:
                r.add_handover(conn, BASE, INITIAL_SHA, raw, sha256(raw).hexdigest(), wall, {}, "0"*64)
            _, _, d, e, parent = r.audit(conn, BASE, wall)
            handover = r.handover_body("synthetic", INITIAL_SHA, INITIAL, NEXT_SHA, NEXT, d, e, parent)
            with self.assertRaisesRegex(ValueError, "independently pinned"), conn:
                r.add_handover(conn, BASE, INITIAL_SHA, NEXT_RAW, NEXT_SHA, wall, handover, "0"*64)
            altered = {**NEXT, "sessions": NEXT["sessions"][1:]}
            raw = r.encoded(altered).encode()
            with self.assertRaisesRegex(ValueError, "calendar rewrite"), conn:
                r.add_handover(conn, BASE, INITIAL_SHA, raw, sha256(raw).hexdigest(), wall, handover, r.digest(handover))
            self.assertEqual(r.last_hash(conn), parent)
            self.assertEqual(conn.execute("SELECT count(*) FROM release_chain_handovers").fetchone(), (0,))

    def test_T14_three_clocks_and_unexited_exposure(self):
        with closing(state_db()) as conn:
            record(conn, 0, (CODE,))
            d = orig.DATES[1]
            execution = orig.authoritative_fixture(d, [CODE])
            for a in r.ARMS:
                execution["physical_review_evidence"][f"{a}/{CODE}"] = {
                    "submit_time": NOW(d, "09:22:10").isoformat(), "price_known_at": NOW(d, "09:21:05").isoformat(),
                    "match_observed_at": NOW(d, "09:25:10").isoformat(),
                    "simulated_fill_at": NOW(d, "09:25:00").isoformat(), "pre_submit_raw_limit_price": 10.,
                    "submitted_shares": 100, "filled_shares": 100, "available_auction_quantity_shares": 100,
                    "status": "FULL", "evidence_id": "synthetic"}
            record(conn, 1, observation=execution)
            for a in r.ARMS:
                opener = day_payload(conn, 1)["arms"][a]["execution_and_exposure"]["opening_orders"][CODE]
                self.assertEqual(opener["signal_intent_ts"], NOW(orig.DATES[0]).isoformat())
                self.assertEqual(opener["first_legal_executable_ts"], NOW(d, "09:15:00").isoformat())
                self.assertEqual(opener["actual_or_simulated_fill_ts"], NOW(d, "09:25:00").isoformat())
                self.assertEqual(opener["ordered_qty"], 100)
                self.assertEqual(opener["estimated_fee"], .5)
                self.assertTrue(opener["proxy_ledger_not_real_execution"])
            for i in range(2, 13):
                dt = orig.DATES[i]
                observation = orig.authoritative_fixture(dt, [CODE], active=(i != 10))
                if i == 11:
                    observation["quotes"][CODE].update(one=True, close=8., open=8., raw_open=8., raw_close=8.)
                record(conn, i, observation=observation)
            trigger = NOW(orig.DATES[10], "14:57:00").isoformat()
            for a in r.ARMS:
                selected = [day_payload(conn, i)["arms"][a]["execution_and_exposure"]["position_exposures"][CODE]
                            for i in (10, 11, 12)]
                self.assertEqual([x["unexited_days"] for x in selected], [1, 2, 2])
                self.assertEqual([x["first_exit_trigger_ts"] for x in selected], [trigger] * 3)
                self.assertEqual(selected[0]["unfilled_reason"], "NO_POSITIVE_VOLUME_OR_SUSPENDED")
                self.assertEqual(selected[1]["unfilled_reason"], "ONE_PRICE_DOWN_SELL_BLOCK")
                self.assertEqual(selected[1]["same_direction_exit_concentration"]["fraction_of_residual_positions"], 1)
                self.assertLess(selected[1]["worst_unrealized_loss"], 0)
                self.assertEqual(selected[2]["residual_position"]["shares"], 0)
                self.assertIsNone(selected[2]["actual_or_simulated_fill_ts"])
                self.assertEqual(selected[2]["actual_fill_status"], "PROXY_RESEARCH_ONLY")
                self.assertTrue(selected[2]["proxy_ledger_not_real_execution"])


class Outcome(unittest.TextTestResult):
    def __init__(self, *args):
        super().__init__(*args)
        self.scores = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.scores.append({"test": test.id().split(".")[-1], "status": "PASS"})

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.scores.append({"test": test.id().split(".")[-1], "status": "FAIL"})

    def addError(self, test, err):
        super().addError(test, err)
        self.scores.append({"test": test.id().split(".")[-1], "status": "ERROR"})


if __name__ == "__main__":
    import sys
    suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(orig.ForwardFixture),
                               unittest.defaultTestLoader.loadTestsFromTestCase(NewTests)])
    res = unittest.TextTestRunner(verbosity=2, resultclass=Outcome).run(suite)
    n = sum(x["status"] == "PASS" for x in res.scores)
    report = {"task": "ACT-087-P0-2", "release_version": r.VERSION, "status": "PASS" if res.wasSuccessful() else "FAIL",
              "tests_passed": n, "tests_total": res.testsRun, "original_v1_fixture_sha256": V1_TEST,
              "recorder_source_sha256": r.current_source_sha(), "synthetic_only": True,
              "isolation": PINS, "guards": r.GUARDS, "tests": res.scores}
    if len(sys.argv) == 2:
        Path(sys.argv[1]).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.exit(0 if res.wasSuccessful() and n >= 14 else 1)
