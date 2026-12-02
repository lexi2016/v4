"""Pure synthetic takeover, rebuilt-hash tamper and execution-clock tests."""
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import run_act086_forward_paper_recorder_v1_2 as r

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PREVIOUS = REPO / "verification/act087_p0_2_forward_recovery"
V11_SOURCE = "9957bae5e87df968ce82531b863ede01a159f17182ebdfc3efc7e37dd25d2ff2"
V11_TEST = "2c2290a8bedf44d02768208f517657993b84116492c4ed53e0511a29ba192a37"
V1_TEST = "7e11cde159504bdfc76209f1c67cd64b7a7f61bdc05a37279845dd3c161a5be4"
r.checked(PREVIOUS / "run_act086_forward_paper_recorder_v1_1.py", V11_SOURCE)
prev_path = PREVIOUS / "test_act087_p0_2_synthetic.py"
r.checked(prev_path, V11_TEST)
sys.path.insert(0, str(PREVIOUS))
previous_spec = importlib.util.spec_from_file_location("frozen_v11_synthetic", prev_path)
p = importlib.util.module_from_spec(previous_spec)
previous_spec.loader.exec_module(p)
V1, ORIG, NOW, FUN, BASE = p.V1, p.orig, p.NOW, p.FUN, p.BASE
CODE, SECOND = p.CODE, p.SECOND
FROZEN = Path("/Users/lexi/Desktop/学习/v4_app/artifacts/ACT086_FROZEN_CONTRACT_20261201")
RELEASE = {**p.INITIAL, "version": r.VERSION, "recorder_sha256": r.current_source_sha()}
RELEASE_RAW = r.encoded(RELEASE).encode()
RELEASE_SHA = sha256(RELEASE_RAW).hexdigest()
WINDOW = "order_submission_window_start_ts"
MATCH = "first_legal_matching_ts"
FILL = "actual_or_simulated_fill_ts"


def existing(path):
    return r.existing_ledger(path, writable=True)


def save_json(path, value):
    raw = r.encoded(value).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def observation(day, symbols, *, timing=None):
    e = {**ORIG.authoritative_fixture(day, symbols), "session": day, "source_manifest_sha256": "9" * 64,
         "canonical_session_manifest_sha256": ORIG.SOURCE["pins"]["manifest"],
         "source_kind": "V4_OWNER_ATTESTED_EXECUTION_OBSERVATION", "owner_receipt_id": "SYNTHETIC_ONLY"}
    e.pop("input_sha256")
    if timing is not None:
        e["timing_review_evidence"] = timing
    return e


def record(conn, idx, codes=(), execution=None, *, pins=None, breadth=None,
           release=RELEASE, release_sha=RELEASE_SHA):
    d = release["sessions"][idx]
    raw = None if execution is None else r.encoded(execution)
    sha = None if raw is None else sha256(raw.encode()).hexdigest()
    with conn:
        return r.record_day(conn, V1, BASE, release_sha, release, d, NOW(d), ORIG.SOURCE,
                            ORIG.CANONICAL_LO if breadth is None else breadth,
                            p.date_input(d, codes), raw, sha, FUN, recovery_pins=pins)


def state_db():
    c = r.connection(":memory:")
    r.sql_schema(c)
    with c:
        c.execute("INSERT INTO v12_meta VALUES(1,?,?,?)", (r.VERSION, RELEASE_SHA, RELEASE_RAW.decode()))
    return c


def audit(conn, pins):
    return r.audit(conn, BASE, NOW(ORIG.DATES[5]), v1=V1, functions=FUN, recovery_pins=pins)


def target_payload(conn, day):
    return r.read_by_ref(conn, "DAILY", day)[1]


