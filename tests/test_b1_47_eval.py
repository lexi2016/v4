"""Directed B1-47 fixtures for accounting, cutoff, and audit edges."""

import sys
from pathlib import Path
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

from b1_47_eval import (ANCHOR, Arm, bh_adjust, fixed_sample_rows, metrics,
                        paired_audit, rank_days, replay)


def fixture():
    codes = np.array(["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"])
    n, s = 6, len(codes)
    history = {"calendar": np.arange(20261201, 20261201 + n),
               "codes": codes, "names": codes, "signal": np.array([0] * s + [2] * s),
               "code": np.tile(np.arange(s), 2), "amount20": np.full(s * 2, 100e6),
               "market_open": np.full((s, n), 10.), "market_close": np.full((s, n), 10.),
               "action_scale": np.ones((s, n)), "action_shift": np.zeros((s, n)),
               "buy_open": np.ones((s, n), bool),
               "exit": {2: np.array([3] * s + [4] * s)},
               "exit_price": {2: np.array([12.] * s + [11.] * s)},
               "early_exit": {2: np.array([2] * s + [4] * s)},
               "early_exit_price": {2: np.array([11.] * s + [12.] * s)},
               "early_trigger": np.array([True] * s + [False] * s),
               "benchmark": {2: np.full(n, .02)}, "benchmark_exit": {2: np.arange(n) + 2},
               "returns": {2: np.full(s * 2, .12)},
               "benchmark_early": np.full(n, .03), "benchmark_early_exit": np.arange(n) + 2,
               "regime": np.ones(n), "market": np.full((n, 8), .18)}
    score = np.tile(np.array([.9, .7, .6, .2]), 2)
    return history, dict(hybrid=score, p_win=score), np.arange(n)


