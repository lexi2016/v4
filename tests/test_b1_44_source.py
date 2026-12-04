"""Exercise the five fixed PA patterns and the strict known-at boundary."""

import unittest

import numpy as np

from ops.b1_44_source import _scan_annotation, pattern_masks


class FixedPatternTest(unittest.TestCase):
    def setUp(self):
        self.d = 49
        self.bars = np.tile([100., 103., 98., 101.], (self.d + 1, 1))
        self.volume = np.full(self.d + 1, 100.)

    def mask(self, bars=None, volume=None, end=None):
        bars = self.bars if bars is None else bars
        volume = self.volume if volume is None else volume
        n = len(bars)
        end = self.d if end is None else end
        eligible = np.arange(n) == end
        return int(pattern_masks(bars, volume, np.ones(n), np.zeros(n), eligible)[end])

    def test_selling_climax_requires_two_rebounds_and_a_low_volume_test(self):
        d = self.d
        self.bars[d-5] = [93, 94, 88, 91]
        self.volume[d-5] = 300.
        self.bars[d] = [90, 92, 88.5, 91]
        self.assertTrue(self.mask() & 1)
        self.bars[d-4:d-1] = [90, 91, 88, 90]
        self.assertFalse(self.mask() & 1)

    def test_micro_double_bottom_needs_confirmed_higher_clv_bullish_bar(self):
        d = self.d
        self.bars[d-5] = [97, 102, 96, 98]
        self.volume[d-5] = 130.
        self.bars[d] = [98, 103, 96.5, 100.5]
        self.assertTrue(self.mask() & 2)
        self.bars[d, 0] = 101.
        self.assertFalse(self.mask() & 2)

    def test_second_pullback_must_be_confirmed_before_the_signal(self):
        d = self.d
        p = d - 10
        self.bars[p] = [102, 106, 101, 105]
        self.bars[p+1:d+1, 2] = [101, 102, 101, 100, 101, 102, 102, 100, 101, 101]
        self.volume[p+5:d] = 80.
        self.bars[d] = [102, 106, 101, 105]
        self.assertTrue(self.mask() & 4)
        self.bars[d-2, 2] = 102.
        self.bars[d-1, 2] = 100.
        self.assertFalse(self.mask() & 4)
        future = np.r_[self.bars, [[103, 104, 102, 103]]]
        self.assertFalse(self.mask(future, np.r_[self.volume, 90.]) & 4)

    def test_change_of_character_uses_previous_known_high(self):
        d = self.d
        self.bars[d-8] = [101, 106, 98, 103]
        ch = d - 3
        self.bars[ch] = [102, 108, 98, 107]
        self.volume[ch] = 200.
        self.bars[ch+1:d+1] = [102, 105, 99, 103]
        self.assertTrue(self.mask() & 8)
        self.bars[ch+1, 2] = 98.
        self.assertFalse(self.mask() & 8)

    def test_confirmation_session_needs_no_bar_and_cannot_be_backdated(self):
        d = self.d
        ch = d - 3
        self.bars[8] = [101, 106, 98, 103]
        self.bars[10] = np.nan
        self.volume[10] = np.nan
        self.bars[ch] = [102, 108, 98, 107]
        self.volume[ch] = 200.
        self.bars[ch+1:d+1] = [102, 105, 99, 103]
        self.assertTrue(self.mask() & 8)
        self.bars[8] = [100, 103, 98, 101]
        self.bars[ch-2] = [101, 106, 98, 103]
        self.assertFalse(self.mask() & 8)

    def test_sos_pullback_freezes_prebreakout_level(self):
        d = self.d
        start = d - 5
        self.bars[start] = [103, 108, 101, 106]
        self.volume[start] = 250.
        self.bars[start+1:d+1] = [104, 106, 103, 105]
        self.volume[start+1:d+1] = 90.
        expected = self.mask()
        self.assertTrue(expected & 16)
        wild = np.r_[self.bars, [[12, 1000, 1, 2], [3, 900, 2, 500]]]
        self.assertEqual(expected, self.mask(wild, np.r_[self.volume, 99_999., 500.]))
        self.bars[start+1, 2] = 101.
        self.assertFalse(self.mask() & 16)

    def test_scan_annotation_preserves_unknown_instead_of_false(self):
        self.assertIsNone(_scan_annotation(np.nan, np.nan)["name"])
        self.assertIsNone(_scan_annotation(np.nan, np.nan)["static_st"])
        self.assertEqual(_scan_annotation(np.nan, np.nan)["static_st_status"], "UNKNOWN")
        self.assertIs(_scan_annotation(" 公司 ", 0)["static_st"], False)
        self.assertEqual(_scan_annotation("  公司  ", 1)["name"], "公司")
        self.assertEqual(_scan_annotation("公司", 1)["static_st_status"], "STATIC_PROXY")


if __name__ == "__main__":
    unittest.main()
