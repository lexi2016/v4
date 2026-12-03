"""Rehearse ACT-124 with fabricated sessions, ephemeral keys and local protected Git."""

from datetime import date, timedelta
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from . import qgqm_v1_2_runtime_sop_runner as sop


ROOT = Path(__file__).resolve().parents[1]
RUN_CACHE = ROOT.parents[1] / "temp_cache"
RESULTS = {}
BUNDLE = sop.FrozenBundle(ROOT)
PRESSURE = {}
RADAR = None


def public(key):
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def iso_sessions():
    start = date.fromisoformat(sop.T0_CANDIDATE)
    days = (start + timedelta(days=i) for i in range(-420, 220))
    return tuple(day.isoformat() for day in days if day.weekday() < 5)


def run_git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True, timeout=25)


class Provider(sop.GitCasRef):
    checkpoint_failure = False

    def compare_and_set(self, expected, signed_state):
        if self.checkpoint_failure and json.loads(signed_state)["state"]["phase"] == "checkpoint":
            self.checkpoint_failure = False
            raise sop.GateError("INJECTED_PROVIDER_FAILURE_BEFORE_CHECKPOINT")
        return super().compare_and_set(expected, signed_state)


class Fixture:
    release_id = "fixture:ACT124:isolated"
    signer_id = "fixture:release:ACT124"
    operator_id = "fixture:external:ACT124"
    recovery_id = "fixture:recovery:ACT124"

    def __init__(self, task):
        self.root = task
        self.local = task / "ledger"
        self.local.mkdir(mode=0o700)
        self.db = self.local / "observation.sqlite3"
        self.remote = task / "independent-provider.git"
        self.git_dir = task / "client.git"
        for directory in (self.remote, self.git_dir):
            run_git("init", "--bare", str(directory))
        run_git("--git-dir", str(self.remote), "config", "receive.denyNonFastForwards", "true")
        run_git("--git-dir", str(self.remote), "config", "receive.denyDeletes", "true")
        # Exercise an independent receive-side policy on the exact fixture
        # ref, including non-fast-forward, deletion and branching rejection.
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("""#!/bin/sh
zero=0000000000000000000000000000000000000000
while read -r old new ref; do
    [ "$ref" = refs/heads/fixture-act124 ] && [ "$new" != "$zero" ] || exit 1
    set -- $(git rev-list --parents -n 1 "$new")
    if [ "$old" = "$zero" ]; then
        [ "$#" -eq 1 ] || exit 1
    else
        [ "$#" -eq 2 ] && [ "$2" = "$old" ] || exit 1
    fi
done
""", encoding="ascii")
        hook.chmod(0o700)
        self.provider = Provider(self.git_dir, self.remote, "refs/heads/fixture-act124", fixture_root=task)

        self.radar, self.settlement, self.atomic = BUNDLE.load()
        self.calendar = iso_sessions()
        self.t0 = self.calendar.index(sop.T0_CANDIDATE)
        self.ids = tuple(f"60{i + 1:04d}.SH" for i in range(5))
        release_key, self.source, remote_key, self.recovery = (Ed25519PrivateKey.generate() for _ in range(4))
        self.trusted = {self.signer_id: public(release_key)}
        self.source_key = public(self.source)
        self.time = self.at(self.t0)
        self.cert = sop.prepare_release(
            BUNDLE, release_id=self.release_id, signer_id=self.signer_id,
            effective_at=self.radar._at_close(sop.T0_CANDIDATE), calendar=self.calendar,
            roster=self.ids, source_public_key=self.source_key, date_upper="2027-06-30", price_basis="VERIFIED_HFQ",
            sign=release_key.sign, trusted_release_keys=self.trusted,
        )
        self.scope = self.radar.authorize_real_forward(
            self.cert, self.calendar, self.ids, trusted_release_keys=self.trusted,
            source_public_key=self.source_key, now=self.time,
        )
        self.binding = sop.LedgerBinding("QGQM/P5.15", self.release_id, self.cert.sha256,
                                         sop.FROZEN_SOURCE_BUNDLE_SHA256, "fixture:database:ACT124")
        self.journal = sop.ExternalJournal(self.provider, self.binding, operator_id=self.operator_id,
                                           operator_public_keys={self.operator_id: public(remote_key)}, sign=remote_key.sign)
        self.integrity = os.urandom(32)
        self.runtime = sop.RuntimeSop(BUNDLE, self.journal, self.db, integrity_key=self.integrity,
                                      trusted_release_keys=self.trusted, source_public_key=self.source_key,
                                      fixture_root=task, recovery_public_keys={self.recovery_id: public(self.recovery)},
                                      clock=lambda: self.time)
        self.cache = None

    def at(self, index):
        return self.radar._at_close(self.calendar[index]) + timedelta(minutes=5)

    def project(self, through):
        self.time = self.at(through)
        first = self.scope.first if self.cache is None else self.scope.first + len(self.cache.daily)
        packets = {}
        for idx in range(first, through + 1):
            day = self.calendar[idx]
            rows = tuple({
                "security_id": code, "trade_date": day, "open": 100.0 + i, "high": 102.0 + i,
                "low": 98.0 + i, "close": 100.0 + i + 0.25, "volume": 100 + i,
                "amount": 10000.0 + i, "adj_factor": 1.0,
            } for i, code in enumerate(self.ids))
            raw = self.radar.v1.frozen_json(rows)
            digest = sha256(raw).hexdigest()
            available = self.radar._at_close(day).isoformat()
            message = self.radar.session_signature_payload(self.scope, day, digest, available, len(raw))
            packets[day] = self.radar.SignedSession(raw, digest, available, self.source.sign(message))
        projection = self.radar.admit_real_sessions(self.scope, self.calendar[through], packets, now=self.time,
                                                    cache=self.cache)
        self.cache = projection.cache
        return projection

    def label(self, index):
        projection = self.project(index)
        day, nxt = self.calendar[index:index + 2]
        series = f"{nxt}/{self.radar.v1.SURGE}/LOW_AMOUNT"
        group = self.radar.v1.content_hash((series, self.ids, self.ids))
        rows = tuple({
            "security_id": code, "data_domain": self.radar.AUTHORIZED_FORWARD,
            "observation_partition": self.radar.FORWARD_OBSERVATION, "run_id": self.scope.authorization_id,
            "release_authorization_id": self.scope.authorization_id,
            "input_manifest_hash": self.scope.authenticated_manifest_sha256, "as_of_close": day,
            "planned_entry_date": nxt, "method_hash": self.radar.v1.METHOD_HASH, "T0": sop.T0_CANDIDATE,
            "as_of_open_tradeability": "UNKNOWN", "production_allowed": False, "buy_gate_updated": False,
            "orders_sent": False, "runtime_allowed": True, "RESEARCH_ONLY": True, "event_context": self.radar.v1.SURGE,
            "implementation_hash": self.radar.SOURCE_SHA256, "event_status": "CONFIRMED",
            "low_amount_membership": True, "dna_available": True, "rank": n + 1, "N": 5, "rank_N": 5,
            "raw_score": 4.0 - n, "dna_tier": ("Q5" if n == 0 else "Q1" if n == 4 else "Q2_Q4_NEUTRAL"),
            "rank_universe_id": series, "rank_universe_hash": group,
        } for n, code in enumerate(self.ids))
        preview = self.radar.ForwardPreview("AUTHORIZED_FORWARD_LABEL", day, nxt, rows, projection.byte_ledger,
                                            projection.cache, issued_at=self.time.isoformat())
        return self.radar._issue_label(self.scope, preview)

    def authorize(self, proof):
        raw = sop.canonical(proof | {"authority_id": self.recovery_id, "authorized_at": self.time.isoformat(),
                                     "expires_at": (self.time + timedelta(minutes=5)).isoformat()})
        return raw, self.recovery.sign(self.runtime._RECOVERY_DOMAIN + raw)

    def store_open(self, record):
        return self.atomic.AtomicStore.open(
            self.db, self.cert.sha256, integrity_key=self.integrity, trusted_release_keys=self.trusted,
            source_public_key=self.source_key, now=self.time, trusted_head=(record["seq"], record["digest"]),
        )


class SopTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="act124-sop-rehearsal-", dir=RUN_CACHE)
        self.addCleanup(self.temporary.cleanup)
        self.task = Path(self.temporary.name)

    def test_01_frozen_bundle_byte_mutation(self):
        clone = self.task / "research"
        clone.mkdir()
        manifest = BUNDLE.verify()
        self.assertEqual(sop.digest(manifest), sop.FROZEN_SOURCE_BUNDLE_SHA256)
        verified = []
        for name, (folder, _, _) in sop.FROZEN_SOURCES.items():
            directory = clone / folder
            directory.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / folder / name, directory / name)
        for name, (folder, _, _) in sop.FROZEN_SOURCES.items():
            path = clone / folder / name
            raw = path.read_bytes()
            path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
            with self.assertRaisesRegex(sop.GateError, f"FROZEN_SOURCE_CHANGED:{name}"):
                sop.verify_bundle(clone)
            path.write_bytes(raw)
            verified.append(name)
        runner = clone / "qgqm_act124" / Path(sop.__file__).name
        runner.parent.mkdir()
        shutil.copyfile(sop.__file__, runner)
        marker = self.task / "unexpected-parent-initializer-ran"
        code = """
import importlib.util
from pathlib import Path
import sys
runner, clone = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(clone.parent))
spec = importlib.util.spec_from_file_location("direct_runner", runner)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
try:
    module.FrozenBundle(clone).load()
except module.GateError as exc:
    if not str(exc).startswith("FROZEN_NAMESPACE_INITIALIZER_FORBIDDEN:"):
        raise
else:
    raise AssertionError("Injected initializer was accepted")
"""
        for directory in (clone, clone / "qgqm_act117", clone / "qgqm_act121"):
            inject = directory / "__init__.py"
            inject.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
            proc = subprocess.run([sys.executable, "-B", "-c", code, str(runner), str(clone)],
                                  capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode())
            self.assertFalse(marker.exists())
            inject.unlink()
        RESULTS["bundle_tamper"] = {"status": "PASS", "actual_sha256": sop.digest(manifest),
                                    "single_byte_changes_rejected": verified,
                                    "unapproved_parent_initializers_refused_without_execution": 3}

    def test_02_genesis_o_excl_and_independent_cas(self):
        fx = Fixture(self.task)
        record = fx.runtime.genesis(fx.scope)
        self.assertEqual(set(record), sop.EXTERNAL_HEAD_FIELDS)
        self.assertEqual((record["seq"], record["external_revision"], record["previous_external_head"]), (1, 1, None))
        after = fx.db.read_bytes()
        with self.assertRaises(FileExistsError):
            fx.atomic.AtomicStore.create(fx.db, fx.scope, integrity_key=fx.integrity, trusted_release_keys=fx.trusted,
                                         source_public_key=fx.source_key, now=fx.time)
        with self.assertRaisesRegex(sop.GateError, "ONE_TIME_GENESIS_REQUIRED"):
            fx.runtime.genesis(fx.scope)
        self.assertEqual(after, fx.db.read_bytes())
        self.assertEqual(fx.runtime.check_startup()["head"], record)
        transport = sop.release_transport(fx.cert)
        self.assertEqual(set(json.loads(fx.cert.payload)), sop.RELEASE_FIELDS)
        self.assertEqual(len(json.loads(fx.cert.payload)), 15)
        self.assertEqual(transport["approval_lineage"]["approval_act_id"], "ACT-123")
        RESULTS["genesis"] = {"status": "PASS", "sqlite_o_excl": True, "external_record_fields": len(record),
                              "release_payload_fields": 15, "trusted_head_matches": True,
                              "provider": fx.provider.probe(), "fixture_release_sha256": fx.cert.sha256}

    def test_03_normal_single_writer_remote_cas_and_readback(self):
        fx = Fixture(self.task)
        older = fx.runtime.genesis(fx.scope)
        label = fx.label(fx.t0)
        stale = fx.journal.read(fx.time)
        held = fx.journal.begin(stale, fx.time)
        with self.assertRaisesRegex(sop.GateError, "STALE_REVISION"):
            fx.journal.begin(stale, fx.time)
        with self.assertRaisesRegex(sop.GateError, "EXTERNAL_FENCE_HELD"):
            fx.runtime.append_fixture(fx.scope, label)
        fx.journal.end(held, fx.time)
        lock = fx.db.with_name(fx.db.name + ".writer.lock")
        with lock.open("rb+") as competing:
            fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(sop.GateError, "LOCAL_SINGLE_WRITER_ROLE_ALREADY_HELD"):
                fx.runtime.append_fixture(fx.scope, label)
        result = fx.runtime.append_fixture(fx.scope, label)
        actual, signed = fx.journal.read(fx.time)
        self.assertEqual(result["head"], signed["head"])
        self.assertEqual(fx.runtime.check_startup()["head"], result["head"])
        self.assertEqual(result["head"]["previous_external_head"], sop.digest(older))
        self.assertEqual(result["head"]["external_revision"], 2)
        self.assertIsNone(signed["fence"])
        # Protected local service must reject administrative bypass try on
        # its receive path. This is not proof of a configured live ref.
        old_oid = stale[0].revision
        rollback_push = subprocess.run(["git", "--git-dir", str(fx.git_dir), "push", "--force",
                                        str(fx.remote), f"{old_oid}:refs/heads/fixture-act124"],
                                       capture_output=True, timeout=25)
        observed_after_rollback = fx.provider._latest_oid()
        self.assertNotEqual(rollback_push.returncode, 0,
                            (old_oid, actual.revision, observed_after_rollback,
                             rollback_push.stdout.decode(), rollback_push.stderr.decode()))
        self.assertEqual(observed_after_rollback, actual.revision)
        delete_push = subprocess.run(["git", "--git-dir", str(fx.git_dir), "push",
                                      str(fx.remote), ":refs/heads/fixture-act124"], capture_output=True, timeout=25)
        self.assertNotEqual(delete_push.returncode, 0)
        self.assertEqual(fx.provider._latest_oid(), actual.revision)
        RESULTS["normal_writer_cas"] = {"status": "PASS", "remote_stale_compare_rejected": True,
                                        "retained_remote_fence_rejected": True, "local_single_writer_fenced": True,
                                        "external_head_readback": True, "non_fast_forward_provider_rejected": True,
                                        "provider_ref_deletion_rejected": True}

    def test_04_whole_db_rollback_is_rejected(self):
        fx = Fixture(self.task)
        old = fx.runtime.genesis(fx.scope)
        previous = self.task / "valid-earlier.sqlite3"
        self.assertFalse(fx.db.with_name(fx.db.name + "-wal").exists())
        shutil.copyfile(fx.db, previous)
        active = fx.runtime.append_fixture(fx.scope, fx.label(fx.t0))["head"]
        real_latest = fx.journal.read(fx.time)[0].revision
        os.replace(previous, fx.db)
        self.assertEqual(fx.store_open(old).authenticated_head(now=fx.time), (old["seq"], old["digest"]))
        with self.assertRaisesRegex(PermissionError, "TRUSTED_STORE_HEAD_MISMATCH"):
            fx.runtime.check_startup()
        with self.assertRaisesRegex(PermissionError, "TRUSTED_STORE_HEAD_MISMATCH"):
            fx.runtime.restore_observations()
        self.assertEqual(fx.journal.read(fx.time)[0].revision, real_latest)
        self.assertGreater(active["seq"], old["seq"])
        RESULTS["whole_db_rollback"] = {"status": "PASS", "old_database_remains_authentic_at_its_old_anchor": True,
                                        "latest_anchor_rejects_rollback": True, "publication_count": 0}

    def test_05_crash_requires_explicit_readonly_extension_recovery(self):
        fx = Fixture(self.task)
        initial = fx.runtime.genesis(fx.scope)
        fx.provider.checkpoint_failure = True
        with self.assertRaisesRegex(sop.PendingCheckpoint, "LOCAL_COMMIT_UNCONFIRMED_PUBLICATION_SUPPRESSED"):
            fx.runtime.append_fixture(fx.scope, fx.label(fx.t0))
        actual, signed = fx.journal.read(fx.time)
        self.assertEqual(signed["head"], initial)
        self.assertIsNotNone(signed["fence"])
        with self.assertRaisesRegex(sop.GateError, "EXTERNAL_FENCE_HELD_EXPLICIT_RECOVERY_REQUIRED"):
            fx.runtime.check_startup()
        before = fx.db.read_bytes()
        proof = fx.runtime.inspect_fixture_recovery()
        self.assertEqual(before, fx.db.read_bytes())
        self.assertEqual(fx.journal.read(fx.time)[0].revision, actual.revision)
        self.assertEqual(proof["scope"], "ADVANCE_AUTHENTICATED_EXTENSION")
        raw, signed_auth = fx.authorize(proof)
        wrong = bytearray(signed_auth)
        wrong[0] ^= 1
        with self.assertRaisesRegex(sop.GateError, "ED25519_SIGNATURE_REJECTED"):
            fx.runtime.recover_fixture(raw, bytes(wrong))
        raw_wrong, signed_wrong = fx.authorize(proof | {"target_head": [9, "a" * 64]})
        with self.assertRaisesRegex(sop.GateError, "NOT_BOUND_TO_EXACT_HEAD"):
            fx.runtime.recover_fixture(raw_wrong, signed_wrong)
        recovered = fx.runtime.recover_fixture(raw, signed_auth)
        self.assertEqual(recovered["head"], fx.runtime.check_startup()["head"])
        self.assertFalse(recovered["output_republished"])
        self.assertFalse(recovered["labels_regenerated"])
        self.assertEqual(before, fx.db.read_bytes())
        with self.assertRaisesRegex(sop.GateError, "REQUIRES_RETAINED_EXTERNAL_FENCE"):
            fx.runtime.recover_fixture(raw, signed_auth)
        RESULTS["crash_recovery"] = {"status": "PASS", "ordinary_start_blocked": True,
                                      "remote_retained_fence": True, "readonly_snapshot_proof": True,
                                      "forged_or_wrong_target_authorization_blocked": True,
                                      "authorized_provider_cas_and_exact_reopen": True,
                                      "recovery_authorization_replay_blocked": True, "publication_count": 0}

    def test_06_all_prohibited_fallbacks(self):
        fx = Fixture(self.task)
        with patch.object(fx.atomic.AtomicStore, "open", side_effect=AssertionError("NO_ANCHOR_MUST_NOT_OPEN")):
            with self.assertRaisesRegex(sop.GateError, "EXTERNAL_TRUSTED_HEAD_REQUIRED"):
                fx.runtime.check_startup()
        initial = fx.runtime.genesis(fx.scope)
        initial_label = fx.label(fx.t0)
        original = fx.runtime.append_fixture(fx.scope, initial_label)
        moved = fx.db.with_name("existing-release.sqlite3")
        fx.db.rename(moved)
        with self.assertRaisesRegex(sop.GateError, "ONE_TIME_GENESIS_REQUIRED"):
            fx.runtime.genesis(fx.scope)
        self.assertFalse(fx.db.exists())
        moved.rename(fx.db)

        # Check actual non-duplicate timing failure at exactly next open.
        next_label = fx.label(fx.t0 + 1)
        timely = fx.time
        fx.time = fx.radar._entry_open(next_label.planned_entry_date)
        with self.assertRaisesRegex(PermissionError, "ADMITTED_BEFORE_PLANNED_ENTRY"):
            fx.runtime.append_fixture(fx.scope, next_label)
        with self.assertRaisesRegex(sop.GateError, "PAST_OBSERVATION_CAN_ONLY_BE_RESTORED"):
            fx.runtime.append_fixture(fx.scope, initial_label)
        with patch.object(fx.radar.v1, "evaluate_index", side_effect=AssertionError("RESTORE_MUST_NOT_RESCORE")):
            restored, _ = fx.runtime.restore_observations()
        self.assertEqual(sop.canonical(restored[0]["rows"]), sop.canonical(initial_label.rows))
        self.assertEqual(fx.runtime.check_startup()["head"], original["head"])
        fx.time = timely
        latest = fx.runtime.append_fixture(fx.scope, next_label)

        # Preserve the real store's frozen settlement identity gate. The
        # previous test already exercises remote CAS per observation.
        # Within this isolated fixture, create a retained signed fence and
        # commit 118 more fabricated observations under it.
        lease = fx.journal.begin(fx.journal.read(fx.time), fx.time)
        store = fx.store_open(latest["head"])
        for index in range(fx.t0 + 2, fx.t0 + fx.settlement.MIN_LABEL_SESSIONS):
            label = fx.label(index)
            membership = store.append_observation(fx.scope, label, now=fx.time)
        self.assertIsNotNone(membership)
        with self.assertRaisesRegex(sop.GateError, "EXTERNAL_FENCE_HELD"):
            fx.runtime.check_startup()
        newer = store.authenticated_head(now=fx.time)
        self.assertGreater(newer[0], original["head"]["seq"])
        self.assertEqual(fx.journal.read(fx.time)[1]["head"], latest["head"])
        proof = fx.runtime.inspect_fixture_recovery()
        self.assertEqual(proof["target_head"], list(newer))
        fx.runtime.recover_fixture(*fx.authorize(proof))
        through_exit = fx.t0 + fx.settlement.MIN_LABEL_SESSIONS + fx.settlement.EXIT_OFFSET
        fx.project(through_exit)
        final = fx.runtime.settle_fixture(fx.scope, fx.cache, membership.settlement_id)
        self.assertTrue(final["publish"])
        with self.assertRaisesRegex(sop.GateError, "EXACT_FROZEN_SETTLEMENT_ID_REQUIRED"):
            fx.runtime.settle_fixture(fx.scope, fx.cache, "f" * 64)
        conflict = fx.runtime.settle_fixture(fx.scope, fx.cache, membership.settlement_id)
        self.assertFalse(conflict["publish"])
        self.assertTrue(conflict["terminal_reused"])
        self.assertIsNone(conflict["receipt"])
        self.assertEqual(final["head"], conflict["head"])
        self.assertIsNone(initial["previous_external_head"])
        RESULTS["prohibited_fallbacks"] = {"status": "PASS", "checks": [
            "no trusted_head=None ordinary startup",
            "no automatic overwrite when local head is newer",
            "no empty ledger replacement for existing release",
            "no regeneration or rejection bypass after planned open",
            "no rescoring of restored immutable labels",
            "no terminal republish under an alternate or already settled ID",
        ], "one_terminal_publication": True}

    @classmethod
    def tearDownClass(cls):
        def good(host):
            return sop.NtpReading(host, 0.025, 0.040, 0.022)

        first, second, third = sop._DEFAULT_NTP_HOSTS

        def timed_out(host, unavailable):
            if host in unavailable:
                raise sop.NtpTransportUnavailable("FIXTURE_TRANSPORT_TIMEOUT")
            return good(host)

        def bad_offset(host):
            return sop.NtpReading(host, 1.25, 0.1, 0.1) if host == third else good(host)

        def invalid_reply(host):
            if host == third:
                raise sop.GateError("FIXTURE_UNSYNCHRONIZED_PACKET")
            return good(host)

        def split(host):
            return sop.NtpReading(host, -0.45 if host == third else 0.30, 0.04, 0.02)

        def uncertain(host):
            return sop.NtpReading(host, 0.01, 0.20, 0.16) if host == third else good(host)

        if len(sop.clock_health(query=good)) != 3:
            raise AssertionError("SYNTHETIC_NTP_HEALTHY_TRIO_REQUIRED")
        reads = sop.clock_health(query=lambda host: timed_out(host, {second}))
        if tuple(read.host for read in reads) != (first, third):
            raise AssertionError("SYNTHETIC_NTP_SINGLE_TRANSPORT_FAILURE_MUST_ALLOW_QUORUM")
        PRESSURE["synthetic_ntp_two_of_three_after_transport_failure"] = True

        for query, status, key in (
            (lambda host: timed_out(host, {first, second}), "NTP_QUORUM_UNAVAILABLE",
             "synthetic_ntp_no_quorum_refused"),
            (bad_offset, "NTP_DRIFT_OR_UNCERTAINTY:", "synthetic_ntp_drift_refused"),
            (invalid_reply, "NTP_RECEIVED_ANOMALOUS_REPLY:", "synthetic_ntp_bad_packet_refused"),
            (split, "NTP_PEERS_DISAGREE", "synthetic_ntp_reachable_disagreement_refused"),
            (uncertain, "NTP_DRIFT_OR_UNCERTAINTY:", "synthetic_ntp_uncertainty_bound_refused"),
        ):
            try:
                sop.clock_health(query=query)
            except sop.GateError as exc:
                if not str(exc).startswith(status):
                    raise
                PRESSURE[key] = True
            else:
                raise AssertionError(status + " must block startup")

def main():
    start = monotonic()
    run = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(SopTests))
    if not run.wasSuccessful() or len(RESULTS) != 6:
        raise SystemExit(1)
    print(json.dumps({"task": "ACT-124", "suite": "ISOLATED_SYNTHETIC_REHEARSAL", "passed": len(RESULTS),
                      "total": run.testsRun, "cases": RESULTS, "elapsed_seconds": round(monotonic() - start, 3),
                      "provider_deployment_validated": False, "clock_checks": PRESSURE, **sop.GOVERNANCE},
                     ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
