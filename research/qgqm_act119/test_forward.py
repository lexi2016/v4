"""Eight ACT-119 synthetic fixtures, alongside the original 16 ACT-117 fixtures."""
from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
import io
import json
from math import ceil, fsum
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from research.qgqm_act117 import test_radar as original
from . import qgqm_v1_1_d2a_forward_radar as radar
from . import qgqm_v1_1_forward_settlement as settlement


def sessions(count=415):
    start = date(2025, 11, 19)
    end = count * 2
    return tuple(str(day) for i in range(end)
                 if (day := start + timedelta(days=i)).weekday() < 5)[:count]


def row(code, day, **changes):
    data = dict(security_id=code, trade_date=day, open=99, high=104, low=98, close=100,
                volume=100, amount=10_000 + int(code[:6]), adj_factor=1)
    return data | changes


def packets(cal, ids, last, adjustments=()):
    shifts = {(i, code): fields for i, code, fields in adjustments}
    return {day: radar.v1.frozen_json([row(code, day, **shifts.get((i, code), {})) for code in ids])
            for i, day in enumerate(cal[:last + 1])}


def authorization(cal, ids, payloads, **changes):
    certificate = {
        "domain": radar.SYNTHETIC, "authorization_id": "ACT119:synthetic", "t0": cal[272],
        "date_upper": cal[-1], "trading_calendar_sha256": radar.v1.content_hash(cal),
        "security_roster_sha256": radar.v1.content_hash(ids),
        "column_whitelist_sha256": radar.COLUMN_WHITELIST_SHA256, "volume_unit": radar.VOLUME_UNIT,
        "synthetic_session_digests": {day: sha256(raw).hexdigest() for day, raw in payloads.items()},
    }
    certificate.update(changes)
    if certificate["domain"] == radar.AUTHORIZED_FORWARD:
        del certificate["synthetic_session_digests"]
    return certificate


def bind(cert, cal, ids):
    raw = radar.v1.frozen_json(cert)
    return radar.authorize_forward(raw, sha256(raw).hexdigest(), cal, ids)


def synthetic_preview(scope, as_of, cache, *, has_event=True):
    cal = scope.calendar
    planned = cal[cal.index(as_of) + 1]
    n = len(scope.ids)
    group = f"{planned}/{radar.v1.SURGE}/LOW_AMOUNT"
    universe = radar.v1.content_hash((group, scope.ids, scope.ids))
    quota = n // 5
    rows = tuple(dict(security_id=code, as_of_close=as_of, planned_entry_date=planned,
                      data_domain=radar.SYNTHETIC, preview_of_domain=radar.AUTHORIZED_FORWARD,
                      observation_partition=radar.FORWARD_OBSERVATION, run_id=scope.authorization_id,
                      method_hash=radar.v1.METHOD_HASH, as_of_open_tradeability="UNKNOWN",
                      T0=None, runtime_allowed=False, production_allowed=False, buy_gate_updated=False,
                      orders_sent=False, event_context=radar.v1.SURGE if has_event else radar.v1.NONE,
                      event_status="CONFIRMED" if has_event else "NONE", low_amount_membership=True,
                      dna_available=True, rank=i + 1, rank_N=n, N=n, raw_score=n - i,
                      rank_universe_id=group, rank_universe_hash=universe,
                      dna_tier="Q5" if i < quota else "Q1" if i >= n - quota else "Q2_Q4_NEUTRAL")
                 for i, code in enumerate(scope.ids))
    # Isolate the settlement fixture's ranking oracle. Authorization, input
    # admission, preview issuance, immutable provenance and maturity all
    # execute their normal implementation path.
    with patch.object(radar.v1, "evaluate_index", return_value=SimpleNamespace(scores={0: 1.0})):
        with patch.object(radar, "rows_at", return_value=rows):
            return radar.preview_forward(scope, cal.index(as_of) + 1, {}, cache=cache)


