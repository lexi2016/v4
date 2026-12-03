"""Pinned legacy regression suites and isolated V1.3 clean-epoch cases."""
from contextlib import closing
from datetime import date, timedelta
import errno
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import run_act086_forward_paper_recorder_v1_3 as r

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FROZEN = REPO / "frozen"
SCRATCH = REPO / "scratch"
OWNER = REPO / "owner"
V12_DIR = REPO / "verification/act087_p0_2r1_forward_recovery"
V12_TEST = V12_DIR / "test_act087_p0_2r1_synthetic.py"
SIGNED_BASE = json.loads(r.checked(FROZEN / "ACT086_FORWARD_FREEZE.json", r.BASE_RELEASE))
V12_SOURCE_SHA = "b65eefa2d550ddd3f2fa38bd6917c9da3fe7e1dc1b8d28536a0e02a2a6a786cd"
V12_TEST_SHA = "9788f69dfbfb6bec624d1709e92ec42cfb3d323b88f458bf9304ca066cc44354"
OFFICIAL_2026 = SIGNED_BASE["sessions"]
T0 = 20261204

r.checked(V12_DIR / "run_act086_forward_paper_recorder_v1_2.py", V12_SOURCE_SHA)
V12_TEST_BYTES = r.checked(V12_TEST, V12_TEST_SHA)
sys.path.insert(0, str(V12_DIR))


def load_test_module(name, transformed=None):
    spec = importlib.util.spec_from_file_location(name, V12_TEST)
    module = importlib.util.module_from_spec(spec)
    if transformed is None:
        spec.loader.exec_module(module)
    else:
        exec(compile(transformed, str(V12_TEST), "exec"), vars(module))
    return module


upstream = load_test_module("act109_pinned_v12_fixture")
p, orig = upstream.p, upstream.ORIG
V1, FUN, NOW = upstream.V1, upstream.FUN, upstream.NOW
CODE, SECOND = upstream.CODE, upstream.SECOND
GUARDS = {**r.GUARDS, "adoption": "NOT_RUN", "deployment": "NOT_RUN",
          **{f"{name}_in_real_environment": "NOT_RUN" for name in
             ("prepare_release", "initialize", "recover", "handover")}}


def cli_process(command, folder, release, now, *, pin=None, extra=()):
    # No wall-clock override is exposed by the production argparse interface.
    # Every child explicitly rejects the canonical capture path.
    bootstrap = """
import sys
sys.path.insert(0, sys.argv.pop(1))
import run_act086_forward_paper_recorder_v1_3 as r
clock = r.stamp(sys.argv.pop(1))
load = r.load_v1
def no_market(*_args):
    raise AssertionError("canonical capture reached synthetic CLI")
def source_only(repo):
    v1 = load(repo)
    v1.capture = no_market
    return v1
r.load_v1 = source_only
raise SystemExit(r.cli(clock_fn=lambda: clock))
"""
    args = [command, "--repo", str(REPO), "--owner", str(OWNER), "--interface",
            str(OWNER / "DATA_LAYER_INTERFACE.py"), "--contract",
            str(FROZEN / "ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json"), "--v1-release",
            str(FROZEN / "ACT086_FORWARD_FREEZE.json"), "--release", str(release),
            "--ledger", str(folder / "ledger.sqlite")]
    if pin is not None:
        args.extend(("--release-sha256", pin))
    return subprocess.run([sys.executable, "-B", "-c", bootstrap, str(HERE), now.isoformat(), *args, *extra],
                          capture_output=True, text=True, check=False)


def verify_legacy_candidate(ledger, release, registry, registry_sha, *, frozen=FROZEN):
    _ = frozen
    sys_pin = sha256(adapted.RELEASE_RAW).hexdigest()
    # The legacy fixture chooses its own filename; provide exactly that ledger.
    args = ["--ledger", str(ledger)]
    if registry is not None:
        args.extend(("--recovery-custody-json", str(registry), "--recovery-custody-sha256", registry_sha))
    return cli_process("verify", ledger.parent, release, NOW(20261220), pin=sys_pin, extra=args)


