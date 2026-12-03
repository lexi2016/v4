"""Sixteen named synthetic acceptance checks for the ACT-117 contract."""
from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
import io
import json
from math import isfinite
import unittest

from . import qgqm_v1_d2a_radar as radar


def bar(close=100.0, volume=100.0, *, opening=None, low=95.0, amount=100.0):
    opening = close if opening is None else opening
    return radar.Bar(opening, max(close, opening) + 2, low, close, volume, amount, True, opening)


def calendar(count):
    first = date(2018, 6, 1)
    return tuple((first + timedelta(days=i)).isoformat() for i in range(count))


def raw_manifest(as_of, revision=1, parent="b" * 64, data_domain="SYNTHETIC"):
    raw = radar.frozen_json({"market_values_available_through": as_of + "T15:00:00+08:00",
                             "signed_parent_sha256": parent, "source_revision": revision,
                             "data_domain": data_domain})
    return raw, sha256(raw).hexdigest()


def rows(cal, day, histories, raw=None, digest=None, implementation_hash=None):
    if raw is None:
        raw, digest = raw_manifest(cal[day - 1])
    ledger = {key: 0 for key in ("trusted_daily_numeric_bytes", "historic_hfq_factor_json_bytes",
                                 "post_2023_dynamic_feature_decoded_bytes", "minute_read")}
    if implementation_hash is None:
        implementation_hash = radar.implementation_digest()
    return radar.rows_at(cal, day, ("000001.SZ",), histories, manifest_raw=raw,
                         manifest_sha=digest, implementation_hash=implementation_hash,
                         implementation_commit="c" * 40, run_id="ACT117_SYNTHETIC",
                         created_at=cal[day] + "T10:00:00+08:00", actual_decode_byte_ledger=ledger)


