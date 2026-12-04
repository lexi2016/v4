"""Bounded regression cases for the B1-43 shadow trade and research gates."""

from copy import deepcopy
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo


SPEC = spec_from_file_location("b1_43_forward_s5_rsi", Path(__file__).parents[1] / "ops/b1_43_forward_s5_rsi.py")
FORWARD = module_from_spec(SPEC)
SPEC.loader.exec_module(FORWARD)


def quote(opening=10., close=10., up=False, down=False):
    return {"open": opening, "close": close, "scale": 1., "shift": 0., "limit_known": True,
            "limit_up": up, "limit_down": down, "tradeable": True}


def candidate(code):
    return {"code": code, "rank": 1, "tactics": ["T1"], "amount20": 100_000_000.}


def prior(code="600000.SH"):
    return {"date": 20261202, "ranked_candidates": [candidate(code)], "opening_plan": [candidate(code)],
            "peer_cohort": [code], "morphology_watch": [], "near_t2_watch": [],
            "market": {"market_state": "MID_UP", "kb06": "R1"}}


def advance(account, quotes, last, slot, weak=False):
    return FORWARD.run_account(account, {"data_completeness": "PARTIAL"}, quotes, last,
                               {"weak_two_consecutive_decreases": weak}, 20261202 + slot, slot)


