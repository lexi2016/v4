"""Portable synthetic fixtures. Run with python -m unittest -v test_b3_account."""

from datetime import date, timedelta
from math import nan
import unittest

from b3_account import (Candidate, Opening, OPEN_KNOWN, StageAFlags, STAGE_A_PROXY,
                        board_band, known_open_gate, simulate)
from b3_metrics import account_metrics, gate_results, nav_metrics, synergy

A, B, C = "000001.SZ", "600001.SH", "600002.SH"


class MemoryQuotes:
    def __init__(self, openings=None, closings=None, proxy=None, *, forbidden_proxy=False, day_tape=None):
        self.openings = openings or {}
        self.closings = closings or {}
        self.proxy = proxy or {}
        self.forbidden_proxy = forbidden_proxy
        self.day_tape = day_tape or {}
        self.calls = []

    def at_open(self, day, code):
        self.calls.append((day, code, "open"))
        return self.openings.get((day, code), Opening(10., 10., 10.))

    def at_close(self, day, code):
        self.calls.append((day, code, "close"))
        return self.closings.get((day, code), self.day_tape.get((day, code), (12., 8., 10., 1000.))[2])

    def stage_a_flags(self, day, code):
        if self.forbidden_proxy:
            raise AssertionError("OPEN_KNOWN MUST NOT USE POST-CLOSE PROXY FIELDS")
        self.calls.append((day, code, "proxy"))
        return self.proxy.get((day, code), StageAFlags(True, False, False))


def fixture(quotes, signals, *, length=6, horizon=2, slots=2, cost_bp=60, execution=OPEN_KNOWN,
            state="R4", dates=None, start=0):
    days = dates or [(date(2026, 1, 1) + timedelta(n)).isoformat() for n in range(length)]
    return simulate(days, [state] * len(days), quotes, signals, start=start, stop=len(days), states={"R4"},
                    horizon=horizon, slots=slots, cost_bp=cost_bp, execution=execution)


def fills(account):
    return [event for event in account.events if event.status.startswith(("ENTRY_FILLED", "EXIT_FILLED"))]


class KnownOpenTest(unittest.TestCase):
    def test_integer_cent_half_up_and_board_reform(self):
        self.assertEqual(known_open_gate(1.16, 1.05, 10, side="BUY"), "OPEN_AT_OR_ABOVE_LIMIT_UP")
        self.assertEqual(known_open_gate(1.15, 1.05, 10, side="BUY"), "PASS")
        self.assertEqual(known_open_gate(.95, 1.05, 10, side="SELL"), "OPEN_AT_OR_BELOW_LIMIT_DOWN")
        self.assertEqual(board_band("300001.SZ", "2020-08-21"), 10)
        self.assertEqual(board_band("300001.SZ", "2020-08-24"), 20)
        self.assertEqual(board_band("688001.SH", "2020-08-21"), 20)
        self.assertEqual(board_band("830001.BJ", "2026-01-01"), 30)
        self.assertEqual(known_open_gate(10, 10, None, side="BUY"), "UNKNOWN_BOARD_BAND")
        self.assertEqual(known_open_gate(10, nan, 10, side="BUY"), "UNKNOWN_PREV_CLOSE")
        self.assertEqual(known_open_gate(0, 10, 10, side="BUY"), "OPEN_MISSING_NONPOSITIVE_OR_NOT_CENT_EXACT")

    def test_open_limit_buy_stays_rejected_and_never_reads_proxy(self):
        quotes = MemoryQuotes(openings={(1, A): Opening(11., 10., 110.)}, forbidden_proxy=True)
        result = fixture(quotes, {0: (Candidate(A, .8),)})
        self.assertEqual([(e.day, e.status) for e in result.events], [(1, "SKIP_OPEN_AT_LIMIT_UP")])
        self.assertTrue(all(row["nav"] == 1 for row in result.daily))
        self.assertEqual(quotes.calls, [(1, A, "open")])

    def test_opening_fill_independent_of_same_day_high_low_close_volume(self):
        source_a = MemoryQuotes(forbidden_proxy=True, day_tape={(1, A): (11., 9., 10., 1000.)})
        source_b = MemoryQuotes(forbidden_proxy=True, day_tape={(1, A): (30., 4., 6., 0.)})
        signal = {0: (Candidate(A, .8),)}
        x = fixture(source_a, signal, length=2)
        y = fixture(source_b, signal, length=2)
        self.assertEqual(fills(x), fills(y))
        self.assertEqual(x.daily[1]["open_sizing_nav"], y.daily[1]["open_sizing_nav"])
        self.assertNotEqual(x.daily[1]["nav"], y.daily[1]["nav"])
        self.assertEqual(source_b.calls, [(1, A, "open"), (1, A, "close")])

    def test_sell_delayed_for_lower_limit_missing_open_and_missing_exact_previous_close(self):
        q = MemoryQuotes(openings={(3, A): Opening(9., 10., 9.), (4, A): Opening(nan, 9., nan),
                                    (5, A): Opening(8.5, nan, 8.5), (6, A): Opening(8.7, 8.6, 8.7)},
                         closings={(4, A): nan}, forbidden_proxy=True)
        result = fixture(q, {0: (Candidate(A, .8),)}, length=7)
        waits = [(e.day, e.reason) for e in result.events if e.status == "EXIT_DEFERRED"]
        self.assertEqual(waits, [(3, "OPEN_AT_OR_BELOW_LIMIT_DOWN"),
                                 (4, "OPEN_MISSING_NONPOSITIVE_OR_NOT_CENT_EXACT"), (5, "UNKNOWN_PREV_CLOSE")])
        self.assertEqual(result.daily[4]["holdings_value"], result.daily[3]["holdings_value"])
        self.assertEqual(result.daily[4]["missing_close_marks"], 1)
        self.assertEqual(result.daily[5]["held_codes"], (A,))
        self.assertEqual(result.daily[6]["held_codes"], ())
        self.assertEqual(fills(result)[-1].due, 3)
        self.assertEqual(fills(result)[-1].day, 6)
        self.assertEqual(result.counts["SELL_UNKNOWN_PREV_CLOSE_SESSIONS"], 1)
        self.assertLess(max(r["accounting_error"] for r in result.daily), 1e-12)