class RadarFixtures(unittest.TestCase):
    def test_01_exact_profile_endpoints(self):
        d = 280
        data = [0.0] * d
        for off in (-272, -19):
            data[d + off] = 200.0
        data[d - 271], data[d - 20] = .1, .3
        close = [100.0] * d
        close[d - 272], close[d - 20] = 50.0, 100.0
        profile = radar.core_profile(d, radar.Prefix(data), close)
        self.assertAlmostEqual(profile[0], .4 / 252)
        self.assertEqual(profile[1:], (12, 252, 1.0))

    def test_02_validity_15_8_168_and_equal_block_weight(self):
        def test(blocks):
            data = [radar.NAN] + [value if i < count else radar.NAN
                                  for count, value in blocks for i in range(21)]
            return radar.core_profile(272, radar.Prefix(data), [100.0] * 253)[:3]

        self.assertEqual(test([(21, .1)] * 8 + [(0, 0)] * 4)[1:], (8, 168))
        self.assertTrue(isfinite(test([(21, .1)] * 8 + [(0, 0)] * 4)[0]))
        self.assertFalse(isfinite(test([(21, .1)] * 7 + [(20, .1)] + [(0, 0)] * 4)[0]))
        result = test([(21, .1)] * 8 + [(15, .9), (14, 5)] + [(0, 0)] * 2)
        self.assertEqual(result[1:], (9, 183))
        self.assertAlmostEqual(result[0], (8 * .1 + .9) / 9)
        result = test([(21, .1)] * 7 + [(14, 5)] * 5)
        self.assertEqual(result[1:], (7, 147))
        self.assertFalse(isfinite(result[0]))

    def test_03_prior_endpoint_missing_no_score(self):
        close = [100.0] * 253
        close[0] = radar.NAN
        raw = radar.core_profile(272, radar.Prefix([.1] * 253), close)
        self.assertTrue(isfinite(raw[0]))
        self.assertFalse(isfinite(raw[3]))
        ids = [f"{i:06d}.SZ" for i in range(22)]
        valid = [(.05 + i * .001, 12, 252, .1 + i * .01) for i in range(21)]
        scores, support = radar.daily_scores(["L10"] * 22, list(range(22)), [1.0] * 22, [raw, *valid], ids)
        self.assertNotIn(0, scores)
        self.assertEqual(support[0][3], 21)
        self.assertEqual(len(scores), 21)

    def test_04_regime_switch(self):
        self.assertEqual(radar.regime_for("300001.SZ", "2020-08-21"), "L10")
        self.assertEqual(radar.regime_for("300001.SZ", "2020-08-24"), "L20")
        self.assertEqual(radar.regime_for("688111.SH", "2020-08-21"), "L20")
        self.assertEqual(radar.regime_for("000001.SZ", "2020-08-24"), "L10")
        self.assertIsNone(radar.regime_for("920001.BJ", "2020-08-24"))

    def test_05_peer_fallback_and_21_person_floor(self):
        def groups(n):
            return radar.peer_groups(["L10"] * n, list(range(n)), list(range(n)), [1.0] * n,
                                     [f"{i:06d}.SZ" for i in range(n)])
        self.assertEqual([(level, len(members)) for _, level, members in groups(63)], [(1, 21)] * 3)
        self.assertEqual([(level, len(members)) for _, level, members in groups(62)], [(2, 62)])
        self.assertEqual([(level, len(members)) for _, level, members in groups(21)], [(2, 21)])
        self.assertEqual(groups(20), [])
        ids = [f"{i:06d}.SZ" for i in range(189)]
        balanced = [i % 3 for i in range(189)]
        level_zero = radar.peer_groups(["L10"] * 189, list(range(189)), balanced, [1.] * 189, ids)
        self.assertEqual([(level, len(members)) for _, level, members in level_zero], [(0, 21)] * 9)

    def test_06_original_domain_is_not_fallback(self):
        ids = [f"{i:06d}.SZ" for i in range(22)]
        regimes, amount = ["L10"] * 22, list(range(1, 23))
        tiers = radar.amount_tiers(regimes, amount, ids)
        groups = radar.peer_groups(regimes, amount, amount, [1.0] * 22, ids)
        self.assertEqual((groups[0][1], len(groups[0][2])), (2, 22))
        self.assertEqual({i for i, tier in tiers.items() if tier == 1}, set(range(8)))

    def test_07_floor_tail_counts_and_insufficient_cohort(self):
        for n in (0, 4, 5, 6, 9, 10):
            c = radar.rank_cohort(range(n), dict(enumerate(range(n))), [str(i) for i in range(n)])
            self.assertEqual((len(c.top), len(c.bottom)), (n // 5, n // 5))
            self.assertFalse(set(c.top) & set(c.bottom))
        cal, d = calendar(281), 280
        prices = [bar(close=99.99 + (t % 5) * .01) for t in range(d)]
        prices[d - 1] = bar(close=104.0, volume=200.0, opening=100.0)
        history = radar.History(prices, 272, d - 1)
        profile = radar.evaluate_index(cal, d, ("000001.SZ",), (history,), include_all_scores=True)
        self.assertEqual(profile.cohorts[radar.SURGE].members, (0,))
        empty_known = rows(cal, d, (history,))[0]
        self.assertEqual(empty_known["rank_N"], 0)
        self.assertEqual(empty_known["domain_status"], radar.DNA_MISSING)
        self.assertIsNone(empty_known["dna_tier"])
        self.assertIn("INSUFFICIENT_COHORT_N", empty_known["missing_reason"])
        # A 21-name reference supports a score, but exactly one event stock enters this rank.
        ids = tuple(f"{i:06d}.SZ" for i in range(21))
        known_histories = [history] + [radar.History(prices[:-1] + [bar()], 272, d - 1)] * 20
        manifest, digest = raw_manifest(cal[d - 1])
        result = radar.rows_at(
            cal, d, ids, known_histories, manifest_raw=manifest, manifest_sha=digest,
            implementation_hash=radar.implementation_digest(), implementation_commit="c" * 40, run_id="FIXTURE",
            created_at=cal[d] + "T09:00:00+08:00",
            actual_decode_byte_ledger={"trusted_daily_numeric_bytes": 0, "historic_hfq_factor_json_bytes": 0,
                                       "post_2023_dynamic_feature_decoded_bytes": 0, "minute_read": 0})
        self.assertTrue(result[0]["dna_available"])
        self.assertEqual(result[0]["rank_N"], 1)
        self.assertIsNone(result[0]["dna_tier"])
        self.assertEqual(result[0]["evidence_status"], "NO_ELIGIBLE_EVENT_RANK_EVIDENCE")
        self.assertIn("INSUFFICIENT_COHORT_N", result[0]["missing_reason"])

    def test_08_all_ties_use_security_id(self):
        ids = ("D", "E", "C", "B", "A")
        c = radar.rank_cohort((3, 2, 1, 0, 4), {i: .1 for i in range(5)}, ids)
        self.assertEqual(c.known, (4, 3, 2, 0, 1))
        self.assertEqual((c.top, c.bottom, c.ties[.1]), ((4,), (1,), 5))

    def test_09_domain_states_exclusive(self):
        cases = ((None, False, radar.DOMAIN_UNKNOWN), (None, True, radar.DOMAIN_UNKNOWN),
                 (1, False, radar.DNA_MISSING), (1, True, radar.LOW), (2, False, radar.OUTSIDE),
                 (3, True, radar.OUTSIDE))
        for tier, available, expected in cases:
            self.assertEqual(radar.domain_status(tier, available), expected)

    def test_10_unknown_versus_confirmed_none(self):
        cal = calendar(26)
        known = radar.History((bar() for _ in range(25)), 24, 24)
        missing = radar.History([bar()] * 24 + [replace(bar(), trusted_hfq=False)], 24, 24)
        a = rows(cal, 25, (known,))[0]
        b = rows(cal, 25, (missing,))[0]
        self.assertEqual((a["event_context"], a["event_status"]), (radar.NONE, "NONE"))
        self.assertEqual((b["event_context"], b["event_status"]), (None, "UNKNOWN"))

    def test_11_surge_and_pullback_mutual_exclusion(self):
        bars = [bar()] * 32
        bars[25], bars[26], bars[27] = (bar(104, 200, opening=100), bar(105), bar(102, 70))
        h = radar.History(bars, 23, 31)
        self.assertEqual(h.events[25], radar.SURGE)
        self.assertEqual(h.events[27], radar.PULLBACK)
        self.assertEqual(sum(event == radar.SURGE for event in h.events[23:]), 1)
        self.assertEqual(sum(event == radar.PULLBACK for event in h.events[23:]), 1)

    def test_12_first_confirmation_consumed_before_cooldown(self):
        bars = [bar()] * 40
        bars[25:28] = [bar(104, 200, opening=100), bar(105), bar(102, 70)]
        bars[33:39] = [bar(104, 200, opening=100), bar(105), bar(103, 70), bar(105), bar(105), bar(103, 70)]
        h = radar.History(bars, 23, 39)
        self.assertEqual(h.events[27], radar.PULLBACK)
        self.assertNotEqual(h.events[35], radar.PULLBACK)
        self.assertNotEqual(h.events[38], radar.PULLBACK)

    def test_13_never_reads_next_session_bar(self):
        cal, d = calendar(32), 31
        def fenced():
            for _ in range(d):
                yield bar()
            raise AssertionError("planned entry OHLC read")
        h = radar.History(fenced(), 23, d - 1)
        h_full = radar.History([bar()] * d + [bar(10000, 10000, opening=9800)], 23, d)
        a, b = rows(cal, d, (h,)), rows(cal, d, (h_full,))
        self.assertEqual(a, b)
        self.assertEqual(a[0]["as_of_open_tradeability"], "UNKNOWN")

    def test_14_bad_hash_and_future_evidence_rejected(self):
        cal, d = calendar(32), 31
        h = radar.History([bar()] * d, 23, d - 1)
        valid, digest = raw_manifest(cal[d - 1])
        with self.assertRaisesRegex(ValueError, "INPUT_MANIFEST_SHA_MISMATCH"):
            rows(cal, d, (h,), valid + b" ", digest)
        future, digest = raw_manifest(cal[d])
        with self.assertRaisesRegex(ValueError, "FUTURE_MARKET_EVIDENCE"):
            rows(cal, d, (h,), future, digest)
        with self.assertRaisesRegex(ValueError, "IMPLEMENTATION_SOURCE_SHA_MISMATCH"):
            rows(cal, d, (h,), implementation_hash="a" * 64)
        with self.assertRaisesRegex(ValueError, "STRICTLY_INCREASING_EXCHANGE_SESSIONS_REQUIRED"):
            rows((*cal[:-2], cal[-1], cal[-2]), d, (h,))
        with self.assertRaisesRegex(ValueError, "CANONICAL_EXCHANGE_SESSION_REQUIRED"):
            rows((*cal[:-1], cal[-1].replace("-", "")), d, (h,))

        late_dates = (*cal[:-2], "2024-02-01", "2024-02-02")
        real_future, digest = raw_manifest(late_dates[-2], data_domain=radar.SIGNED_DATA_DOMAIN)
        with self.assertRaisesRegex(ValueError, "SIGNED_REAL_MARKET_TIMESTAMP_OUTSIDE_HISTORY"):
            rows(late_dates, d, (h,), real_future, digest)
        past_real, digest = raw_manifest(cal[-3], data_domain=radar.SIGNED_DATA_DOMAIN)
        with self.assertRaisesRegex(ValueError, "SIGNED_REAL_SESSION_OUTSIDE_HISTORY"):
            rows((*cal[:-1], "2024-02-02"), d, (h,), past_real, digest)
        old_real, digest = raw_manifest("2018-05-31", data_domain=radar.SIGNED_DATA_DOMAIN)
        with self.assertRaisesRegex(ValueError, "SIGNED_REAL_MARKET_TIMESTAMP_OUTSIDE_HISTORY"):
            rows(cal, d, (h,), old_real, digest)
        past_real, digest = raw_manifest(cal[-3], data_domain=radar.SIGNED_DATA_DOMAIN)
        with self.assertRaisesRegex(ValueError, "SIGNED_REAL_SECURITY_UNIVERSE_MISMATCH"):
            rows(cal, d, (h,), past_real, digest)
        self.assertEqual(rows(late_dates, d, (h,))[0]["data_domain"], "SYNTHETIC")

    def test_15_source_revision_append_preserves_prior_snapshot(self):
        cal, d = calendar(32), 31
        h = radar.History([bar()] * d, 23, d - 1)
        original = rows(cal, d, (h,))
        a = radar.append_revision((), original, "initial signed source")
        raw, digest = raw_manifest(cal[d - 1], revision=2, parent="f" * 64)
        revised = rows(cal, d, (h,), raw, digest)
        b = radar.append_revision(a, revised, "signed source correction")
        original[0]["event_context"] = "corrupted caller copy"
        self.assertEqual(a, b[:1])
        self.assertNotEqual(json.loads(b[0][-1])[0]["event_context"], "corrupted caller copy")
        self.assertNotEqual(b[0][3], b[1][3])
        with self.assertRaisesRegex(ValueError, "REVISIONS_MUST_APPEND_NEW_SOURCE"):
            radar.append_revision(b, revised, "duplicate replay")

    def test_16_order_buygate_production_writes_rejected(self):
        for call in (radar.submit_order, radar.update_buy_gate, radar.write_production):
            with self.assertRaisesRegex(PermissionError, "RESEARCH_ONLY_RADAR_WRITE_DISABLED"):
                call("000001.SZ", quantity=1)


def run_fixtures():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RadarFixtures)
    capture = io.StringIO()
    result = unittest.TextTestRunner(stream=capture, verbosity=2).run(suite)
    checks = [line.split(" (", 1)[0] for line in capture.getvalue().splitlines() if line.endswith(" ... ok")]
    return {"passed": len(checks), "total": result.testsRun, "status": "PASS" if result.wasSuccessful() else "FAIL",
            "checks": checks, "unittest_log": capture.getvalue()}


if __name__ == "__main__":
    result = run_fixtures()
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(result["status"] != "PASS")