def create_bound_recovery(folder):
    ledger = folder / "synthetic-v12.sqlite"
    release = folder / "synthetic-release.json"
    release.write_bytes(RELEASE_RAW)
    r.create_ledger(ledger, RELEASE_RAW, RELEASE_SHA)
    d1, d2 = ORIG.DATES[1:3]
    with closing(existing(ledger)) as conn:
        record(conn, 0, (CODE,))
        record(conn, 1, (SECOND,))
        ev = folder / "synthetic-owner.json"
        ticket = p.request(conn, 1, save_json(ev, observation(d1, [CODE])), d2)
        ticket_raw = r.encoded(ticket)
        ticket_sha = sha256(ticket_raw.encode()).hexdigest()
        pins = {str(d1): ticket_sha}
        with conn:
            r.add_recovery(conn, BASE, V1, RELEASE_SHA, NOW(d2, "12:00:00"), ticket_raw,
                           ticket_sha, ev, FUN, recovery_pins=pins)
        record(conn, 2, execution=observation(d2, [CODE, SECOND]), pins=pins)
        _, _, daily, effective, _ = audit(conn, pins)
        for arm in r.ARMS:
            restored = effective[d1][1]["arms"][arm]["paper"]["state"]
            assert CODE in restored["holdings"]
            assert restored["orders"][0][1] == SECOND
            assert set(daily[d2][1]["arms"][arm]["paper"]["state"]["holdings"]) == {CODE, SECOND}
    registry = folder / "independently-approved-custody.json"
    registry_sha = save_json(registry, {"initial_release_sha256": RELEASE_SHA, "version": r.CUSTODY_VERSION,
                                        "requests": pins})
    return ledger, release, registry, registry_sha, pins


def cli_verify(ledger, release, registry, registry_sha, *, frozen=FROZEN):
    # Exercise the actual argparse/CLI verifier in a fresh Python process. Only its wall clock is
    # injected in-process; the production CLI has no option to specify a replacement clock.
    bootstrap = ("import sys; from pathlib import Path; "
                 "sys.path.insert(0,sys.argv.pop(1)); "
                 "import run_act086_forward_paper_recorder_v1_2 as r; "
                 "raise SystemExit(r.cli(clock_fn=lambda:r.stamp('2026-12-20T16:00:00+08:00')))")
    args = ["verify", "--repo", str(REPO), "--owner", "/DENIED_SYNTHETIC_NO_OWNER",
            "--interface", "/DENIED_SYNTHETIC_NO_INTERFACE", "--contract",
            str(frozen / "ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json"),
            "--v1-release", str(frozen / "ACT086_FORWARD_FREEZE.json"), "--release", str(release),
            "--release-sha256", RELEASE_SHA, "--ledger", str(ledger)]
    if registry is not None:
        args += ["--recovery-custody-json", str(registry), "--recovery-custody-sha256", registry_sha]
    return subprocess.run([sys.executable, "-B", "-c", bootstrap, str(HERE), *args],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)


def rehash_attack(path, edit):
    """Model an attacker bypassing SQL triggers and recomputing every dependent internal digest."""
    with closing(existing(path)) as conn, conn:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            conn.execute(f'DROP TRIGGER "{name}"')
        old_to_new = {}
        parent = None
        for seq, kind, old_ref, old_hash in conn.execute("SELECT seq,kind,ref,hash FROM journal ORDER BY seq").fetchall():
            table, key, hash_key = r.TABLES[kind]
            checksum, payload = r.read_by_ref(conn, kind, old_ref)
            assert checksum == old_hash
            for k in ("previous_record_sha256", "previous_effective_record_hash", "original_missing_receipt_id"):
                if payload.get(k) in old_to_new:
                    payload[k] = old_to_new[payload[k]]
            if "recovery_derivation_chain" in payload:
                origin = payload["recovery_derivation_chain"]["prior_effective_record_hash"]
                if origin in old_to_new:
                    payload["recovery_derivation_chain"]["prior_effective_record_hash"] = old_to_new[origin]
            payload["prev_record_hash"] = parent
            edit(kind, payload)
            if kind == "RECOVERY":
                for arm in r.ARMS:
                    payload["recovery_derivation_chain"][arm]["recovered_state_sha256"] = r.digest(
                        payload["arms"][arm]["paper"]["state"])
                del payload["event_hash"]
                payload["recovery_event_id"] = r.digest([payload["D"], payload["original_missing_receipt_id"],
                                                         payload["evidence_source_sha256"]])
            else:
                assert kind == "DAILY"
            computed = r.digest(payload)
            if kind == "RECOVERY":
                payload["event_hash"] = computed
            ref = payload.get("recovery_event_id", old_ref)
            conn.execute(f"UPDATE {table} SET {key}=?,{hash_key}=?,payload=? WHERE {key}=?",
                         (ref, computed, r.encoded(payload), old_ref))
            conn.execute("UPDATE journal SET ref=?,hash=?,prev_hash=? WHERE seq=?", (ref, computed, parent, seq))
            old_to_new[old_hash] = computed
            parent = computed
        assert len(old_to_new) == 4
        assert sum(old != new for old, new in old_to_new.items()) >= 1
    with closing(existing(path)) as conn:
        parent = None
        for kind, ref, checksum, prev in conn.execute("SELECT kind,ref,hash,prev_hash FROM journal ORDER BY seq"):
            self_hash, payload = r.read_by_ref(conn, kind, ref)
            assert checksum == self_hash and prev == payload["prev_record_hash"] == parent
            parent = checksum