def scenario(*, negative=False, delayed=None, excluded=False):
    cal, ids = sessions(), tuple(f"{600001 + i}.SH" for i in range(5))
    first, frozen, last = 272, 391, 398
    closes = (103, 101, 100, 99, 98) if not negative else (98, 99, 100, 101, 103)
    shifts = [(i, code, {"open": 100, "close": closes[j]})
              for i in range(last + 1) for j, code in enumerate(ids)]
    if delayed:
        shifts.extend(((397, ids[0], {"open": 100, "close": None}),
                       (398, ids[0], {"open": 97, "high": 97, "low": 97, "close": 97}),
                       (399, ids[0], {"open": 100, "close": 103})))
        last = 399
    if excluded:
        shifts.append((first + 61, ids[0], {"open": None, "close": closes[0]}))
    payloads = packets(cal, ids, last, shifts)
    scope = bind(authorization(cal, ids, payloads), cal, ids)
    caches, cache = {}, None
    for i in range(first, last + 1):
        newly_admitted = ({day: payloads[day] for day in cal[:first + 1]} if cache is None else
                          {cal[i]: payloads[cal[i]]})
        cache = radar.admit_synthetic_sessions(scope, cal[i], newly_admitted, cache=cache).cache
        caches[i] = cache
    engine = settlement.ShadowSettlement(scope)
    return cal, ids, first, frozen, last, engine, caches


def feed(cal, start, stop, engine, caches, predicate):
    for i in range(start, stop + 1):
        engine.ingest_label(synthetic_preview(engine._scope, cal[i], caches[i], has_event=predicate(i)))


