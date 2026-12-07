import hashlib
from pathlib import Path
import tempfile
import unittest

import numpy as np

from append_daily_prop_qfq import (
    ARCHIVE_RULE, DAY_DTYPE, NEW, OLD, closed_interval_factors, event_bridge,
    event_terms, materialize_symbol, qualification, raw_series, recover_signed_history_prefix, regime,
)


class AppendTest(unittest.TestCase):
    def file(self, root, name, rows, role):
        target = Path(root) / name
        out = np.zeros(len(rows), dtype=DAY_DTYPE)
        for k, (day, price) in enumerate(rows):
            out[k] = (day, price, price + 5, price - 5, price, 8000, 1230, 0)
        blob = out.tobytes()
        target.write_bytes(blob)
        return dict(path=str(target), sha256=hashlib.sha256(blob).hexdigest(), source_role=role)

    def test_current_previous_price_basis_and_cash_event(self):
        with tempfile.TemporaryDirectory() as root:
            archive = self.file(root, "archive.day", [(20261203, 1000)], "archive")
            native = self.file(root, "native.day", [(OLD, 1000)], "native")
            updated = self.file(root, "updated.day", [(OLD, 1000), (NEW, 1000)], "native")
            prior = dict(raw_files=[native, archive], raw_resolution=ARCHIVE_RULE, events=[])
            current = dict(raw_files=[updated, archive], raw_resolution=ARCHIVE_RULE,
                           events=[dict(ex_date=NEW, a=1, b=-1)])
            row, above, error, bridge = materialize_symbol(
                "000001.SZ", current, prior, [20261203, OLD, NEW], "STATIC_NON_ST")
            self.assertIsNone(above)
            self.assertEqual((row["close"], row["raw_close"], error), (10, 10, 0))
            self.assertEqual(row["amount"], 8000)
            self.assertEqual(row["volume"], 1230)
            self.assertEqual(bridge["old_history_to_new_scale"], .9)
            self.assertEqual(bridge["max_factor_bridge_error"], 0)

    def test_chained_theoretical_previous_price_and_right_edge(self):
        factors = closed_interval_factors(np.array([20261201, NEW]), np.array([10., 8.]),
                                          [(20261203, 1., -1.), (NEW, .5, .25)])
        np.testing.assert_allclose(factors, [.475, 1.])
        factors = closed_interval_factors(np.array([20261201]), np.array([10.]), [(OLD, 1., -1.)])
        np.testing.assert_allclose(factors, [.9])
        self.assertEqual(event_bridge(10, [(OLD, 1, -1), (NEW, .5, .25)]), .475)

    def test_archive_priority_and_source_tamper(self):
        with tempfile.TemporaryDirectory() as root:
            archive = self.file(root, "archive.day", [(OLD, 10)], "archive")
            native = self.file(root, "native.day", [(OLD, 20), (NEW, 30)], "native")
            actual = raw_series("000001.SZ", dict(raw_files=[native, archive],
                                raw_resolution=ARCHIVE_RULE), NEW, {})
            self.assertEqual(actual["close"].tolist(), [10, 30])
            with self.assertRaisesRegex(ValueError, "OVERLAP"):
                raw_series("000001.SZ", dict(raw_files=[native, archive]), NEW, {})
            with self.assertRaisesRegex(ValueError, "DATES_OUTSIDE"):
                raw_series("000001.SZ", dict(raw_files=[native]), OLD, {})
            Path(archive["path"]).write_bytes(Path(native["path"]).read_bytes())
            with self.assertRaisesRegex(ValueError, "SHA_MISMATCH"):
                raw_series("000001.SZ", dict(raw_files=[archive]), NEW, {})

    def test_signed_old_prefix_recovery_requires_exact_missing_suffix(self):
        with tempfile.TemporaryDirectory() as root:
            data = self.file(root, "native.day", [(OLD, 20), (NEW, 30)], "native")
            payload = Path(data["path"]).read_bytes()
            prefix = payload[:DAY_DTYPE.itemsize]
            sha = hashlib.sha256(prefix).hexdigest()
            self.assertEqual(recover_signed_history_prefix(payload, sha), prefix)
            with self.assertRaisesRegex(ValueError, "CANNOT_BE_AUTHENTICATED"):
                recover_signed_history_prefix(payload, "a" * 64)
            replacement = self.file(root, "future.day", [(OLD, 20), (20261208, 30)], "native")
            with self.assertRaisesRegex(ValueError, "CANNOT_BE_AUTHENTICATED"):
                recover_signed_history_prefix(Path(replacement["path"]).read_bytes(), sha)

    def test_scope_and_frozen_threshold_boundaries(self):
        self.assertEqual(qualification("688001.SH", 1, 1, 20, "STATIC_NON_ST"), "MARKET_BOARD_EXCLUDED")
        self.assertEqual(qualification("000001.SZ", 1, 0, 20, "STATIC_NON_ST"),
                         "NO_POSITIVE_RAW_VOLUME_AMOUNT")
        self.assertEqual(qualification("000001.SZ", 1, 1, 19, "STATIC_NON_ST"), "OBSERVED_LT20")
        self.assertEqual(qualification("000001.SZ", 1, 1, 20, "STATIC_UNKNOWN"), "STATIC_UNKNOWN")
        self.assertEqual(qualification("000001.SZ", 1, 1, 20, "STATIC_NON_ST"), "ELIGIBLE")
        self.assertEqual([regime(x, .56) for x in [.1999, .20, .3491, .554590, .56]],
                         ["R1", "R2", "R3", "R5", "R4"])
        with self.assertRaisesRegex(ValueError, "D_MINUS_FIVE"):
            regime(.56, np.nan)
        with self.assertRaisesRegex(ValueError, "EVENT_DATE"):
            event_terms({"events": [{"ex_date": NEW, "a": 1, "b": -1}]}, OLD)
        with self.assertRaisesRegex(ValueError, "NOT_POSITIVE"):
            event_bridge(1, [(NEW, 1, -2)])


if __name__ == "__main__":
    unittest.main()