def timing(day, phase, submission, first_match, observed, *, filled=None, status=None):
    v = {"submission": {"phase": phase, "submitted_at": NOW(day, submission).isoformat(), "evidence_id": "SYNTHETIC_SUBMIT"}}
    if first_match is not None:
        v["matching"] = {"first_legal_matching_ts": NOW(day, first_match).isoformat(),
                         "observed_at": NOW(day, observed).isoformat(), "evidence_id": "SYNTHETIC_MATCH"}
    if status is not None:
        v["fill"] = {"status": status, "filled_at": NOW(day, filled).isoformat() if filled else None,
                     "evidence_id": "SYNTHETIC_FILL"}
    return v


class R1Tests(unittest.TestCase):
    def fresh_attack(self, edit, expected):
        with TemporaryDirectory() as root:
            folder = Path(root)
            ledger, release, registry, registry_sha, pins = create_bound_recovery(folder)
            positive = cli_verify(ledger, release, registry, registry_sha)
            self.assertEqual(positive.returncode, 0, positive.stderr)
            self.assertEqual(json.loads(positive.stdout)["status"], "VERIFIED_CHAIN")
            rehash_attack(ledger, edit)
            with closing(existing(ledger)) as c, self.assertRaisesRegex(r.ReplayTamper, expected):
                audit(c, pins)
            after_tamper = ledger.read_bytes()
            refusal = cli_verify(ledger, release, registry, registry_sha)
            self.assertEqual(refusal.returncode, 2, refusal.stderr)
            self.assertEqual(json.loads(refusal.stderr)["error_code"], expected)
            self.assertEqual(ledger.read_bytes(), after_tamper)

    def test_T15_cash_and_successor_rehashed(self):
        def changed(kind, payload):
            if kind == "RECOVERY":
                for arm in r.ARMS:
                    payload["arms"][arm]["paper"]["state"]["cash"] += 100
        self.fresh_attack(changed, "ACT086_V12_TAMPER_RECOVERY_REPLAY")

        def successor(kind, payload):
            if kind == "DAILY" and payload["D"] == ORIG.DATES[2]:
                for arm in r.ARMS:
                    payload["arms"][arm]["paper"]["state"]["cash"] += 100
        self.fresh_attack(successor, "ACT086_V12_TAMPER_DAILY_REPLAY")

        def spoof_prefix(kind, payload):
            if kind == "DAILY" and payload["D"] == ORIG.DATES[2]:
                payload["legacy_source"] = {"forged_successor": True}
        self.fresh_attack(spoof_prefix, "ACT086_V12_TAMPER_DAILY_REPLAY")

    def test_T16_holdings_and_custody_rehashed(self):
        def changed(kind, payload):
            if kind == "RECOVERY":
                for arm in r.ARMS:
                    holdings = payload["arms"][arm]["paper"]["state"]["holdings"]
                    item = holdings.pop(CODE)
                    item.update(code="000099.SZ", shares=item["shares"] + 100)
                    holdings["000099.SZ"] = item
        self.fresh_attack(changed, "ACT086_V12_TAMPER_RECOVERY_REPLAY")

        def raw_source(kind, payload):
            if kind == "RECOVERY":
                doc = json.loads(payload["evidence_source_json_utf8"])
                doc["quotes"][CODE]["open"] += 1
                raw = r.encoded(doc)
                proof = json.loads(payload["recovery_request_json_utf8"])
                proof["evidence_source_sha256"] = sha256(raw.encode()).hexdigest()
                new_request = r.encoded(proof)
                payload.update(evidence_source_json_utf8=raw, evidence_source_sha256=proof["evidence_source_sha256"],
                               recovery_request_json_utf8=new_request, recovery_request_sha256=sha256(new_request.encode()).hexdigest())
        self.fresh_attack(raw_source, "ACT086_V12_TAMPER_RECOVERY_AUTHORITY")

    def test_T17_pending_rehashed_and_missing_authority(self):
        def changed(kind, payload):
            if kind == "RECOVERY":
                for arm in r.ARMS:
                    payload["arms"][arm]["paper"]["state"]["orders"][0][1] = "000099.SZ"
        self.fresh_attack(changed, "ACT086_V12_TAMPER_RECOVERY_REPLAY")
        with TemporaryDirectory() as root:
            ledger, release, registry, _, _ = create_bound_recovery(Path(root))
            for path, pin in ((None, None), (registry, "0" * 64)):
                result = cli_verify(ledger, release, path, pin)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(json.loads(result.stderr)["error_code"], "ACT086_V12_TAMPER_RECOVERY_AUTHORITY")
        self.candidate_rollover()

    def candidate_rollover(self):
        """The V1.2 CLI state path still accepts a proper V1-prefix rollover synthetically."""
        with TemporaryDirectory() as root:
            folder = Path(root)
            old, new = folder / "synthetic-v1.sqlite", folder / "synthetic-v12.sqlite"
            with closing(V1.database(old, r.BASE_RELEASE)) as conn:
                for idx, d in enumerate(ORIG.DATES):
                    codes = (CODE,) if d == 20261229 else (SECOND,) if d == 20261231 else ()
                    ex = ORIG.authoritative_fixture(d, [CODE]) if d >= 20261230 else None
                    with conn:
                        last = V1.record(conn, r.BASE_RELEASE, ORIG.FREEZE, idx, NOW(d), ORIG.SOURCE,
                                         ORIG.CANONICAL_LO, p.date_input(d, codes), ex, FUN)
            initial_bytes, latest = old.read_bytes(), last["sha256"]
            original_sha = sha256(initial_bytes).hexdigest()
            r.create_ledger(new, RELEASE_RAW, RELEASE_SHA)
            plus = {**p.NEXT, "version": RELEASE["version"], "recorder_sha256": RELEASE["recorder_sha256"],
                    "prev_release_sha256": RELEASE_SHA}
            plus_bytes = r.encoded(plus).encode()
            plus_sha = sha256(plus_bytes).hexdigest()
            wall = NOW(20261231, "19:00:00")
            opts = {"v1": V1, "functions": FUN}
            with closing(existing(new)) as conn:
                imported_rows = r.legacy_snapshot(old, original_sha, latest, ORIG.DATES)
                with conn:
                    r.import_snapshot(conn, RELEASE, RELEASE_SHA, BASE, wall, imported_rows, original_sha, latest, **opts)
                active, old_rel, daily, effective, head = r.audit(conn, BASE, wall, **opts)
                body = r.handover_body("SYNTHETIC_R1", active, old_rel, plus_sha, plus, daily, effective, head)
                self.assertEqual(body["last_v1_original_record_hash"], latest)
                for arm in r.ARMS:
                    self.assertEqual(body["carryover_positions_json"][arm][CODE]["remaining_holding_sessions"], 8)
                    self.assertEqual(body["carryover_pending_orders_json"][arm]["next_open_orders"][0][1], SECOND)
                with conn:
                    done = r.add_handover(conn, BASE, RELEASE_SHA, plus_bytes, plus_sha, wall, body, r.digest(body), **opts)
                ordinal = len(ORIG.DATES)
                self.assertEqual(record(conn, ordinal, execution=observation(plus["sessions"][ordinal], [CODE, SECOND]),
                                        release=plus, release_sha=plus_sha)["status"], "PASS_RECORDING_ONLY")
                opened = r.audit(conn, BASE, NOW(plus["sessions"][ordinal]), **opts)
                self.assertEqual(opened[0], plus_sha)
                self.assertEqual(opened[2][plus["sessions"][ordinal]][1]["prev_record_hash"], done["handover_sha256"])
            self.assertEqual(old.read_bytes(), initial_bytes)

    def test_T18_separated_and_blank_clocks_after_reopen(self):
        with closing(state_db()) as conn:
            d0, d1 = ORIG.DATES[:2]
            record(conn, 0, (CODE, SECOND))
            for arm in r.ARMS:
                c = target_payload(conn, d0)["arms"][arm]["execution_and_exposure"]["candidate_orders"][CODE]
                self.assertTrue(all(c[k] is None for k in (WINDOW, MATCH, FILL)))
                self.assertEqual(c["actual_fill_status"], "UNKNOWN")
            open_proof = timing(d1, "OPENING_CALL_AUCTION", "09:21:00", "09:25:00", "09:25:04",
                                filled="09:25:00", status="FILLED")
            bad = timing(d1, "OPENING_CALL_AUCTION", "09:21:00", "09:15:00", "09:25:04",
                         filled="09:25:00", status="FILLED")
            with self.assertRaisesRegex(r.ReplayTamper, "ACT086_V12_TAMPER_ORDER_TIMING"):
                record(conn, 1, execution=observation(d1, [CODE, SECOND], timing={f"{r.ARMS[0]}/BUY/{CODE}": bad}))
            e = observation(d1, [CODE, SECOND], timing={f"{arm}/BUY/{CODE}": open_proof for arm in r.ARMS})
            record(conn, 1, execution=e)
            for arm in r.ARMS:
                op = target_payload(conn, d1)["arms"][arm]["execution_and_exposure"]["opening_orders"]
                self.assertEqual(op[CODE][WINDOW], NOW(d1, "09:15:00").isoformat())
                self.assertEqual(op[CODE][MATCH], NOW(d1, "09:25:00").isoformat())
                self.assertEqual(op[CODE][FILL], NOW(d1, "09:25:00").isoformat())
                self.assertEqual(op[CODE]["signal_intent_ts"], NOW(d0).isoformat())
                self.assertTrue(all(op[SECOND][k] is None for k in (WINDOW, MATCH, FILL)))
                self.assertEqual(op[SECOND]["actual_fill_status"], "UNKNOWN")
                self.assertEqual(op[SECOND]["legacy_proxy_fill_observation"], "BOOK_PROXY_BUY")
            for i in range(2, 10):
                d = ORIG.DATES[i]
                record(conn, i, execution=observation(d, [CODE, SECOND]))
            d10 = ORIG.DATES[10]
            close_proof = timing(d10, "CLOSING_CALL_AUCTION", "14:57:05", "15:00:00", "15:00:02",
                                 filled="15:00:00", status="FILLED")
            inverted = timing(d10, "CLOSING_CALL_AUCTION", "14:58:05", "15:00:00", "14:58:04",
                              filled="15:00:00", status="FILLED")
            result = f"{r.ARMS[0]}/SELL/{CODE}"
            with self.assertRaisesRegex(r.ReplayTamper, "ACT086_V12_TAMPER_ORDER_TIMING"):
                record(conn, 10, execution=observation(d10, [CODE, SECOND], timing={result: inverted}))
            known = {f"{arm}/SELL/{CODE}": close_proof for arm in r.ARMS}
            record(conn, 10, execution=observation(d10, [CODE, SECOND], timing=known))
            active = r.audit(conn, BASE, NOW(d10), v1=V1, functions=FUN)
            self.assertEqual(active[2][d10][1]["status"], "PASS_RECORDING_ONLY")
            for arm in r.ARMS:
                ex = target_payload(conn, d10)["arms"][arm]["execution_and_exposure"]["position_exposures"]
                self.assertEqual(ex[CODE][WINDOW], NOW(d10, "14:57:00").isoformat())
                self.assertEqual(ex[CODE][MATCH], NOW(d10, "15:00:00").isoformat())
                self.assertEqual(ex[CODE][FILL], NOW(d10, "15:00:00").isoformat())
                self.assertTrue(all(ex[SECOND][k] is None for k in (WINDOW, MATCH, FILL)))
                self.assertEqual(ex[SECOND]["actual_fill_status"], "UNKNOWN")
            entry = r.base_evidence(None)
            submission_only = timing(d1, "CONTINUOUS_MORNING", "09:30:00", None, None)
            r.attach_order_times(entry, submission_only, None, d1, r.OPEN_PHASES, NOW(d1))
            self.assertEqual(entry[WINDOW], NOW(d1, "09:30:00").isoformat())
            self.assertIsNone(entry[MATCH])
            self.assertIsNone(entry[FILL])
            self.assertEqual(entry["actual_fill_status"], "UNKNOWN")
            missing = timing(d1, "OPENING_CALL_AUCTION", "09:21:00", None, None)
            missing["fill"] = open_proof["fill"]
            with self.assertRaisesRegex(r.ReplayTamper, "linked matching"):
                r.attach_order_times(r.base_evidence(None), missing, None, d1, r.OPEN_PHASES, NOW(d1))


        # Native V1.2 regression for T+10 deferral, R2 signal and successive HOLD exposure.
        with closing(state_db()) as conn:
            record(conn, 0, (CODE,))
            for idx in range(1, 10):
                day = ORIG.DATES[idx]
                record(conn, idx, execution=observation(day, [CODE]))
            d10, d11, d12 = ORIG.DATES[10:13]
            down = observation(d10, [CODE])
            down["quotes"][CODE].update(open=8., close=8., raw_open=8., raw_close=8., one=True)
            record(conn, 10, execution=down)
            record(conn, 11)
            record(conn, 12)
            for arm in r.ARMS:
                rows = [target_payload(conn, d)["arms"][arm]["execution_and_exposure"]["position_exposures"][CODE]
                        for d in (d10, d11, d12)]
                self.assertEqual([x["unexited_days"] for x in rows], [1, None, None])
                self.assertEqual([x["exit_trigger_proxy_session"] for x in rows], [d10] * 3)
                self.assertEqual(rows[0]["unfilled_reason"], "ONE_PRICE_DOWN_SELL_BLOCK")
                self.assertLess(rows[0]["worst_unrealized_loss"], 0)
                self.assertEqual(rows[1]["residual_position"]["basis"], "LAST_KNOWN_LEGACY_FRACTIONAL_PROXY")
                self.assertEqual(rows[2]["residual_position"], rows[1]["residual_position"])
                self.assertTrue(all(x[WINDOW] is None and x[MATCH] is None and x[FILL] is None for x in rows))
        with closing(state_db()) as conn:
            day = ORIG.DATES[1]
            record(conn, 0, (CODE,))
            record(conn, 1, execution=observation(day, [CODE]), breadth={"fraction": .6, "bucket": 2})
            for arm in r.ARMS:
                row = target_payload(conn, day)["arms"][arm]["execution_and_exposure"]["position_exposures"][CODE]
                self.assertEqual(row["first_exit_trigger_ts"], NOW(day).isoformat())
                self.assertIsNone(row[WINDOW])
                self.assertIsNone(row[MATCH])