class ForwardFixtures(unittest.TestCase):
    def test_17_missing_true_volume_rejected(self):
        cal, ids = sessions(), ("600001.SH",)
        raw = packets(cal, ids, 272)
        bad = row(ids[0], cal[0])
        del bad["volume"]
        raw[cal[0]] = radar.v1.frozen_json([bad])
        scope = bind(authorization(cal, ids, raw), cal, ids)
        with self.assertRaisesRegex(ValueError, "EXACT_NINE_COLUMN"):
            radar.preview_forward(scope, 273, raw)

    def test_18_extra_derived_column_rejected(self):
        cal, ids = sessions(), ("600001.SH",)
        raw = packets(cal, ids, 272)
        raw[cal[0]] = radar.v1.frozen_json([row(ids[0], cal[0], future_indicator=1)])
        scope = bind(authorization(cal, ids, raw), cal, ids)
        with self.assertRaisesRegex(ValueError, "EXACT_NINE_COLUMN"):
            radar.preview_forward(scope, 273, raw)

    def test_19_hfq_and_verified_open_are_derived(self):
        cal = sessions()
        good = row("600001.SH", cal[0], low=100, high=100, close=100, volume=0, amount=0)
        options = {"as_of_close": cal[0], "source_hash_verified": True}
        mapped = radar.map_row(good, **options)
        self.assertTrue(mapped.trusted_hfq and mapped.verified_open)
        self.assertEqual(mapped.as_act117_bar().verified_open, 99)
        self.assertEqual(mapped.volume, 0)
        items = ({"adj_factor": 0}, {"open": None}, {"low": 0}, {"high": 99},
                 {"close": None}, {"volume": -1}, {"amount": -1}, {"trade_date": cal[1]})
        for bad in items:
            with self.subTest(bad=bad):
                obs = radar.map_row(good | bad, **options)
                self.assertFalse(obs.trusted_hfq)
                if "open" in bad or "trade_date" in bad:
                    self.assertFalse(obs.verified_open)
        unauth = radar.map_row(good, **(options | {"source_hash_verified": False}))
        self.assertFalse(unauth.trusted_hfq or unauth.verified_open)
        with self.assertRaises(TypeError):
            radar.map_row(good, as_of_close=cal[0])

    def test_20_authorization_calendar_roster_and_real_hold(self):
        cal, ids = sessions(), ("600001.SH",)
        cert = authorization(cal, ids, {}, domain=radar.AUTHORIZED_FORWARD)
        self.assertGreaterEqual(date.fromisoformat(cert["t0"]), radar.FIRST_POSSIBLE_REAL_T0)
        missing = cert.copy()
        del missing["authorization_id"]
        with self.assertRaisesRegex(ValueError, "AUTHORIZATION_FIELDS_REQUIRED"):
            bind(missing, cal, ids)
        for k, error in (("trading_calendar_sha256", "CALENDAR"), ("security_roster_sha256", "ROSTER"),
                         ("column_whitelist_sha256", "COLUMN_WHITELIST")):
            with self.subTest(k=k), self.assertRaisesRegex(ValueError, error):
                bind(cert | {k: "a" * 64}, cal, ids)
        with self.assertRaisesRegex(ValueError, "FORWARD_T0_PRECEDES"):
            bind(cert | {"t0": cal[261]}, cal, ids)
        with self.assertRaisesRegex(PermissionError, "REAL_FORWARD_HELD_T0_NULL"):
            bind(cert, cal, ids)
        genuine = bind(authorization(cal, ids, {}), cal, ids)
        with self.assertRaisesRegex(PermissionError, "SYNTHETIC_PREVIEW_SCOPE_REQUIRED"):
            radar.preview_forward(replace(genuine), 273, {})
        self.assertIsNone(radar.T0)

    def test_21_t0_partition_no_double_count_and_cooldown_edges(self):
        cal = sessions()
        ids = tuple(f"{600001 + i}.SH" for i in range(25))
        common, pull, carry = ids[:3]
        adjustments = [
            (263, common, {"open": 102}), (272, common, {"open": 100, "close": 103, "volume": 160}),
            (273, common, {"open": 102, "high": 108, "close": 107, "volume": 180}),
            (258, carry, {"open": 102}), (263, carry, {"open": 102}),
            (272, carry, {"open": 100, "close": 103, "volume": 160}),
            (260, pull, {"open": 100, "close": 103, "volume": 180}), (261, pull, {"close": 102}),
            (262, pull, {"close": 101, "volume": 90}), (270, pull, {"open": 100, "close": 103, "volume": 180}),
            (271, pull, {"open": 104, "high": 108, "close": 107, "volume": 190}),
            (272, pull, {"high": 107, "close": 104, "volume": 90}),
            (273, pull, {"close": 102, "volume": 90}),
        ]
        raw = packets(cal, ids, 273, adjustments)
        scope = bind(authorization(cal, ids, raw), cal, ids)
        self.assertEqual(radar.session_domain(scope, cal[271]), radar.BOOTSTRAP_HISTORY)
        self.assertEqual(radar.session_domain(scope, cal[272]), radar.FORWARD_OBSERVATION)
        first = radar.preview_forward(scope, 273, {day: raw[day] for day in cal[:273]})
        second = radar.preview_forward(scope, 274, {cal[273]: raw[cal[273]]}, cache=first.cache)
        self.assertEqual(first.status, "SYNTHETIC_FORWARD_PREVIEW")
        self.assertEqual(first.byte_ledger["synthetic_bootstrap_decoded_bytes"], sum(len(raw[d]) for d in cal[:272]))
        self.assertEqual(first.byte_ledger["synthetic_forward_decoded_bytes"], len(raw[cal[272]]))
        self.assertEqual(second.byte_ledger["synthetic_bootstrap_decoded_bytes"], 0)
        self.assertEqual(second.byte_ledger["synthetic_forward_decoded_bytes"], len(raw[cal[273]]))
        self.assertEqual(second.byte_ledger["bootstrap_read_reason"], "EXACT_BOOTSTRAP_CACHE_REUSED")
        self.assertTrue(all(first.byte_ledger[key] == second.byte_ledger[key] == 0 for key in radar.LEDGER_FORBIDDEN))
        self.assertEqual(first.byte_ledger["bootstrap_warmup_bytes"], 0)
        self.assertEqual(first.byte_ledger["forward_observation_bytes"], 0)
        self.assertEqual(first.day.events[:3], (radar.v1.NONE, radar.v1.NONE, radar.v1.SURGE))
        self.assertEqual(second.day.events[:2], (radar.v1.SURGE, radar.v1.PULLBACK))
        self.assertTrue(all(item["as_of_open_tradeability"] == "UNKNOWN" and item["T0"] is None
                            for item in first.rows))
        with self.assertRaisesRegex(ValueError, "DUPLICATE_OR_FUTURE"):
            radar.preview_forward(scope, 274, {cal[272]: raw[cal[272]], cal[273]: raw[cal[273]]},
                                  cache=first.cache)
        with self.assertRaisesRegex(ValueError, "ISSUED_PROJECTION_INTEGRITY_REQUIRED"):
            radar.preview_forward(scope, 274, {cal[273]: raw[cal[273]]}, cache=replace(first.cache))
        with self.assertRaisesRegex(ValueError, "CAUSAL_CONTIGUOUS_PREFIX"):
            radar.preview_forward(scope, 273, {}, cache=second.cache)

    def test_22_incomplete_prefix_never_reuses_prior_label(self):
        cal, ids = sessions(), tuple(f"{600001 + i}.SH" for i in range(25))
        raw = packets(cal, ids, 272)
        scope = bind(authorization(cal, ids, raw), cal, ids)
        missing = {day: payload for day, payload in raw.items() if day != cal[11]}
        first = radar.preview_forward(scope, 273, missing)
        self.assertEqual((first.status, first.rows, first.cache.daily), (radar.WARMUP_INSUFFICIENT, (), ()))
        ready = radar.preview_forward(scope, 273, raw)
        self.assertTrue(ready.rows)
        later = radar.preview_forward(scope, 274, {}, cache=ready.cache)
        self.assertEqual((later.status, later.rows), (radar.WARMUP_INSUFFICIENT, ()))
        self.assertEqual(later.as_of_close, cal[273])

    def test_23_first_120_60_freeze_and_wait_for_maturity(self):
        cal, _ids, start, frozen, last, engine, caches = scenario(delayed=True)
        self.assertEqual(engine.settle(caches[start]).status, "MEMBERSHIP_NOT_FROZEN")
        genuine = synthetic_preview(engine._scope, cal[start], caches[start])
        with self.assertRaisesRegex(ValueError, "ISSUED_LABEL_INTEGRITY_REQUIRED"):
            engine.ingest_label(replace(genuine, cache=caches[start + 1]))
        with self.assertRaisesRegex(ValueError, "ISSUED_LABEL_INTEGRITY_REQUIRED"):
            engine.ingest_label(replace(genuine, rows=genuine.rows))
        genuine.rows[0]["raw_score"] = -999
        with self.assertRaisesRegex(ValueError, "ISSUED_LABEL_INTEGRITY_REQUIRED"):
            engine.ingest_label(genuine)
        feed(cal, start, frozen - 1, engine, caches, lambda i: i >= frozen - 59)
        self.assertIsNone(engine.membership)
        feed(cal, frozen, frozen, engine, caches, lambda _i: True)
        self.assertEqual((engine.membership.observation_count, len(engine.membership.events)), (120, 60))
        with self.assertRaisesRegex(ValueError, "CANNOT_APPEND"):
            feed(cal, frozen + 1, frozen + 1, engine, caches, lambda _i: True)
        result = engine.settle(caches[398])
        self.assertEqual(result.status, "FROZEN_WAITING_FOR_MATURITY")
        latest = result.samples[-1].trades[0]
        self.assertEqual(latest.deferrals, ((cal[397], "missing_trusted_close"),
                                             (cal[398], "directional_one_price_down_proxy")))
        self.assertEqual(latest.stale_mark_days, (cal[397],))
        self.assertEqual(engine.settle(caches[last]).samples[-1].trades[0].exit_date, cal[399])
        cal, _ids, start, frozen, _last, engine, caches = scenario()
        feed(cal, start, frozen, engine, caches, lambda i: i >= frozen - 58)
        self.assertIsNone(engine.membership)
        feed(cal, frozen + 1, frozen + 1, engine, caches, lambda _i: True)
        self.assertEqual(engine.membership.observation_count, 121)

    def test_24_one_shot_paired_block_determinism_and_decisions(self):
        summaries = []
        for negative in (False, False, True):
            cal, _ids, start, freeze, last, engine, caches = scenario(negative=negative)
            feed(cal, start, freeze, engine, caches, lambda i: i >= freeze - 60)
            admitted = caches[last]
            forged_daily = tuple((day, (bars[0]._replace(close=1000.0), *bars[1:]))
                                 for day, bars in admitted.daily)
            with self.assertRaisesRegex(ValueError, "ISSUED_PROJECTION_INTEGRITY_REQUIRED"):
                engine.settle(replace(admitted, daily=forged_daily))
            intact_daily = admitted.daily
            object.__setattr__(admitted, "daily", forged_daily)
            try:
                with self.assertRaisesRegex(ValueError, "ISSUED_PROJECTION_INTEGRITY_REQUIRED"):
                    engine.settle(admitted)
            finally:
                object.__setattr__(admitted, "daily", intact_daily)
            full = engine.settle(caches[last])
            self.assertTrue(full.formally_settled)
            self.assertEqual(full.status, settlement.FALSIFIED if negative else settlement.NOT_FALSIFIED)
            self.assertFalse(full.production_allowed or full.buy_gate_updated or full.orders_sent or full.runtime_allowed)
            self.assertEqual(len(full.sample_axis), 61)
            self.assertTrue(all(len(item.label_provenance_sha256) == len(item.projection_provenance_sha256) == 64
                                for item in full.membership.events))
            self.assertAlmostEqual(full.samples[0].trades[0].net_return,
                                   (0.98 if negative else 1.03) * 0.997 / 1.001 - 1)
            summaries.append(full)
            with self.assertRaisesRegex(ValueError, "ALREADY_FINALIZED"):
                engine.settle(caches[last])
        self.assertEqual(summaries[0], summaries[1])

        n = 61
        rng = np.random.Generator(np.random.PCG64(20261204))
        known = np.arange(n) / n
        anti = 1 - known
        means = []
        for starts in rng.integers(n - 20 + 1, size=(1999, ceil(n / 20))):
            item = [known[j] for start in starts for j in range(start, start + 20)]
            means.append(fsum(item) / len(item))
        intervals = settlement.paired_block_intervals(known, anti)
        np.testing.assert_allclose(intervals[0][1:], np.percentile(means, (2.5, 97.5), method="linear"), atol=2e-15)
        self.assertAlmostEqual(intervals[0][1] + intervals[1][2], 1.0)
        self.assertAlmostEqual(intervals[0][2] + intervals[1][1], 1.0)

        cal, _ids, start, freeze, last, engine, caches = scenario(excluded=True)
        feed(cal, start, freeze, engine, caches, lambda i: i >= freeze - 60)
        incomplete = engine.settle(caches[last])
        self.assertEqual(incomplete.status, settlement.PAIR_UNDEFINED)
        self.assertIn(cal[start + 61], incomplete.sample_axis)
        self.assertFalse(incomplete.formally_settled)
        self.assertTrue(any(sample.r_q5 is None for sample in incomplete.samples))


def run_fixtures():
    suite = unittest.TestSuite((unittest.defaultTestLoader.loadTestsFromTestCase(original.RadarFixtures),
                                unittest.defaultTestLoader.loadTestsFromTestCase(ForwardFixtures)))
    cases = tuple(test._testMethodName for group in suite for test in group)
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    evidence = {"total": result.testsRun, "passed": result.testsRun - len(result.failures) - len(result.errors),
                "status": "PASS" if result.wasSuccessful() else "FAIL",
                "cases": cases, "runner_output": output.getvalue()}
    return evidence


if __name__ == "__main__":
    result = run_fixtures()
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["status"] == "PASS" else 1)
