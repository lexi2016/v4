import unittest

import numpy as np

from top200_labels import LimitFlags, boards_for_signal, peak_flags, precision_parts, topk_mask


class OutcomeTest(unittest.TestCase):
    def make(self, n=24):
        self.symbols = np.array(["600001.SH", "600002.SH", "600003.SH", "600004.SH"])
        self.pool = np.ones((n, 4), dtype=bool)
        self.open = np.full((n, 4), 10.)
        self.high = np.full((n, 4), 11.)
        self.close = np.full((n, 4), 10.)
        blank = lambda: np.zeros((n, 4), dtype=bool)
        self.flags = LimitFlags(blank(), blank(), blank(), blank(), np.zeros((n, 4)), ~blank(), blank())

    def test_code_ties(self):
        self.make()
        keep = topk_mask(np.array([2., 2, 3, 2]), self.pool[0],
                         self.symbols[::-1], 2)
        self.assertEqual(keep.tolist(), [False, False, True, True])

    def test_hit_miss_unknown_and_immature(self):
        self.make()
        self.pool[1, 3] = False
        self.close[2, 3] = np.nan
        out = boards_for_signal(0, 24, self.symbols, self.pool,
                                self.open, self.high, self.close, self.flags)
        self.assertTrue(out["NOMINAL_H1"].observed[3])
        self.assertFalse(out["NOMINAL_H1"].winners[3])
        self.assertFalse(out["NOMINAL_H1_H3_ANY"].observed[3])
        np.testing.assert_array_equal(precision_parts(np.array([0, 3]), out["NOMINAL_H1"], self.pool[0]),
                                      [2, 2, 1, 4, 3])
        tail = boards_for_signal(21, 24, self.symbols, self.pool, self.open, self.high, self.close, self.flags)
        self.assertTrue(all(record.status == "IMMATURE_TAIL" for record in tail.values()))

    def test_known_block_separate_from_missing_and_high_sensitivity(self):
        self.make()
        self.flags.open_blocked[1, 1] = True
        self.flags.close_blocked[2, 2] = True
        self.flags.open_unknown[1, 3] = True
        out = boards_for_signal(0, 24, self.symbols, self.pool, self.open, self.high, self.close, self.flags)
        close = out["BUYABLE_CLOSE_H2"]
        self.assertEqual(close.observed.tolist(), [True, True, True, False])
        self.assertEqual(close.winners.tolist(), [True, False, False, False])
        self.assertAlmostEqual(close.net_returns[0], .997 / 1.003 - 1)
        self.assertAlmostEqual(out["BUYABLE_HIGH_H2"].net_returns[0], 1.1 * .997 / 1.003 - 1)
        self.assertTrue(np.isnan(close.net_returns[1:]).all())

    def test_positive_price_suspension_at_entry_is_known_nonmember(self):
        self.make()
        self.flags.confirmed_bar[1, 1] = False
        self.flags.known_suspended[1, 1] = True
        result = boards_for_signal(0, 24, self.symbols, self.pool,
                                   self.open, self.high, self.close, self.flags)
        self.assertTrue(result["BUYABLE_CLOSE_H3"].observed[1])
        self.assertFalse(result["BUYABLE_CLOSE_H3"].winners[1])
        self.assertTrue(np.isnan(result["BUYABLE_CLOSE_H3"].net_returns[1]))
        self.assertTrue(result["NOMINAL_H1"].winners[1])

    def test_positive_price_unconfirmed_exit_is_unknown(self):
        self.make()
        self.flags.confirmed_bar[3, 2] = False
        self.flags.confirmed_bar[3, 3] = False
        self.flags.known_suspended[3, 2] = True
        result = boards_for_signal(0, 24, self.symbols, self.pool,
                                   self.open, self.high, self.close, self.flags)
        self.assertTrue(result["BUYABLE_CLOSE_H3"].observed[2])
        self.assertFalse(result["BUYABLE_CLOSE_H3"].observed[3])
        self.assertFalse(result["BUYABLE_CLOSE_H3"].winners[2:].any())
        self.assertTrue(result["NOMINAL_H3"].winners[2:].all())

    def test_peak_ties_and_no_lookahead_tail(self):
        self.make()
        self.high[5, 1] = self.high[9, 1] = 12
        self.high[8, 0] = np.nan
        out = boards_for_signal(0, 24, self.symbols, self.pool, self.open, self.high, self.close, self.flags)
        known, peaks = peak_flags(0, 24, self.high, out["NOMINAL_H1_H3_ANY"])
        self.assertEqual(known.tolist(), [False, True, True, True])
        self.assertEqual(peaks.tolist(), [-1, 5, 1, 1])
        self.assertFalse(peak_flags(4, 24, self.high, out["NOMINAL_H1_H3_ANY"])[0].any())


if __name__ == "__main__":
    unittest.main()