class AccountTest(unittest.TestCase):
    def test_stage_a_waits_for_clear_after_one_price_down_and_refuses_clear_up(self):
        proxy = {(1, A): StageAFlags(True, False, True), (2, A): StageAFlags(False, False, False)}
        opens = {(1, A): Opening(9., 10., 9.), (2, A): Opening(nan, 10., nan)}
        triggers = {0: (Candidate(A, .8),)}
        stage_a = fixture(MemoryQuotes(openings=opens, proxy=proxy), triggers, execution=STAGE_A_PROXY)
        self.assertEqual([(e.day, e.status) for e in fills(stage_a)], [(3, "ENTRY_FILLED_AFTER_DELAY"), (5, "EXIT_FILLED")])
        self.assertEqual(stage_a.counts["ENTRY_DEFERRED_STAGE_A_PROXY"], 2)
        causal = fixture(MemoryQuotes(openings=opens, forbidden_proxy=True), triggers)
        self.assertEqual(fills(causal)[0].day, 1)
        blocked = fixture(MemoryQuotes(openings=opens, proxy={**proxy, (3, A): StageAFlags(True, True, False)}),
                          triggers, execution=STAGE_A_PROXY)
        self.assertFalse(fills(blocked))
        self.assertEqual(blocked.events[-1].reason, "STAGE_A_ONE_PRICE_UP")
        unavailable = fixture(MemoryQuotes(proxy={(1, A): StageAFlags(False, False, False)}), triggers,
                              execution=STAGE_A_PROXY)
        self.assertEqual(unavailable.counts["ENTRY_DEFERRED_STAGE_A_PROXY"], 0)

    def test_tie_break_slot_priority_and_held_signal_dropped_before_same_open_exit(self):
        result = fixture(MemoryQuotes(), {0: (Candidate(B, .9), Candidate(A, .9), Candidate(C, .7)),
                                          2: (Candidate(A, .99), Candidate(C, .89))}, slots=1)
        self.assertEqual([(e.code, e.day) for e in fills(result) if e.status.startswith("ENTRY")], [(A, 1), (C, 3)])
        self.assertEqual(result.counts["REJECT_NO_SLOT"], 2)
        self.assertTrue(any(e.code == A and e.signal == 2 and e.status == "SKIP_ALREADY_HELD" for e in result.events))

    def test_cash_rejects_full_fee_uses_open_nav_not_previous_close(self):
        quotes = MemoryQuotes(openings={(2, A): Opening(10.5, 10., 20.)}, closings={(1, A): 9.5})
        result = fixture(quotes, {0: (Candidate(A, .8),), 1: (Candidate(B, .8),)}, horizon=4)
        self.assertEqual(result.daily[1]["held_codes"], (A,))
        self.assertGreater(result.daily[2]["open_sizing_nav"], result.daily[1]["nav"])
        self.assertEqual(result.daily[2]["held_codes"], (A,))
        self.assertEqual(result.counts["CASH_REQUESTS"], 2)
        self.assertEqual(result.counts["REJECT_INSUFFICIENT_CASH"], 1)
        self.assertEqual(account_metrics(result)["insufficient_cash_rate"], .5)

    def test_atomic_daily_accounting_and_costs_by_trade(self):
        for cost in (40, 60, 80):
            with self.subTest(cost=cost):
                result = fixture(MemoryQuotes(openings={(3, A): Opening(10.5, 10., 12.)}),
                                 {0: (Candidate(A, .8),), 2: (Candidate(B, .8),)}, cost_bp=cost, slots=1)
                rate = cost / 20000
                ent, exit_, second = fills(result)[:3]
                self.assertAlmostEqual(ent.notional + ent.fee, 1.)
                self.assertAlmostEqual(exit_.notional * rate, exit_.fee)
                self.assertAlmostEqual(second.notional + second.fee, exit_.notional - exit_.fee)
                self.assertAlmostEqual(result.daily[3]["fee"], exit_.fee + second.fee)
                for row in result.daily:
                    self.assertEqual(row["nav"], row["cash"] + row["holdings_value"])
                    self.assertLess(row["accounting_error"], 1e-12)
                    self.assertGreaterEqual(row["cash"], 0.)

    def test_fresh_window_no_carried_signals_and_tail(self):
        result = fixture(MemoryQuotes(), {0: (Candidate(A, .8),), 2: (Candidate(B, .8),), 3: (Candidate(C, .8),)},
                         length=4, start=2)
        self.assertEqual([r["held_codes"] for r in result.daily], [(), (B,)])
        self.assertEqual(result.counts["RIGHT_CENSORED_POSITION"], 1)
        self.assertEqual(result.counts["RIGHT_CENSORED_ENTRY_WINDOW"], 1)
        self.assertEqual(result.daily[0]["nav"], 1.)
        empty = fixture(MemoryQuotes(), {0: (Candidate(A, .8),)}, state="R3")
        summary = account_metrics(empty)
        self.assertIsNone(summary["insufficient_cash_rate"])
        self.assertFalse(gate_results(summary)["gate_cash_rejections_lt_030"])


