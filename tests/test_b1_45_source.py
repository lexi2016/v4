"""Targeted checks for frozen date boundaries and peer direction."""

import sys
from pathlib import Path
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

import b1_45_source as subject


class CausalPathTest(unittest.TestCase):
    def test_adjustment_and_horizons(self):
        n = 280
        close = 100 + np.arange(n) / 10
        raw = np.column_stack((close - 1, close + 5, close - 6, close))
        scale, shift = np.ones(n), np.zeros(n)
        scale[261:], shift[261:] = 0.5, -1
        daily, paths = subject.causal_paths(raw, scale, shift)
        date = 262
        c = close[date] * 0.50 - 1
        self.assertAlmostEqual(daily[261], (close[261] * .5 - 1) / (close[260] * .5 - 1) - 1)
        self.assertAlmostEqual(paths[date, 0], c / (close[date - 60] * .5 - 1) - 1)
        self.assertAlmostEqual(paths[date, 1], c / (close[date - 252] * .5 - 1) - 1)
        self.assertAlmostEqual(paths[date, 2], c / ((close[date - 19] - 6) * .5 - 1) - 1)
        expected_overnight = sum(
            np.log(((close[i] - 1) * scale[i] + shift[i]) / (close[i - 1] * scale[i] + shift[i]))
            for i in range(date - 4, date + 1)
        )
        expected_intraday = sum(
            np.log((close[i] * scale[i] + shift[i]) / ((close[i] - 1) * scale[i] + shift[i]))
            for i in range(date - 4, date + 1)
        )
        self.assertAlmostEqual(paths[date, 3], expected_overnight)
        self.assertAlmostEqual(paths[date, 4], expected_intraday)
        self.assertTrue(np.isnan(paths[:252, 1]).all())

    def test_missing_windows_and_prefix_invariance(self):
        n = 280
        close = np.linspace(20, 80, n)
        prices = np.column_stack((close - 1, close + 1, close - 2, close))
        prices[267] = np.nan
        scale, shift = np.ones(n), np.zeros(n)
        first = subject.causal_paths(prices[:272], scale[:272], shift[:272])
        edited = prices.copy()
        edited[272:] *= 0.01
        after = subject.causal_paths(edited, scale, shift)
        self.assertTrue(np.isnan(first[0][267:269]).all())
        self.assertTrue(np.isnan(first[1][271, 2:]).all())
        self.assertTrue(np.isfinite(first[1][271, :2]).all())
        for expected, actual in zip(first, after, strict=True):
            np.testing.assert_array_equal(expected, actual[:272])


class PeerProjectionTest(unittest.TestCase):
    def test_positive_pearson_ties_exclusion_and_missing(self):
        trended = np.linspace(-0.02, .03, 60)
        daily = np.vstack([trended for _ in range(14)])
        daily[11] = -trended
        daily[12] = 0.01
        daily[13, 0] = np.nan
        reverse_tickers = np.arange(len(daily) - 1, -1, -1)
        spread, count, witness = subject.peer_rows(
            daily, reverse_tickers, np.asarray([0, 12, 13]), sample=True
        )
        self.assertEqual(count, 12)
        self.assertEqual(witness["peer_indices"], list(range(10, 0, -1)))
        self.assertAlmostEqual(spread[0], 0.0)
        self.assertTrue(np.isnan(spread[1:]).all())

    def test_measured_five_session_transmission_and_pool(self):
        base = np.linspace(-0.025, .025, 60)
        daily = np.vstack((base, *[(1 + j / 30) * base for j in range(1, 11)], 10 * base))
        peers = np.arange(11)
        spread, _, witness = subject.peer_rows(daily, peers, np.asarray([0, 11]), sample=True)
        factors = np.prod(1 + daily[:11, -5:], axis=1) - 1
        self.assertAlmostEqual(spread[0], factors[1:].mean() - factors[0])
        self.assertIn(10, witness["peer_indices"])
        self.assertTrue(np.isnan(spread[1]))
        short, _, _ = subject.peer_rows(daily, peers[:-1], np.asarray([0]))
        self.assertTrue(np.isnan(short[0]))

    def test_against_direct_pearson_oracle(self):
        random = np.random.default_rng(3)
        daily = random.normal(0, .02, (83, 60))
        pool = random.permutation(np.arange(83))
        query = np.asarray([14, 35, 82])
        measured, _, witness = subject.peer_rows(daily, pool, query, sample=True)
        expected = []
        first_peers = None
        for current in query:
            ordered = sorted((j for j in pool if j != current),
                             key=lambda j: -np.corrcoef(daily[current], daily[j])[0, 1])[:10]
            row_factors = np.prod(1 + daily[ordered, -5:], axis=1)
            expected.append(row_factors.mean() - np.prod(1 + daily[current, -5:]))
            if first_peers is None:
                first_peers = ordered
        np.testing.assert_allclose(measured, expected, atol=1e-14)
        self.assertEqual(witness["peer_indices"], first_peers)

    def test_candidate_alignment_and_absent_rows(self):
        data = {"codes": ("a", "b", "c"), "b145": {
            "keys": np.asarray([1, 3, 8]), "extra": np.arange(18).reshape((3, 6))
        }}
        np.testing.assert_array_equal(subject.align_extras(data, [2, 0], [2, 1]),
                                      data["b145"]["extra"][[2, 0]])
        with self.assertRaisesRegex(RuntimeError, "FEATURE_KEY_MISSING"):
            subject.align_extras(data, [2], [1])


if __name__ == "__main__":
    unittest.main()
