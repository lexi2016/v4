"""Synthetic strict-account checks and parity against the pinned R06 price formula."""

from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from whitebox_account import Book, stats
from whitebox_model import PRICE, make_design, selection_plan

from r07_account import BASELINE, GRID, blend, replay_control
from r07_pipeline import ranked_days, selection
from run_r07 import load_pinned_module

FROZEN_CHECKPOINT = None


def fixture(days=24, codes=10):
    shape = days, codes
    missing = np.zeros(shape, dtype=bool)
    known = ~missing
    dates = np.datetime64('2008-01-02') + np.arange(days)
    tape = SimpleNamespace(days=dates, codes=np.array([f'A{i:03d}' for i in range(codes)]),
                           open=np.ones(shape), close=np.ones(shape), common_pool=known.copy())
    flags = SimpleNamespace(confirmed_bar=known, known_suspended=missing.copy(),
                            close_blocked=missing.copy(), close_unknown=missing.copy(),
                            limit_up_feature=np.zeros(shape))
    return SimpleNamespace(tape=tape, start=0, stop=days, raw_regimes=np.repeat('R1', days),
                           missing=missing, legacy_limit=flags, entry_blocked=missing.copy(),
                           entry_unknown=missing.copy(), exit_blocked=missing.copy(), industry={})


def run(stage, gate='G2_DEFENSIVE', duration='H10_BASE', *, cost=60, picks=None, top20=frozenset()):
    ranks = tuple((picks.get(d, ()) if picks is not None else (0, 1, 2, 3, 4), top20)
                  for d in range(stage.stop))
    return replay_control(stage, f'{gate}__{duration}', cost, ranks)


