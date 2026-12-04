from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_45_eval as ev
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits


class B145EvalTest(unittest.TestCase):
    def test_rank_preserves_nans_scope_ties_and_raw_columns(self):
        raw = np.array([[1., .3, 1., np.nan], [1., .3, 0., -2.], [5., .3, 1., 2.],
                        [np.nan, .6, 0., 9.], [-8., .6, 1., 3.]])
        day = np.array([3, 3, 3, 4, 4])
        names = ("ret_5d", "breadth_ma60", "tactic_T1", "ret_60d")
        ranked = ev.ranked_design(raw, names, day)
        np.testing.assert_allclose(ranked[:, 0], [.5, .5, 1, np.nan, 1])
        np.testing.assert_array_equal(ranked[:, 1:3], raw[:, 1:3])
        np.testing.assert_allclose(ranked[:, 3], [np.nan, .5, 1, 1, .5])

    def test_exit_inside_embargo_excluded_and_mature_day_min_3(self):
        calendar = np.arange(60)
        day = np.array([0, 0, 0, 0, 2, 2, 2, 6, 10, 40, 41])
        net = np.array([.01, .01, .5, .3, .6, .5, .3, .5, .4, .5, .2])
        exits = np.array([9, 8, 10, 11, 10, 15, -1, 10, 11, 50, 59])
        rows, target, test, receipt = ev.fold_target(
            {"year": 2023, "start": 41, "stop": 60, "cutoff": 40, "max_signal": 10},
            calendar, day, net, exits)
        np.testing.assert_array_equal(rows, [0, 1, 2])
        np.testing.assert_allclose(target, [.5, .5, 1.])
        np.testing.assert_array_equal(test, [10])
        self.assertEqual(receipt["purge_session_count"], 30)
        self.assertEqual(receipt["latest_actual_train_exit"], 10)
        self.assertEqual(receipt["insufficient_daily_label_rows"], 2)

    def test_signal_limit_up_not_a_d_plus_1_label_block(self):
        calendar = np.arange(32)
        true = np.ones((2, 32), dtype=bool)
        buyable = true.copy()
        buyable[1, 1] = False
        price = np.broadcast_to(5.0, true.shape)
        world = SimpleNamespace(calendar=calendar, buyable=buyable, sell_open=true, opened=price, closed=price,
                                scale=np.ones_like(price), shift=np.zeros_like(price))
        day_locked = np.zeros_like(true)
        day_locked[:, 0] = True
        masks = {"one_word_up": day_locked, "one_word_down": np.zeros_like(true), "strict_close_sellable": true}
        pool = np.zeros_like(true)
        pool[:, 0] = True

        modules, _ = ev.verify_dependency_abi()
        replay42 = modules[-1]
        labels = ev.mature_label_paths(world, masks, pool, replay42.frozen._next_true)
        np.testing.assert_array_equal(labels.exits[:, 0], [30, -1])
        np.testing.assert_allclose(labels.gross[:, 0], [1.0, np.nan])
        self.assertTrue(masks["one_word_up"][:, 0].all())

    def test_fusion_treats_score_scales_equally_and_uses_same_day(self):
        d0 = np.array([.4, 22., .8, -1., .4])
        d3 = np.array([100., 1., 4., 2., 200.])
        day = np.array([1, 2, 1, 2, 1])
        result = .5 * ev.percentile(d0, day) + .5 * ev.percentile(d3, day)
        np.testing.assert_allclose(result, [7/12, .75, 2/3, .75, .75])

    def test_split_gain_groups_tactic_dummies(self):
        xv = np.arange(300, dtype=float)
        x = np.column_stack((xv, (xv % 2) == 0, xv > 250))
        y = (xv > 140).astype(float)
        with threadpool_limits(1):
            model = HistGradientBoostingRegressor(max_iter=4, early_stopping=False,
                                                  categorical_features=None).fit(x, y)
        gains = ev.split_gain(model, ("ret_5d", "tactic_T1", "tactic_T2"))
        self.assertEqual({row["feature"] for row in gains}, {"ret_5d", "tactic_id"})
        self.assertAlmostEqual(sum(row["gain_share"] for row in gains), 1.0)
        self.assertEqual(gains[0]["feature"], "ret_5d")

    def test_dsr_uses_33_trials_on_daily_units(self):
        rng = np.random.default_rng(44)
        returns = rng.normal(.001, .015, size=(947, 5))
        historical = np.linspace(-.7, 1.9, num=29)
        context = {"history": [{"sharpe_annualized_252": v} for v in historical], "historical_trial_count": 29,
                   "n_trials_cum": 33, "trial_unit": "fixture", "sources": [], "formula_reference": "fixture"}
        result = ev.deflated_sharpe(returns, context)
        self.assertEqual(result["n_trials_cum"], 33)
        value = returns.mean(axis=0) / returns.std(axis=0, ddof=1)
        self.assertAlmostEqual(result["rows"][0]["daily_sharpe"], value[0])
        self.assertAlmostEqual(result["trial_sharpe_sample_sd_daily"],
                               np.std(np.r_[historical / np.sqrt(252.), value[1:]], ddof=1))
        self.assertTrue(all(0 <= row["dsr"] <= 1 for row in result["rows"]))

    def test_slice_decomposition_matches_total_arithmetic_excess(self):
        returns = np.linspace(-.02, .04, num=20).reshape(4, 5)
        days = np.array([20230103, 20230104, 20240102, 20260105])
        breadth = np.array([.349, .35, .51, .2])
        rows = ev.loss_slices(returns, days, breadth, ev.D3)
        self.assertAlmostEqual(sum(r["arithmetic_excess_vs_d0"] for r in rows["all"]
                                   if r["account"] == ev.D3 and r["sessions"]),
                               sum(returns[:, 3] - returns[:, 0]))
        self.assertEqual(sum(r["sessions"] for r in rows["all"] if r["account"] == ev.D3), 4)

    def test_immutable_weight_archive_and_recovery_smoke(self):
        x = np.arange(180., dtype=float).reshape(-1, 1)
        y = np.linspace(.1, 1., len(x))
        key = (ev.D1, 2023, "ALL")
        jobs = {key: (np.arange(150), y[:150], np.arange(150, len(x)), 20221114)}
        with tempfile.TemporaryDirectory() as pathname:
            directory = Path(pathname)
            cfg = (jobs, {ev.D1: (x, ("ret_5d",))}, {"max_iter": 2, "categorical_features": None}, directory)
            try:
                ev._FIT_CONTEXT = (*cfg, {})
                _, _, initial, record = ev._fit_one(key)
                intent, model, receipt = ev._fit_paths(directory, *key)
                self.assertEqual(sha256(model.read_bytes()).hexdigest(), record["weight_sha256"])
                self.assertEqual(json.loads(intent.read_bytes())["train_rows"], 150)
                ev._FIT_CONTEXT = (*cfg, {key: receipt.read_bytes()})
                _, _, recovered, recovered_receipt = ev._fit_one(key)
                np.testing.assert_array_equal(recovered, initial)
                self.assertEqual(recovered_receipt, record)
                model.write_bytes(model.read_bytes() + b"x")
                with self.assertRaisesRegex(RuntimeError, "RECOVERY_FIT_WEIGHT_CHANGED"):
                    ev._fit_one(key)
            finally:
                ev._FIT_CONTEXT = None


if __name__ == "__main__":
    unittest.main()
