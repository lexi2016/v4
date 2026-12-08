"""Synthetic oracles for the frozen research scope. No market files are opened."""
from types import SimpleNamespace
import unittest

import numpy as np
from sklearn.linear_model import HuberRegressor

from run_v2 import BASELINE, choose, passes_gate
from r06_account import normalize_tilt, replay_surgery, ticket_budgets
from r06_contrast import clustered_auc, discrimination, label_runs
from whitebox_account import replay
from whitebox_model import (
    Design, EPSILON, RIDGE, TRACKS, cv_blocks, fit_model, industry_features, make_labels,
    numerical_huber, purged_days, selection_plan,
)


def fixture(n=25, m=12):
    rng = np.random.default_rng(6)
    opens = rng.uniform(8., 12., size=(n, m))
    close = opens * rng.uniform(.98, 1.02, size=(n, m))
    days = np.datetime64('2021-01-01') + np.arange(n)
    mask = np.zeros((n, m), dtype=bool)
    return SimpleNamespace(
        tape=SimpleNamespace(open=opens, close=close, codes=np.array([f'{i:06}.SZ' for i in range(m)]), days=days,
                             common_pool=~mask, ohlc_valid=~mask, volume_positive=~mask),
        entry_blocked=mask.copy(), entry_unknown=mask.copy(), exit_blocked=mask.copy(), missing=mask.copy(),
        confirmed=np.ones(n, dtype=int), raw_regimes=np.array(['R2'] * n), start=0, stop=n, industry={},
    )


def merged_roster(stage):
    slots = tuple((tuple(range(5)), tuple(range(6, 11)) if regime == 'R1' else ())
                  for regime in stage.raw_regimes)
    tiers = np.array([1., .5, 0., .5, 0.])
    weights = tuple((tiers[tier - 1] / (100. if regime == 'R1' else 50.), .02 if regime == 'R1' else None)
                    for tier, regime in zip(stage.confirmed, stage.raw_regimes, strict=True))
    return slots, weights