class BookTests(unittest.TestCase):
    def test_portfolio_csv_preserves_generator_rows(self):
        from b1_47_report import _csv

        result = _csv({"row": i, "amount": i + .5} for i in range(2))
        self.assertEqual(result.decode("utf-8-sig").splitlines(), ["row,amount", "0,0.5", "1,1.5"])

    def test_deferred_fixed_open_sale_funds_same_sleeve_next_buys(self):
        market, prediction, days = fixture()
        arm = Arm(2, ANCHOR.head, 3, "FIXED_TH", "ALWAYS")
        ranks = rank_days(market, prediction, arm.head, days)
        book = replay(market, arm, 40, days, ranks, np.zeros(len(days), bool))
        gross = 1.2 * .998 / 1.002
        self.assertEqual(book["filled"].tolist(), [3, 0, 3, 0, 0, 0])
        self.assertAlmostEqual(book["order_value"][2], (500_000. * gross) / 1.002)
        self.assertAlmostEqual(book["nav"][3, 1], 500_000.)
        self.assertEqual(sorted({r[3] for r in book["records"]}), [3, 4])

    def test_no_hindsight_replacement_and_fee_path(self):
        market, prediction, days = fixture()
        market["buy_open"][0, 1] = False
        arm = Arm(2, ANCHOR.head, 3, "FIXED_TH", "ALWAYS")
        ranks = rank_days(market, prediction, arm.head, days)
        first = replay(market, arm, 40, days, ranks, np.zeros(len(days), bool))
        second = replay(market, arm, 60, days, ranks, np.zeros(len(days), bool))
        self.assertEqual(first["pick_rows"][0].tolist(), [0, 1, 2])
        self.assertEqual(first["filled"][0], 2)
        self.assertEqual(first["rejected"][0], 1)
        self.assertNotIn(3, [row for row, _, _ in first["fill_records"]])
        self.assertLess(second["nav"][-1].sum(), first["nav"][-1].sum())

    def test_early_affine_price_ratio_and_design_cutoff(self):
        market, prediction, days = fixture()
        market["action_scale"][:, 2] = 2.
        market["action_shift"][:, 2] = 5.
        arm = Arm(2, ANCHOR.head, 3, "EARLY_STOP_D2", "ALWAYS")
        ranks = rank_days(market, prediction, arm.head, days)
        report = replay(market, arm, 40, days[:3], ranks[:3], np.zeros(3, bool))
        self.assertEqual({rec[3] for rec in report["records"]}, {2})
        self.assertAlmostEqual(report["records"][0][5], 27. / 25. * .998 / 1.002 - 1)
        self.assertEqual(report["filled"].tolist(), [3, 0, 0])
        fixed = replay(market, Arm(2, ANCHOR.head, 3, "FIXED_TH", "ALWAYS"),
                       40, days[:3], ranks[:3], np.zeros(3, bool))
        compact = metrics(fixed, np.ones(3, bool), market["amount20"])
        self.assertEqual(compact["filled_mature_trades"], 0)
        self.assertEqual(compact["terminal_open_trade_count"], 3)
        self.assertIsNone(compact["absolute_win"])

    def test_partial_month_does_not_convert_known_history_missing_to_pending(self):
        market, prediction, _days = fixture()
        market["calendar"] = np.array([20261127, 20261130, 20261201, 20261202, 20261203, 20261204])
        market["market_open"][0, [1, 3]] = np.nan
        market["live_provenance"] = {"status": "PARTIAL"}
        rows = fixed_sample_rows(market, 2, prediction, lambda _row: [], 20261127, 20261203)
        self.assertEqual(rows[0]["maturity_status"], "NO_VERIFIED_D1_OPEN")
        self.assertEqual(rows[4]["maturity_status"], "PENDING_MATURITY")

    def test_static_repair_cannot_rewrite_pre_vintage_scores_or_nav(self):
        from base64 import b64encode
        import zlib
        from b1_47_eval import HORIZONS
        from b1_47_run import _verify_static_prefix, _verify_static_replay

        cal = np.array([20260811, 20260812, 20260813, 20260814])
        axis = {"calendar": cal, "codes": np.array(["a", "b"])}
        old = {**axis, "signal": np.array([0, 1, 2, 2, 3]), "code": np.array([0, 0, 0, 1, 1])}
        new = {**axis, "signal": np.array([0, 1, 2, 3]), "code": np.array([0, 0, 1, 1])}
        cols = ("reg", "p_win", "reg_rank", "win_rank", "hybrid", "stress_probability_cut")
        source = {h: {k: np.array([1., .2, .3, .4, .5]) for k in cols} for h in HORIZONS}
        rescored = {h: {k: np.array([1., .2, .8, .7]) for k in cols} for h in HORIZONS}
        self.assertEqual(_verify_static_prefix(old, new, source, rescored), 2)
        rescored[3]["p_win"][1] = .3
        with self.assertRaisesRegex(RuntimeError, "PAST_PREDICTION_DRIFT"):
            _verify_static_prefix(old, new, source, rescored)

        original_values = np.zeros((4, 72), dtype="<f8")
        after = original_values.copy()
        after[-1, 3] = .1
        axis = {"date": cal.tolist(), "arm": [f"arm-{i}" for i in range(72)]}
        shared = {"return_axis": axis, "design_selection": {"winner_horizon": 3}}
        initial = {**shared, "daily_return_40bp": {
            "shape": [4, 72], "encoding": "base64(zlib(raw))", "dtype": "<f8", "order": "C",
            "encoded": b64encode(zlib.compress(original_values.tobytes())).decode("ascii")}}
        replayed = {**shared, "daily_return_40bp": after}
        self.assertEqual(_verify_static_replay(initial, replayed)["unchanged_daily_sessions"], 2)
        after[1, 3] = .1
        with self.assertRaisesRegex(RuntimeError, "PREENTRY_PORTFOLIO_RETURN_DRIFT"):
            _verify_static_replay(initial, replayed)

    def test_BH_and_bootstrap_single_block_guard(self):
        np.testing.assert_allclose(bh_adjust(np.array([.04, .001, .01])), [.04, .003, .015])
        exact = paired_audit(np.column_stack((np.arange(20), np.arange(20))), 0)
        self.assertEqual(exact["status"], "INSUFFICIENT_SESSIONS")
        full = paired_audit(np.column_stack((np.arange(23), np.arange(23))), 0)
        self.assertEqual(full["raw_p"], [None, 1.])


if __name__ == "__main__":
    unittest.main()
