from datetime import date
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from top200_compute import Accuracy, FEATURES, Portrait, stat
from top200_labels import DayBoard
from top200_oos import census, stage1_verified
from top200_stage0 import ROOT, within_day_group


class DiagnosticOracleTest(unittest.TestCase):
    def test_daily_lift_weighting_invalid_and_absent_signal_source(self):
        data = Accuracy()
        known = np.array([True, True, True, False])
        winner = np.array([True, False, False, False])
        net = np.array([.05, -.02, .01, np.nan])
        day = DayBoard("MATURE", known, winner, net, 1)
        data.add(np.array([0, 1, 3]), day, np.array([True, True, True, True]))
        data.add(np.array([0]), day, np.array([False, True, False, True]))
        data.add(None, day, np.ones(4, dtype=bool))
        data.add(np.array([], dtype=np.int64), day, np.ones(4, dtype=bool))
        summary = data.row()
        self.assertEqual(summary["signal_source_unavailable_dates"], 1)
        self.assertEqual(summary["signals_label_unknown"], 1)
        self.assertEqual(summary["hits"], 2)
        self.assertEqual(summary["effective_top200_seats"], 3)
        self.assertEqual(summary["hit_net_n"], 2)
        self.assertEqual(summary["miss_net_p5"], -.02)
        self.assertAlmostEqual(summary["lift"], 3)

    def test_same_day_control_sd_paired_effect_and_finite_quartiles(self):
        samples = Portrait()
        first = np.array([[3., 0., 1., 2.], [5., 3., np.nan, 7.]])
        value = {k: first for k in FEATURES}
        winner = np.array([True, False, False, False])
        control = np.array([False, True, True, True])
        samples.add(value, 0, winner, control)
        samples.add(value, 1, winner, control)
        row = next(samples.rows())
        self.assertEqual((row["winner_n"], row["control_n"], row["effect_n"]), (2, 5, 2))
        self.assertEqual(row["winner_p25"], 3.5)
        self.assertEqual(row["control_median"], 2)
        self.assertAlmostEqual(row["effect_size_same_day_control_sd"], 1)
        self.assertIsNone(stat(np.array([np.nan]))["median"])

    def test_pure_projection_rejects_a_mixed_boundary_row_group(self):
        stats = SimpleNamespace(has_min_max=True, null_count=0,
                                min=date(2021, 12, 30), max=date(2022, 1, 4))
        group = SimpleNamespace(column=lambda _: SimpleNamespace(statistics=stats))
        file = SimpleNamespace(metadata=SimpleNamespace(row_group=lambda _: group),
                               schema_arrow=SimpleNamespace(names=["trade_date"]))
        with self.assertRaisesRegex(ValueError, "REACHES_BEYOND_CUSTODY"):
            within_day_group(file, 0, "trade_date", date(2008, 1, 2), date(2021, 12, 31))

    def test_oos_entry_rejects_wrong_lock_hash_before_payload(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            temp = Path(folder)
            (temp / "TOP200_STAGE1_LOCK.json").write_text("{}")
            with patch("top200_oos.ROOT", temp):
                with self.assertRaisesRegex(ValueError, "BOUND_INPUT_CHANGED"):
                    stage1_verified("0" * 64)
            self.assertFalse((temp / "stage2").exists())

    def test_census_pools_counts_and_does_not_average_quantiles(self):
        item = dict(regime="R4", board="BUYABLE_CLOSE_H3", strategy="B3_OPT", hits=1,
                    signals_label_observed=4, effective_top200_seats=200,
                    lift_paired_hits=1, weighted_expected_random_hits=.25,
                    lift_denominator_paired_signals=4, hit_net_n=1, hit_net_mean=.04)
        other = dict(item, hits=2, hit_net_n=2, hit_net_mean=.01)
        row, = census([dict(item, split="IS", hit_net_p5=.04), dict(other, split="OOS", hit_net_p5=.01)])
        self.assertEqual(row["hits"], 3)
        self.assertEqual(row["effective_top200_seats"], 400)
        self.assertEqual(row["precision"], .375)
        self.assertAlmostEqual(row["hit_net_mean"], .02)
        self.assertNotIn("hit_net_p5", row)


if __name__ == "__main__":
    unittest.main()