class ForwardTests(unittest.TestCase):
    def test_dplus_one_skips_one_word_up_and_does_not_fill_unknown(self):
        account = FORWARD.new_account(40)
        trade = advance(account, {"600000.SH": quote(up=True)}, prior(), 1)
        self.assertEqual(trade["events"][0]["event"], "buy_blocked_limit_up")
        self.assertEqual(advance(account, {}, prior(), 2)["events"][0]["event"], "quote_or_limit_unconfirmed")
        self.assertEqual(account["nav"], 1_000_000.)

    def test_dplus_one_never_fills_an_unplanned_backup(self):
        plan = prior()
        plan["ranked_candidates"].append(candidate("600001.SH") | {"rank": 11})
        account = FORWARD.new_account(40)
        trade = advance(account, {"600000.SH": quote(up=True), "600001.SH": quote()}, plan, 1)
        self.assertEqual(trade["bought"], 0)
        self.assertEqual({r["code"] for r in trade["events"]}, {"600000.SH"})

    def test_replacement_uses_actual_plan_membership_and_excludes_old_lots(self):
        plan = prior("600002.SH")
        plan["ranked_candidates"] = [candidate(code) | {"rank": rank}
                                     for rank, code in enumerate(("600000.SH", "600001.SH", "600002.SH"), 1)]
        plan["peer_cohort"] = [r["code"] for r in plan["ranked_candidates"]]
        plan["accounts"] = {"40": {"held": [{"code": "600001.SH"}]}}
        book = {"peer_batches": {}, "idle_streak": []}
        log = {"events": [{"code": "600002.SH", "event": "shadow_buy"}],
               "bought": 1, "stale_marks": 0, "prior_nav": 1_000_000.}
        quotes = {code: quote() for code in plan["peer_cohort"]}
        FORWARD.watch_cycle(book, plan, quotes, 20261203, FORWARD.new_account(40), log)
        self.assertEqual(set(book["peer_batches"]["20261202"]["replacements"]), {"600000.SH"})

    def test_slot_full_is_not_an_idle_opportunity(self):
        plan = prior()
        plan["accounts"] = {"40": {"held": [{"code": "600000.SH"}]}}
        plan["opening_plan"] = []
        plan["morphology_watch"] = [candidate("600001.SH")]
        book = {"peer_batches": {}, "idle_streak": [{"date": 20261202}]}
        log = {"events": [], "bought": 0, "stale_marks": 0, "prior_nav": 1_000_000.}
        FORWARD.watch_cycle(book, plan, {"600001.SH": quote(close=11.)}, 20261203, FORWARD.new_account(40), log)
        self.assertEqual(book["idle_streak"], [])

    def test_calendar_blocks_internal_gap_and_allows_missing_trailing_receipt(self):
        owner_dir = Mock()
        repo_calendar = Path(__file__).parents[1] / "contracts"
        shanghai = ZoneInfo("Asia/Shanghai")
        with patch.object(FORWARD, "CALENDAR_CONTRACTS", repo_calendar):
            owner_dir.glob.return_value = [Path(f"a-{d}.json") for d in (20261202, 20261204)]
            with self.assertRaisesRegex(RuntimeError, "GAP:20261203:LATER_RECEIPT:20261204"):
                FORWARD.select_days(None, datetime(2026, 12, 4, 18, tzinfo=shanghai), owner_dir)
            owner_dir.glob.return_value = [Path(f"a-{d}.json") for d in (20261202, 20261203)]
            before, before_meta = FORWARD.select_days(None, datetime(2026, 12, 4, 10, tzinfo=shanghai), owner_dir)
            after, after_meta = FORWARD.select_days(None, datetime(2026, 12, 6, 18, tzinfo=shanghai), owner_dir)
        self.assertEqual(before, [20261202, 20261203])
        self.assertEqual(before, after)
        self.assertEqual(before_meta["waiting_for_owner_receipt"], [])
        self.assertEqual(after_meta["waiting_for_owner_receipt"], [20261204])

    def test_worst_weather_is_cumulative_and_omits_nonnegative_buckets(self):
        self.assertIsNone(FORWARD.worst_weather({"UP": {"pnl_rmb": 0.}}))
        self.assertEqual(FORWARD.worst_weather({"MID": {"pnl_rmb": -3.}, "LOW": {"pnl_rmb": -20.}}),
                         {"bucket": "LOW", "cumulative_pnl_rmb": -20.})

    def test_pending_open_sale_delays_and_retains_cash_settlement(self):
        code = "600000.SH"
        account = FORWARD.new_account(40)
        advance(account, {code: quote()}, prior(), 1)
        held = account["held"][0]
        self.assertAlmostEqual(held["spent"], 98_196.)
        advance(account, {code: quote(close=12.)}, None, 9)
        out = advance(account, {code: quote(close=10.9)}, None, 10, weak=True)
        self.assertEqual(out["exit_signals"][0]["reason"], "BOTH")
        out = advance(account, {code: quote(opening=9.8, close=9.8, down=True)}, None, 11)
        self.assertEqual(out["events"][0]["event"], "sell_delayed_limit_down")
        self.assertEqual(len(account["held"]), 1)
        out = advance(account, {code: quote(opening=11.)}, None, 12)
        self.assertEqual(out["events"][0]["event"], "shadow_sell")
        self.assertAlmostEqual(account["closed"][0]["net_proceeds"], 98_000. * 1.1 * .998)

    def test_t30_uses_signal_not_entry_clock_and_retries_close(self):
        code = "600000.SH"
        account = FORWARD.new_account(60)
        advance(account, {code: quote()}, prior(), 1)
        advance(account, {code: quote(down=True)}, None, 30)
        self.assertEqual(len(account["held"]), 1)
        out = advance(account, {code: quote(close=11.)}, None, 31)
        self.assertEqual(out["events"][0]["phase"], "close")
        self.assertEqual(account["closed"][0]["exit_reason"], "T+30")
        self.assertAlmostEqual(account["closed"][0]["net_proceeds"], 98_000. * 1.1 * .997)

    def test_maturity_distinct_days_drawdown_and_idle_thresholds(self):
        account = FORWARD.new_account(40)
        book = {"residuals": [], "weather": {}, "idle_streak":
                [{"shadow_return": 0., "observation_return": .01} for _ in range(7)]}
        account["closed"] = [{"exit_date": 20260101 + i % 9, "net_pnl": -i, "code": str(i)}
                             for i in range(20)]
        account["drawdown"] = -.12
        out = FORWARD.gates(book, account)
        self.assertEqual(out["mature_sample"]["status"], "COLLECTING")
        self.assertEqual(out["drawdown"]["status"], "YELLOW")
        self.assertEqual(out["idle"]["status"], "TRIGGERED")
        account["closed"][-1]["exit_date"] = 20260110
        account["drawdown"] = -.18
        out = FORWARD.gates(deepcopy(book), account)
        self.assertEqual(out["mature_sample"]["status"], "TRIGGERED")
        self.assertEqual(out["drawdown"]["status"], "RED")
        self.assertEqual(len(out["drawdown"]["top_loss"]), 5)


if __name__ == "__main__":
    unittest.main()
