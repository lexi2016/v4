import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np


class AccountTests(unittest.TestCase):
    def replay(self, plan, *, blocked=(), unknown=(), exit_blocked=(), opens=None, closed=None, horizon=1):
        from whitebox_account import replay

        prices = np.full((5, 3), 10.) if opens is None else np.asarray(opens, dtype=float)
        close = prices.copy() if closed is None else np.asarray(closed, dtype=float)
        arrays = [np.zeros_like(prices, dtype=bool) for _ in range(3)]
        for mask, keys in zip(arrays, (blocked, unknown, exit_blocked), strict=True):
            for key in keys:
                mask[key] = True
        view = SimpleNamespace(
            tape=SimpleNamespace(open=prices, close=close,
                                 codes=np.array(['000001.SZ', '000002.SZ', '000003.SZ']),
                                 days=np.arange(np.datetime64('2021-01-01'), np.datetime64('2021-01-06'))),
            entry_blocked=arrays[0], entry_unknown=arrays[1], exit_blocked=arrays[2],
            confirmed=np.ones(5, dtype=int), raw_regimes=np.array(['R1'] * 5),
            start=0, stop=5,
        )
        days = [[()] for _ in range(5)]
        for i, orders in plan.items():
            days[i] = [orders]
        return replay(view, 'test', 60, tuple(days), ('WHITEBOX',), (horizon,))

    def test_cost_once_h1_next_session_and_mark(self):
        book = self.replay({0: (0,)}, closed=[[10]*3, [12, 10, 10], [10]*3, [10]*3, [10]*3])
        trade = book.trades[0]
        self.assertEqual(trade['exit_date'], '2021-01-03')
        self.assertAlmostEqual(trade['net_return'], .997 / 1.003 - 1)
        self.assertGreater(book.daily[1]['nav'], 1)
        self.assertAlmostEqual(sum(x['fee'] for x in book.daily), .2 / 1.003 * .006)

    def test_rejection_does_not_promote_or_reallocate(self):
        book = self.replay({0: (0, 1)}, blocked=((1, 0),))
        self.assertEqual([x['status'] for x in book.trades], ['REJECT_UP_OPEN', 'CLOSED'])
        self.assertAlmostEqual(book.trades[1]['entry_notional'], .2 / 1.003)
        self.assertEqual(book.daily[1]['positions'], 1)

    def test_ambiguous_entry_is_not_a_fill(self):
        book = self.replay({0: (0,)}, unknown=((1, 0),))
        self.assertEqual(book.trades[0]['status'], 'REJECT_UNKNOWN_OPEN')
        self.assertEqual(book.daily[-1]['nav'], 1)

    def test_slot_pending_and_boundary_open_lot(self):
        book = self.replay({0: (0,), 3: (1,)}, exit_blocked=((2, 0), (3, 0), (4, 0)))
        self.assertEqual([x['status'] for x in book.trades], ['UNRESOLVED_EXIT_PENDING', 'UNRESOLVED_HORIZON'])
        self.assertEqual(book.trades[0]['delayed_exit_sessions'], 3)
        self.assertEqual(book.daily[-1]['positions'], 2)
        self.assertIsNone(book.trades[0]['net_return'])


class IsolationTests(unittest.TestCase):
    def test_attempt_claim_exclusive(self):
        from whitebox_data import claim_once, digest

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / 'manifest.json'
            manifest.write_text('{}')
            custody = root / 'custody.json'
            from whitebox_data import write_json
            write_json(custody, {'status': 'AUTHORIZED', 'lock_sha256': 'a' * 64,
                                 'manifest_sha256': digest(manifest), 'attempt': 1})
            claim_once(custody, manifest, 'a' * 64)
            with self.assertRaises(FileExistsError):
                claim_once(custody, manifest, 'a' * 64)

    def test_failed_witness_cannot_bind(self):
        from whitebox_data import validate_witness

        value = {'phase': 'IS', 'status': 'PASS', 'network_allowed': False,
                 'owner_scope': 'OWNER_AUTHORIZED_PROXY_RESEARCH', 'pit_certified': False,
                 'IS_2022_plus_quote_bytes': 0, 'IS_2022_plus_parquet_footer_bytes': 0,
                 'IS_2022_plus_read_bytes': 0, 'profile_sha256': 'a' * 64,
                 'blocked_open_attempts': [{'errno': 1, 'bytes_read': 1}]}
        with self.assertRaises(ValueError):
            validate_witness(value, {})

    def test_strict_opening_limits_reject_nonflat(self):
        from whitebox_data import strict_open_flags

        days = np.arange(np.datetime64('2021-01-01'), np.datetime64('2021-01-09'))
        opening = np.full((8, 3), 10.)
        close = opening.copy()
        opening[7] = [11., 10.50, 10.40]
        valid = np.ones_like(opening, dtype=bool)
        raw = {'open': opening, 'close': close, 'qfq_relative_factor': np.ones_like(opening)}
        block, unknown, exit_blocked, missing = strict_open_flags(days, np.array(['600001.SH'] * 3), valid, raw)
        np.testing.assert_array_equal(block[7], [True, False, False])
        np.testing.assert_array_equal(unknown[7], [False, True, False])
        np.testing.assert_array_equal(exit_blocked[7], [False, False, False])
        self.assertFalse(missing.any())



