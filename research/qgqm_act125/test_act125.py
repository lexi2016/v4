"""Offline activation checks. The only external journal here is a synthetic bare repo."""

from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from research.qgqm_act124.test_runtime_sop import BUNDLE, Fixture
from research.qgqm_act125 import activate as live
from research.qgqm_act125 import stage_baostock as stage
from research.qgqm_act125 import trusted_clock as times

WORK_ROOT = Path(__file__).resolve().parents[3] / "controller"


class InputContractTests(TestCase):
    def test_time_window_conservative_edges(self):
        for rejected in (live.CLOSE, live.OPEN - live.CLOCK_MARGIN, live.OPEN):
            with self.assertRaisesRegex(live.GateError, "ACTIVATION_WINDOW"):
                live.clock_between(rejected)
        time = live.CLOSE + live.CLOCK_MARGIN
        self.assertEqual(live.clock_between(time), time)
        self.assertEqual(stage.FACTOR_READY.hour, 18)

    def test_calendar_and_roster_lf_and_canonical_are_independently_checked(self):
        days = (live.LOWER, live.T0, live.ENTRY, live.UPPER)
        roster = ("000001.SZ", "600000.SH")
        with patch.object(live, "ROSTER_SHA256", live.sop.digest(roster)), patch.object(
            live, "ROSTER_LF_SHA256", sha256("\n".join(roster).encode()).hexdigest()
        ):
            with self.assertRaisesRegex(live.GateError, "409_SESSION_CALENDAR"):
                live.axis(days, roster)

    def test_complete_rule_requires_authenticated_nonbypass_evidence(self):
        allow = {"id": live.RULESET, "source": "lexi2016/v4", "target": "branch",
                 "enforcement": "active", "bypass_actors": [], "current_user_can_bypass": "never",
                 "conditions": {"ref_name": {"exclude": [], "include": [
                     live.sop.LIVE_HEAD_REF, "refs/heads/qgqm-v12-trusted-head-act124-rehearsal"]}},
                 "rules": [{"type": rule} for rule in live.RULE_TYPES]}
        self.assertTrue(live.provider_attestation(allow).immutable_history)
        for variant in (allow | {"bypass_actors": [{"actor_id": 1}]},
                        allow | {"enforcement": "evaluate"},
                        allow | {"current_user_can_bypass": "always"},
                        allow | {"rules": [{"type": "deletion"}]}):
            with self.assertRaises(live.GateError):
                live.provider_attestation(variant)

    def test_raw_lot_size_and_bad_numbers_rejected(self):
        row = dict(open="10", high="10.5", low="9", close="10", volume="980000", amount="9800000")
        self.assertEqual(stage._raw_values(row)[4], 980000)
        for variant in (row | {"close": "NaN"}, row | {"volume": "9800"}, row | {"amount": "Infinity"}):
            with self.assertRaises(live.GateError):
                stage._raw_values(variant)

    def test_native_rounding_evidence_exact_and_ambiguous(self):
        self.assertEqual(stage.rounding_unique_factor([(Decimal("10000"), "12345.6700")]),
                         Decimal("1.234567"))
        for pairs in ([(Decimal("1"), "1.2346")],
                      [(Decimal("10000"), "12345.6700"), (Decimal("10000"), "12445.6700")]):
            with self.assertRaisesRegex(live.GateError, "FACTOR_BASE_NOT_UNIQUE"):
                stage.rounding_unique_factor(pairs)
        with self.assertRaisesRegex(live.GateError, "OUTSIDE_AUTHORIZATION"):
            stage.raw_day(None, "2025-10-22", {})
        with self.assertRaisesRegex(live.GateError, "OUTSIDE_AUTHORIZATION"):
            stage.sparse_factors(None, "2026-12-05", {})

    def test_cumulative_factor_asof_exact(self):
        row = (Decimal("1"),) * 6
        observations = {"2026-12-01": row, "2026-12-02": row, "2026-12-03": row, "2026-12-04": row}
        with patch.object(stage, "native_base", return_value=Decimal("1.4")) as base:
            self.assertEqual(
                stage.attach_factors(None, "sh.600000", observations, {"2026-12-03": Decimal("1.5")}), (2, 1))
            self.assertEqual(tuple(base.call_args.args[-1]), ("2026-12-01", "2026-12-02"))
        self.assertEqual([value[-1] for value in observations.values()], [Decimal("1.4")] * 2 + [Decimal("1.5")] * 2)


    def test_current_factor_sparse_freshness_reconciles_raw_preclose(self):
        prior = (Decimal("10"),) * 6 + (Decimal("1"),)
        current = (Decimal("8"),) * 6 + (Decimal("1.25"),)
        by_code = {"sh.600000": {stage.PREVIOUS_CLOSE_DAY: prior, live.T0: current}}
        self.assertEqual(stage.reconcile_t0_factor_update(
            by_code, {"sh.600000": Decimal("8")}, {"sh.600000": Decimal("1.25")}), 1)
        with self.assertRaisesRegex(live.GateError, "FACTORS_NOT_RECONCILED"):
            stage.reconcile_t0_factor_update(by_code, {"sh.600000": Decimal("8")}, {})

    def test_socks_envelope_rejects_fragment_or_wrong_port(self):
        frame = bytes.fromhex("000000017f000001007b") + b"reply"
        self.assertEqual(times._unwrap(frame, "time.apple.com"), b"reply")
        for invalid in (b"\x00\x00\x01" + frame[3:], frame[:8] + b"\x00\x50" + frame[10:]):
            with self.assertRaises(live.GateError):
                times._unwrap(invalid, "time.apple.com")

    def test_ntp_reply_requires_exact_origin_and_non_anomalous_delay(self):
        import struct
        tx = struct.pack("!II", 1234, 0)
        recv = bytearray(48)
        recv[0:2] = bytes([0x24, 1])
        recv[24:32] = tx
        recv[32:40] = struct.pack("!II", 1234, 1073741824)
        recv[40:48] = struct.pack("!II", 1234, 2147483648)
        read = times._parse_ntp(recv, tx, "time.apple.com", 1234, 1234.75, 0.75)
        self.assertEqual((read.offset_seconds, read.delay_seconds), (0.0, 0.5))
        with self.assertRaisesRegex(live.GateError, "UNMATCHED"):
            times._parse_ntp(recv, bytes(8), "time.apple.com", 1234, 1234.75, 0.75)
        with self.assertRaisesRegex(live.GateError, "LOCAL_CLOCK_STEP"):
            times._parse_ntp(recv, tx, "time.apple.com", 1234, 1234.75, 0.5)