RESULTS = {
    "T15": {"rehashed_internal_chain": True, "recovery_cash_plus_100_both_arms": "RECOVERY_REPLAY_REFUSED",
            "independent_successor_cash": "DAILY_REPLAY_REFUSED", "forged_legacy_successor": "DAILY_REPLAY_REFUSED",
            "direct_audit": True, "fresh_cli_verify": True},
    "T16": {"rehashed_internal_chain": True, "swapped_symbol_and_quantity": "RECOVERY_REPLAY_REFUSED",
            "rewritten_source_and_request_sha": "RECOVERY_AUTHORITY_REFUSED", "direct_audit": True, "fresh_cli_verify": True},
    "T17": {"rehashed_internal_chain": True, "pending_order_symbol_changed": "RECOVERY_REPLAY_REFUSED",
            "missing_or_wrong_external_authority": "RECOVERY_AUTHORITY_REFUSED", "direct_audit": True, "fresh_cli_verify": True,
            "candidate_v1_snapshot_rollover": "PASS_NO_DRIFT Original V1 synthetic snapshot bytes unchanged"},
    "T18": {"opening_submission": "09:15:00", "opening_matching": "09:25:00",
            "closing_submission": "14:57:00", "closing_matching": "15:00:00",
            "mixed_or_inverted": "ORDER_TIMING_REFUSED", "missing_required_proof": "NULL_UNKNOWN",
            "proxy_only_buy_sell": "NULL_UNKNOWN", "candidate_T10_block_and_two_HOLD": "PASS_LAST_KNOWN_RETAINED",
            "candidate_R2_observed_signal": "PASS"},
}


