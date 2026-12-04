"""Targeted B1-44 regression contracts."""

from hashlib import sha256
from pathlib import Path
import pickle
from types import SimpleNamespace
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_44_eval as ev


def next_true(mask):
    width = mask.shape[1]
    out = np.minimum.accumulate(np.where(mask, np.arange(width), width)[:, ::-1], axis=1)[:, ::-1]
    return np.where(out == width, -1, out)


class ArchivedPredictor:
    def get_params(self):
        return {}

    def predict(self, x):
        return x[:, 0] * .125

    def fit(self, *_):
        raise AssertionError("Recovery attempted to fit")


class B144EvalTests(unittest.TestCase):
    def test_strict_lock_delays_to_next_open_and_diagnostic_cutoff_does_not_see_it(self):
        shape = (3, 14)
        op = np.full(shape, 100.0)
        op[0, 11] = 105
        close = np.full(shape, 103.0)
        close[2, 10] = 206
        scale = np.ones(shape)
        scale[2, 10:] = 2
        zeros = np.zeros(shape)
        allowed = np.ones(shape, dtype=bool)
        buy, sell, locked_up, locked_down = (allowed.copy(), allowed.copy(),
                                            zeros.astype(bool), zeros.astype(bool))
        locked_down[0, 10] = True
        sell[0, 10] = False
        locked_up[1, 1] = True
        buy[1, 1] = False
        world = SimpleNamespace(opened=op, closed=close, scale=scale, shift=zeros, buyable=buy, sell_open=sell)
        f = dict(one_word_up=locked_up, one_word_down=locked_down, strict_close_sellable=sell)
        paths = ev.build_paths(world, f, allowed, 13, next_true, (10,))[10]
        cutoff = ev.build_paths(world, f, allowed, 10, next_true, (10,))[10]
        self.assertEqual(paths.exits[0, 0], 11)
        self.assertAlmostEqual(paths.gross[0, 0], 1.05)
        self.assertEqual(cutoff.exits[0, 0], -1)
        self.assertEqual(paths.exits[1, 0], -1)
        self.assertAlmostEqual(paths.gross[2, 0], 1.03)
        self.assertFalse(paths.pool[1, 1])

    def test_actual_exit_date_overlap_is_inclusive_and_stock_local(self):
        code = np.array([0, 0, 0, 1, 0])
        day = np.array([1, 4, 5, 5, 8])
        exit_day = np.array([5, 6, 8, 7, 10])
        np.testing.assert_equal(ev.independent_ids(code, day, exit_day), [0, 4, 3])

    def test_peer_pool_is_same_date_and_diagnostic_exits_are_censored(self):
        calendar = np.array([20221226, 20221227, 20221228, 20221229, 20221230, 20230103])
        gross = np.array([[1.08, 1.20, np.nan, np.nan, np.nan, np.nan],
                          [1.02, 1.15, np.nan, np.nan, np.nan, np.nan],
                          [1.01, 1.10, np.nan, np.nan, np.nan, np.nan]])
        exits = np.array([[3, 5, -1, -1, -1, -1], [3, 4, -1, -1, -1, -1], [5, 4, -1, -1, -1, -1]])
        path = ev.Paths(gross, exits, np.isfinite(gross))
        out, day, values = ev.summary_dates(calendar, np.zeros(6), (np.array([0, 1]), np.array([0, 0])),
                                            path, 20221226, 20221230, None)
        self.assertEqual(out["mature_candidates"], 1)
        self.assertEqual(out["independent_trades"], 1)
        self.assertAlmostEqual(day[0], .03)
        np.testing.assert_allclose(values, [.03])

    def test_shared_block_adjustment_keeps_untestable_arm_in_family(self):
        res = ev.moving_block_test(np.column_stack([np.full(40, .01), np.zeros(40), np.full(40, np.nan)]),
                                   ("higher", "equal", "unknown"), draws=99)
        self.assertEqual(res["family_size"], 3)
        self.assertEqual([x["p_raw"] for x in res["rows"]], [.01, 1.0, 1.0])
        self.assertEqual(res["rows"][0]["q_bh_fdr"], .03)
        self.assertEqual(res["rows"][2]["status"], "UNTESTABLE")

    def test_numeric_promotion_uses_literal_thresholds_and_recent_years(self):
        values = {}
        for arm in ev.ACCOUNTS:
            for fee in ev.FEES:
                m = {"calendar_cagr": .28, "calmar": 1.35, "maxdd": -.20,
                     "amount20_median_rmb": 85_000_000}
                values[arm, fee] = {"metrics": {"OOS_2023_2026": m, **{str(y): {"return": .01} for y in ev.YEARS}}}
        values[ev.C1, 40]["metrics"]["OOS_2023_2026"]["calmar"] = 1.314
        values[ev.C2, 40]["metrics"]["2026"]["return"] = 0
        selected = ev.selection(values, {ev.C3: 1, ev.C4: 1})
        self.assertFalse(selected["gates"][ev.C1]["gates"]["calmar40"])
        self.assertFalse(selected["gates"][ev.C2]["gates"]["positive_2025_2026"])
        self.assertEqual(selected["eligible_challengers"], [ev.C3, ev.C4])

    def test_dual_rule_fill_allocates_realized_and_marked_money_once(self):
        dtype = [("event", "i4"), ("exit_idx", "i4"), ("proceeds", "f8"),
                 ("spent", "f8"), ("terminal_mark", "f8")]
        arm = {"trades": np.array([(0, 10, 115, 100, np.nan),
                                  (1, -1, np.nan, 100, 92)], dtype=dtype)}
        out = ev.attribution(arm, np.array([2, 0]), np.array([1, 2]),
                             SimpleNamespace(T={"T1": 2, "T2": 4, "T5": 32, "T6": 64}))
        rows = {r["tactic"]: r for r in out}
        self.assertEqual(rows["T1"]["realized_net_pnl_rmb"], 7.5)
        self.assertEqual(rows["N1"]["realized_net_pnl_rmb"], 7.5)
        self.assertEqual(rows["N2"]["open_mark_pnl_rmb"], -8.0)
        self.assertEqual(sum(row["additive_fill_equivalents"] for row in out), 2)

    def test_recovery_verifies_archived_model_and_does_not_fit(self):
        x = np.arange(12).reshape(4, 3)
        model = ArchivedPredictor()
        transform = {"x_lower": np.zeros(3), "x_upper": np.ones(3), "y_clip": np.arange(2),
                     "standard": {"median": np.zeros(3), "center": np.zeros(3), "scale": np.ones(3)}}
        design = {"x": x, "test_x": x[:2], "test_ids": np.array([12, 13]), "transform": transform, "proof": {}}
        smoke_x = x[[0, 1, 3]]
        names = ("a", "b", "c")
        bundle = {"account": ev.C2, "fold_year": 2023, "model": model, "feature_names": names,
                  "transform": transform, "sklearn": ev.sklearn.__version__,
                  "smoke_x": smoke_x, "smoke_y": model.predict(smoke_x)}
        raw = pickle.dumps(bundle)
        filename = f"{ev.C2}_2023_HGB_WITH_AMT.pkl"
        row = {"file": filename, "bytes": len(raw), "sha256": sha256(raw).hexdigest(),
               "train_rows": 4, "test_rows": 2}
        with TemporaryDirectory() as temp, patch.object(ev, "HistGradientBoostingRegressor", ArchivedPredictor):
            directory = Path(temp)
            file = directory / filename
            file.write_bytes(raw)
            idx, prediction, receipt = ev._recover_one((ev.C2, 2023), (design, names, {}), row, directory)
            self.assertEqual(receipt["fit_calls"], 0)
            self.assertEqual(receipt["prior_fit_calls"], 1)
            np.testing.assert_array_equal(idx, [12, 13])
            np.testing.assert_array_equal(prediction, model.predict(x[:2]))
            self.assertEqual(file.read_bytes(), raw)
            bad = {**row, "test_rows": 3}
            with self.assertRaisesRegex(RuntimeError, "B144_RECOVERY_ROWS_OR_FILENAME_CHANGED"):
                ev._recover_one((ev.C2, 2023), (design, names, {}), bad, directory)


if __name__ == "__main__":
    unittest.main()
