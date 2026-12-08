import unittest
from types import SimpleNamespace

import numpy as np

from evaluation import BASELINE, attribution, passes, selection
from signals import FEATURE_COUNT, GRID, cap_multipliers, clean_labels, daily_ranks, fit_logistic
from whitebox_model import purged_days


class ContractTests(unittest.TestCase):
    def test_exact_grid_and_hard_gates(self):
        self.assertEqual(len(GRID), 12)
        a = list(GRID)
        scores = [dict(arm=arm, sharpe=.5, maxdd=-.2, calmar=.3, top200_lift=1.24999)
                  for arm in (*a, BASELINE)]
        self.assertEqual(selection(scores)['verdict'], 'RETAIN_V4_DUALCORE')
        self.assertEqual(len(selection(scores)['oos_grid']), 12)
        scores[0]['top200_lift'] = 1.25
        scores[0]['maxdd'] = -.5587
        self.assertTrue(passes(scores[0]))
        scores[0]['sharpe'] = .294
        self.assertFalse(passes(scores[0]))
        scores[0]['sharpe'] = .5
        scores[1].update(top200_lift=1.3, calmar=.5)
        self.assertEqual(selection(scores)['oos_grid'], [a[1]])
        scores[1]['calmar'] = .3
        self.assertEqual(selection(scores)['arm'], a[1])

    def test_purge_and_embargo_include_label_endpoint(self):
        kept = np.flatnonzero(purged_days(np.arange(28), 5, (11, 16)))
        np.testing.assert_equal(kept, [0, 1, 2, 3, 4, 22, 23, 24, 25, 26, 27])

    def test_fuse_compounds_and_hysteresis(self):
        returns = np.array([-.015] * 5 + [0., 0., 0., 0., 0.])
        np.testing.assert_equal(cap_multipliers(returns), [1, 1, 1, 1, .5, .5, .5, 1, 1, 1])
        returns[5] = np.nan
        self.assertEqual(cap_multipliers(returns)[-1], .5)

    def test_clean_path_excludes_exit_session_low_and_unknown(self):
        shape = (8, 204)
        opening = np.full(shape, 100.)
        opening[6] += np.arange(204) * .1
        low = np.full(shape, 95.)
        low[3, 200] = 89.99
        low[3, 201] = 90.
        low[3, 202] = np.nan
        low[6] = 10.
        tape = SimpleNamespace(open=opening, low=low)
        flags = np.zeros(shape, dtype=bool)
        stage = SimpleNamespace(tape=tape, start=0, stop=8, entry_blocked=flags.copy(),
                                entry_unknown=flags, missing=flags, exit_blocked=flags.copy())
        stage.entry_blocked[1, 0] = True
        stage.exit_blocked[6, 4] = True
        design = SimpleNamespace(day=np.repeat(np.arange(8), 203),
                                 symbol=np.tile(np.arange(203), 8))
        labels = clean_labels(stage, design, 5)
        self.assertTrue(np.isnan(labels[0]))
        self.assertEqual(labels[1], 0)
        self.assertEqual(labels[2], 0)
        self.assertEqual(labels[3], 0)  # Outside-pool code 203 occupies the 200th available slot.
        self.assertEqual(labels[4], 1)  # A quoted exit belongs to the label even if the account cannot sell.
        self.assertNotIn(203, design.symbol)
        self.assertEqual(labels[200], 0)
        self.assertEqual(labels[201], 1)
        self.assertTrue(np.isnan(labels[202]))
        self.assertTrue(np.isnan(labels[406:]).all())

    def test_logistic_matches_closed_form_paired_input(self):
        # Equal centers within each class give zero slopes, leaving log empirical odds.
        rng = np.random.default_rng(28)
        positive = rng.normal(size=(200, FEATURE_COUNT))
        negative = rng.normal(size=(600, FEATURE_COUNT))
        x = np.concatenate((positive, -positive, negative, -negative))
        y = np.r_[np.ones(400), np.zeros(1200)]
        events = []
        got = fit_logistic(SimpleNamespace(matrix=x), y, np.arange(len(y)),
                           lambda *event: events.append(event))
        np.testing.assert_allclose(got['coefficient'], 0., atol=1e-10, rtol=0)
        self.assertAlmostEqual(got['intercept'], np.log(1 / 3), places=10)
        self.assertEqual(events, [(1600, 400)])

    def test_next_open_cap_and_h5_buffer(self):
        from r07_account import replay_control
        from test_r07 import fixture
        stage = fixture(days=15, codes=10)
        stage.raw_regimes[:] = 'R1'
        ranks = (((0,), frozenset({0})),) * 15
        cap = np.ones(15)
        cap[1:3] = .5
        book = replay_control(stage, 'G1_BALANCED__H10_BUF20', 60, ranks,
                              hold_sessions=5, daily_cap_scale=cap)
        self.assertEqual([row['open_exposure_cap'] for row in book.daily[:5]], [0, 1, .5, .5, 1])
        first = next(event for event in book.trades if event['entry_date'])
        self.assertEqual(first['scheduled_exit'], str(stage.tape.days[6]))
        self.assertEqual(first['buffer_deferred_exit'], str(stage.tape.days[11]))

    def test_fuse_liquidity_filter_and_ranking(self):
        mat = np.zeros((10, FEATURE_COUNT))
        mat[:, 0] = np.arange(10)
        beta = [1.] + [0.] * (FEATURE_COUNT - 1)
        model = dict(coefficient=beta, scale=np.ones(FEATURE_COUNT), center=np.zeros(FEATURE_COUNT),
                     intercept=0.)
        design = SimpleNamespace(day=np.zeros(10, dtype=int), symbol=np.arange(10), matrix=mat,
                                 complete={'WB_PRICE_ONLY': np.ones(10, dtype=bool)})
        amount = np.array([list(reversed(range(10)))])
        self.assertEqual(daily_ranks(design, 0, 1, model, model, amount, 1., 'F0_BASE')[0][0],
                         (9, 8, 7, 6, 5))
        self.assertEqual(daily_ranks(design, 0, 1, model, model, amount, .5, 'F1_LIQ20_FUSE')[0][0],
                         (7, 6, 5, 4, 3))

    def test_attribution_uses_closed_lots_and_keeps_unknown(self):
        board = SimpleNamespace(strict=np.array([[1., 0., np.nan]]))
        stage = SimpleNamespace(start=3)
        events = [dict(signal_index=3, code_index=code, net_return=value)
                  for code, value in ((0, .1), (0, None), (1, -.2), (2, .05))]
        rows = list(attribution(stage, board, events))
        self.assertEqual([row['closed_lots'] for row in rows], [1, 1, 1])
        self.assertEqual(rows[0]['net_win_rate'], 1.)
        self.assertEqual(rows[1]['net_p5'], -.2)
