"""Deterministic fixtures for the W3 one-session book extension."""
from fractions import Fraction
from types import SimpleNamespace
import unittest

import numpy as np

import w3_r05_book as w3


def confirmation(values):
    return values.copy()


def initial():
    return w3.ExecutionTape(
        np.array(["2026-12-03", w3.ANCHOR], dtype="datetime64[D]"),
        np.array(["ABC", "DEF", "NOP"]), np.array([1, 1]), np.array([1, 1]),
        np.array([[10., 20., 30.], [10., 20., 31.]]),
        np.array([[10., 20., 30.], [10., 20., 32.]]),
        np.ones((2, 3), dtype=bool), np.zeros((2, 3), dtype=bool), np.zeros((2, 3), dtype=bool),
    )


def bar(code, price, *, volume=100, date=w3.DAY):
    return {"ts_code": code, "trade_date": date, "open": price, "close": price,
            "raw_open": price, "raw_close": price, "raw_high": price, "raw_low": price,
            "volume": volume, "qfq_relative_factor": 1.0}


class QuoteBridgeTest(unittest.TestCase):
    def test_scale_division_reclassifies_raw_one_price_move(self):
        tape = initial()
        extended, witness = w3.append_execution_day(tape, [bar("ABC", 9.9), bar("DEF", 19.)],
                                                   {"ABC": .9}, 1, confirmation)
        np.testing.assert_array_equal(tape.op, extended.op[:-1])
        np.testing.assert_array_equal(tape.cl, extended.cl[:-1])
        self.assertAlmostEqual(11., extended.op[-1, 0])
        self.assertTrue(extended.up[-1, 0])
        self.assertTrue(extended.down[-1, 1])
        self.assertFalse(extended.tradable[-1, 2])
        self.assertTrue(np.isnan(extended.cl[-1, 2]))
        self.assertEqual(witness["bridge_codes_available_in_w2_tape"], ["ABC"])

    def test_duplicate_date_bad_scale_and_regime_rewrite_fail_closed(self):
        tape = initial()
        for quotes in ([bar("ABC", 10), bar("ABC", 11)], [bar("ABC", 10, date=w3.ANCHOR)]):
            with self.subTest(quotes=quotes), self.assertRaises(ValueError):
                w3.append_execution_day(tape, quotes, {}, 1, confirmation)
        with self.assertRaisesRegex(ValueError, "historical confirmations"):
            w3.append_execution_day(tape, [], {}, 1, lambda r: r + 1)
        for ratio in ("0", "-2", "nan"):
            with self.subTest(ratio=ratio), self.assertRaises(ValueError):
                w3.load_bridge([{"ts_code": "ABC", "effective_date": w3.DAY,
                                 "old_history_to_new_scale": ratio, "new_qfq_factor_today": "1"}])

    def test_held_lot_without_current_quote_carries_mark_not_fake_trade(self):
        extended, _ = w3.append_execution_day(initial(), [bar("ABC", 10)], {}, 1, confirmation)
        event = {"leg": "PFT", "signal_date": "2026-12-02", "entry_date": "2026-12-03",
                 "code": "NOP", "holding_sessions": 5, "entry_notional": Fraction(15),
                 "entry_fee": Fraction(0)}
        lots = w3.reconstruct_positions([event], extended, w3.DAY)
        self.assertEqual(lots[0]["shares"], Fraction(1, 2))
        self.assertEqual(lots[0]["market_value"], Fraction(16))
        self.assertEqual(lots[0]["sessions_until_due"], 3)
        self.assertFalse(lots[0]["current_close_quote_observed"])


