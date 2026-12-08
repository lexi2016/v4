"""Focused R06 regression checks on synthetic records only."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from r06_account import normalize_tilt, replay_surgery, ticket_budgets
from r06_contrast import (category_features, discrimination, label_runs, matched_industry_days,
                          rank_profile, rank_profile_no_cutoff)
from whitebox_account import replay


def fixture():
    rng = np.random.default_rng(6)
    n, m = 25, 12
    opens = rng.uniform(8., 12., size=(n, m))
    close = opens * rng.uniform(.98, 1.02, size=(n, m))
    days = np.arange(np.datetime64('2021-01-01'), np.datetime64('2021-01-26'))
    mask = np.zeros((n, m), dtype=bool)
    stage = SimpleNamespace(
        tape=SimpleNamespace(open=opens, close=close, codes=np.array([f'{i:06}.SZ' for i in range(m)]), days=days),
        entry_blocked=mask.copy(), entry_unknown=mask.copy(), exit_blocked=mask.copy(), missing=mask.copy(),
        confirmed=np.ones(n, dtype=int), raw_regimes=np.array(['R2'] * n), start=0, stop=n,
    )
    stage.raw_regimes[[0, 4, 13]] = 'R1'
    stage.raw_regimes[[1, 10, 11]] = 'R3'
    stage.confirmed[[10]] = 3
    stage.confirmed[[1, 11]] = 2
    stage.entry_blocked[1, 6] = True
    stage.entry_unknown[2, 2] = True
    stage.exit_blocked[11, 0] = True
    ranks = tuple((tuple(range(d % 3, 6)), tuple(range(6, 12)) if stage.raw_regimes[d] == 'R1' else ())
                  for d in range(n))
    scale = [1., .5, 0.]
    weights = tuple(((scale[stage.confirmed[d] - 1] / 50.) * (.5 if stage.raw_regimes[d] == 'R1' else 1.),
                     .5 / 25. if stage.raw_regimes[d] == 'R1' else None) for d in range(n))
    return stage, ranks, weights


class AccountTests(unittest.TestCase):
    def test_untouched_period_exact_ledger_equality_both_costs(self):
        stage, ranks, weights = fixture()
        for cost in (40, 60):
            incumbent = replay(stage, 'CHECK', cost, ranks, ('B1', 'PFT'), (10, 5), reference='W2', weights=weights)
            local = replay_surgery(stage, 'CHECK', cost, ranks, ('B1', 'PFT'), (10, 5), weights=weights)
            self.assertEqual(incumbent.daily, local.daily)
            self.assertEqual(incumbent.trades, local.trades)

    def test_r3_half_off_existing_lots_exit_and_tier_not_opened(self):
        stage, ranks, weights = fixture()
        books = [replay_surgery(stage, 'CHECK', 60, ranks, ('B1', 'PFT'), (10, 5), weights=weights, r3_scale=k)
                 for k in (1., .5, 0.)]
        trades = [[event for event in book.trades if event['signal_index'] == 1 and event['entry_date'] is not None]
                  for book in books]
        self.assertGreater(len(trades[0]), 0)
        self.assertEqual(len(trades[0]), len(trades[1]))
        self.assertEqual(trades[2], [])
        self.assertTrue(all(a['entry_notional'] == 2 * b['entry_notional'] for a, b in zip(*trades[:2], strict=True)))
        for book in books:
            self.assertFalse(any(event['signal_index'] == 10 for event in book.trades))
            earlier = [event for event in book.trades if event['signal_index'] == 0]
            self.assertTrue(any(event['delayed_exit_sessions'] == 1 and event['status'] == 'CLOSED' for event in earlier))
            self.assertEqual(earlier, [event for event in books[0].trades if event['signal_index'] == 0])

    def test_tilt_cap_redistributes(self):
        values = normalize_tilt([1.5, .5, .5, .5, .5])
        np.testing.assert_allclose(values, [2., .75, .75, .75, .75])
        self.assertAlmostEqual(sum(values), 5.)

    def test_tilt_overextension_overrides_boost_and_never_tilts_non_r1(self):
        tilt = {'AMT20_PCT': np.array([[.2, .25, .5]]), 'VR20': np.array([[1.6, 1., np.nan]]),
                'WHITE_BIAS': np.array([[.13, .05, np.nan]]), 'POS250': np.array([[.7, .8, .8]])}
        original = ((1, 0), (2, 1), (3, 2))
        for sleeve in ('B1', 'PFT'):
            np.testing.assert_array_equal(ticket_budgets('R1', sleeve, 0, original, .02, 1., tilt), [.01, .03, .02])
        self.assertEqual(ticket_budgets('R3', 'B1', 0, original, .02, .5, tilt), (.01,) * 3)
        self.assertEqual(ticket_budgets('R2', 'B1', 0, original, .02, .5, tilt), (.02,) * 3)

    def test_rejected_tilt_ticket_not_promoted_or_redistributed(self):
        stage, ranks, weights = fixture()
        tilt = {key: np.full(stage.tape.open.shape, np.nan) for key in ('AMT20_PCT', 'VR20', 'WHITE_BIAS', 'POS250')}
        tilt['AMT20_PCT'][0, 6] = .2
        book = replay_surgery(stage, 'CHECK', 60, ranks, ('B1', 'PFT'), (10, 5), weights=weights, tilt=tilt)
        pft = [x for x in book.trades if x['signal_index'] == 0 and x['leg'] == 'PFT']
        self.assertEqual([event['rank'] for event in pft], [1, 2, 3, 4, 5])
        self.assertEqual(pft[0]['status'], 'REJECT_UP_OPEN')
        self.assertTrue(all(event['entry_notional'] < .02 for event in pft[1:]))


class ContrastTests(unittest.TestCase):
    def test_labels_are_exhaustive_and_inclusive_and_do_not_merge_horizons(self):
        values = np.array([.1, -.05, .03, np.nan, np.inf], dtype=np.float32)
        for horizon in (5, 10):
            valid, wins, fails = label_runs(values)
            np.testing.assert_array_equal(valid, [True, True, True, False, False])
            np.testing.assert_array_equal(wins, [horizon == 5, horizon == 10, False, False, False])
            np.testing.assert_array_equal(fails, [horizon == 10, horizon == 5, False, False, False])
            values[:2] = values[1::-1]

    def test_tied_empirical_auc_and_ks(self):
        wins, fails = [1, 2, 2], [0, 2]
        auc, ks, rule = rank_profile(wins, fails)
        self.assertAlmostEqual(auc, 2 / 3)
        self.assertAlmostEqual(ks, .5)
        self.assertEqual(rule['is_cutoff'], 1.)
        np.testing.assert_allclose(rank_profile_no_cutoff(wins, fails), (auc, ks))

    def test_constant_population_has_no_cutoff(self):
        self.assertEqual(rank_profile([1, 1], [1]), (.5, 0., None))
        self.assertEqual(rank_profile([], [1]), None)

    def test_cutoff_reapplication_does_not_reselect_and_can_detect_flip(self):
        rules = {}
        before = discrimination([4., 6.], [1., 3.], rules, 'H5/demo', True)
        with patch('r06_contrast.rank_profile', side_effect=AssertionError('OOS optimizer was called')):
            after = discrimination([1., 2.], [9., 10.], rules, 'H5/demo', False)
        self.assertEqual(before['direction'], 'HIGH')
        self.assertEqual(after['is_cutoff'], before['is_cutoff'])
        self.assertEqual(after['auc_high'], 0.)
        self.assertFalse(after['auc_sign_stable'])
        self.assertFalse(after['is_cutoff_direction_stable'])

    def test_low_direction_rule_and_interval(self):
        auc, ks, cut = rank_profile([1, 2], [3, 4])
        self.assertEqual((auc, ks), (0., 1.))
        self.assertEqual((cut['operator'], cut['is_cutoff'], cut['is_interval_high']), ('<=', 2., 3.))

    def test_ambiguous_cutoff_chooses_high_and_leftmost(self):
        _, _, rule = rank_profile([0, 3], [1, 2])
        self.assertEqual((rule['direction'], rule['is_interval_low']), ('HIGH', 2.))
        _, _, rule = rank_profile([1, 3], [0, 2])
        self.assertEqual(rule['is_interval_low'], 0.)

    def test_category_boundaries_unknown_and_regimes(self):
        features = {'AMT20_PCT': np.array([[.2, .4, .6, .8, .81, np.nan]], dtype=np.float32),
                    'POS250': np.array([[.19, .2, .6, .61, .9, np.nan]]),
                    'WHITE_GT_YELLOW': np.array([[1, 0, 0, 1, 0, np.nan]])}
        axes = (np.zeros(6, dtype=int), np.arange(6))
        stage = SimpleNamespace(raw_regimes=np.array(['R3']))
        category = {name: values.tolist() for _, name, values, _ in category_features(stage, features, axes)}
        self.assertEqual(category['MARKET_REGIME'], ['R3'] * 6)
        self.assertEqual(category['AMT20_QUINTILE'], ['Q1', 'Q2', 'Q3', 'Q4', 'Q5', 'UNKNOWN'])
        self.assertEqual(category['POS250_BUCKET'], ['LOW', 'MID', 'MID', 'HIGH', 'HIGH', 'UNKNOWN'])

    def test_matched_industry_contrast_equal_weight_days(self):
        d = np.array([0, 0, 0, 1, 1, 2, 2])
        bucket = np.array(['RESONANCE_GE_5', 'RESONANCE_GE_5', 'LONE_1_2', 'RESONANCE_GE_5',
                           'LONE_1_2', 'RESONANCE_GE_5', 'LONE_1_2'])
        returns = np.array([.1, .1, 0., -.1, .1, .5, np.nan])
        masks = label_runs(returns)
        result = matched_industry_days(d, bucket, returns, *masks)
        self.assertEqual(result['matched_days'], 2)
        self.assertEqual(result['matched_resonance_n'], 3)
        self.assertEqual(result['matched_lone_n'], 2)
        self.assertAlmostEqual(result['delta_mean_net_return'], -.05)
        self.assertEqual(result['delta_win_big_rate'], 0.)


if __name__ == '__main__':
    unittest.main()
