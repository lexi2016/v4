import unittest

import numpy as np

from w4_core import (average_percentile, deciles, group_masks, net_open_returns,
                     decile_scorecard, paired_pvalue, paired_selection_rows, residual_momentum,
                     scorecard, top_codes)


class W4CoreTests(unittest.TestCase):
    def test_decile_rank_and_code_tie_are_stable(self):
        values = np.array([[1., 1., 2., 3., 4., 5., 6., 7., 8., 9.]])
        eligible = np.ones_like(values, dtype=bool)
        rank = average_percentile(values, eligible)
        self.assertEqual(rank[0, 0], rank[0, 1])
        buckets = deciles(values, eligible)
        self.assertEqual(buckets.tolist(), [[1, 1, 2, 3, 4, 5, 6, 7, 8, 9]])
        exact_boundary = deciles(np.arange(1., 11.).reshape(1, -1),
                                np.ones((1, 10), dtype=bool))
        self.assertEqual(int(exact_boundary[0, 0]), 0)
        picks = top_codes(eligible[0], values[0], np.array(list("jihgfedcba")), 3)
        self.assertEqual(picks.tolist(), [9, 8, 7])

    def test_residual_momentum_is_causal_and_window_cutoff_changes_endpoint(self):
        market = np.tile(np.array([-.017, .003, .013, .023, -.007]), 20)
        stock = (0.004 + .8 * market)[:, None]
        stock[35, 0] += .05
        a = residual_momentum(stock, market, window=20, min_pairs=15)
        b = residual_momentum(stock, market, window=20, min_pairs=15, exclude_latest=5)
        self.assertTrue(np.isnan(a[13, 0]))
        self.assertTrue(np.isfinite(a[19, 0]))
        self.assertAlmostEqual(a[19, 0], .004 / (np.std(np.full(20, .0), ddof=1) + 1e-8), places=3)
        self.assertTrue(np.isfinite(b[19, 0]))
        changed = stock.copy()
        changed[19, 0] += .3
        later_a = residual_momentum(changed, market, window=20, min_pairs=15)
        later_b = residual_momentum(changed, market, window=20, min_pairs=15, exclude_latest=5)
        self.assertNotEqual(a[19, 0], later_a[19, 0])
        self.assertEqual(b[19, 0], later_b[19, 0])

    def test_group_masks_keep_unknown_trend_out_and_form_six_matrix_cells(self):
        shape = (2, 20)
        pool = np.ones(shape, bool)
        trend = np.tile(np.r_[np.ones(10), np.zeros(9), np.nan], (2, 1))
        features = {"WHITE_GT_YELLOW": trend,
                    "POS250": np.tile(np.linspace(0, 1, 20), (2, 1)),
                    "ASYM_ILLIQ": np.tile(np.arange(20), (2, 1)).astype(float)}
        scores = np.zeros(shape, dtype=float)
        scores[:, 6:10] = 1.0
        features["ASYM_ILLIQ"][:, 9] = np.nan
        groups, cells = group_masks(features, pool, scores, residual_top_cut=.8)
        self.assertFalse(groups["G1_TREND_BASE"][:, -1].any())
        self.assertFalse(groups["G3_UNDERWATER_RESID_LIQ"][:, -1].any())
        self.assertEqual(len(cells), 6)
        self.assertEqual(int(groups["G2_TREND_RESID_LIQ"][0].sum()), 3)
        self.assertTrue(np.all(groups["G4_STAGE_MATRIX"] ==
                               np.logical_or.reduce(list(cells.values()))))

    def test_net_return_pairing_and_pvalue_edges(self):
        opening = np.array([[10., 10.]])
        closes = np.array([[11., 9.]])
        returns = net_open_returns(opening, closes, np.array([[True, False]]), .006)
        self.assertAlmostEqual(returns[0, 0], 11*.997/(10*1.003)-1)
        self.assertTrue(np.isnan(returns[0, 1]))
        self.assertIsNone(paired_pvalue(np.array([1.])))
        self.assertEqual(paired_pvalue(np.array([0., 0.])), 1.)

    def test_scorecard_and_overlap_use_same_date_topk(self):
        codes = np.array(["A", "B", "C"])
        group = {"G1": np.ones((2, 3), bool)}
        score = np.tile([3., 2., 1.], (2, 1))
        regimes = np.array(["R1", "R2"])
        hits = np.array([[1., 0., 0.], [0., 1., 0.]])
        net = {(1, .006): np.array([[.1, -.1, 0.], [0., .1, -.1]])}
        rows = scorecard(group, score, codes, regimes, hits, net)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["topk_hits"], 2)
        self.assertEqual(rows[0]["topk_selected"], 6)
        overlap = paired_selection_rows(group["G1"], group["G1"], score, score,
                                        codes, hits, net)
        self.assertEqual(overlap[0]["jaccard"], 1.)
        self.assertEqual(overlap[0]["left_only_hits"], 0)

    def test_decile_scorecard_preserves_missing_outcomes_and_date_group(self):
        bucket = np.tile(np.arange(10), (2, 1))
        hit = np.zeros((2, 10))
        hit[0, 9] = 1
        hit[1, 9] = np.nan
        returns = {(5, .006): np.ones((2, 10)) * .02}
        rows = decile_scorecard(bucket, hit, returns, np.array(["R1", "R2"]), split="IS")
        row = next(r for r in rows if r["regime"] == "R1" and r["decile"] == 10)
        self.assertEqual(row["observations"], 1)
        self.assertEqual(row["hit_rate"], 1.)
        self.assertAlmostEqual(row["H5_60BP_MEAN"], .02)
        self.assertAlmostEqual(row["matched_baseline_hit_rate"], .1)
        self.assertAlmostEqual(row["lift"], 10.)
        normal_tail = next(r for r in rows if r["regime"] == "NORMAL_R2_R5" and r["decile"] == 10)
        self.assertEqual(normal_tail["observations"], 0)


if __name__ == "__main__":
    unittest.main()