class RiskAndSynergyTests(unittest.TestCase):
    def test_gate_exact_strictness(self):
        expected = {"cagr": 0, "sharpe": .40, "maxdd": -.25, "annualized_two_way_turnover": 25,
                    "insufficient_cash_rate": .30}
        self.assertEqual(list(gate_results(expected).values()), [False, True, False, True, False])
        with self.assertRaises(ValueError):
            nav_metrics([1., nan])

    def test_same_day_sets_loss_and_static_blend(self):
        prices = MemoryQuotes(closings={(1, A): 12., (2, A): 9., (3, A): 11.})
        trial = fixture(prices, {0: (Candidate(A, .8),)}, length=4, slots=1, horizon=5)
        core = [{"trade_date": row["trade_date"], "nav": nav, "held_codes": hold} for row, nav, hold in
                zip(trial.daily, (1., 1.1, .95, 1.05), ((), (A, B), (B,), (A,)), strict=True)]
        metrics = synergy(trial, core)
        self.assertEqual(metrics["both_empty_days"], 1)
        self.assertEqual(metrics["holdings_jaccard_mean"], .5)
        self.assertEqual(metrics["dualcore_losing_both_loss_days"], 1)
        expected, _, _ = nav_metrics([.8 * core_row["nav"] + .2 * run_row["nav"]
                                      for core_row, run_row in zip(core, trial.daily, strict=True)])
        self.assertAlmostEqual(metrics["static_80_20_maxdd"], expected["maxdd"])
        with self.assertRaises(ValueError):
            synergy(trial, core[1:])


if __name__ == "__main__":
    unittest.main()