if __name__ == "__main__":
    suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(ORIG.ForwardFixture),
                               unittest.defaultTestLoader.loadTestsFromTestCase(p.NewTests),
                               unittest.defaultTestLoader.loadTestsFromTestCase(R1Tests)])
    res = unittest.TextTestRunner(verbosity=2, resultclass=p.Outcome).run(suite)
    passes = sum(x["status"] == "PASS" for x in res.scores)
    report = {"task": "ACT-087-P0-2R1", "version": r.VERSION,
              "status": "PASS" if res.wasSuccessful() else "FAIL", "tests_passed": passes, "tests_total": res.testsRun,
              "V1_test_sha256": V1_TEST, "V1_1_source_sha256": V11_SOURCE, "V1_1_test_sha256": V11_TEST,
              "V1_2_source_sha256": r.current_source_sha(), "tests": res.scores,
              "explicit_R1_probe_results": {k: v for k, v in RESULTS.items()
                                            if any(x["test"].startswith(f"test_{k}") and x["status"] == "PASS" for x in res.scores)},
              "guards": {**r.GUARDS, "adoption": "NOT_RUN", "deployment": "NOT_RUN"},
              "isolation": {**p.PINS, "synthetic_only": True, "actual_cli_uses_pinned_v1_contract_and_release_only": True,
                            "canonical_market_reader_calls": 0}}
    if len(sys.argv) == 2:
        Path(sys.argv[1]).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    sys.exit(0 if res.wasSuccessful() and passes >= 18 else 1)