class JsonDiagnosticsTests(unittest.TestCase):
    def test_yearly_loss_count_serializes_with_numpy_trade_return(self):
        from whitebox_account import Book
        from whitebox_data import read_json, write_json
        from whitebox_rounds import realized_diagnostics

        stage = SimpleNamespace(start=0)
        outcome = SimpleNamespace(strict=np.array([[0.]]))
        book = Book(
            [{"arm": "A", "cost_bp": 60, "trade_date": "2008-01-02",
              "nav": .9, "two_way_turnover": .1}],
            [{"status": "CLOSED", "signal_index": 0, "code_index": 0, "net_return": np.float64(-.1),
              "signal_date": "2008-01-02", "market_regime": "R1", "code": "600001.SH"},
             {"status": "CLOSED", "signal_index": 0, "code_index": 0, "net_return": np.float64(.1),
              "signal_date": "2008-01-02", "market_regime": "R1", "code": "600002.SH"}],
        )
        finding = realized_diagnostics(stage, outcome, book)
        self.assertIs(type(finding["drawdown_years"][0]["loss_n"]), int)
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "RSI_FINDINGS.json"
            write_json(destination, {"R2": {"drawdowns_losses_and_misses": [finding]}})
            restored = read_json(destination)["R2"]["drawdowns_losses_and_misses"][0]
            self.assertEqual(restored["drawdown_years"][0]["loss_n"], 1)
            self.assertIsNone(restored["hit_distribution"]["p5"])

    def test_numpy_primitives_round_trip_and_share_canonical_hash(self):
        from whitebox_data import canonical_hash, read_json, write_json

        item = {"nested": [np.int64(11), np.uint64(2), np.float32(.5), np.longdouble(.25),
                            np.bool_(True), np.str_("R1"), None]}
        plain = {"nested": [11, 2, .5, .25, True, "R1", None]}
        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "lock.json"
            write_json(destination, item)
            self.assertEqual(read_json(destination), plain)
            self.assertEqual(canonical_hash(item), canonical_hash(plain))

    def test_nonfinite_does_not_create_json_or_digest(self):
        from whitebox_data import canonical_hash, write_json

        for value in (float("nan"), float("inf"), np.float32("nan"), np.float64("-inf")):
            with self.subTest(value=value), TemporaryDirectory() as tmp:
                path = Path(tmp) / "rejected.json"
                with self.assertRaises(ValueError):
                    write_json(path, {"nested": [value]})
                self.assertFalse(path.exists())
                with self.assertRaises(ValueError):
                    canonical_hash({"nested": [value]})



    def test_recent_file_keeps_complete_daily_top200(self):
        import csv
        import gzip

        from whitebox_features import DIMENSIONS
        from whitebox_rounds import save_recent

        tape = SimpleNamespace(days=np.array(["2025-01-02"], dtype="datetime64[D]"),
                               codes=np.asarray([f"600{i:03d}.SH" for i in range(201)]))
        stage = SimpleNamespace(tape=tape, start=0, raw_regimes=["R1"], industry={}, cap={})
        winners = np.ones((1, 201))
        winners[0, -1] = 0.
        data = SimpleNamespace(strict=winners, legacy=winners)
        features = {name: np.ones_like(winners) for names in DIMENSIONS.values() for name in names}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "recent.csv.gz"
            self.assertEqual(save_recent(path, stage, features, data), 200)
            with gzip.open(path, "rt", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 200)
            self.assertEqual(rows[-1]["ts_code"], "600199.SH")

if __name__ == '__main__':
    unittest.main()
