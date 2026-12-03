"""Original 24 fixtures plus 10 V1.2 fixtures. All post-cutoff rows are invented."""
from dataclasses import replace
from datetime import date, timedelta
from hashlib import sha256
import io
import json
from math import ceil
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, PrivateFormat, NoEncryption
import numpy as np

from research.qgqm_act119 import test_forward as legacy
from . import qgqm_v1_2_atomic_store as atomic
from . import qgqm_v1_2_d2a_forward_radar as radar
from . import qgqm_v1_2_forward_settlement as settle


ROOT = Path(__file__).resolve().parents[3]
CACHE = ROOT / "temp_cache"
FROZEN_T0 = "2026-12-04"
SETTLEMENT_SAMPLE_SHA256 = None


def session_axis():
    t0 = date.fromisoformat(FROZEN_T0)
    before = tuple(str(t0 - timedelta(days=n)) for n in range(1, 410)
                   if (t0 - timedelta(days=n)).weekday() < 5)[:272]
    after = tuple(str(t0 + timedelta(days=n)) for n in range(204)
                  if (t0 + timedelta(days=n)).weekday() < 5)
    return (*reversed(before), *after)


def public(key):
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def raw_private(key):
    return key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()).hex()


class Scenario:
    def __init__(self, *, count=5, keys=None, basis="VERIFIED_HFQ"):
        self.cal = session_axis()
        self.ids = tuple(f"{600001+i:06d}.SH" for i in range(count))
        self.release_key, self.feed_key = (tuple(Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key))
                                                  for key in keys) if keys else
                                           (Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()))
        self.trusted = {"fixture:ACT122": public(self.release_key)}
        self.source_key = public(self.feed_key)
        self.integrity = sha256(b"ACT121 isolated DB integrity only" + self.source_key).digest()
        self.spec = {
            "domain": radar.AUTHORIZED_FORWARD, "approved_act_id": "ACT-122",
            "release_authorization_id": "fixture:V12:synthetic-bytes", "signer_id": "fixture:ACT122",
            "source_module_sha256": radar.implementation_digest(), "T0": self.cal[272],
            "effective_at": radar._at_close(self.cal[272]).isoformat(),
            "column_whitelist_sha256": radar.COLUMN_WHITELIST_SHA256, "volume_unit": radar.VOLUME_UNIT,
            "trading_calendar_sha256": radar.v1.content_hash(self.cal), "security_roster_sha256": radar.v1.content_hash(self.ids),
            "data_source_sha256": sha256(self.source_key).hexdigest(),
            "date_lower": self.cal[0], "date_upper": self.cal[-1], "price_basis": basis,
        }
        self.calendar_clock = radar._at_close(self.cal[-1]) + timedelta(minutes=5)
        self.cert = self.certificate()
        self.scope = self.bind(self.cert)

    def certificate(self, **overrides):
        raw = radar.v1.frozen_json(self.spec | overrides)
        return radar.ReleaseAuthorization(raw, sha256(raw).hexdigest(), self.release_key.sign(raw))

    def bind(self, cert=None, **changes):
        kwargs = dict(trusted_release_keys=self.trusted, source_public_key=self.source_key, now=self.calendar_clock)
        kwargs.update(changes)
        return radar.authorize_real_forward(cert, self.cal, self.ids, **kwargs)

    def _rows(self, day, i):
        out = []
        for k, code in enumerate(self.ids):
            if len(self.ids) == 5:
                opening, close = 100.0, float(105 - 2*k)
            else:
                opening = 100 + k + i * ((k + 1) / 2000)
                close = opening + (i + k) % 7 * .035
            high, low = max(opening, close) + 2, opening - 1
            factor = 2.0
            if self.spec["price_basis"] == "RAW_WITH_ADJ_FACTOR_MULTIPLY":
                opening, high, low, close = (q / factor for q in (opening, high, low, close))
            out.append(dict(security_id=code, trade_date=day, open=opening, high=high, low=low, close=close,
                            volume=100 + (i + k) % 17, amount=10_000 + k * 2, adj_factor=factor))
        return out

    def packet(self, i, scope, *, available_at=None, **changes):
        day = self.cal[i]
        rows = self._rows(day, i)
        if changes:
            rows[0].update(changes)
        raw = radar.v1.frozen_json(rows)
        digest = sha256(raw).hexdigest()
        available = (available_at or radar._at_close(day)).isoformat()
        signed = radar.session_signature_payload(scope, day, digest, available, len(raw))
        return radar.SignedSession(raw, digest, available, self.feed_key.sign(signed))

    def packets(self, first, last, scope):
        return {self.cal[i]: self.packet(i, scope) for i in range(first, last + 1)}

    def store_args(self):
        return dict(integrity_key=self.integrity, trusted_release_keys=self.trusted,
                    source_public_key=self.source_key, now=self.calendar_clock)

    def create(self, path):
        return atomic.AtomicStore.create(path, self.scope, **self.store_args())

    def reopen(self, path, **kwargs):
        return atomic.AtomicStore.open(path, self.cert.sha256, **(self.store_args() | kwargs))

    def observed_at(self, i):
        return radar._at_close(self.cal[i]) + timedelta(minutes=5)

    def observation(self, i, cache=None):
        scope = self.scope
        first = 0 if cache is None else len(cache.daily)
        projection = radar.admit_real_sessions(scope, self.cal[i], self.packets(first, i, scope),
                                               now=self.observed_at(i), cache=cache)
        as_of, entry = self.cal[i:i+2]
        dayid = f"{entry}/{radar.v1.SURGE}/LOW_AMOUNT"
        group = radar.v1.content_hash((dayid, self.ids, self.ids))
        # Fabricated scores exercise persistence and lifecycle without fitting or rerunning a model.
        rows = tuple(dict(security_id=code, data_domain=radar.AUTHORIZED_FORWARD,
                          observation_partition=radar.FORWARD_OBSERVATION, run_id=scope.authorization_id,
                          release_authorization_id=scope.authorization_id,
                          input_manifest_hash=scope.authenticated_manifest_sha256, as_of_close=as_of,
                          planned_entry_date=entry, method_hash=radar.v1.METHOD_HASH, T0=self.cal[272],
                          as_of_open_tradeability="UNKNOWN", production_allowed=False, buy_gate_updated=False,
                          orders_sent=False, runtime_allowed=True, RESEARCH_ONLY=True, event_context=radar.v1.SURGE,
                          implementation_hash=radar.SOURCE_SHA256, event_status="CONFIRMED",
                          low_amount_membership=True, dna_available=True, rank=k + 1, N=5, rank_N=5,
                          raw_score=4.0 - k, dna_tier=("Q5" if k == 0 else "Q1" if k == 4 else "Q2_Q4_NEUTRAL"),
                          rank_universe_id=dayid, rank_universe_hash=group) for k, code in enumerate(self.ids))
        preview = radar.ForwardPreview("AUTHORIZED_FORWARD_LABEL", as_of, entry, rows, projection.byte_ledger,
                                       projection.cache, issued_at=self.observed_at(i).isoformat())
        return radar._issue_label(scope, preview)

    def frozen_db(self, path):
        store = self.create(path)
        cache = None
        for i in range(272, 392):
            preview = self.observation(i, cache)
            cache = preview.cache
            membership = store.append_observation(self.scope, preview, now=self.observed_at(i))
            if i < 391 and membership is not None:
                raise AssertionError("EARLY_FREEZE")
        return store, membership

    def child(self, path, settlement_id, *, duplicate_only=False):
        raw = json.dumps({"keys": [raw_private(self.release_key), raw_private(self.feed_key)],
                          "path": str(path), "settlement_id": settlement_id, "duplicate_only": duplicate_only})
        child = subprocess.Popen([sys.executable, "-B", "-m", __spec__.name, "--reopen"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        child.stdin.write(raw)
        child.stdin.close()
        return child

    @staticmethod
    def join(child):
        raw, err = child.stdout.read(), child.stderr.read()
        code = child.wait(timeout=40)
        child.stdout.close()
        child.stderr.close()
        if code:
            raise AssertionError("isolated synthetic child failed: " + err[-1500:])
        return json.loads(raw)


def reopen_child():
    data = json.load(sys.stdin)
    demo = Scenario(keys=data["keys"])
    db = demo.reopen(Path(data["path"]))
    scope = db.reopen_scope(now=demo.calendar_clock)
    observations, membership = db.restored_observations(now=demo.calendar_clock)
    if membership is None or len(observations) != 120:
        raise AssertionError("RESTORE_DID_NOT_RECOVER_FROZEN_LABELS")
    if data["duplicate_only"]:
        with patch.object(settle, "_settle_membership", side_effect=AssertionError("duplicate execution")):
            outcome = db.settle_once(scope, None, data["settlement_id"], now=demo.calendar_clock)
    else:
        latest = 397
        result = radar.admit_real_sessions(scope, demo.cal[latest], demo.packets(0, latest, scope), now=demo.calendar_clock)
        outcome = db.settle_once(scope, result.cache, data["settlement_id"], now=demo.calendar_clock)
    receipt = outcome.payload
    contract = (receipt["status"], receipt["bootstrap"], receipt["valid_event_mask"],
                receipt["bootstrap_index_sha256"], receipt["formally_settled"])
    print(json.dumps({"pid": __import__("os").getpid(), "reused_terminal": outcome.reused_terminal,
                      "formally_settled": receipt["formally_settled"], "status": receipt["status"],
                      "snapshot_count": len(observations),
                      "settlement_sample_sha256": radar.v1.content_hash(contract)}))


class V12Fixtures(unittest.TestCase):
    diagnostics = {}

    def test_25_signed_release_admits_real_shape_with_synthetic_bytes(self):
        demo = Scenario(count=66)
        as_of = radar._at_close(demo.cal[272])
        packets = demo.packets(0, 272, demo.scope)
        result = radar.preview_authorized_forward(demo.scope, 273, packets, now=as_of)
        self.assertEqual(result.status, "AUTHORIZED_FORWARD_LABEL")
        self.assertEqual(len(result.rows), 66)
        self.assertTrue(all(row["data_domain"] == radar.AUTHORIZED_FORWARD and row["T0"] == FROZEN_T0
                            and not row["orders_sent"] and row["as_of_open_tradeability"] == "UNKNOWN"
                            for row in result.rows))
        self.assertEqual(result.byte_ledger["bootstrap_warmup_bytes"], sum(len(p.payload) for p in list(packets.values())[:-1]))
        self.assertEqual(result.byte_ledger["forward_observation_bytes"], len(packets[demo.cal[272]].payload))
        following = radar.admit_real_sessions(demo.scope, demo.cal[273], demo.packets(273, 273, demo.scope),
                                              cache=result.cache, now=radar._at_close(demo.cal[273]))
        self.assertEqual(following.byte_ledger["bootstrap_warmup_bytes"], 0)
        self.assertGreater(following.byte_ledger["forward_observation_bytes"], 0)
        self.diagnostics["synthetic_payload_exercising_real_route"] = dict(result.byte_ledger)

    def test_26_invalid_release_provenance_rejected(self):
        demo = Scenario()
        invalid = (
            (None, {}),
            (demo.certificate(source_module_sha256="ab" * 32), {}),
            (demo.certificate(trading_calendar_sha256="cd" * 32), {}),
            (demo.certificate(security_roster_sha256="cd" * 32), {}),
            (demo.certificate(T0="2026-12-03"), {}),
            (demo.certificate(price_basis="AMBIGUOUS"), {}),
            (demo.certificate(approved_act_id="ACT-121"), {}),
            (demo.cert, {"trusted_release_keys": {}}),
            (demo.cert, {"now": radar._at_close(demo.cal[271])}),
            (replace(demo.cert, signature=bytes(64)), {}),
            (replace(demo.cert, sha256="00" * 32), {}),
        )
        for certificate, kwargs in invalid:
            with self.subTest(overrides=list(kwargs)), self.assertRaises((PermissionError, ValueError)):
                demo.bind(certificate, **kwargs)
        original = demo.packet(0, demo.scope)
        forged = replace(original, payload=original.payload + b" ", sha256=sha256(original.payload + b" ").hexdigest())
        packets = demo.packets(0, 272, demo.scope)
        with self.assertRaises(PermissionError):
            radar.admit_real_sessions(demo.scope, demo.cal[272], packets | {demo.cal[0]: forged}, now=demo.calendar_clock)
        with self.assertRaises(PermissionError):
            radar.admit_synthetic_sessions(demo.scope, demo.cal[272], {}, cache=None)
        with self.assertRaises(PermissionError):
            settle.ShadowSettlement(demo.scope)
        with self.assertRaises(PermissionError):
            radar.admit_real_sessions(demo.scope, demo.cal[272], packets, now=radar._at_close(demo.cal[271]))
        late = radar._at_close(demo.cal[273]) + timedelta(minutes=10)
        delayed_packet = demo.packet(272, demo.scope, available_at=late)
        delayed_payloads = packets | {demo.cal[272]: delayed_packet}
        with self.assertRaisesRegex(PermissionError, "ISSUED_BEFORE_PLANNED_ENTRY"):
            radar.preview_authorized_forward(demo.scope, 273, delayed_payloads, now=late)
        with self.assertRaisesRegex(PermissionError, "ISSUED_BEFORE_PLANNED_ENTRY"):
            radar.preview_authorized_forward(demo.scope, 273, packets, now=radar._entry_open(demo.cal[273]))
        future_cache = radar.admit_real_sessions(demo.scope, demo.cal[272], delayed_payloads, now=late).cache
        with self.assertRaisesRegex(PermissionError, "SOURCE_NOT_AVAILABLE"):
            radar.preview_authorized_forward(demo.scope, 273, {}, cache=future_cache, now=demo.observed_at(272))
        self.diagnostics["late_label_and_backdated_cache_rejected"] = True

    def test_27_raw_factor_explicitly_matches_verified_hfq(self):
        direct, raw = Scenario(count=66), Scenario(count=66, basis="RAW_WITH_ADJ_FACTOR_MULTIPLY")
        def label(demo):
            return radar.preview_authorized_forward(demo.scope, 273, demo.packets(0, 272, demo.scope),
                                                     now=demo.observed_at(272))
        lhs, rhs = label(direct), label(raw)
        self.assertTrue(lhs.rows and rhs.rows)
        self.assertEqual(lhs.cache.daily, rhs.cache.daily)
        self.assertEqual([x["raw_score"] for x in lhs.rows], [x["raw_score"] for x in rhs.rows])
        self.assertEqual([x["dna_tier"] for x in lhs.rows], [x["dna_tier"] for x in rhs.rows])

    def test_28_full_session_axis_not_sparse_event_axis(self):
        mask = (True, False) * 60
        paired = settle.paired_block_intervals(mask, [1.0] * 120, [2.0] * 120)
        self.assertEqual((paired.candidate_block_count, paired.blocks_per_draw), (101, 6))
        self.assertEqual(paired.intervals, ((1., 1., 1.), (2., 2., 2.)))
        self.diagnostics["alternating_events_full_axis"] = {"sessions": 120, "events": 60, "candidates": 101}

    def test_29_weights_count_only_hits(self):
        mask = np.arange(121) % 2 == 0
        left, right = np.arange(121, dtype=float) ** 2, -np.arange(121, dtype=float)
        left[~mask], right[~mask] = 10 ** 12, -10 ** 12
        result = settle.paired_block_intervals(mask, left, right)
        starts = np.random.Generator(np.random.PCG64(20261204)).integers(0, 102, size=(1999, ceil(121 / 20)))
        samples = []
        for draw in starts:
            indices = [d for start in draw for d in range(start, start + 20) if mask[d]]
            samples.append((float(left[indices].mean()), float(right[indices].mean())))
        low, high = np.percentile(samples, [2.5, 97.5], axis=0, method="linear")
        self.assertTrue(np.array_equal(result.intervals, ((left[mask].mean(), low[0], high[0]), (right[mask].mean(), low[1], high[1]))))

    def test_30_zero_hits_pauses_without_redraw(self):
        mask = (True,) * 60 + (False,) * 60
        reference = np.random.Generator(np.random.PCG64(20261204)).integers(0, 101, size=(1999, 6))
        empty = int(np.all(reference >= 60, axis=1).sum())
        result = settle.paired_block_intervals(mask, [1.0]*120, [1.0]*120)
        self.assertGreater(empty, 0)
        self.assertEqual((result.intervals, result.empty_replicate_count), ((), empty))
        demo = Scenario()
        projection = radar.admit_real_sessions(demo.scope, demo.cal[397], demo.packets(0, 397, demo.scope),
                                               now=demo.calendar_clock)
        events = tuple(settle.EventDay(demo.cal[i], demo.cal[i+1], demo.ids, demo.ids[:1], demo.ids[-1:],
                                       "a"*64, "b"*64, "c"*64) for i in range(272, 332))
        membership = settle.freeze_membership(demo.scope, 120, events)
        check = settle._settle_membership(demo.scope, membership, projection.cache)
        self.assertEqual((check.status, check.empty_replicate_count, check.formally_settled),
                         (settle.BOOTSTRAP_PAUSED, empty, False))
        self.diagnostics["empty_bootstrap_replicates"] = empty

    def test_31_atomic_append_preserves_prior_snapshots(self):
        with tempfile.TemporaryDirectory(dir=CACHE, prefix="writer_sqlite_") as tmp:
            path = Path(tmp) / "ledger.sqlite"
            demo = Scenario()
            db = demo.create(path)
            preview = demo.observation(272)
            before = db.authenticated_head(now=demo.calendar_clock)
            with self.assertRaisesRegex(PermissionError, "ADMITTED_BEFORE_PLANNED_ENTRY"):
                db.append_observation(demo.scope, preview, now=radar._entry_open(demo.cal[273]))
            with patch.object(db, "_observe", side_effect=RuntimeError("synthetic interruption")):
                with self.assertRaises(RuntimeError):
                    db.append_observation(demo.scope, preview, now=demo.observed_at(272))
            self.assertEqual(db.authenticated_head(now=demo.calendar_clock), before)
            self.assertIsNone(db.append_observation(demo.scope, preview, now=demo.observed_at(272)))
            self.diagnostics["late_durable_observation_rejected_without_append"] = True
            post = db.authenticated_head(now=demo.calendar_clock)
            with self.assertRaises(ValueError):
                db.append_observation(demo.scope, preview, now=demo.observed_at(272))
            with self.assertRaises(FileExistsError):
                demo.create(path)
            with self.assertRaises(FileNotFoundError):
                demo.reopen(Path(tmp) / "missing.sqlite")
            with self.assertRaises(PermissionError):
                demo.reopen(path, trusted_head=before)
            self.assertEqual(demo.reopen(path, trusted_head=post).authenticated_head(now=demo.calendar_clock), post)
            with sqlite3.connect(path) as connection:
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute("UPDATE journal SET payload=? WHERE kind='observation'", (b"{}",))
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute("DELETE FROM journal WHERE kind='observation'")

    def test_32_independent_process_recovers_and_finalizes(self):
        global SETTLEMENT_SAMPLE_SHA256
        with tempfile.TemporaryDirectory(dir=CACHE, prefix="writer_sqlite_") as tmp:
            path = Path(tmp) / "ledger.sqlite"
            demo = Scenario()
            db, event_book = demo.frozen_db(path)
            snapshots, restored = db.restored_observations(now=demo.calendar_clock)
            self.assertEqual(restored.settlement_id, event_book.settlement_id)
            self.assertEqual(len(snapshots), 120)
            child = demo.join(demo.child(path, event_book.settlement_id))
            self.assertTrue(child["formally_settled"])
            self.assertFalse(child["reused_terminal"])
            self.assertEqual(child["snapshot_count"], 120)
            self.assertNotEqual(child["pid"], __import__("os").getpid())
            SETTLEMENT_SAMPLE_SHA256 = child["settlement_sample_sha256"]
            self.diagnostics["sqlite_recovery"] = {"independent_process": True,
                                                   "settlement_sample_sha256": SETTLEMENT_SAMPLE_SHA256}

    def test_33_competing_processes_and_restart_observe_single_cas(self):
        with tempfile.TemporaryDirectory(dir=CACHE, prefix="writer_sqlite_") as tmp:
            path = Path(tmp) / "ledger.sqlite"
            demo = Scenario()
            _db, event_book = demo.frozen_db(path)
            first = demo.child(path, event_book.settlement_id)
            second = demo.child(path, event_book.settlement_id)
            outputs = [demo.join(first), demo.join(second)]
            self.assertEqual(sorted(row["reused_terminal"] for row in outputs), [False, True])
            self.assertTrue(all(row["formally_settled"] for row in outputs))
            final = demo.join(demo.child(path, event_book.settlement_id, duplicate_only=True))
            self.assertTrue(final["reused_terminal"])
            self.assertEqual({row["settlement_sample_sha256"] for row in [*outputs, final]}, {SETTLEMENT_SAMPLE_SHA256})
            with sqlite3.connect(path) as raw:
                self.assertEqual(raw.execute("SELECT COUNT(*) FROM settlements").fetchone()[0], 1)
            self.diagnostics["sqlite_cas"] = {"concurrent_processes": 2, "formal_publications": 1,
                                              "later_restart_reused_terminal_without_evaluation": True}

    def test_34_disk_label_and_visible_digest_tamper_fail_recovery(self):
        with tempfile.TemporaryDirectory(dir=CACHE, prefix="writer_sqlite_") as tmp:
            path = Path(tmp) / "ledger.sqlite"
            demo = Scenario()
            db = demo.create(path)
            db.append_observation(demo.scope, demo.observation(272), now=demo.observed_at(272))
            with sqlite3.connect(path) as raw:
                raw.execute("DROP TRIGGER journal_no_update")
                seq, old, prev = raw.execute("SELECT seq,payload,prev FROM journal WHERE kind='observation'").fetchone()
                changed = old.replace(b'"raw_score":4.0', b'"raw_score":9.0', 1)
                self.assertNotEqual(old, changed)
                forged = radar.v1.content_hash((seq, "observation", prev, sha256(changed).hexdigest()))
                raw.execute("UPDATE journal SET payload=?,digest=? WHERE seq=?", (changed, forged, seq))
                raw.execute("UPDATE journal_head SET digest=? WHERE seq=?", (forged, seq))
            with self.assertRaises(PermissionError):
                demo.reopen(path)
            self.diagnostics["tamper_closed"] = True


def run_fixtures():
    current = unittest.defaultTestLoader.loadTestsFromTestCase(V12Fixtures)
    names = [test._testMethodName for test in current]
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(current)
    original = legacy.run_fixtures()
    compat_names = [name for name in unittest.defaultTestLoader.getTestCaseNames(legacy.ForwardFixtures)
                    if 17 <= int(name.split("_")[1]) <= 22]
    compat_stream = io.StringIO()
    with patch.object(legacy, "radar", radar):
        compatible = unittest.TextTestRunner(stream=compat_stream, verbosity=2).run(
            unittest.TestSuite(legacy.ForwardFixtures(name) for name in compat_names))
    if not compatible.wasSuccessful() or compatible.testsRun != 6:
        print(compat_stream.getvalue(), file=sys.stderr)
        raise AssertionError("ACT119_T17_THROUGH_T22_V12_LEGACY_ENTRYPOINT_COMPATIBILITY_REQUIRED")
    V12Fixtures.diagnostics["v12_act119_legacy_preview_entrypoint"] = {"passed": 6, "cases": compat_names}
    passed = original["passed"] + result.testsRun - len(result.failures) - len(result.errors)
    return {"status": "PASS" if passed == 34 else "FAIL", "passed": passed, "total": original["total"] + result.testsRun,
            "cases": [*original["cases"], *names], "runner_output": original["runner_output"] + stream.getvalue(),
            "v12_synthetic_diagnostics": dict(V12Fixtures.diagnostics)}


if __name__ == "__main__":
    if sys.argv[1:] == ["--reopen"]:
        reopen_child()
    else:
        summary = run_fixtures()
        print(summary["runner_output"])
        print(f'{summary["passed"]}/{summary["total"]}')
        raise SystemExit(summary["passed"] != 34)