class CashFlowTest(unittest.TestCase):
    def test_crossed_cost_and_unexpired_exit_guard(self):
        fixed = "2026-12-03"
        buys = [dict(leg=leg, code=f"{leg}{i}", signal_date=w3.ANCHOR,
                     scheduled_entry=w3.DAY, status="REJECTED_BUY_NO_CAPACITY_OR_CASH")
                for i in range(5) for leg in w3.LOT_HORIZON]
        buys[0] |= {"entry_date": w3.DAY, "entry_notional": Fraction(1, 5), "entry_fee": Fraction(0),
                    "status": "RIGHT_CENSORED_EXIT"}
        sell = dict(leg="PFT", code=buys[0]["code"], signal_date=fixed,
                    scheduled_entry=w3.ANCHOR, entry_date=w3.ANCHOR,
                    exit_date=w3.DAY, exit_notional=Fraction(3, 10), exit_fee=Fraction(3, 10000))
        daily = {"buy_notional": 0., "sell_notional": .1, "fee": .0003, "gross_fee": .0015,
                 "fee_savings": .0012, "fee_savings_bp": 12., "nav": 1.0997, "cash": .5997,
                 "holdings_value": .5, "accounting_error": 0.}
        old = {"nav": 1., "cash": .5}
        due = {w3.lot_key(sell)}
        res = w3.validate_day_flows(daily, old, [*buys, sell], due)
        self.assertEqual(res["actual_entries_by_leg"], {"B1": 1, "PFT": 0})
        self.assertEqual(res["actual_exits_by_leg"], {"B1": 0, "PFT": 1})
        self.assertAlmostEqual(res["same_code_netting_details"][0]["crossed_notional"], .2)
        self.assertAlmostEqual(res["net_exit_proceeds_after_allocated_fee"], .2997)
        with self.assertRaisesRegex(ValueError, "Unexpired W2 lots"):
            w3.validate_day_flows(daily, old, [*buys, sell], set())



    def test_same_leg_rollover_is_excluded_from_cross_leg_savings(self):
        attempts = [dict(leg=leg, code=f"{leg}{i}", signal_date=w3.ANCHOR,
                         scheduled_entry=w3.DAY, status="REJECTED_BUY_NO_CAPACITY_OR_CASH")
                    for leg in w3.LOT_HORIZON for i in range(5)]
        attempts[0] |= {"entry_date": w3.DAY, "entry_notional": Fraction(1, 5), "entry_fee": Fraction(0),
                        "status": "RIGHT_CENSORED_EXIT"}
        rollover = dict(leg="B1", code=attempts[0]["code"], signal_date="2026-11-20",
                        scheduled_entry="2026-11-23", entry_date="2026-11-23",
                        exit_date=w3.DAY, exit_notional=Fraction(3, 10), exit_fee=Fraction(3, 10000))
        daily = {"buy_notional": 0., "sell_notional": .1, "fee": .0003, "gross_fee": .0003,
                 "fee_savings": 0., "fee_savings_bp": 0., "nav": 1.0997, "cash": .5997,
                 "holdings_value": .5, "accounting_error": 0.}
        result = w3.validate_day_flows(daily, {"nav": 1., "cash": .5},
                                       [*attempts, rollover], {w3.lot_key(rollover)})
        self.assertAlmostEqual(result["netting_within_legs_notional"], .2)
        self.assertEqual(result["netting_fee_saved"], 0.)
        self.assertEqual(result["same_code_netting_details"][0]["crossed_notional"], 0.)


class B1SleeveTest(unittest.TestCase):
    def test_pandas_csv_rank_is_exact_integral(self):
        self.assertEqual(w3.exact_rank("1.0"), 1)
        self.assertEqual(w3.exact_rank("42"), 42)
        for bad in ("1.5", "-1", "NaN", ""):
            with self.subTest(rank=bad), self.assertRaises(ValueError):
                w3.exact_rank(bad)

    def test_excludes_all_owned_names_and_counts_only_next_slot_retained_lots(self):
        tape = SimpleNamespace(days=np.array([f"2026-11-{d:02d}" for d in range(1, 21)], dtype="datetime64[D]"))
        portfolio = [
            {"leg": "B1", "entry_date": "2026-11-01", "sessions_until_due": -9, "code": "DUE"},
            {"leg": "B1", "entry_date": "2026-11-11", "sessions_until_due": 2, "code": "RETAIN"},
            {"leg": "B1", "entry_date": "2026-11-18", "sessions_until_due": 8, "code": "OTHER"},
            {"leg": "PFT", "entry_date": "2026-11-11", "sessions_until_due": 2, "code": "PFT_ONLY"},
        ]
        ranked = ["RETAIN", "NEW_1", "OTHER", "PFT_ONLY", "DUE", "NEW_2", "NEW_3", "NEW_4"]
        res = w3.pick_b1(ranked, portfolio, 0, tape, 0, 5)
        self.assertEqual(res["slot_capacity_before_open_execution"], 4)
        self.assertEqual(res["slot_lots_due_next_or_overdue"], ["DUE"])
        self.assertEqual(res["ordered_candidate_codes"], ["NEW_1", "PFT_ONLY", "NEW_2", "NEW_3"])



class DualcoreNextSlotTest(unittest.TestCase):
    def test_pft_can_overlap_staggered_positions_and_capacity_stays_causal(self):
        rows = [{"code": "HELD", "leg": "PFT", "sessions_until_due": "2"},
                {"code": "STALE", "leg": "PFT", "sessions_until_due": "-4"},
                {"code": "RETAIN", "leg": "PFT", "sessions_until_due": "6"}]
        slot = w3.slot_from_sessions_until_due(rows, "PFT", 5, 1193, 5,
                                             ["HELD", "STALE", "X", "Y", "Z"], False)
        self.assertEqual(slot["next_slot_index_zero_based"], 3)
        self.assertEqual(slot["slots_available_before_next_open"], 4)
        self.assertEqual(slot["candidate_codes"], ["HELD", "STALE", "X", "Y"])
        self.assertEqual(slot["due_or_overdue_in_next_slot"], ["STALE"])
        self.assertEqual(slot["retained_not_due_in_next_slot"], ["RETAIN"])
        self.assertEqual(slot["selected_codes_already_held_in_same_leg_other_cohorts"], ["HELD", "STALE"])


if __name__ == "__main__":
    unittest.main()