class QuorumRetryTests(TestCase):
    def test_two_missing_quorums_then_fresh_full_success(self):
        fresh = (
            live.sop.NtpReading("time.apple.com", 0.07, 0.12, 0.0001),
            live.sop.NtpReading("time.cloudflare.com", 0.08, 0.13, 0.0001),
        )
        rounds = [live.GateError("NTP_QUORUM_UNAVAILABLE"), live.GateError("NTP_QUORUM_UNAVAILABLE"), fresh]
        with (patch.object(times, "system_proxy", return_value=("localhost", 1080)),
              patch.object(times.sop, "clock_health", side_effect=rounds) as quorum,
              patch.object(times, "sleep") as delay):
            clock = times.RoutedTrustedClock()
            clock()
            self.assertEqual(clock.last_readings, fresh)
            self.assertIsNotNone(clock._sample)
            self.assertEqual(quorum.call_count, 3)
            self.assertEqual(delay.call_count, 2)

    def test_anomalous_reply_or_drift_fails_without_retry(self):
        for error in ("NTP_RECEIVED_ANOMALOUS_REPLY:time.apple.com", "NTP_DRIFT_OR_UNCERTAINTY:time.apple.com"):
            with (self.subTest(error=error),
                  patch.object(times, "system_proxy", return_value=("localhost", 1080)),
                  patch.object(times.sop, "clock_health", side_effect=live.GateError(error)) as quorum,
                  patch.object(times, "sleep") as delay):
                clock = times.RoutedTrustedClock()
                with self.assertRaisesRegex(live.GateError, error):
                    clock()
                quorum.assert_called_once()
                delay.assert_not_called()
                self.assertEqual(clock.last_readings, ())
                self.assertIsNone(clock._sample)

    def test_wall_step_between_attempts_prevents_the_next_quorum_round(self):
        stepped = False
        time_source = times.time

        def step(_):
            nonlocal stepped
            stepped = True

        with (patch.object(times, "system_proxy", return_value=("localhost", 1080)),
              patch.object(times.sop, "clock_health", side_effect=live.GateError("NTP_QUORUM_UNAVAILABLE")) as quorum,
              patch.object(times, "time", side_effect=lambda: time_source() + (10 if stepped else 0)),
              patch.object(times, "sleep", side_effect=step)):
            clock = times.RoutedTrustedClock()
            with self.assertRaisesRegex(live.GateError, "LOCAL_WALL_CLOCK_STEP"):
                clock()
            quorum.assert_called_once()
            self.assertIsNone(clock._sample)

    def test_quorum_exhaustion_invalidates_expired_sample(self):
        failure = live.GateError("NTP_QUORUM_UNAVAILABLE")
        with (patch.object(times, "system_proxy", return_value=("localhost", 1080)),
              patch.object(times.sop, "clock_health", side_effect=failure) as quorum,
              patch.object(times, "sleep") as delay):
            clock = times.RoutedTrustedClock()
            clock._sample = (times.time() - 60, times.monotonic() - 60)
            clock.last_readings = (live.sop.NtpReading("time.apple.com", 0.01, 0.1, 0.0001),)
            with self.assertRaisesRegex(live.GateError, "NTP_QUORUM_UNAVAILABLE"):
                clock()
            self.assertIsNone(clock._sample)
            self.assertEqual(clock.last_readings, ())
            self.assertEqual(quorum.call_count, 3)
            self.assertEqual(delay.call_count, 2)