class AccountTests(unittest.TestCase):
    def test_signal_regime_applies_at_next_open_and_r5_seeks_flat(self):
        stage = fixture()
        stage.raw_regimes[1:3] = 'R5'
        book = run(stage)
        self.assertGreater(book.daily[1]['holdings_value'], 0)
        self.assertEqual(book.daily[2]['open_exposure_cap'], 0)
        self.assertEqual(book.daily[2]['holdings_value'], 0)
        self.assertGreater(book.daily[2]['sell_notional'], 0)
        self.assertEqual(book.daily[2]['buy_notional'], 0.)
        self.assertGreater(book.daily[4]['buy_notional'], 0.)

    def test_marked_residual_records_freeze_and_clears_at_first_open(self):
        stage = fixture()
        stage.raw_regimes[1:3] = 'R5'
        stage.exit_blocked[2, 0] = True
        book = run(stage)
        first = book.daily[2]
        self.assertGreater(first['open_cap_residual_fraction'], 0.)
        self.assertEqual(first['cap_breach_opens'], 1)
        self.assertEqual(first['blocked_sell_freeze_opens'], 1)
        self.assertEqual(first['buy_notional'], 0.)
        self.assertEqual(book.daily[3]['holdings_value'], 0.)

    def test_blocked_expiry_below_cap_does_not_freeze_valid_seats(self):
        stage = fixture()
        stage.exit_blocked[11, 0] = True
        book = run(stage, picks={0: (0,), 10: (1, 2, 3, 4, 5)})
        self.assertEqual(book.daily[11]['blocked_expiry_lots'], 1)
        self.assertEqual(book.daily[11]['open_cap_residual_fraction'], 0.)
        self.assertGreater(book.daily[11]['buy_notional'], 0.)
        self.assertEqual(sum(row['entry_date'] == str(stage.tape.days[11]) for row in book.trades), 4)

    def test_partial_trim_obeys_net_fee_cap_and_full_lot_return(self):
        stage = fixture()
        stage.raw_regimes[3:6] = 'R3'
        stage.tape.open[4:, :5] = 8.
        stage.tape.close[4:, :5] = 8.
        book = run(stage, picks={0: (0, 1, 2, 3, 4)})
        trim = book.daily[4]
        self.assertGreater(trim['cap_trim_events'], 0)
        self.assertAlmostEqual(trim['open_invested_fraction'], .3, places=11)
        self.assertEqual(trim['buy_notional'], 0.)
        self.assertEqual(stats(book)['closed_trades'], 5)
        for trade in book.trades:
            self.assertAlmostEqual(trade['net_return'], 8 * (1 - .003) / (1 + .003) - 1)

    def test_unknown_up_open_and_missing_do_not_refill(self):
        stage = fixture()
        stage.entry_blocked[1, 0] = True
        stage.entry_unknown[1, 1] = True
        stage.missing[1, 2] = True
        book = run(stage, picks={0: (0, 1, 2, 3, 4)})
        self.assertEqual([row['status'] for row in book.trades[:3]],
                         ['REJECT_UP_OPEN', 'REJECT_UNKNOWN_OPEN', 'REJECT_MISSING_OR_SUSPENDED_OPEN'])
        self.assertEqual(stats(book)['filled_trades'], 2)

    def test_h10_and_h15_expire_on_matching_open(self):
        stage = fixture()
        for duration, expiry in (('H10_BASE', 11), ('H15_SLOW', 16)):
            with self.subTest(duration=duration):
                book = run(stage, duration=duration, picks={0: (0,)})
                self.assertEqual(book.trades[0]['exit_date'], str(stage.tape.days[expiry]))
                self.assertAlmostEqual(book.trades[0]['net_return'], (1 - .003) / (1 + .003) - 1)

    def test_buffer_extends_exactly_once_and_obeys_actual_delayed_open(self):
        stage = fixture()
        stage.exit_blocked[21, 0] = True
        stage.tape.open[22, 0] = 1.25
        book = run(stage, duration='H10_BUF20', picks={0: (0,)}, top20={0})
        trade, = book.trades
        self.assertEqual(trade['buffer_signal'], str(stage.tape.days[10]))
        self.assertEqual(trade['buffer_deferred_exit'], str(stage.tape.days[21]))
        self.assertEqual(trade['exit_date'], str(stage.tape.days[22]))
        self.assertEqual(trade['delayed_exit_sessions'], 1)
        self.assertAlmostEqual(trade['net_return'], 1.25 * (1 - .003) / (1 + .003) - 1)
        self.assertEqual(sum(day['buffer_extensions'] for day in book.daily), 1)

    def test_buffer_refuses_ineligible_close_flags_and_ranks(self):
        for field, value in (('known_suspended', True), ('close_blocked', True), ('close_unknown', True),
                             ('confirmed_bar', False), ('limit_up_feature', 1.), ('limit_up_feature', np.nan),
                             (None, None)):
            with self.subTest(field=field, value=value):
                stage = fixture()
                if field is not None:
                    getattr(stage.legacy_limit, field)[10, 0] = value
                book = run(stage, duration='H10_BUF20', picks={0: (0,)}, top20={0} if field else set())
                self.assertNotIn('buffer_signal', book.trades[0])
                self.assertEqual(book.trades[0]['exit_date'], str(stage.tape.days[11]))

    def test_cap_takes_precedence_over_buffer(self):
        stage = fixture()
        stage.raw_regimes[10] = 'R5'
        book = run(stage, duration='H10_BUF20', picks={0: (0,)}, top20={0})
        self.assertEqual(book.daily[11]['buffer_extensions'], 1)
        self.assertEqual(book.daily[11]['buffer_cap_trim_events'], 1)
        self.assertEqual(book.trades[0]['exit_date'], str(stage.tape.days[11]))

    def test_costs_use_full_round_trip_on_same_open_flows(self):
        stage = fixture()
        for cost, rate in ((40, .002), (60, .003)):
            book = run(stage, cost=cost, picks={0: (1,)})
            entry, = book.trades
            self.assertAlmostEqual(entry['entry_fee'], entry['entry_notional'] * rate)
            self.assertAlmostEqual(entry['exit_fee'], entry['exit_notional'] * rate)

    def test_blend_starts_half_each_and_weights_drift_without_transfer(self):
        def row(i, nav, cash, held, buy=0., sell=0.):
            return dict(trade_date=str(i), market_regime='R1', cost_bp=60, nav=nav, cash=cash,
                        holdings_value=held, buy_notional=buy, sell_notional=sell, fee=0.,
                        reconciliation_error=0., positions=int(bool(held)), stale_marks=0)
        equity = Book([row(0, 2., 0., 2.), row(1, 4., 0., 4., buy=.1)], [])
        cash = Book([row(0, 1., 1., 0.), row(1, 1., 1., 0.)], [])
        book = blend(equity, cash)
        self.assertEqual([day['nav'] for day in book.daily], [1.5, 2.5])
        self.assertAlmostEqual(book.daily[1]['holdings_value'] / book.daily[1]['nav'], .8)
        self.assertAlmostEqual(book.daily[1]['daily_return'], 2.5 / 1.5 - 1)
        self.assertAlmostEqual(book.daily[1]['two_way_turnover'], .05 / 1.5)