class SurgeryTests(unittest.TestCase):
    def test_unmodified_accounts_match_incumbent(self):
        stage = fixture()
        stage.raw_regimes[[0, 4, 13]] = 'R1'
        stage.raw_regimes[[1, 10, 11]] = 'R3'
        stage.confirmed[[1, 11]] = 2
        stage.entry_blocked[1, 6] = True
        stage.entry_unknown[2, 2] = True
        stage.exit_blocked[11, 0] = True
        orders, weights = merged_roster(stage)
        for cost in (40, 60):
            oracle = replay(stage, 'TEST', cost, orders, ('B1', 'PFT'), (10, 5), reference='W2', weights=weights)
            actual = replay_surgery(stage, 'TEST', cost, orders, ('B1', 'PFT'), (10, 5), weights=weights)
            for actual_rows, expected_rows in ((actual.daily, oracle.daily), (actual.trades, oracle.trades)):
                self.assertEqual([{key: a[key] for key in e} for a, e in zip(actual_rows, expected_rows, strict=True)],
                                 expected_rows)

    def test_cap_overflow_retained_as_cash(self):
        result, cash, iterations = normalize_tilt([1.5, .5, .5, .5, .5])
        np.testing.assert_allclose(result, [2., 5 / 7, 5 / 7, 5 / 7, 5 / 7])
        self.assertAlmostEqual(cash, 1 / 7)
        self.assertAlmostEqual(result.sum() + cash, 5.)
        self.assertEqual(iterations, 1)

    def test_boost_both_once_and_white_penalty_multiplies(self):
        tilt = {'AMT20_PCT': np.array([[.2, .8, .5, np.nan]]), 'VR20': np.array([[1.6, 1., 1.7, 1.7]]),
                'WHITE_BIAS': np.array([[.13, .05, .05, .13]]), 'POS250': np.array([[.7, .8, .8, .8]])}
        orders = ((1, 0), (2, 1), (3, 2), (4, 3))
        scaled, missing, _, _, missing_cash, _, _ = ticket_budgets('R1', 'PFT', 0, orders, 1., 1., tilt)
        expected = np.array([.75, 1., 1.5, 0.]) * (3. / 3.25)
        np.testing.assert_allclose(scaled, expected)
        self.assertEqual(missing, (3,))
        self.assertEqual(missing_cash, 1.)
        half, _, deferred, *_ = ticket_budgets('R3', 'B1', 0, orders, 1., .5, tilt)
        self.assertEqual(half, (.5,) * 4)
        self.assertEqual(deferred, 2.)

    def test_r3_repeated_slot_no_double_protection_and_release_to_original_leg(self):
        stage = fixture(n=22)
        stage.tape.open[:] = 10.
        stage.tape.close[:] = 10.
        stage.raw_regimes[[0, 10]] = 'R3'
        stage.raw_regimes[20] = 'R1'
        stage.confirmed[20] = 2
        orders = tuple((tuple(range(5)) if d in (0, 10, 20) else (), (6,) if d == 20 else ())
                       for d in range(stage.stop))
        _, weights = merged_roster(stage)
        book = replay_surgery(stage, 'OFF', 60, orders, ('B1', 'PFT'), (10, 5), weights=weights, r3_scale=0.)
        self.assertAlmostEqual(book.daily[1]['B1_protected_cash_close'], .1)
        self.assertAlmostEqual(book.daily[11]['B1_protected_cash_close'], .1)
        self.assertEqual(book.daily[11]['newly_reclassified_protected_cash'], 0.)
        self.assertEqual([x for x in book.trades if x['leg'] == 'PFT' and x['entry_date']], [])
        self.assertGreater(book.daily[21]['B1_protected_cash_close'], 0.)

    def test_partial_reserve_allows_unrestricted_pft_transfer(self):
        stage = fixture(n=13)
        stage.tape.open[:] = 10.
        stage.tape.close[:] = 10.
        stage.raw_regimes[0] = 'R3'
        stage.raw_regimes[10] = 'R1'
        stage.confirmed[[0, 10]] = 2
        orders = tuple((tuple(range(5)) if d == 0 else (), tuple(range(6, 11)) if d == 10 else ())
                       for d in range(stage.stop))
        _, weights = merged_roster(stage)
        book = replay_surgery(stage, 'OFF', 60, orders, ('B1', 'PFT'), (10, 5), weights=weights, r3_scale=0.)
        self.assertAlmostEqual(book.daily[1]['B1_protected_cash_close'], .05015)
        self.assertAlmostEqual(book.daily[11]['B1_protected_cash_close'], .05015)
        pft = [x for x in book.trades if x['leg'] == 'PFT' and x['entry_date']]
        self.assertEqual(len(pft), 5)
        self.assertAlmostEqual(sum(x['entry_notional'] + x['entry_fee'] for x in pft), .04985)

    def test_rejected_and_missing_tilt_not_redistributed(self):
        stage = fixture()
        stage.raw_regimes[0] = 'R1'
        stage.confirmed[0] = 2
        stage.entry_blocked[1, 6] = True
        orders, weights = merged_roster(stage)
        tilt = {key: np.full(stage.tape.open.shape, val) for key, val in
                (('AMT20_PCT', .5), ('VR20', 1.), ('WHITE_BIAS', 0.), ('POS250', .5))}
        tilt['VR20'][0, 7] = np.nan
        book = replay_surgery(stage, 'TILT', 60, orders, ('B1', 'PFT'), (10, 5), weights=weights, tilt=tilt)
        pft = [x for x in book.trades if x['signal_index'] == 0 and x['leg'] == 'PFT']
        self.assertEqual([x['status'] for x in pft[:2]], ['REJECT_UP_OPEN', 'REJECT_S2_MISSING_FEATURE'])
        self.assertTrue(all(x['ticket_budget'] == x['base_ticket_budget'] for x in pft[2:]))
        self.assertGreater(book.daily[1]['PFT_protected_cash_close'], 0.)


