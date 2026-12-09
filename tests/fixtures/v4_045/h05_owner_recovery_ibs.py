from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
overlay = Path(sys.argv[1])
manifest = (overlay / "owner-overlay.json").read_bytes()
packet = json.loads(manifest)
os.environ.update(
    V4_CANDIDATE_COMMIT_SHA=packet["base_commit_sha"],
    V4_RELEASE_MANIFEST_SHA256=packet["base_release_sha256"],
)
sealed_supervisor = load("baseline_supervisor", overlay / "run_zsxq_owner_export_overlay.py")
base, _ = sealed_supervisor.supervisor(overlay, hashlib.sha256(manifest).hexdigest())
base["pinned_exporter"]()
exporter = load("v4_045_exporter", Path(sys.argv[2]))
supervisor = load("v4_045_supervisor", Path(sys.argv[3]))
from v4_core.runner import native_capture_scope
DAY = "2026-12-09"
PRIMARY, SECONDARY = "research/1530", "research/1600"


def clock(hour, minute):
    return datetime(2026, 12, 9, hour, minute, tzinfo=exporter.ZONE)


def role_states(receipt):
    return {row["role"]: row["status"] for row in receipt["role_results"]}


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="v4-045-zsxq-test-")
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        home = self.workspace / "home"
        home.mkdir(mode=0o700)
        marker = home / native_capture_scope.MARKER_NAME
        marker.write_text(json.dumps({
            "schema": native_capture_scope.MARKER_SCHEMA, "workspace": str(self.workspace),
            "home": str(home), "purpose": native_capture_scope.PURPOSE, "production_allowed": False,
        }), encoding="utf-8")
        marker.chmod(0o600)
        self.cfg = exporter.V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
        self.staged = home / "data" / "native_inputs" / DAY / "staged"
        self.owner_root = self.workspace / "unqueried-owner-root"
        source = [
            {"topic_id": "999999999999", "content": "已存所有者证据", "group": {"group_id": "15555851111822"},
             "create_time": "2026-12-09T14:55:00+08:00", "title": "已存证据"}
        ]
        groups = {"15555851111822": {"source_name": "fixture", "completed_pages": 1}}
        evidence = {"trade_date": DAY, "owner_slot": "1500", "run_id": "fixture-local",
                    "owner_topics_sha256": "0" * 64}
        self.seed = (source, groups, evidence, clock(15, 1), clock(15, 0))
        def isolated_policy(path, day, roles):
            if path != home:
                raise AssertionError("fixture escaped isolated home")
            return None

        for context in (
            patch.object(native_capture_scope, "_live_capture_workspace", isolated_policy),
            patch.object(native_capture_scope, "_trusted_workspace", lambda: self.workspace),
            patch.object(exporter, "_load", lambda *args: self.seed),
            patch.object(exporter, "_installed_binary_identity", lambda: {}),
            patch.object(exporter, "_stock_master_at", lambda *args: ({}, {})),
        ):
            context.start()
            self.addCleanup(context.stop)

    def run_export(self, now):
        return exporter.export_owner(self.owner_root, DAY, "1500", now, cfg=self.cfg)

    def test_recover_secondary_after_partial_primary_and_replay_is_noop(self):
        publish = exporter.publish_bytes

        def fail_secondary(path, data, **kwargs):
            if json.loads(data).get("role") == SECONDARY:
                raise OSError("injected interrupted secondary member")
            return publish(path, data, **kwargs)

        with patch.object(exporter, "publish_bytes", fail_secondary):
            first = self.run_export(clock(15, 5))
        self.assertEqual(role_states(first), {
            PRIMARY: "STAGED_EXISTING_OWNER_CAPTURE", SECONDARY: "CANNOT_CONFIRM",
        })
        self.assertEqual(supervisor.exit_receipt(first)[1], 1)
        before = {p.name: p.read_bytes() for p in self.staged.glob("*.json")}
        self.assertEqual(len(before), 2)
        second = self.run_export(clock(15, 6))
        self.assertEqual(role_states(second), {
            PRIMARY: "ALREADY_BOUND", SECONDARY: "STAGED_EXISTING_OWNER_CAPTURE",
        })
        self.assertEqual(supervisor.exit_receipt(second)[1], 0)
        after = {p.name: p.read_bytes() for p in self.staged.glob("*.json")}
        self.assertEqual(len(after), 4)
        self.assertTrue(all(after[path] == data for path, data in before.items()))
        with patch.object(exporter, "_load", side_effect=AssertionError("already bound must not reread owner")):
            replay = self.run_export(clock(15, 7))
        self.assertEqual(role_states(replay), {PRIMARY: "ALREADY_BOUND", SECONDARY: "ALREADY_BOUND"})
        reply, code = supervisor.exit_receipt(replay)
        self.assertEqual((reply["exit_disposition"], code), ("NOOP", 0))
        self.assertEqual(after, {p.name: p.read_bytes() for p in self.staged.glob("*.json")})

    def test_primary_expired_secondary_can_still_stage_without_lookahead(self):
        select_slot = base["select_slot"]
        self.assertIsNone(select_slot(DAY, clock(15, 29), [], exporter))
        slot = select_slot(DAY, clock(15, 31), [], exporter)
        self.assertEqual(slot, "1500")
        self.assertIsNone(select_slot(DAY, clock(15, 59), [], exporter))
        self.assertEqual(select_slot(DAY, clock(16, 5), [], exporter), "1600")
        result = exporter.export_owner(self.owner_root, DAY, slot, clock(15, 31), cfg=self.cfg)
        self.assertEqual(role_states(result), {
            PRIMARY: "SKIPPED_OUTSIDE_FRESH_WINDOW", SECONDARY: "STAGED_EXISTING_OWNER_CAPTURE",
        })
        self.assertEqual(supervisor.exit_receipt(result)[1], 1)
        self.assertEqual(len(list(self.staged.glob("*.json"))), 2)

    def test_hash_bound_index_with_corrupt_member_is_not_already_bound(self):
        initial = self.run_export(clock(15, 5))
        primary_member = self.staged / f"{initial['source_sha256']}.json"
        primary_member.write_text("{}")
        replay = self.run_export(clock(15, 6))
        self.assertEqual(role_states(replay), {PRIMARY: "CANNOT_CONFIRM", SECONDARY: "ALREADY_BOUND"})
        self.assertEqual(supervisor.exit_receipt(replay)[1], 1)
        self.assertEqual(len(list(self.staged.glob("*.json"))), 4)

    def test_invalid_stock_master_keeps_body_entity_gate_on_resumed_roles(self):
        invalid = exporter._StockMasterPinInvalid("ZSXQ_NATIVE_STOCK_MASTER_PIN_INVALID")
        with patch.object(exporter, "_stock_master_at", side_effect=invalid):
            result = self.run_export(clock(15, 5))
        for evidence in result["role_results"]:
            member = json.loads((self.staged / f"{evidence['source_sha256']}.json").read_bytes())
            self.assertIsNone(member["upstream_evidence"]["stock_master_binding"])
            self.assertEqual(member["stock_master"], {})
            self.assertTrue(all(row.get("require_verified_body_entity") is True for row in member["source_rows"]))
            self.assertIn(str(invalid), member["cannot_confirm"])

    def test_nothing_is_published_after_cutoff(self):
        result = self.run_export(clock(16, 1))
        self.assertEqual(role_states(result), {
            PRIMARY: "SKIPPED_OUTSIDE_FRESH_WINDOW", SECONDARY: "SKIPPED_OUTSIDE_FRESH_WINDOW",
        })
        self.assertEqual(supervisor.exit_receipt(result)[1], 1)
        self.assertEqual(list(self.staged.glob("*.json")), [])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
