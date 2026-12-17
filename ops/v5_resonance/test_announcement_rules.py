from __future__ import annotations

import asyncio
import contextlib
import copy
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


def frozen_prereg_payload() -> dict:
    return json.loads(pipeline.ANN_PREREG_PATH.read_bytes())


def write_json(path: Path, value: dict) -> str:
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def ann(ts: str, title: str, matched_rule=None) -> dict:
    return {"ann_iso_cst": ts, "title": title, "matched_rule": matched_rule}


class AnnouncementRulesTests(unittest.TestCase):
    def test_frozen_taxonomy_contract_and_r08_yellow_fallback_order(self):
        rules = frozen_prereg_payload()["priority_ordered_semantic_taxonomy"]
        self.assertEqual([r["priority"] for r in rules], list(range(1, 9)))
        self.assertEqual(
            [r["action"] for r in rules],
            ["EXEMPT_NON_MINE"] * 4 + ["SECONDARY_WATCH"] + ["ACTIVE_MINE_VETO"] * 3,
        )
        self.assertEqual(
            [r["category"] for r in rules[-3:]],
            ["REDUCTION_NEW_PLAN", "REGULATORY_INQUIRY_ISSUED", "OTHER_EXPLICIT_HARD_MINES"],
        )
        loaded_rules, compiled = pipeline.load_announcement_rules()
        self.assertEqual(len(loaded_rules), 8)
        self.assertEqual([rule[0] for rule in compiled], [1, 2, 3, 4, 5, 6, 7, 8, 5.1, 5.2])

    def test_four_exemptions_do_not_trigger_red_and_three_real_stocks_do(self):
        _, compiled = pipeline.load_announcement_rules()
        cutoff = "2026-12-18T08:25:00+08:00"
        exempt_titles = [
            "提前终止减持计划公告",
            "关于股东减持实施完毕的公告",
            "关于收到问询函后的回复公告",
            "可转债停止转股并停牌公告",
        ]
        for index, title in enumerate(exempt_titles, 1):
            with self.subTest(exemption=index):
                classified = pipeline.reclassify_pit_announcements(
                    [ann("2026-12-18T08:20:00+08:00", title, {"action": "ACTIVE_MINE_VETO"})], cutoff, compiled
                )
                self.assertEqual(classified[0]["matched_rule"]["priority"], float(index))
                self.assertEqual(classified[0]["matched_rule"]["action"], "EXEMPT_NON_MINE")
                self.assertEqual(pipeline.r08.decide_traffic_light(classified)["light"], "GREEN")

        stocks = {
            "000889.SZ": [
                ann("2026-12-18T08:24:00+08:00", "关于控股股东部分股份补充质押的公告", {"action": "ACTIVE_MINE_VETO"}),
                ann("2026-12-18T08:20:00+08:00", "重大仲裁的公告", {"action": "SECONDARY_WATCH"}),
                ann("2026-12-18T08:26:00+08:00", "重大诉讼公告（超过截止时间）", None),
            ],
            "603501.SH": [
                ann("2026-12-18T08:23:00+08:00", "关于收到上海证券交易所关于购买资产相关事项的监管问询函的公告", None),
            ],
            "301027.SZ": [
                ann("2026-12-18T08:22:00+08:00", "关于累计诉讼、仲裁情况的公告", None),
            ],
        }
        expected_categories = {
            "000889.SZ": "OTHER_EXPLICIT_HARD_MINES",
            "603501.SH": "REGULATORY_INQUIRY_ISSUED",
            "301027.SZ": "OTHER_EXPLICIT_HARD_MINES",
        }
        for code, records in stocks.items():
            with self.subTest(stock=code):
                classified = pipeline.reclassify_pit_announcements(records, cutoff, compiled)
                light = pipeline.r08.decide_traffic_light(classified)
                self.assertEqual(light["light"], "RED")
                self.assertEqual(light["category"], expected_categories[code])
                self.assertEqual(
                    pipeline.cninfo_red_tier_reason(classified, code),
                    f"官方公告红灯:{light['display_text'].split('：', 1)[1][:-1]}",
                )
                if code == "000889.SZ":
                    self.assertEqual(classified[0]["title"], "关于控股股东部分股份补充质押的公告")
                    self.assertEqual(classified[0]["matched_rule"]["action"], "SECONDARY_WATCH")
                    self.assertEqual(classified[1]["matched_rule"]["category"], "OTHER_EXPLICIT_HARD_MINES")

    def test_semantic_red_rules_precede_yellow_fallback_and_pledge_only_stays_yellow(self):
        _, compiled = pipeline.load_announcement_rules()
        cutoff = "2026-12-18T08:25:00+08:00"
        cases = [
            ("关于股份质押及收到监管问询函的公告", "REGULATORY_INQUIRY_ISSUED", "ACTIVE_MINE_VETO"),
            ("关于股份质押及重大诉讼的公告", "OTHER_EXPLICIT_HARD_MINES", "ACTIVE_MINE_VETO"),
            ("关于股份质押的公告", "PLEDGE_SUPPLEMENT_RISK", "SECONDARY_WATCH"),
        ]
        for title, category, action in cases:
            with self.subTest(title=title):
                classified = pipeline.reclassify_pit_announcements(
                    [ann("2026-12-18T08:20:00+08:00", title, None)], cutoff, compiled
                )
                self.assertEqual(classified[0]["matched_rule"]["category"], category)
                self.assertEqual(classified[0]["matched_rule"]["action"], action)

    def test_normal_no_hit_is_green_and_future_rows_are_excluded(self):
        _, compiled = pipeline.load_announcement_rules()
        announcements = pipeline.reclassify_pit_announcements(
            [
                ann("2026-12-18T08:00:00+08:00", "年度股东大会决议公告", {"action": "ACTIVE_MINE_VETO"}),
                ann("2026-12-18T08:30:00+08:00", "重大诉讼公告", None),
            ],
            "2026-12-18T08:25:00+08:00",
            compiled,
        )
        self.assertEqual(len(announcements), 1)
        self.assertIsNone(announcements[0]["matched_rule"])
        self.assertEqual(pipeline.r08.decide_traffic_light(announcements)["light"], "GREEN")

    def test_missing_and_malformed_frozen_taxonomy_fail_even_with_matching_sha(self):
        frozen = frozen_prereg_payload()
        key = "priority_ordered_semantic_taxonomy"
        variants = {}

        missing = copy.deepcopy(frozen)
        del missing[key]
        variants["missing_key"] = missing
        empty = copy.deepcopy(frozen)
        empty[key] = []
        variants["zero_rules"] = empty
        seven = copy.deepcopy(frozen)
        seven[key] = seven[key][:-1]
        variants["seven_rules_same_fixture_sha"] = seven
        nine = copy.deepcopy(frozen)
        ninth = copy.deepcopy(nine[key][-1])
        ninth["priority"] = 9
        nine[key].append(ninth)
        variants["nine_rules"] = nine
        gap = copy.deepcopy(frozen)
        for rule, priority in zip(gap[key][5:], (7, 8, 9)):
            rule["priority"] = priority
        variants["priority_gap"] = gap
        missing_action = copy.deepcopy(frozen)
        del missing_action[key][0]["action"]
        variants["missing_action"] = missing_action
        wrong_action_order = copy.deepcopy(frozen)
        wrong_action_order[key][0]["action"], wrong_action_order[key][4]["action"] = (
            wrong_action_order[key][4]["action"],
            wrong_action_order[key][0]["action"],
        )
        variants["wrong_action_order"] = wrong_action_order
        wrong_tail_category = copy.deepcopy(frozen)
        wrong_tail_category[key][-1]["category"] = "REGULATORY_INQUIRY_ISSUED"
        variants["wrong_tail_category"] = wrong_tail_category
        empty_pattern = copy.deepcopy(frozen)
        empty_pattern[key][0]["pattern"] = ""
        variants["empty_pattern"] = empty_pattern

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, payload in variants.items():
                path = root / f"{name}.json"
                expected_sha = write_json(path, payload)
                with self.subTest(variant=name), self.assertRaisesRegex(pipeline.AnnouncementRulesError, "ANN_RULES_INVALID"):
                    pipeline.load_announcement_rules(path, expected_sha)

            with self.assertRaisesRegex(pipeline.AnnouncementRulesError, "ANN_PREREG_SHA_MISMATCH"):
                pipeline.load_announcement_rules(pipeline.ANN_PREREG_PATH, "0" * 64)

    def test_main_and_readiness_fail_closed_and_record_self_check(self):
        frozen = frozen_prereg_payload()
        frozen["priority_ordered_semantic_taxonomy"] = frozen["priority_ordered_semantic_taxonomy"][:-1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_prereg = root / "bad_prereg.json"
            expected_sha = write_json(bad_prereg, frozen)
            args = SimpleNamespace(
                trade_date="2026-12-18",
                cutoff="08:25:00",
                out_dir=str(root / "run_out"),
                cache_dir=str(root / "run_cache"),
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

            code, report = self._run_readiness(root / "bad_ready", bad_prereg, expected_sha)
            self.assertEqual(code, 2)
            self.assertFalse(report["READY_FOR_TARGET_DATE"])
            self.assertEqual(report["ann_rules_self_check"], "FAIL")
            self.assertIn("ANN_RULES_INVALID", report["ann_prereg_error"])

            code, report = self._run_readiness(
                root / "good_ready", pipeline.ANN_PREREG_PATH, pipeline.EXPECTED_ANN_SHA
            )
            self.assertEqual(code, 0)
            self.assertTrue(report["READY_FOR_TARGET_DATE"])
            self.assertEqual(report["ann_rules_self_check"], "8/8")

    def _run_readiness(self, root: Path, prereg_path: Path, expected_ann_sha: str):
        assets = root / "assets"
        assets.mkdir(parents=True)
        n19 = assets / "n19.bin"
        fw_db = assets / "flywheel.db"
        n19.write_bytes(b"n19")
        fw_db.write_bytes(b"flywheel")
        qwen = assets / "qwen"
        v4 = assets / "v4"
        interface = assets / "interface"
        qwen.mkdir()
        v4.mkdir()
        interface.mkdir()
        stock_names = assets / "stock_names.json"
        digest = assets / "digest.csv"
        stock_names.write_text("{}\n", encoding="utf-8")
        digest.write_text("code\n", encoding="utf-8")
        tracks = []
        for index in range(6):
            track = assets / f"track_{index}.csv"
            track.write_text("code\n", encoding="utf-8")
            tracks.append((f"track_{index}", track))
        cache_dir = root / "cache"
        cache_dir.mkdir()
        (cache_dir / "n19_cache.jsonl").write_text("{}\n", encoding="utf-8")
        out_dir = root / "readiness"
        overrides = {
            "ANN_PREREG_PATH": prereg_path,
            "EXPECTED_ANN_SHA": expected_ann_sha,
            "N19_ADAPTER_PATH": n19,
            "EXPECTED_N19_SHA": pipeline.sha256_file(n19),
            "FROZEN_FW_DB": fw_db,
            "EXPECTED_FW_SHA": pipeline.sha256_file(fw_db),
            "QWEN4_DIR": qwen,
            "STOCK_NAMES_PATH": stock_names,
            "V4_APP_DIR": v4,
            "INTERFACE_DIR": interface,
            "W34_DIGEST_96_CSV": digest,
            "W34_EVIDENCE_TRACKS": tracks,
        }
        with patch.multiple(pipeline, **overrides), patch.object(pipeline, "resolve_pool_paths", return_value={}):
            code = pipeline.check_readiness(date(2026, 12, 18), "08:25:00", out_dir, cache_dir)
        report_path = out_dir / "readiness_20261218_0825.json"
        return code, json.loads(report_path.read_text(encoding="utf-8"))

    def test_normal_entry_prints_frozen_rule_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            n19 = root / "n19.bin"
            fw_db = root / "flywheel.db"
            n19.write_bytes(b"n19")
            fw_db.write_bytes(b"flywheel")
            args = SimpleNamespace(
                trade_date="2026-12-18",
                cutoff="08:25:00",
                out_dir=str(root / "out"),
                cache_dir=str(root / "cache"),
                check_readiness=False,
                refresh_cninfo=False,
                dry_run=True,
            )
            stdout = io.StringIO()
            with patch.multiple(
                pipeline,
                N19_ADAPTER_PATH=n19,
                EXPECTED_N19_SHA=pipeline.sha256_file(n19),
                FROZEN_FW_DB=fw_db,
                EXPECTED_FW_SHA=pipeline.sha256_file(fw_db),
            ), patch.object(pipeline, "load_active_watchlist", side_effect=RuntimeError("test stop")), contextlib.redirect_stdout(stdout):
                with self.assertRaisesRegex(RuntimeError, "test stop"):
                    asyncio.run(pipeline.main_async(args))
            self.assertIn("[ANN_RULES_SELF_CHECK] 8/8", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
