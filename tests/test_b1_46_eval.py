"""Focused tests with the actual signed engine and synthetic assets. No model fitting."""

from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_46_eval as ev
import b1_46_report as report


class OfflineEvaluation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules, _, cls.signed, _ = ev.verify_dependency_abi()

    def run_fixture(self):
        _, replay39, _, replay40, replay42 = self.modules
        dates = np.array(self.signed["oos_daily_paired_input"]["calendar_dates"])
        n = len(dates)
        k = 3
        timeline = np.arange(n)
        prices = 84. + np.array([.01, .12, -.15])[:, None] * np.minimum(timeline, 70)
        common = np.ones((k, n), dtype=bool)
        down = np.zeros((k, n), dtype=bool)
        down[2, 32] = True
        close = common & ~down
        next_close = replay42.frozen._next_true(close)
        world = SimpleNamespace(calendar=dates, opened=prices, closed=prices, scale=np.ones((k, n)),
                                shift=np.zeros((k, n)), sell_open=common & ~down, buyable=common,
                                next_close=next_close, cap_yi=np.zeros(k))
        stage = SimpleNamespace(labels=np.zeros(n, dtype=np.int8))
        features = {"state": stage.labels, "weakness": np.zeros(n, dtype=bool),
                    "one_word_down": down, "limit_band_known": common, "entry_atr14_norm": np.ones((k, n))}
        events = {"code_idx": np.array([0, 1, 2]), "signal_idx": np.array([2, 2, 2]),
                  "amount20": np.array([60_000_000., 80_000_000., 190_000_000.])}

        def book(order):
            selected = np.zeros(k, dtype=bool)
            selected[order] = True
            return SimpleNamespace(events=events, daily_route_mask=np.ones(n, dtype=np.int8),
                                   pool_eligible=selected, admission=selected, orders={3: np.asarray(order)},
                                   selected_tactic=np.full(k, replay42.engine.T["T1"]),
                                   source=np.ones(k), raw_tactic=np.ones(k))

        books = {ev.E0: book([0, 1]), ev.D3: book([0, 2])}
        barrier = SimpleNamespace(wait=lambda timeout: None)
        ev._REPLAY = (world, stage, books, features, replay39, replay40, replay42, barrier)
        try:
            return dict(ev._replay_job((name, fee)) for name in (ev.E0, ev.D3, ev.E4) for fee in ev.FEES)
        finally:
            ev._REPLAY = None

    def test_literal_sleeves_signed_engine_and_duplicate_median(self):
        result = self.run_fixture()
        proof = ev._book_blend_evidence(result)
        self.assertEqual(proof["capital_per_sleeve_rmb"], 500_000)
        self.assertEqual(proof["cross_sleeve_transfer_count"], 0)
        self.assertEqual(proof["periodic_rebalance_count"], 0)
        for fee in ev.FEES:
            mix = result[ev.E4, fee]
            a, b = (mix["sleeves"][arm] for arm in (ev.E0, ev.D3))
            self.assertEqual(mix["metrics"][ev.OOS]["buys"], 4)
            self.assertEqual(mix["metrics"][ev.OOS]["amount20_median_rmb"], 70_000_000.)
            self.assertNotEqual(mix["metrics"][ev.OOS]["amount20_median_rmb"],
                                (a["amount20_median_rmb"] + b["amount20_median_rmb"]) / 2)
            self.assertTrue(np.array_equal(mix["nav"], a["nav_rmb"] + b["nav_rmb"]))
            self.assertFalse(np.array_equal(mix["returns"],
                                            (result[ev.E0, fee]["returns"] + result[ev.D3, fee]["returns"]) / 2))
            self.assertEqual(mix["execution"]["two_sleeve_same_stock_same_entry_day"], 1)
            self.assertEqual(mix["execution"]["scheduled_limit_open_sells"], 1)
            self.assertAlmostEqual(mix["metrics"][ev.OOS]["mean_occupied_slot_fraction"],
                                   float((a["slots"] + b["slots"]).mean()) / 20)

    def test_engine_start_scope_restores_after_exception(self):
        engine = self.modules[-1].engine
        with self.assertRaisesRegex(ValueError, "fixture"):
            with ev._initial_capital(engine, ev.SLEEVE_INITIAL):
                self.assertEqual(engine.INITIAL, 500_000.)
                raise ValueError("fixture")
        self.assertEqual(engine.INITIAL, 1_000_000.)

    def test_regime_slice_uses_exact_threshold_and_close_day_compounding(self):
        ret = np.tile(np.array([.10, -.30, -.10, .20])[:, None], (1, 5))
        day = np.array([20230103, 20230104, 20230105, 20230106])
        breadth = np.array([.34, .35, .34, .35])
        x = ev.regime_slices({40: ret}, day, breadth)["rows"]
        bear, non = (next(r for r in x if r["account"] == "E0" and r["year"] == 2023 and r["regime"] == label)
                     for label in ("BEAR", "NON_BEAR"))
        self.assertEqual((bear["sessions"], non["sessions"]), (2, 2))
        self.assertAlmostEqual(bear["compounded_return"], -.01)
        self.assertAlmostEqual(bear["maxdd_on_slice_sessions"], -.10)
        self.assertAlmostEqual(non["compounded_return"], -.16)
        self.assertAlmostEqual(non["maxdd_on_slice_sessions"], -.30)

    def test_dsr_uses_33_prior_and_4_new_trials(self):
        history = json.loads((Path(__file__).resolve().parents[2] / "evidence/DSR_HISTORY.json").read_bytes())
        pair = np.random.default_rng(19).normal(0, .004, size=(30, 5))
        report = ev.deflated_sharpe(pair, history)
        self.assertEqual(report["n_trials_cum"], 37)
        self.assertEqual(len(report["rows"]), 5)
        self.assertTrue(all(0 < r["dsr"] < 1 for r in report["rows"]))
        with self.assertRaisesRegex(RuntimeError, "CUMULATIVE_TRIAL_COUNT"):
            ev.deflated_sharpe(pair, history | {"n_trials_cum": 36})

    def test_reporting_preserves_four_hashes_and_e4_rank_is_na(self):
        actual = self.run_fixture()
        fake = {(name, fee): actual[ev.E4 if name == ev.E4 else ev.E0, fee]
                for name in ev.ACCOUNTS for fee in ev.FEES}
        y = np.array(self.signed["oos_daily_paired_input"]["calendar_dates"])
        b = np.resize(np.array([.35, .34]), len(y))
        prepared = {"day": np.array([1, 1, 1, 3, 3, 3]), "code": np.tile(np.arange(3), 2),
                    "net": np.arange(6, dtype=float) / 10, "calendar": y, "breadth": b,
                    "scores": {a: np.arange(6, dtype=float) / 11 for a in ev.SCORING}}
        ranking = ev._rank_quality(prepared, self.modules[0])
        self.assertIsNone(ranking[ev.E4][ev.OOS + ":ALL"]["corr_vs_core"]["daily_mean"])
        self.assertEqual(ranking[ev.E4][ev.OOS + ":ALL"]["sleeve_ranking_refs"], [ev.E0, ev.D3])
        data = {
            "account_labels": ev.LONG_NAMES,
            "accounts": {a: {"fees": {str(f): fake[a, f]["metrics"] for f in ev.FEES},
                             "execution": {str(f): fake[a, f]["execution"] for f in ev.FEES}} for a in ev.ACCOUNTS},
            "dsr": {"rows": [{"account": a, "dsr": .5, "daily_sharpe": .01, "pearson_kurtosis": 3., "skewness": 0.}
                            for a in ev.ACCOUNTS], "n_trials_cum": 37},
            "bh_fdr": {"rows": [{"member": a, "p_raw": .5, "q_bh_fdr": .5} for a in ev.ACCOUNTS[1:]]},
            "promotion": ev.promotion(fake, {"promotion": {}}), "rank_quality": ranking,
            "feature_importance": {"summary": [], "per_fold": []},
            "regime_slices": ev.regime_slices({f: np.column_stack([fake[a, f]["returns"] for a in ev.ACCOUNTS])
                                               for f in ev.FEES}, y, b),
        }
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            receipt = report.build(data, folder)
            self.assertEqual([row["name"] for row in receipt], list(report.ORIGINALS))
            brief = (folder / report.ORIGINALS[-1]).read_text()
            for row in receipt:
                file = folder / row["name"]
                self.assertEqual(row["sha256"], sha256(file.read_bytes()).hexdigest())
                self.assertEqual(row["bytes"], file.stat().st_size)
                self.assertEqual(row["sha256"] in brief, row["name"] != report.ORIGINALS[-1])
            self.assertEqual(receipt, report.build(data, folder))


if __name__ == "__main__":
    unittest.main()