class TransactionTests(TestCase):
    def _transaction_args(self, fixture):
        trust = live.Trust(fixture.signer_id, fixture.trusted, None, fixture.source_key,
                           fixture.source.sign, fixture.operator_id, {}, None, fixture.integrity)
        label = fixture.label(fixture.t0)
        packets = []
        for index in range(fixture.scope.first, fixture.t0 + 1):
            day = fixture.calendar[index]
            payload = live.sop.canonical([{"security_id": code, "trade_date": day, "open": 10, "high": 10,
                                          "low": 10, "close": 10, "volume": 1, "amount": 10, "adj_factor": 1}
                                         for code in fixture.ids])
            packets.append(live.StagedSession(day, (fixture.time - timedelta(seconds=1)).isoformat(),
                                               payload, sha256(payload).hexdigest()))
        return trust, label, packets

    def test_anchored_genesis_and_exact_t0_append_readback(self):
        with TemporaryDirectory(prefix="writer_fixture_", dir=WORK_ROOT) as directory:
            fixture = Fixture(Path(directory))
            trust, label, packets = self._transaction_args(fixture)
            observed = []

            def synthetic_scorer(scope, planned, signed, *, now):
                observed.append(fixture.journal.read(now)[1]["head"]["seq"])
                self.assertEqual(planned, scope.t0 + 1)
                projection = fixture.radar.admit_real_sessions(scope, live.T0, signed, now=now)
                self.assertTrue(projection.complete)
                certified = fixture.radar.ForwardPreview(
                    label.status, label.as_of_close, label.planned_entry_date, label.rows,
                    projection.byte_ledger, projection.cache, issued_at=label.issued_at)
                return fixture.radar._issue_label(scope, certified)

            with patch.object(fixture.radar, "preview_authorized_forward", side_effect=synthetic_scorer):
                result = live.transacted_activation(BUNDLE, fixture.db, fixture.journal, trust, fixture.scope,
                                                    packets, lambda: fixture.time)
            self.assertEqual(observed, [result["genesis_head"]["seq"]])
            self.assertGreater(result["external_head"]["seq"], result["genesis_head"]["seq"])
            self.assertEqual(result["external_head"]["remote_commit"], fixture.journal.read(fixture.time)[0].revision)
            self.assertEqual(result["groups"]["E_SURGE"]["D2A_TOP_PICK"][0]["rank"], 1)
            self.assertEqual(result["groups"]["E_SURGE"]["D2A_BOTTOM_ANTI"][0]["rank"], 5)
            self.assertFalse(result["orders_sent"])
            self.assertEqual(result["byte_ledger"]["sealed_historical_eval_bytes"], 0)
            with self.assertRaisesRegex(live.GateError, "ONE_TIME"):
                live.transacted_activation(BUNDLE, fixture.db, fixture.journal, trust, fixture.scope, packets,
                                            lambda: fixture.time)

    def test_provider_checkpoint_failure_preserves_local_and_suppresses_result(self):
        with TemporaryDirectory(prefix="writer_fixture_", dir=WORK_ROOT) as directory:
            fixture = Fixture(Path(directory))
            trust, _, packets = self._transaction_args(fixture)
            fixture.provider.checkpoint_failure = True
            with self.assertRaisesRegex(live.sop.PendingCheckpoint, "GENESIS_REQUIRES_EXPLICIT_RECOVERY"):
                live.transacted_activation(BUNDLE, fixture.db, fixture.journal, trust, fixture.scope, packets,
                                            lambda: fixture.time)
            self.assertTrue(fixture.db.is_file())
            self.assertIsNotNone(fixture.journal.read(fixture.time)[1]["fence"])


if __name__ == "__main__":
    main()