class LockedLogicTests(unittest.TestCase):
    def test_frozen_formula_and_top_twenty_use_full_d_qualification(self):
        stage = fixture(days=3, codes=12)
        shape = stage.tape.close.shape
        stage.tape.ohlc_valid = np.ones(shape, dtype=bool)
        stage.tape.volume_positive = np.ones(shape, dtype=bool)
        rng = np.random.default_rng(7)
        features = {key: rng.normal(size=shape).astype(np.float32) for key in set(PRICE)}
        features['WHITE_BIAS'][1, :3] = np.nan
        self.assertIsNotNone(FROZEN_CHECKPOINT, 'inject the validated R06 checkpoint before running this suite')
        design = make_design(stage, features)
        for index, model in enumerate((*FROZEN_CHECKPOINT['fold_models'], FROZEN_CHECKPOINT['refit']), 1):
            with self.subTest(model=index):
                ranked, coverage = ranked_days(design, model, 0, 3)
                oracle = selection_plan(design, model, 0, 3)
                self.assertEqual(tuple((picks,) for picks, _ in ranked), oracle)
                self.assertEqual(coverage, [12, 9, 12])
                self.assertEqual([len(top) for _, top in ranked], [2, 1, 2])
                self.assertTrue(all(top <= set(picks) for picks, top in ranked))

    def test_selection_gate_and_fallback_use_is_dd_then_locked_ties(self):
        baseline = dict(sharpe=.2944150834, maxdd=-.5286589617, calmar=.1, p5=-.1)
        cards = dict.fromkeys(GRID, dict(sharpe=.1, maxdd=-.49, calmar=.1, p5=-.1))
        cards[BASELINE] = baseline
        passing = sorted(GRID)[:2]
        for arm in passing:
            cards[arm] = dict(sharpe=.3, maxdd=-.5586589617, calmar=.1, p5=-.1)
        self.assertEqual(selection(cards)['selected_arm'], passing[0])
        cards[passing[0]] = dict(sharpe=.5, maxdd=-.6, calmar=.1, p5=-.1)
        cards[passing[1]] = dict(sharpe=.2944150834, maxdd=-.55, calmar=.1, p5=-.1)
        picked = selection(cards)
        self.assertEqual(picked['verdict'], 'RETAIN_V4_DUALCORE')
        self.assertEqual(picked['blend_whitebox_arm'], passing[1])
        self.assertIsNone(picked['selected_arm'])

    def test_pinned_loader_refuses_changed_file_before_execution(self):
        path = Path(__file__).resolve()
        with self.assertRaisesRegex(ValueError, 'SOURCE_PIN_MISMATCH'):
            load_pinned_module('untrusted_r07_test_source', path, '0' * 64)