class ModelTests(unittest.TestCase):
    def test_contiguous_five_folds_and_exact_purge(self):
        dates = np.arange(500)
        blocks = cv_blocks(0, 500)
        self.assertEqual(blocks, [(0, 100), (100, 200), (200, 300), (300, 400), (400, 500)])
        for h in (5, 10):
            train = dates[purged_days(dates, h, blocks[1])]
            self.assertTrue((train[train < 100] + h + 1 < 100).all())
            self.assertEqual(train[train < 100][-1], 100 - h - 2)
            self.assertEqual(train[train >= 200][0], 200 + h + 1)

    def test_strict_open_label_and_equal_weight_peers(self):
        stage = fixture(n=14, m=3)
        stage.tape.open[:] = 10.
        stage.tape.open[6] = [11., 12., 13.]
        stage.entry_blocked[1, 2] = True
        stage.exit_blocked[11, 1] = True
        row_d, sym = np.where(stage.tape.common_pool)
        design = Design(row_d, sym, np.empty((len(row_d), 0)), {})
        h5, n5 = make_labels(stage, design, 5)
        h10, n10 = make_labels(stage, design, 10)
        np.testing.assert_allclose(h5[:2], [-.05 * .997 / 1.003, .05 * .997 / 1.003])
        self.assertTrue(np.isnan(h5[2]))
        self.assertEqual(n5[0], 2)
        self.assertEqual(n10[0], 1)
        self.assertEqual(h10[0], 0.)
        self.assertTrue(np.isnan(h10[-3:]).all())

    def test_huber_implementation_numerically_matches_sklearn(self):
        rng = np.random.default_rng(42)
        x = np.asfortranarray(rng.normal(size=(500, 5)))
        y = x @ np.array([.1, -.2, .3, .05, 0.]) + rng.normal(size=len(x)) * .15 + .02
        y[::10] += 2.
        expected = HuberRegressor(epsilon=EPSILON, alpha=RIDGE, max_iter=500, tol=1e-10).fit(x, y)
        actual, gradient = numerical_huber(x, y)
        self.assertTrue(actual.success)
        self.assertLess(gradient, 2e-6)
        np.testing.assert_allclose(actual.x, [*expected.coef_, expected.intercept_, expected.scale_], atol=3e-6)

    def test_fold_local_industry_imputation_and_shared_candidate_support(self):
        track = 'WB_WITH_D_IND'
        columns = len(TRACKS[track])
        rng = np.random.default_rng(8)
        x = rng.normal(size=(80, columns)).astype(np.float32)
        x[:40:2, -1] = np.nan
        x[40:, -1] = 9999.
        day, symbol = np.arange(80) // 2, np.arange(80) % 2
        design = Design(day, symbol, x, {track: np.ones(80, dtype=bool)})
        y = x[:, 0] * .1 + rng.normal(size=80) * .1
        model, diag = fit_model(design, y, np.arange(40), track, on_solver_start=lambda: None)
        self.assertTrue(diag['converged'])
        self.assertEqual(diag['training_feature_missing_rows'][TRACKS[track][-1]], 20)
        self.assertAlmostEqual(model['center'][-1], float(x[1:40:2, -1].mean()), places=5)
        self.assertEqual(len(selection_plan(design, model, 0, 1)[0][0]), 2)

    def test_static_industry_features_do_not_use_future_close(self):
        stage = fixture(n=36, m=3)
        stage.industry = {'000000.SZ': ('A', '2026'), '000001.SZ': ('A', '2026'), '000002.SZ': ('B', '2026')}
        groups, before = industry_features(stage)
        stage.tape.close[25:] *= 2.
        _, after = industry_features(stage)
        self.assertEqual(tuple(groups), (0, 0, 1))
        for key in before:
            self.assertTrue(np.isfinite(before[key][24, :2]).all())
            np.testing.assert_equal(before[key][:25], after[key][:25])

    def test_sharpe_primary_drawdown_veto_and_fallback(self):
        baseline = {'sharpe': .5, 'maxdd': -.1, 'calmar': 1., 'p5': -.1}
        cards = {BASELINE: baseline, 'tie': dict(baseline, calmar=7.),
                 'bad_dd': dict(baseline, sharpe=9., maxdd=-.132),
                 'pass': dict(baseline, sharpe=.51, maxdd=-.13, calmar=.2)}
        self.assertTrue(passes_gate(cards['pass'], baseline))
        self.assertFalse(passes_gate(cards['bad_dd'], baseline))
        self.assertEqual(choose(cards, ('tie', 'bad_dd')), BASELINE)
        self.assertEqual(choose(cards, ('tie', 'bad_dd', 'pass')), 'pass')


class ContrastTests(unittest.TestCase):
    def test_labels_are_separate_inclusive_and_preserve_unknown(self):
        values = np.array([.1, -.05, .03, np.nan, np.inf], dtype=np.float32)
        valid, wins, fails = label_runs(values)
        np.testing.assert_array_equal(valid, [True, True, True, False, False])
        np.testing.assert_array_equal(wins, [True, False, False, False, False])
        np.testing.assert_array_equal(fails, [False, True, False, False, False])

    def test_clustered_auc_and_frozen_n30_cutoff(self):
        n = 100
        dates = np.repeat(np.arange(10), 10)
        wins = np.arange(n) % 7 + dates / 3.
        fails = (np.arange(n) % 5 + dates / 3.) * .8
        robust = clustered_auc(wins, fails, dates, dates, 10)
        self.assertEqual(robust['auc_date_clusters'], 10)
        self.assertEqual(robust['auc_time_block_clusters'], 5)
        self.assertGreater(robust['auc_date_cluster_se'], 0.)
        rules = {}
        frozen = discrimination(wins, fails, rules, 'H5/F', True, dates, dates, 10)
        reversed_row = discrimination(fails, wins, rules, 'H5/F', False, dates, dates, 10)
        self.assertEqual(reversed_row['is_cutoff'], frozen['is_cutoff'])
        self.assertFalse(reversed_row['auc_sign_stable'])
        result = discrimination(wins[:29], fails, rules, 'H10/F', True, dates[:29], dates, 10)
        self.assertIsNone(result['auc_high'])
        self.assertIsNone(rules['H10/F'])


if __name__ == '__main__':
    unittest.main()
