from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v5_resonance_watchlist_pipeline as pipeline  # noqa: E402


def sample_prereg() -> dict:
    return {
        "priority_ordered_semantic_taxonomy": [
            {
                "priority": 1,
                "category": "REDUCTION_TERMINATED",
                "cn_label": "减持终止",
                "action": "EXEMPT_NON_MINE",
                "pattern": "(?:提前终止减持|终止减持计划)",
            },
            {
                "priority": 6,
                "category": "REDUCTION_NEW_PLAN",
                "cn_label": "减持计划",
                "action": "ACTIVE_MINE_VETO",
                "pattern": "(?:减持计划|拟减持)",
            },
            {
                "priority": 8,
                "category": "OTHER_EXPLICIT_HARD_MINES",
                "cn_label": "诉讼与仲裁",
                "action": "ACTIVE_MINE_VETO",
                "pattern": "(?:重大诉讼|仲裁)",
            },
        ]
    }


def write_json(path: Path, value: dict) -> str:
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


class AnnouncementRulesTests(unittest.TestCase):
    def load_sample(self, directory: Path):
        path = directory / "prereg.json"
        expected_sha = write_json(path, sample_prereg())
        return pipeline.load_announcement_rules(path, expected_sha)

    def test_frozen_prereg_loads_taxonomy_and_both_r08_yellows(self):
        rules, compiled = pipeline.load_announcement_rules()
        self.assertEqual(len(rules), 8)
        self.assertEqual([rule[0] for rule in compiled], [1, 2, 3, 4, 5, 5.1, 5.2, 6, 7, 8])

    def test_three_cached_stocks_reclassify_by_title_and_keep_pit(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, compiled = self.load_sample(Path(tmp))
            stocks = {
                "000889.SZ": [
                    {
                        "ann_iso_cst": "2026-12-17T08:24:00+08:00",
                        "title": "关于股东股份质押的公告",
                        "matched_rule": {"action": "ACTIVE_MINE_VETO", "category": "stale"},
                    },
                    {
                        "ann_iso_cst": "2026-12-17T08:20:00+08:00",
                        "title": "关于重大仲裁事项的公告",
                        "matched_rule": {"action": "SECONDARY_WATCH", "category": "stale"},
                    },
                    {
                        "ann_iso_cst": "2026-12-17T08:26:00+08:00",
                        "title": "重大诉讼公告（超出截止时间）",
                        "matched_rule": None,
                    },
                ],
                "000002.SZ": [
                    {
                        "ann_iso_cst": "2026-12-17T08:21:00+08:00",
                        "title": "终止减持计划公告",
                        "matched_rule": {"action": "ACTIVE_MINE_VETO", "category": "stale"},
                    }
                ],
                "000003.SZ": [
                    {
                        "ann_iso_cst": "2026-12-17T08:22:00+08:00",
                        "title": "股票交易异常波动公告",
                        "matched_rule": {"action": "ACTIVE_MINE_VETO", "category": "stale"},
                    }
                ],
            }
            cutoff = "2026-12-17T08:25:00+08:00"
            classified = {
                code: pipeline.reclassify_pit_announcements(rows, cutoff, compiled)
                for code, rows in stocks.items()
            }

            zhongjia = classified["000889.SZ"]
            self.assertEqual(len(zhongjia), 2)
            latest_title = zhongjia[0]["title"]
            self.assertEqual(latest_title, "关于股东股份质押的公告")
            self.assertEqual(zhongjia[0]["matched_rule"]["action"], "SECONDARY_WATCH")
            self.assertEqual(pipeline.r08.decide_traffic_light(zhongjia)["light"], "RED")
            trigger_title = pipeline.first_announcement_title_for_action(zhongjia, "ACTIVE_MINE_VETO")
            self.assertEqual(trigger_title, "关于重大仲裁事项的公告")
            tier_reason = f"官方公告红灯:{trigger_title}"
            self.assertIn(trigger_title, tier_reason)
            self.assertNotIn(latest_title, tier_reason)

            terminated = classified["000002.SZ"][0]["matched_rule"]
            self.assertEqual((terminated["priority"], terminated["action"]), (1.0, "EXEMPT_NON_MINE"))
            fluctuation = classified["000003.SZ"][0]["matched_rule"]
            self.assertEqual((fluctuation["priority"], fluctuation["action"]), (5.2, "SECONDARY_WATCH"))

    def test_normal_no_hit_is_green_and_future_rows_are_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, compiled = self.load_sample(Path(tmp))
            announcements = pipeline.reclassify_pit_announcements(
                [
                    {"ann_iso_cst": "2026-12-17T08:00:00+08:00", "title": "股东大会会议通知", "matched_rule": {"action": "ACTIVE_MINE_VETO"}},
                    {"ann_iso_cst": "2026-12-17T08:30:00+08:00", "title": "重大诉讼公告", "matched_rule": None},
                ],
                "2026-12-17T08:25:00+08:00",
                compiled,
            )
            self.assertEqual(len(announcements), 1)
            self.assertIsNone(announcements[0]["matched_rule"])
            self.assertEqual(pipeline.r08.decide_traffic_light(announcements)["light"], "GREEN")
            self.assertEqual(pipeline.first_announcement_title_for_action(announcements, "ACTIVE_MINE_VETO"), "")

    def test_missing_empty_bad_and_hash_mismatch_rules_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(pipeline.AnnouncementRulesError, "ANN_PREREG_MISSING"):
                pipeline.load_announcement_rules(root / "missing.json", "unused")

            cases = [
                ({}, "priority_ordered_semantic_taxonomy"),
                ({"priority_ordered_semantic_taxonomy": []}, "non-empty list"),
            ]
            malformed = sample_prereg()
            malformed["priority_ordered_semantic_taxonomy"][0]["pattern"] = "("
            cases.append((malformed, "pattern"))
            for index, (payload, error) in enumerate(cases):
                path = root / f"invalid_{index}.json"
                expected_sha = write_json(path, payload)
                with self.subTest(error=error), self.assertRaisesRegex(pipeline.AnnouncementRulesError, error):
                    pipeline.load_announcement_rules(path, expected_sha)

            valid_path = root / "valid.json"
            expected_sha = write_json(valid_path, sample_prereg())
            with self.assertRaisesRegex(pipeline.AnnouncementRulesError, "ANN_PREREG_SHA_MISMATCH"):
                pipeline.load_announcement_rules(valid_path, "0" * 64)

    def test_main_and_readiness_return_nonzero_for_invalid_taxonomy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_prereg = root / "bad_prereg.json"
            expected_sha = write_json(bad_prereg, {"priority_ordered_semantic_taxonomy": []})
            args = SimpleNamespace(
                trade_date="2026-12-17",
                cutoff="08:25:00",
                out_dir=str(root / "out"),
                cache_dir=str(root / "cache"),
                check_readiness=False,
                refresh_cninfo=False,
            )
            stderr = io.StringIO()
            with patch.object(pipeline, "ANN_PREREG_PATH", bad_prereg), patch.object(
                pipeline, "EXPECTED_ANN_SHA", expected_sha
            ), contextlib.redirect_stderr(stderr):
                self.assertEqual(asyncio.run(pipeline.main_async(args)), 2)
            self.assertIn("ANN_RULES_INVALID", stderr.getvalue())
            self.assertFalse(Path(args.out_dir).exists())
            self.assertFalse(Path(args.cache_dir).exists())

            ann_status, error = pipeline.announcement_rule_readiness_status(bad_prereg, expected_sha)
            self.assertFalse(ann_status)
            self.assertIn("ANN_RULES_INVALID", error or "")


if __name__ == "__main__":
    unittest.main()
