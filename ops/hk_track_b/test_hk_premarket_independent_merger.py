import csv
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from hk054_publish_hk_only import AUDIT_LOCKS, AUDIT_TESTS, publish_verified
from hk057_live_job import (
    GoogleDrive, calendar_gate, freeze_evidence, freeze_inputs, freeze_lockup, stage_upstreams, upstream_names,
)

from hk_premarket_independent_merger import (
    EvidenceError, HK_FOLDER, HK_TZ, IPO_SOURCE_HEADER, LOCKUP_COLUMNS, LOCKUP_SOURCE_FORMAT, MERGED_HEADER,
    RADAR_HEADER, REPLAY_DATE, RISK_VETO_LOCKUP, TIER1, TIER2, lockup_decision, merge, replay_tier1, source_seal,
)


DATE = "2026-12-10"
KEY = DATE.replace("-", "")
FREEZE = DATE + "T08:00:00+08:00"


class MergerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.out = self.root / "merged"
        self.official = self.root / "official.json"
        self.sfc = self.root / "sfc.json"
        self.radar = self.inputs / f"LINE_HK_PREMARKET_{KEY}.csv"
        self.catalysts = self.inputs / f"LINE_HK_CATALYST_PREMARKET_{KEY}.csv"
        self.sweep = self.inputs / f"HK_SWEEP_{KEY}.csv"
        self.write_csv(self.radar, RADAR_HEADER, [
            (f"{i:05}.HK", f"名称{i}", "HK_PFT_V4", "HK032_MONSTER_RADAR", f"{0.5 - i / 100:.6f}", FREEZE)
            for i in range(1, 9)
        ])
        items = {f"{i:05}": {"buy_status": "VERIFIED_BUY", "tradable": True, "sh_buy": True, "sz_buy": False}
                 for i in range(1, 11)}
        items["00004"].update(buy_status="SELL_ONLY", sh_buy=False)
        items["00006"].update(tradable=None)
        items["00008"].update(buy_status="NOT_IN_LIST", sh_buy=False)
        self.official.write_text(json.dumps({
            "as_of_date": DATE, "source_as_of_date": "2026-12-09",
            "source_ref": "official_fixture", "items": items,
        }))
        self.sfc.write_text(json.dumps({
            "as_of_date": DATE, "coverage_through": DATE, "source_ref": "sfc_fixture",
            "notices": [
                {"code": "00005", "announcement_date": "2025-12-11"},
                {"code": "00007", "announcement_date": "2025-12-10"},
            ],
        }))

    @staticmethod
    def write_csv(path, fields, rows):
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(fields)
            writer.writerows(rows)

    def run_merge(self, **kwargs):
        return merge(DATE, self.inputs, self.official, self.sfc, self.out, **kwargs)

    def test_tier1_dedup_veto_and_futu(self):
        self.write_csv(self.catalysts, ("ts_code", "stock_name", "tier", "catalyst_type", "catalyst_summary", "frozen_ts"), [
            ("00003.HK", "量价双源", "Tier1", "TIER1_BD_LICENSE_OUT", "许可", FREEZE),
            ("00009.HK", "临床结果", "Tier1", "TIER1_PHASE3_CLINICAL", "结果", FREEZE),
            ("00010.HK", "较低优先", "Tier2", "OTHER", "未入榜", FREEZE),
        ])
        self.write_csv(self.sweep, ("ts_code", "sweep_status", "risk_reason"), [
            ("00002.HK", "VETO", "债务违约"), ("00001.HK", "WARN_CORP_ACTION", "拆细"),
        ])
        receipt = self.run_merge()
        self.assertEqual(receipt["ranked_codes"], ["00003", "00009", "00001", "00007"])
        csv_path = self.out / f"HK_PREMARKET_MERGED_{KEY}.csv"
        with csv_path.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["priority_tier"] for r in rows], [TIER1, TIER1, TIER2, TIER2])
        self.assertEqual([r["merge_rank"] for r in rows], ["1", "2", "3", "4"])
        self.assertIn("双源共振", rows[0]["catalyst_summary"])
        self.assertEqual(rows[2]["sweep_status"], "WARN_CORP_ACTION")
        self.assertEqual((self.out / f"HK_PREMARKET_MERGED_{KEY}_FUTU.txt").read_text().splitlines(),
                         [r["ts_code"][:5] for r in rows])
        self.assertEqual(receipt["excluded_items"], {
            "00002": ["HK_SWEEP_VETO"], "00004": ["SELL_ONLY"],
            "00005": ["SFC_CONCENTRATION_365D"], "00006": ["TRADABILITY_UNCONFIRMED"],
            "00008": ["NOT_IN_LIST"],
        })

    def test_missing_upstream_and_deterministic_rerun(self):
        receipt = self.run_merge()
        self.assertEqual(receipt["upstream_status"], "MISSING_V5_HK_CATALYST_OR_SWEEP_DEGRADED")
        self.assertFalse(receipt["replay_tier1_fixture_used"])
        self.assertEqual(receipt["ashare_hub_uploads_count"], 0)
        self.assertEqual(receipt["ashare_cross_join_count"], 0)
        self.assertEqual(receipt["destination_folder_id"], HK_FOLDER)
        self.assertEqual(receipt["candidates"]["00001"]["sweep_status"], "MISSING_SWEEP")
        first = {path.name: path.read_bytes() for path in self.out.iterdir()}
        self.assertEqual(receipt, self.run_merge())
        self.assertEqual(first, {path.name: path.read_bytes() for path in self.out.iterdir()})

    def test_malformed_file_not_degraded(self):
        self.sweep.write_text("foo,status\n00001,VETO\n")
        with self.assertRaises(EvidenceError):
            self.run_merge()
        self.assertFalse(self.out.exists())

    def test_cross_market_code_rejected(self):
        self.write_csv(self.radar, RADAR_HEADER, [
            ("000001.SZ", "A股", "HK_PFT_V4", "HK032_MONSTER_RADAR", "0.300000", FREEZE),
        ])
        with self.assertRaisesRegex(EvidenceError, "HK security code"):
            self.run_merge()

    def test_stale_sfc_proof_is_rejected(self):
        evidence = json.loads(self.sfc.read_text())
        evidence["coverage_through"] = "2026-12-09"
        self.sfc.write_text(json.dumps(evidence))
        with self.assertRaisesRegex(EvidenceError, "SFC coverage"):
            self.run_merge()

    def test_unverified_replay_fallback_is_rejected(self):
        cutoff = datetime.combine(REPLAY_DATE, time(8, 39), HK_TZ)
        with self.assertRaisesRegex(EvidenceError, "signed"):
            replay_tier1(b"not the signed replay", REPLAY_DATE, cutoff)

    def test_post_cutoff_radar_is_rejected(self):
        self.write_csv(self.radar, RADAR_HEADER, [
            ("00001.HK", "H", "HK_PFT_V4", "HK032_MONSTER_RADAR", "0.300000", DATE + "T08:40:00+08:00"),
        ])
        with self.assertRaisesRegex(EvidenceError, "post-cutoff"):
            self.run_merge()


    def write_lockup_config(self, preferred_rows, fallback_rows=(), identity_names=None):
        config = {"format": LOCKUP_SOURCE_FORMAT}
        for role, rows in (("hk058", preferred_rows), ("local_authoritative", fallback_rows)):
            path = self.root / f"{role}.csv"
            self.write_csv(path, IPO_SOURCE_HEADER, rows)
            config[role] = {"path": path.name, "sha256": source_seal(path.read_bytes())["sha256"]}
        if identity_names is not None:
            config["identity_names"] = identity_names
        config_path = self.root / "ipo_config.json"
        config_path.write_text(json.dumps(config))
        return config_path

    @staticmethod
    def listed(code, age, grade="OFFICIAL_VERIFIED", known=DATE):
        ipo = (REPLAY_DATE - timedelta(days=age)).isoformat()
        return code, ipo, known, "fixture_listing_admission", grade

    def rows_by_code(self):
        with (self.out / f"HK_PREMARKET_MERGED_{KEY}.csv").open(encoding="utf-8") as f:
            reader = csv.DictReader(f)
            self.assertEqual(tuple(reader.fieldnames), MERGED_HEADER + LOCKUP_COLUMNS)
            return {row["ts_code"]: row for row in reader}

    def test_tier1_catalyst_in_lockup_kept_pinned(self):
        self.write_csv(self.catalysts,
                       ("ts_code", "stock_name", "tier", "catalyst_type", "catalyst_summary", "frozen_ts"), [
            ("00003.HK", "某公司-B", "Tier1", "TIER1_BD_LICENSE_OUT", "许可", FREEZE),
            ("00009.HK", "临床结果", "Tier1", "TIER1_PHASE3_CLINICAL", "结果", FREEZE),
        ])
        config = self.write_lockup_config([
            self.listed("00003", 335), self.listed("00009", 400),
        ], [self.listed("00003", 333, "AUTHORITATIVE_LOCAL")])
        receipt = self.run_merge(lockup_config=config)
        row = self.rows_by_code()["00003.HK"]
        self.assertEqual((row["priority_tier"], row["merge_rank"], row["days_since_ipo"]), (TIER1, "1", "335"))
        self.assertEqual((row["lockup_cliff_flag"], row["lockup_veto_action"]), ("12M_WINDOW", "TAG_ONLY_TIER1_KEEP"))
        self.assertIn("[LOCKUP_CLIFF_WARNING: 12M_WINDOW]", row["risk_boundary"])
        self.assertEqual(receipt["futu_codes"][:2], ["00003", "00009"])
        self.assertEqual(receipt["candidates"]["00003"]["lockup_metadata"]["source_role"], "hk058")
        self.assertEqual(receipt["lockup_policy"]["lockup_source_provenance"]["dual_source_date_conflicts"][0]["code"],
                         "00003")

    def test_non_tier1_in_lockup_demoted_out_of_futu(self):
        config = self.write_lockup_config([], [
            self.listed("00001", 210, "AUTHORITATIVE_LOCAL"),
            self.listed("00002", 211, "AUTHORITATIVE_LOCAL"),
        ])
        receipt = self.run_merge(lockup_config=config)
        rows = self.rows_by_code()
        row = rows["00001.HK"]
        self.assertEqual((row["priority_tier"], row["lockup_cliff_flag"], row["lockup_veto_action"]),
                         (RISK_VETO_LOCKUP, "6M_WINDOW", "VETO_DEMOTE_RISK_WATCH"))
        self.assertEqual(row["merge_rank"], str(len(rows)))
        self.assertEqual(rows["00002.HK"]["lockup_veto_action"], "PASS")
        self.assertEqual(receipt["lockup_demoted_codes"], ["00001"])
        codes = (self.out / f"HK_PREMARKET_MERGED_{KEY}_FUTU.txt").read_text().splitlines()
        self.assertEqual(receipt["futu_codes"], codes)
        self.assertNotIn("00001", codes)

    def test_unknown_list_date_tagged_not_silently_dropped(self):
        config = self.write_lockup_config([], [
            self.listed("00001", 150, "AUTHORITATIVE_LOCAL", known="2026-12-11"),
            self.listed("00002", 365, "AUTHORITATIVE_LOCAL"),
            self.listed("00003", 365, "AUTHORITATIVE_LOCAL"),
        ], {"00002": ["已退市另一家"], "00003": ["名称3-B"]})
        receipt = self.run_merge(lockup_config=config)
        rows = self.rows_by_code()
        for code in ("00001", "00002", "00007"):
            row = rows[f"{code}.HK"]
            self.assertEqual((row["ipo_list_date"], row["days_since_ipo"]), ("", ""))
            self.assertEqual((row["lockup_cliff_flag"], row["lockup_veto_action"]), ("UNKNOWN", "PASS_WITH_UNKNOWN_TAG"))
            self.assertIn(code, receipt["futu_codes"])
        self.assertEqual(receipt["lockup_issuer_mismatch_codes"], ["00002"])
        self.assertEqual(receipt["lockup_demoted_codes"], ["00003"])
        self.assertEqual(receipt["lockup_data_gap_count"], 3)

    def test_ashare_isolation_zero_uploads(self):
        config = self.write_lockup_config([])
        receipt = self.run_merge(lockup_config=config)
        self.assertEqual(receipt["destination_folder_id"], HK_FOLDER)
        self.assertEqual(receipt["ashare_hub_uploads_count"], 0)
        self.assertEqual(receipt["ashare_cross_join_count"], 0)
        self.assertEqual(receipt["lockup_metadata_external_http"], 0)

    def test_unconfined_ipo_source_is_rejected_before_file_read(self):
        config = self.write_lockup_config([])
        payload = json.loads(config.read_bytes())
        for value in ("../outside.csv", "/outside.csv", "nested/source.csv"):
            with self.subTest(path=value):
                payload["hk058"]["path"] = value
                config.write_text(json.dumps(payload))
                with self.assertRaisesRegex(EvidenceError, "colocated CSV basename"):
                    self.run_merge(lockup_config=config)
        link = self.root / "linked_metadata.csv"
        link.symlink_to(self.root / "hk058.csv")
        payload["hk058"]["path"] = link.name
        config.write_text(json.dumps(payload))
        with self.assertRaisesRegex(EvidenceError, "regular local CSV"):
            self.run_merge(lockup_config=config)
        self.assertFalse(self.out.exists())

    def test_closed_day_windows_are_exact(self):
        expected = {149: "CLEAR", 150: "6M_WINDOW", 210: "6M_WINDOW", 211: "CLEAR",
                    334: "CLEAR", 335: "12M_WINDOW", 395: "12M_WINDOW", 396: "CLEAR"}
        for age, flag in expected.items():
            with self.subTest(age=age):
                raw = dict(zip(IPO_SOURCE_HEADER, self.listed("00001", age), strict=True))
                decision = lockup_decision(REPLAY_DATE, raw, False)
                self.assertEqual(decision["lockup_cliff_flag"], flag)
                self.assertEqual(decision["days_since_ipo"], age)

    def test_live_lockup_projection_is_bound_to_official_commit_and_reusable(self):
        config = self.write_lockup_config([self.listed("00001", 150), self.listed("09999", 210)])
        cutoff = datetime.combine(REPLAY_DATE, time(8, 39), HK_TZ)
        stage = self.root / "live"
        stage.mkdir()
        evidence = stage / "evidence"
        evidence.mkdir()
        (evidence / "official.json").write_bytes(self.official.read_bytes())
        first = freeze_lockup(stage, config, evidence, "a" * 64, "b" * 64, REPLAY_DATE, cutoff, False)
        self.assertEqual(set(first[0][0]), {"00001"})
        self.assertEqual(freeze_lockup(stage, Path("unused"), evidence, "a" * 64, "b" * 64,
                                       REPLAY_DATE, cutoff, True), first)
        with self.assertRaisesRegex(EvidenceError, "does not match"):
            freeze_lockup(stage, config, evidence, "a" * 64, "c" * 64, REPLAY_DATE, cutoff, True)


class ScheduledJobTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.calendar = {
            "source_ref": "HKEX_fixture", "covered_from": DATE, "covered_through": "2026-12-13",
            "session_dates": [DATE, "2026-12-11"],
        }

    def test_calendar_weekend_prior_session_and_coverage(self):
        self.assertEqual(calendar_gate(self.calendar, date(2026, 12, 11)),
                         ("HK_TRADING_DAY", date(2026, 12, 10)))
        self.assertEqual(calendar_gate(self.calendar, date(2026, 12, 12)),
                         ("NOOP_NON_HK_TRADING_DAY", None))
        with self.assertRaisesRegex(EvidenceError, "calendar horizon"):
            calendar_gate(self.calendar, date(2026, 12, 14))

    def test_missing_radar_fail_closed(self):
        source = Mock()
        source.matching.return_value = []
        cutoff = datetime(2026, 12, 11, 8, 39, tzinfo=HK_TZ)
        with self.assertRaisesRegex(EvidenceError, "mandatory same-day HK032"):
            stage_upstreams(source, self.root, None, cutoff.date(), cutoff)
        self.assertEqual(source.matching.call_count, 3)
        source.download.assert_not_called()

    def test_drive_read_and_upload_use_one_hk_parent(self):
        drive = GoogleDrive(Path(__file__).resolve())
        drive.command = Mock(side_effect=[
            b'{"files":[]}',
            json.dumps({"id": "HK_TEST_FILE123", "name": "HK_PREMARKET_MERGED_20261211.csv",
                        "parents": [HK_FOLDER]}).encode(),
        ])
        filename = "HK_PREMARKET_MERGED_20261211.csv"
        path = self.root / filename
        path.write_bytes(b"sample")
        delivered = drive.publish([path])
        self.assertEqual(delivered[filename]["id"], "HK_TEST_FILE123")
        list_op, create_op = drive.command.call_args_list
        operation, params = list_op.args
        self.assertEqual(operation, "list")
        self.assertEqual(params["q"], f"'{HK_FOLDER}' in parents and trashed=false and name='{filename}'")
        self.assertEqual(create_op.args[0], "create")
        self.assertEqual(json.loads(create_op.args[3]), {"name": filename, "parents": [HK_FOLDER]})

    def test_destination_collision_never_creates_second_object(self):
        drive = GoogleDrive(Path(__file__).resolve())
        drive.command = Mock(return_value=json.dumps({"files": [{
            "id": "HK_TEST_FILE123", "name": "HK_PREMARKET_MERGED_20261211.csv",
            "parents": [HK_FOLDER], "size": "4", "sha256Checksum": "0" * 64,
        }]}).encode())
        path = self.root / "HK_PREMARKET_MERGED_20261211.csv"
        path.write_bytes(b"news")
        with self.assertRaisesRegex(EvidenceError, "different or unverifiable"):
            drive.publish([path])
        self.assertEqual(drive.command.call_count, 1)


    def test_frozen_upstreams_reused_without_source_calls_and_tamper_rejected(self):
        target = date(2026, 12, 11)
        cutoff = datetime.combine(target, time(8, 39), HK_TZ)
        names = upstream_names(target)

        def stage(_drive, attempt, _local, _target, _cutoff):
            blob = b"signed radar"
            (attempt / names[0]).write_bytes(blob)
            return {names[0]: {"source": "LOCAL_HK_OUTBOX", **source_seal(blob)},
                    names[1]: {"source": "MISSING_AT_0839"}, names[2]: {"source": "MISSING_AT_0839"}}

        with patch("hk057_live_job.stage_upstreams", side_effect=stage) as mocked:
            first = freeze_inputs(self.root, None, None, target, cutoff, recovery_only=False)
            self.assertEqual(first, freeze_inputs(self.root, None, None, target, cutoff, recovery_only=True))
            mocked.assert_called_once()
        first[0].joinpath(names[0]).write_bytes(b"tampered")
        with self.assertRaisesRegex(EvidenceError, "SHA-256 mismatch"):
            freeze_inputs(self.root, None, None, target, cutoff, recovery_only=True)

    def test_partial_evidence_attempt_retained_and_complete_pair_reused(self):
        target, prior = date(2026, 12, 11), date(2026, 12, 10)
        cutoff = datetime.combine(target, time(8, 39), HK_TZ)
        inputs = self.root / "inputs"
        inputs.mkdir()

        def acquire(_inputs, attempt, _target, _prior, _cutoff):
            (attempt / "official.json").write_text(json.dumps({
                "as_of_date": target.isoformat(), "source_as_of_date": prior.isoformat(),
                "source_ref": "fixture", "items": {},
            }))
            if len(list(self.root.glob(".evidence-attempt-*"))) == 1:
                raise EvidenceError("fixture partial write")
            (attempt / "sfc.json").write_text(json.dumps({
                "as_of_date": target.isoformat(), "coverage_through": target.isoformat(),
                "source_ref": "fixture", "notices": [],
            }))

        with patch("hk057_live_job.acquire_official", side_effect=acquire) as mocked:
            with self.assertRaisesRegex(EvidenceError, "partial write"):
                freeze_evidence(self.root, inputs, "a" * 64, target, prior, cutoff, recovery_only=False)
            self.assertFalse(self.root.joinpath("evidence").exists())
            retained, = self.root.glob(".evidence-attempt-*")
            self.assertTrue((retained / "official.json").is_file())
            first = freeze_evidence(self.root, inputs, "a" * 64, target, prior, cutoff, recovery_only=False)
            second = freeze_evidence(self.root, inputs, "a" * 64, target, prior, cutoff, recovery_only=True)
            self.assertEqual(first, second)
            self.assertEqual(mocked.call_count, 2)
            with self.assertRaisesRegex(EvidenceError, "does not match"):
                freeze_evidence(self.root, inputs, "b" * 64, target, prior, cutoff, recovery_only=True)

    def test_partial_drive_create_retry_reuses_uploaded_artifact(self):
        names = ["HK_PREMARKET_MERGED_20261211.csv", "HK_PREMARKET_MERGED_20261211_FUTU.txt"]
        paths = [self.root / name for name in names]
        for path in paths:
            path.write_bytes(b"bytes")
        drive = GoogleDrive(Path(__file__).resolve())
        inserted = {}
        calls = []

        def command(operation, params, *args, **kwargs):
            if operation == "list":
                found = [item for name, item in inserted.items() if name in params["q"]]
                found = [item for item in found if f"name='{item['name']}'" in params["q"]]
                return json.dumps({"files": found}).encode()
            remote = json.loads(args[1])
            name = remote["name"]
            calls.append(name)
            if name == names[1] and calls.count(name) == 1:
                raise EvidenceError("fixture upload interruption")
            remote.update(id=f"HK_TEST_DRIVE_{len(calls)}",
                          size="5", sha256Checksum=source_seal(b"bytes")["sha256"])
            inserted[name] = remote
            return json.dumps(remote).encode()

        drive.command = Mock(side_effect=command)
        with self.assertRaisesRegex(EvidenceError, "upload interruption"):
            drive.publish(paths)
        delivered = drive.publish(paths)
        self.assertEqual(delivered[names[0]]["disposition"], "REUSED_IDENTICAL")
        self.assertEqual(delivered[names[1]]["disposition"], "CREATED")
        self.assertEqual(calls, [names[0], names[1], names[1]])

    def test_hk054_publisher_validates_both_sources_and_reuses_local_ack(self):
        root = self.root
        evidence = root / "evidence"
        evidence.mkdir()
        csv_name, futu_name = f"LINE_HK_PREMARKET_{KEY}.csv", f"LINE_HK_PREMARKET_{KEY}_FUTU.txt"
        MergerTests.write_csv(root / csv_name, RADAR_HEADER, [
            ("00002.HK", "HK", "HK_PFT_V4", "HK032_MONSTER_RADAR", "0.300000", FREEZE),
        ])
        (root / futu_name).write_bytes(b"00002\n")
        audit = {
            "task_id": "HK-054 v2", "target_trade_date": DATE, "latest_data_date": "2026-12-09",
            "frozen_ts": FREEZE, "tests": dict.fromkeys(AUDIT_TESTS, "PASS"), "status_locks": AUDIT_LOCKS,
            "local_files": {name: source_seal((root / name).read_bytes()) for name in (csv_name, futu_name)},
        }
        (evidence / "scoring_acceptance.json").write_text(json.dumps(audit))
        drive = Mock()
        drive.publish.side_effect = lambda paths: {
            path.name: {**source_seal(path.read_bytes()), "id": f"HK_FILE_NUMBER_{i}",
                        "url": f"https://drive.google.com/open?id=HK_FILE_NUMBER_{i}"}
            for i, path in enumerate(paths)
        }
        state, acks = publish_verified(root, REPLAY_DATE, drive)
        self.assertEqual(state, "COMPLETE")
        self.assertEqual([row["folder_id"] for row in acks], [HK_FOLDER, HK_FOLDER])
        self.assertEqual(publish_verified(root, REPLAY_DATE, drive), ("REUSED_LOCAL_SUCCESS_RECEIPT", acks))
        (root / futu_name).write_bytes(b"00003\n")
        with self.assertRaisesRegex(EvidenceError, "SHA-256 mismatch"):
            publish_verified(root, REPLAY_DATE, drive)
        drive.publish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