def v13_replay_tests():
    """Change only module selection, versioned storage, release assembly and subprocess routing."""
    old = V12_TEST_BYTES.decode()
    substitutions = (
        ("\nimport run_act086_forward_paper_recorder_v1_2 as r\n",
         "\nimport run_act086_forward_paper_recorder_v1_3 as r\n"),
        ('FROZEN = Path("/Users/lexi/Desktop/学习/v4_app/artifacts/ACT086_FROZEN_CONTRACT_20261201")',
         "FROZEN = REPO / 'frozen'"),
        ('RELEASE = {**p.INITIAL, "version": r.VERSION, "recorder_sha256": r.current_source_sha()}',
         'RELEASE = {**p.INITIAL, **r.epoch_identity(BASE), "version": r.VERSION, "recorder_sha256": r.current_source_sha()}'),
        ("INSERT INTO v12_meta", "INSERT INTO v13_meta"),
        ('plus = {**p.NEXT, "version": RELEASE["version"]', 'plus = {**RELEASE, **p.NEXT, "version": RELEASE["version"]'),
    )
    for before, after in substitutions:
        if old.count(before) != 1:
            raise ValueError(f"Upstream synthetic adaptation match is not unique: {before}")
        old = old.replace(before, after)
    fixture = load_test_module("act109_v13_replay_fixture", old)
    fixture.cli_verify = verify_legacy_candidate
    return fixture


adapted = v13_replay_tests()


def write_json(path, value):
    raw = (r.encoded(value) + "\n").encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def custody_args(path, pin):
    return ("--recovery-custody-json", str(path), "--recovery-custody-sha256", pin)


def record(conn, release, pin, day, *, codes=(), evidence=None, registry=None, now=None):
    raw = None if evidence is None else r.encoded(evidence)
    sha = None if raw is None else sha256(raw.encode()).hexdigest()
    with conn:
        return r.record_day(conn, V1, SIGNED_BASE, pin, release, day, now or NOW(day), orig.SOURCE,
                            orig.CANONICAL_LO, p.date_input(day, codes), raw, sha, FUN, recovery_pins=registry)


def rewrite_initial(ledger, replacement):
    with closing(r.connection(ledger)) as conn, conn:
        raw = r.encoded(replacement) + "\n"
        conn.execute("DROP TRIGGER v13_meta_no_update")
        conn.execute("UPDATE v13_meta SET initial_sha=?, release_raw=? WHERE id=1",
                     (sha256(raw.encode()).hexdigest(), raw))


def sandbox_probes(canary):
    notes = {}
    for operation, kind in (("bind", socket.SOCK_STREAM), ("connect", socket.SOCK_STREAM),
                            ("sendto", socket.SOCK_DGRAM)):
        try:
            with socket.socket(socket.AF_INET, kind) as sock:
                target = ("127.0.0.1", 0) if operation == "bind" else ("127.0.0.1", 49179)
                if operation == "sendto":
                    sock.sendto(b"SYNTHETIC_DENIAL_PROBE", target)
                else:
                    getattr(sock, operation)(target)
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EACCES}:
                raise
            notes[operation] = "OS_DENIED"
        else:
            raise RuntimeError(f"Sandbox permitted {operation}")
    for name, attempt in (("nonallowlisted_read", canary.read_bytes),
                          ("nonallowlisted_write", lambda: canary.with_suffix(".write_probe").touch(exist_ok=False))):
        try:
            attempt()
        except PermissionError:
            notes[name] = "OS_DENIED"
        else:
            raise RuntimeError(f"Sandbox permitted {name}")
    if SCRATCH.resolve() != Path(os.environ["TMPDIR"]).resolve():
        raise RuntimeError("Synthetic temporary directory is outside its allowed fixture")
    return notes


