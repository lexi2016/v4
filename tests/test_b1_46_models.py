from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import b1_46_models as models


class ModelOracle:
    def __init__(self, **settings):
        self.settings = settings
        self._predictors = ()
        self.n_iter_ = settings.get("max_iter", 1)

    def get_params(self):
        return self.settings

    def fit(self, design, target):
        return self

    def predict(self, design):
        return np.arange(len(design), dtype=float)


class B146ModelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules, cls.refs, cls.verdict, cls.bundles = models.verify_dependency_abi()

    def test_signed_dependency_preflight_identity(self):
        self.assertEqual(len(self.bundles), 8)
        self.assertEqual(self.modules[-1].frozen._next_true.__module__, "b133_replay")
        self.assertEqual(self.modules[2]._fold_target.__module__, "b140_models")
        self.assertEqual(self.verdict["fit"]["fit_calls"], 20)
        self.assertEqual(sum(models.FIT_COUNTS.values()), 16)

    def test_raw_cutoff_excludes_candidate_and_peer_exits_and_leaves_all_cross_section(self):
        calendar = np.arange(20220001, 20220081)
        fold = {"year": 2023, "start": 60, "stop": 80, "cutoff": 59, "max_signal": 29}
        day = np.array([0, 0, 0, 60, 60])
        code = np.array([0, 1, 2, 0, 1])
        gross = np.ones((4, len(calendar)), dtype=float)
        gross[:, 0] = [1.13, 1.06, 200.0, 100.0]
        exits = np.full(gross.shape, -1, dtype=int)
        exits[:, 0] = [27, 29, 30, 55]
        valid = exits >= 0
        pool = valid.copy()
        aligned, proof = models._aligned_raw_target(self.modules[2], fold, calendar, code, day,
                                                    (gross, exits, valid, pool))
        pre, known, test, y, _, _ = aligned
        np.testing.assert_array_equal(pre, [0, 1, 2])
        np.testing.assert_array_equal(known, [True, True, False])
        np.testing.assert_array_equal(test, [3, 4])
        np.testing.assert_allclose(y, [1.0, -1.0])
        self.assertEqual(proof["max_peer_exit_date"], calendar[29])
        self.assertEqual(proof["maximum_label_exit_date"], calendar[29])
        self.assertEqual(proof["peer_labels"], 2)
        self.assertEqual(proof["purge_sessions"], calendar[30:60].tolist())
        legacy = self.modules[2]._fold_target(fold, calendar, code, day, (gross, exits, valid, pool))
        self.assertEqual(legacy[-1]["fit_rows"], 3)
        self.assertEqual(legacy[-1]["peer_labels"], 4)
        self.assertEqual(legacy[-1]["max_peer_exit_date"], calendar[55])

    def _design(self):
        return models.Design(np.array([1, 2]), np.array([4]), np.array([[1.], [2.]]),
                             np.array([.2, .5]), np.array([[4.]]), ("ret_5d",),
                             20221120, models.RANK_RECIPE)

    def test_d3_recovery_path_uses_no_fit_and_checks_exact_design(self):
        design = self._design()
        spec = models._fit_spec((models.previous.D3, 2023, "BEAR"), design, {})
        model = ModelOracle()
        bundle = {"spec": spec, "model": model, "smoke": np.array([0.0, 1.0])}
        signed = {"smoke_sha256": models.previous._array_sha(bundle["smoke"]),
                  "prediction_sha256": models.previous._array_sha(np.array([0.0])),
                  "weight_bytes": 2, "weight_sha256": "signed"}
        with patch.object(model, "fit", side_effect=AssertionError("fit forbidden")):
            scores, review = models._recover_d3((2023, "BEAR"), design, {}, signed, bundle)
        np.testing.assert_array_equal(scores, [0.0])
        self.assertEqual(review["fit_calls"], 0)
        wrong = {**bundle, "spec": {**spec, "target_sha256": "different"}}
        with self.assertRaisesRegex(RuntimeError, "SIGNED_D3_EXACT_DESIGN_MISMATCH"):
            models._recover_d3((2023, "BEAR"), design, {}, signed, wrong)

    def test_durable_fit_journal_reloads_without_second_fit(self):
        job = (models.E3, 2023, "BEAR")
        design = self._design()
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            state = ({job: design}, {"max_iter": 1}, directory)
            with patch.object(models, "HistGradientBoostingRegressor", ModelOracle):
                with patch.object(models, "_WORK", (*state, {})):
                    _, prediction, record = models._fit_one(job)
                intent, weight, journal = models.previous._fit_paths(directory, *job)
                self.assertTrue(intent.is_file() and weight.is_file() and journal.is_file())
                self.assertEqual(sha256(weight.read_bytes()).hexdigest(), record["weight_sha256"])
                with patch.object(models, "_WORK", (*state, {job: record})), patch.object(
                        ModelOracle, "fit", side_effect=AssertionError("recovery must not fit")):
                    _, recovered, _ = models._fit_one(job)
                    np.testing.assert_array_equal(recovered, prediction)
                    weight.write_bytes(weight.read_bytes() + b"corrupt")
                    with self.assertRaisesRegex(RuntimeError, "SIGNED_FILE_HASH_INVALID"):
                        models._fit_one(job)


if __name__ == "__main__":
    unittest.main()
