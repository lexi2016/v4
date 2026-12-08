from types import SimpleNamespace
from unittest import TestCase

import numpy as np

from account import replay_budget
from budget import ARMS, PQ, determine, passes, risk_tape, select
from research import ACCOUNT, validate_neutral
from r07_account import replay_control
from test_r07 import fixture


class BudgetTests(TestCase):
    def setUp(self):
        self.market = SimpleNamespace(pool_sigma=np.array([.30, 0., np.nan]),
                                      amount_ratio=np.array([.79, .8, np.nan]),
                                      micro_width5=np.array([.39, .39, .39]),
                                      micro_relative5=np.array([-.01, -.01, -.01]),
                                      width3_max=np.array([.149, .15, np.nan]),
                                      width5_change=np.array([-.01, -.01, -.01]),
                                      index_slope=np.array([-.01, -.01, -.01]))

    def test_fixed_gate_strict_calmar_and_fallback_rank(self):
        cards = [dict(arm=arm, cagr=.12, sharpe=.75-i*.001, maxdd=-.20,
                      top200_lift=1.30, calmar=.430) for i, arm in enumerate(ARMS)]
        self.assertFalse(passes(cards[0]))
        choice = select(cards)
        self.assertEqual(choice['evaluated'], 'V2_VOL_12')
        self.assertIsNone(choice['selected'])
        cards[-1].update(calmar=.431, sharpe=.75)
        self.assertEqual(select(cards)['selected'], 'V2_TREND_W20')

    def test_vol_clamp_and_zero_missing(self):
        arm = 'V2_VOL_12'
        self.assertEqual(determine(arm, self.market, 0, 'R1', []).multiplier, .4)
        self.assertEqual(determine(arm, self.market, 1, 'R1', []).multiplier, 1.)
        self.assertEqual(determine(arm, self.market, 2, 'R1', []).multiplier, 0.)
        daily = [dict(daily_return=value) for value in (-.1, .1)*10]
        state = determine(arm, self.market, 0, 'R1', daily)
        self.assertEqual((state.multiplier, state.state), (.35, 'VOL_PORTFOLIO'))

    def test_liquidity_triple_and_width_boundaries(self):
        self.assertEqual(determine('V2_LIQ_05_10', self.market, 0, 'R1', []).micro_total, .10)
        self.assertEqual(determine('V2_LIQ_05_10', self.market, 1, 'R1', []).micro_total, 0.)
        self.assertEqual(determine('V2_TREND_W15', self.market, 0, 'R1', []).multiplier, .5)
        self.assertEqual(determine('V2_TREND_W15', self.market, 1, 'R1', []).multiplier, 1.)
        self.assertEqual(determine('V2_TREND_W20', self.market, 2, 'R2', []).multiplier, 1.)

    def test_neutral_parity_with_buffer_and_blocked_open(self):
        stage = fixture(35)
        stage.raw_regimes[13:18] = 'R5'
        stage.exit_blocked[14:16, 0] = True
        stage.entry_blocked[3, 1] = True
        ranks = [((0, 1, 2, 3, 4), frozenset((0, 1))) for _ in range(stage.stop)]
        validate_neutral(replay_control(stage, ACCOUNT, 60, ranks),
                         replay_budget(stage, PQ, 60, ranks, None))

    def test_d_freeze_applies_once_at_next_open(self):
        stage = fixture(14)
        market = SimpleNamespace(pool_sigma=np.r_[.5, np.zeros(13)])
        ranks = [((0, 1), frozenset()) for _ in range(stage.stop)]
        reduced = replay_budget(stage, 'V2_VOL_12', 60, ranks, market)
        control = replay_control(stage, ACCOUNT, 60, ranks)
        self.assertEqual(reduced.daily[0]['buy_notional'], 0.)
        self.assertAlmostEqual(reduced.daily[1]['buy_notional'], .35 * control.daily[1]['buy_notional'])
        self.assertEqual(reduced.daily[2]['budget_multiplier'], 1.)
        self.assertEqual(reduced.daily[1]['open_exposure_cap'], control.daily[1]['open_exposure_cap'])

    def test_liquidity_slot_is_aggregate_and_open_rejection_has_priority(self):
        stage = fixture(12)
        shape = stage.tape.close.shape
        risk = SimpleNamespace(micro=np.ones(shape, dtype=bool), amount_median=np.full(shape, 1.e6),
                               amount_ratio=np.repeat(.79, stage.stop), micro_width5=np.repeat(.39, stage.stop),
                               micro_relative5=np.repeat(-.01, stage.stop))
        stage.entry_blocked[1, 0] = True
        ranks = [((0, 1, 2), frozenset()) for _ in range(stage.stop)]
        book = replay_budget(stage, 'V2_LIQ_05_10', 60, ranks, risk)
        self.assertAlmostEqual(book.daily[1]['buy_notional'], .005)
        self.assertEqual(book.trades[0]['status'], 'REJECT_UP_OPEN')
        self.assertEqual(book.trades[2]['entry_notional'], 0.)

    def test_liquidity_trims_only_next_open_and_preserves_blocked_lots(self):
        stage = fixture(9)
        shape = stage.tape.close.shape
        risk = SimpleNamespace(micro=np.ones(shape, dtype=bool), amount_median=np.full(shape, 1.e7),
                               amount_ratio=np.r_[np.ones(5), np.repeat(.7, 4)],
                               micro_width5=np.repeat(.35, stage.stop),
                               micro_relative5=np.repeat(-.01, stage.stop))
        stage.exit_blocked[6, :] = True
        ranks = [((0, 1, 2, 3, 4), frozenset()) for _ in range(stage.stop)]
        book = replay_budget(stage, 'V2_LIQ_05_10', 60, ranks, risk)
        self.assertEqual(book.daily[5]['micro_trim_fraction'], 0.)
        self.assertGreater(book.daily[6]['micro_residual_fraction'], 0.)
        self.assertEqual(book.daily[6]['buy_notional'], 0.)
        self.assertGreater(book.daily[7]['micro_trim_fraction'], 0.)
        self.assertAlmostEqual(book.daily[7]['micro_residual_fraction'], 0., places=12)

    def test_micro_cap_survives_nonmicro_buy_fees(self):
        stage = fixture(12, 10)
        micro = np.zeros(stage.tape.close.shape, dtype=bool)
        micro[:, :5] = True
        risk = SimpleNamespace(micro=micro, amount_median=np.full(micro.shape, 1.e7),
                               amount_ratio=np.r_[np.ones(5), np.repeat(.7, 7)],
                               micro_width5=np.repeat(.35, stage.stop),
                               micro_relative5=np.repeat(-.01, stage.stop))
        ranks = [((0, 1, 2, 3, 4), frozenset())] * 5 + [((5, 6, 7, 8, 9), frozenset())] * 7
        book = replay_budget(stage, 'V2_LIQ_05_10', 60, ranks, risk)
        for day in book.daily[6:]:
            self.assertGreater(day['buy_notional'], 0.)
            self.assertLessEqual(day['micro_open_fraction'], .10 + 1e-12)
            self.assertEqual(day['micro_blocked_lots'], 0)

    def test_market_cutoff_prevents_future_mutation_from_affecting_past(self):
        stage = fixture(75, 10)
        tape = stage.tape
        tape.ohlc_valid = tape.volume_positive = np.ones(tape.close.shape, bool)
        tape.amount = np.ones(tape.close.shape) * 100.
        tape.close = np.arange(1, 76.)[:, None] * tape.close
        tape.common_pool_ew_return = np.ones(stage.stop) * .01
        pcts = np.repeat(np.linspace(.10, 1., 10)[None, :], stage.stop, axis=0)
        before = risk_tape(stage, pcts, liquidity=True)
        tape.amount[71:, 0] *= .5
        tape.close[71:] *= .5
        tape.common_pool_ew_return[71:] = -.15
        after = risk_tape(stage, pcts, liquidity=True)
        for field in ('amount_ratio', 'micro_width5', 'micro_relative5', 'ma60_width', 'width3_max',
                      'width5_change', 'index_slope', 'pool_sigma'):
            np.testing.assert_array_equal(getattr(before, field)[:71], getattr(after, field)[:71])