def baseline_repro():
    old = upstream.r
    start = upstream.RELEASE["sessions"].index(T0)
    with closing(upstream.state_db()) as conn:
        try:
            upstream.record(conn, start, release=upstream.RELEASE, release_sha=upstream.RELEASE_SHA)
        except ValueError as exc:
            if "gap" not in str(exc):
                raise
            count = conn.execute("SELECT count(*) FROM mechanical").fetchone()[0]
            if old.guarded_session(upstream.BASE, upstream.RELEASE, T0, NOW(T0)) != 2 or count != 0:
                raise AssertionError("Unexpected V1.2 baseline ordinal or nonempty fixture")
            return {"status": "REPRODUCED", "code": "P0-108-01", "ordinal": 2, "recorded_days": count,
                    "refusal": str(exc)}
    raise AssertionError("V1.2 unexpectedly recorded a clean 2026-12-04 first day")


class CleanRestart(unittest.TestCase):
    def output(self, completed):
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def reject(self, completed, detail):
        self.assertNotEqual(completed.returncode, 0, completed.stdout)
        self.assertIn(detail, completed.stderr)
        self.assertNotIn("canonical capture reached", completed.stderr)

    def prepared(self, folder, t0=T0):
        file = folder / "initial-release.json"
        prepared = self.output(cli_process("prepare-release", folder, file, NOW(20261203),
                                          extra=("--run-epoch-start-date", str(t0))))
        pin = prepared["release_sha256"]
        self.assertEqual(prepared["status"], "CANDIDATE_RELEASE_NEEDS_EXTERNAL_PIN")
        release = json.loads(r.checked(file, pin))
        ledger = folder / "ledger.sqlite"
        ready = self.output(cli_process("initialize", folder, file, NOW(t0, "15:30:00"), pin=pin))
        self.assertEqual(ready["status"], "INDEPENDENT_V1_3_LEDGER_INITIALIZED")
        before = ledger.read_bytes()
        self.reject(cli_process("initialize", folder, file, NOW(t0, "15:30:00"), pin=pin), "File exists")
        self.assertEqual(ledger.read_bytes(), before)
        return ledger, file, release, pin

    def verify(self, folder, file, pin, now, extra=()):
        result = self.output(cli_process("verify", folder, file, now, pin=pin, extra=extra))
        self.assertEqual(result["status"], "VERIFIED_CHAIN")
        return result

    def test_T19_empty_clean_epoch_ordinal_zero(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ledger, file, release, pin = self.prepared(folder)
            self.assertEqual(release["run_epoch_mode"], r.CLEAN_EPOCH)
            self.assertEqual(release["run_epoch_start_date"], T0)
            self.assertEqual(release["excluded_pre_epoch_sessions"], [20261202, 20261203])
            self.assertEqual(release["sessions"], OFFICIAL_2026[2:])
            self.assertEqual((release["sessions"][0], release["sessions"][-1], len(release["sessions"])),
                             (20261204, 20261231, 20))
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                done = record(conn, release, pin, T0, codes=(CODE,), now=NOW(T0, "15:31:00"))
                self.assertEqual(done["status"], "PASS_RECORDING_ONLY")
                row = r.read_by_ref(conn, "DAILY", T0)[1]
                self.assertEqual((row["ordinal"], row["engineering_only"]), (0, True))
                self.assertIsNone(row["previous_effective_record_hash"])
                self.assertEqual(conn.execute("SELECT session FROM mechanical").fetchall(), [(T0,)])
                for arm in r.ARMS:
                    book = row["arms"][arm]["paper"]["state"]
                    self.assertEqual(book["orders"][0][:2], [0, CODE])
                    self.assertEqual(row["arms"][arm]["cards"][0]["D"], T0)
                    self.assertEqual(row["arms"][arm]["read_only_tracker"][0]["age"], 0)
            result = self.verify(folder, file, pin, NOW(T0))
            self.assertEqual(result["engineering_only_first_20_signal_sessions"], OFFICIAL_2026[2:])
            self.assertEqual(result["first_complete_trade_date"], T0)
            self.assertEqual(result["initial_release_sha256"], sha256(file.read_bytes()).hexdigest())

    def test_T20_pre_epoch_gap_freeze_and_calendar_refusals(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ledger, file, release, pin = self.prepared(folder)
            original = ledger.read_bytes()
            for day in (20261202, 20261203):
                self.reject(cli_process("record", folder, file, NOW(day), pin=pin,
                                        extra=("--session", str(day))), "no backfill" if day == 20261203
                            else "release signature clock")
            self.reject(cli_process("record", folder, file, NOW(20261205), pin=pin,
                                    extra=("--session", "20261205")), "no backfill")
            self.reject(cli_process("record", folder, file, NOW(20261207), pin=pin,
                                    extra=("--session", "20261207")), "No backfill or skipped")
            self.reject(cli_process("record", folder, file, NOW(T0, "15:29:59"), pin=pin,
                                    extra=("--session", str(T0))), "at or after 15:30")
            self.assertEqual(ledger.read_bytes(), original)
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                with self.assertRaisesRegex(ValueError, "no backfill"):
                    record(conn, release, pin, 20261202, now=NOW(T0))
                with self.assertRaisesRegex(ValueError, "gap|skipped"):
                    record(conn, release, pin, 20261207)
                self.assertEqual(conn.execute("SELECT count(*) FROM mechanical").fetchone()[0], 0)
            for start in (20261202, 20261205, 20270104):
                self.reject(cli_process("prepare-release", folder, folder / "invalid.json", NOW(20261203),
                                        extra=("--run-epoch-start-date", str(start))), "must be a signed 2026 session")
            with self.assertRaisesRegex(ValueError, "freeze"):
                r.guarded_session({**release, "signed_at": NOW(T0).isoformat()}, T0, NOW(T0))
            broken_variants = (
                {**release, "sessions": [release["sessions"][0], *release["sessions"][2:]]},
                {**release, "sessions": [*release["sessions"], 20270104]},
                {**release, "excluded_pre_epoch_sessions": [20261202]},
            )
            for variant in broken_variants:
                with self.assertRaisesRegex(ValueError, "exact signed 2026 calendar suffix"):
                    r.validate_release(variant, SIGNED_BASE, NOW(T0))
            self.reject(cli_process("adopt-v1-snapshot", folder, file, NOW(T0), pin=pin),
                        "cannot adopt a V1 snapshot")

    def recovered_hold(self, folder, ledger, file, release, pin):
        day = release["sessions"][1]
        late = release["sessions"][2]
        with closing(r.existing_ledger(ledger, writable=True)) as conn:
            record(conn, release, pin, T0, codes=(CODE,), now=NOW(T0, "15:31:00"))
            held = record(conn, release, pin, day, now=NOW(day, "15:31:00"))
            self.assertEqual(held["status"], "HOLD_NEEDS_EVIDENCE")
            original = conn.execute("SELECT * FROM mechanical WHERE session=?", (day,)).fetchone()
        evidence_path = folder / "late-evidence.json"
        evidence_sha = write_json(evidence_path, upstream.observation(day, [CODE]))
        request = {
            "target_session_date": day, "original_missing_receipt_id": held["sha256"],
            "evidence_source_sha256": evidence_sha, "evidence_public_available_ts": NOW(day, "15:41:00").isoformat(),
            "evidence_actual_arrival_ts": NOW(late, "11:00:00").isoformat(), "evidence_custody_id": "SYNTHETIC_T22",
        }
        request_path = folder / "request.json"
        request_sha = write_json(request_path, request)
        map_path = folder / "approved-custody.json"
        map_pin = write_json(map_path, {"version": r.CUSTODY_VERSION, "initial_release_sha256": pin,
                                        "requests": {str(day): request_sha}})
        recover = ("--request-json", str(request_path), "--request-sha256", request_sha,
                   "--execution-json", str(evidence_path), *custody_args(map_path, map_pin))
        result = self.output(cli_process("recover", folder, file, NOW(late, "12:00:00"), pin=pin, extra=recover))
        self.assertEqual(result["status"], r.MODE)
        with closing(r.existing_ledger(ledger)) as conn:
            self.assertEqual(original, conn.execute("SELECT * FROM mechanical WHERE session=?", (day,)).fetchone())
            stored = r.read_by_ref(conn, "RECOVERY", result["recovery_event_id"])[1]
            self.assertEqual(stored["ordinal"], 1)
        self.verify(folder, file, pin, NOW(late, "12:30:00"), custody_args(map_path, map_pin))
        return map_path, map_pin, {str(day): request_sha}

    def test_T21_epoch_rechain_and_unauthorized_custody(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ledger, file, release, pin = self.prepared(folder)
            for i, wrong in enumerate((
                {**release, "run_epoch_start_date": 20261207},
                {**release, "excluded_pre_epoch_sessions": [20261203, 20261202]},
                {**release, **r.epoch_identity(SIGNED_BASE, 20261207), "sessions": OFFICIAL_2026[3:]},
            )):
                probe = folder / f"wrong-{i}"
                probe.mkdir()
                copied = probe / "ledger.sqlite"
                copied.write_bytes(ledger.read_bytes())
                rewrite_initial(copied, wrong)
                self.reject(cli_process("verify", probe, file, NOW(20261207), pin=pin),
                            "exact signed 2026 calendar suffix" if i < 2 else "different signed release")
            alternate = folder / "internally-consistent-epoch-replacement"
            alternate.mkdir()
            other_db, other_file, other_release, other_pin = self.prepared(alternate, t0=20261207)
            with closing(r.existing_ledger(other_db, writable=True)) as conn:
                record(conn, other_release, other_pin, 20261207)
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                record(conn, release, pin, T0, codes=(CODE,), now=NOW(T0, "15:31:00"))
            resealed = folder / "populated-epoch-rechain"
            resealed.mkdir()
            copy = resealed / "ledger.sqlite"
            copy.write_bytes(ledger.read_bytes())
            with closing(r.existing_ledger(other_db)) as replacement, closing(r.connection(copy)) as conn, conn:
                for table in ("v13_meta", "mechanical", "journal"):
                    conn.execute(f"DROP TRIGGER {table}_no_update")
                root = replacement.execute("SELECT initial_sha,release_raw FROM v13_meta").fetchone()
                daily = replacement.execute("SELECT session,digest,payload FROM mechanical").fetchone()
                journal = replacement.execute("SELECT ref,hash FROM journal").fetchone()
                conn.execute("UPDATE v13_meta SET initial_sha=?, release_raw=?", root)
                conn.execute("UPDATE mechanical SET session=?, digest=?, payload=?", daily)
                conn.execute("UPDATE journal SET ref=?, hash=?", journal)
            self.assertEqual(self.verify(resealed, other_file, other_pin, NOW(20261207))["recorded_dates"],
                             [20261207])
            self.reject(cli_process("verify", resealed, file, NOW(20261207), pin=pin), "different signed release")

            map_file, map_pin, requests = self.recovered_hold(folder, ledger, file, release, pin)
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                record(conn, release, pin, 20261208, registry=requests, evidence=upstream.observation(20261208, [CODE]))
            self.verify(folder, file, pin, NOW(20261208), custody_args(map_file, map_pin))
            self.reject(cli_process("verify", folder, file, NOW(20261208), pin=pin), "RECOVERY_AUTHORITY")
            wrong_map = folder / "foreign-initial.json"
            wrong_map_pin = write_json(wrong_map, {"version": r.CUSTODY_VERSION, "requests": requests,
                                                     "initial_release_sha256": "a" * 64})
            self.reject(cli_process("verify", folder, file, NOW(20261208), pin=pin,
                                    extra=custody_args(wrong_map, wrong_map_pin)), "wrong-run custody")
            hashed_before = ledger.read_bytes()
            adapted.rehash_attack(ledger, lambda kind, row: row.update(engineering_only=False)
                                   if kind == "DAILY" and row["D"] == T0 else None)
            self.assertNotEqual(hashed_before, ledger.read_bytes())
            self.reject(cli_process("verify", folder, file, NOW(20261208), pin=pin,
                                    extra=custody_args(map_file, map_pin)), "Invalid daily chain")

    def extend(self, folder, file, release, pin, extra):
        base_day = date(2027, 1, 4)
        dates = [int((base_day + timedelta(days=d)).strftime("%Y%m%d"))
                 for d in range(35) if (base_day + timedelta(days=d)).weekday() < 5]
        docs = []
        refs = []
        for host in ("www.sse.com.cn", "www.szse.cn"):
            path = folder / f"synthetic-{host}.txt"
            path.write_text(f"SYNTHETIC_ONLY calendar exhibit for {host}\n")
            docs.append(("--official-calendar-doc", str(path)))
            refs.append({"url": f"https://{host}/disclosure/SYNTHETIC_ONLY_2027",
                         "sha256": sha256(path.read_bytes()).hexdigest(),
                         "public_available_at": NOW(20261231, "16:10:00").isoformat()})
        proof = folder / "synthetic-2027-proof.json"
        proof_pin = write_json(proof, {"dates": dates, "source_documents": refs,
                                       "source_explanation": "SYNTHETIC_ONLY, not an official announcement"})
        candidate = folder / "extended-release.json"
        args = ("--new-release", str(candidate), "--official-calendar-json", str(proof),
                "--official-calendar-sha256", proof_pin, *docs[0], *docs[1], *extra)
        prepared = self.output(cli_process("prepare-release", folder, file, NOW(20261231, "17:00:00"),
                                          pin=pin, extra=args))
        next_pin = prepared["release_sha256"]
        next_release = json.loads(r.checked(candidate, next_pin))
        self.assertEqual(next_release["sessions"], release["sessions"] + dates)
        for key in r.EPOCH_KEYS:
            self.assertEqual(next_release[key], release[key])
        self.assertEqual(next_release["prev_release_sha256"], pin)
        hand = ("--new-release", str(candidate), "--new-release-sha256", next_pin,
                "--handover-id", "SYNTHETIC_ACT109", *extra)
        planned = self.output(cli_process("prepare-handover", folder, file, NOW(20261231, "18:00:00"),
                                          pin=pin, extra=hand))
        req_path = folder / "handover-request.json"
        write_json(req_path, planned["body"])
        enacted = self.output(cli_process("handover", folder, file, NOW(20261231, "18:00:00"), pin=pin,
                                          extra=(*hand, "--request-json", str(req_path),
                                                 "--handover-body-sha256", planned["review_pin_sha256"])))
        return candidate, next_release, next_pin, planned["body"], enacted["handover_sha256"]

    def test_T22_recovery_and_cross_year_state_and_ordinals(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ledger, file, release, pin = self.prepared(folder)
            map_file, map_pin, requests = self.recovered_hold(folder, ledger, file, release, pin)
            extra = custody_args(map_file, map_pin)
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                for day in release["sessions"][2:]:
                    codes = (SECOND,) if day == 20261229 else ()
                    self.assertEqual(record(conn, release, pin, day, codes=codes, registry=requests,
                                            evidence=upstream.observation(day, [CODE, SECOND]))["status"],
                                     "PASS_RECORDING_ONLY")
                old = r.read_by_ref(conn, "DAILY", 20261231)[1]
            extended_file, extended, next_pin, hand, node = self.extend(folder, file, release, pin, extra)
            day = extended["sessions"][20]
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                self.assertEqual(record(conn, extended, next_pin, day, registry=requests,
                                        evidence=upstream.observation(day, [SECOND]))["status"], "PASS_RECORDING_ONLY")
                new = r.read_by_ref(conn, "DAILY", day)[1]
                self.assertEqual(new["prev_record_hash"], node)
                self.assertEqual((old["ordinal"], new["ordinal"], new["engineering_only"]), (19, 20, False))
                for arm in r.ARMS:
                    before = old["arms"][arm]["paper"]["state"]
                    after = new["arms"][arm]["paper"]["state"]
                    pos = hand["carryover_positions_json"][arm][SECOND]
                    self.assertEqual(hand["carryover_cash_json"][arm], before["cash"])
                    self.assertEqual(before["cash"], after["cash"])
                    self.assertEqual(before["holdings"][SECOND], after["holdings"][SECOND])
                    self.assertEqual(pos["position"], before["holdings"][SECOND])
                    self.assertEqual((pos["signal_session"], pos["opened_session"], pos["remaining_holding_sessions"]),
                                     (20261229, 20261230, 8))
                next_states = {arm: new["arms"][arm]["paper"]["state"] for arm in r.ARMS}
                next_positions = r.carryover(next_states, extended["sessions"][:21])["carryover_positions_json"]
                self.assertTrue(all(next_positions[arm][SECOND]["remaining_holding_sessions"] == 7 for arm in r.ARMS))
            verified = self.verify(folder, extended_file, next_pin, NOW(day), extra)
            self.assertEqual(verified["initial_release_sha256"], pin)
            self.assertEqual(verified["recorded_dates"], release["sessions"] + [day])
            self.assertIn(20261207, verified["engineering_only_first_20_signal_sessions"])
            self.assertTrue(verified["has_late_evidence_rebuild"])

        # T0 may be late enough that ordinals 0..19 span two signed releases.
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ledger, file, release, pin = self.prepared(folder, t0=20261231)
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                record(conn, release, pin, 20261231)
            extended_file, extended, next_pin, _, _ = self.extend(folder, file, release, pin, ())
            day = extended["sessions"][1]
            with closing(r.existing_ledger(ledger, writable=True)) as conn:
                record(conn, extended, next_pin, day)
                row = r.read_by_ref(conn, "DAILY", day)[1]
                self.assertEqual((row["ordinal"], row["engineering_only"]), (1, True))
            reopened = self.verify(folder, extended_file, next_pin, NOW(day))
            self.assertEqual(reopened["initial_release_sha256"], pin)
            self.assertEqual(reopened["engineering_only_first_20_signal_sessions"], extended["sessions"][:20])


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Pass an isolated report output and a preexisting synthetic nonallowlisted canary")
    path, canary = (Path(p) for p in sys.argv[1:])
    isolation = sandbox_probes(canary)
    baseline = baseline_repro()
    suites = ((orig.ForwardFixture, "V1_PINNED"), (p.NewTests, "V1_1_PINNED"),
              (adapted.R1Tests, "V1_3_REPLAY"), (CleanRestart, "V1_3_EPOCH"))
    loader = unittest.defaultTestLoader
    tests = unittest.TestSuite(loader.loadTestsFromTestCase(cls) for cls, _ in suites)
    outcome = unittest.TextTestRunner(verbosity=2, resultclass=p.Outcome).run(tests)
    expected = [name for cls, engine in suites for name in loader.getTestCaseNames(cls)]
    actual = [item["test"] for item in outcome.scores]
    exact = actual == expected and len(actual) == len(set(actual)) == 22
    identifiers = {name: (f"T{i:02}", engine) for i, (name, engine) in enumerate(
        ((name, engine) for cls, engine in suites for name in loader.getTestCaseNames(cls)), start=1)}
    rows = [dict(item, id=identifiers[item["test"]][0], tested_path=identifiers[item["test"]][1])
            for item in outcome.scores]
    passed = sum(row["status"] == "PASS" for row in rows)
    report = {"task": "ACT-109", "version": r.VERSION, "recorder_source_sha256": r.current_source_sha(),
              "test_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
              "status": "PASS" if exact and outcome.wasSuccessful() else "FAIL",
              "tests_passed": passed, "tests_total": outcome.testsRun, "tests": rows, "guards": GUARDS,
              "baseline_v12": baseline, "isolation": dict(isolation, synthetic_only=True, historical_market_bytes=0,
                                                          market_bytes_2024_plus=0, real_ledger_reads=0,
                                                          real_ledger_writes=0, canonical_capture_calls=0)}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return 0 if exact and outcome.wasSuccessful() and passed == 22 else 1


if __name__ == "__main__":
    raise SystemExit(main())
