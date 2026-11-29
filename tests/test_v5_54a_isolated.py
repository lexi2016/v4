"""V5-54A whole-version refusals exercise the same validation entry point as the real pack."""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ops.v5_54a import contract
from ops.v5_54a.finalize import finalize


class IsolatedPackTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.now = datetime.fromisoformat("2026-11-30T23:00:00+08:00")
        self.request = {
            "version": contract.BUILD, "D": contract.DATE, "O": "2026-11-30",
            "T": "2026-11-29T21:13:49.608+08:00", "generation": contract.GENERATION,
            "expires_at": self.now + timedelta(minutes=30),
        }
        dates = [*range(20260901, 20260930), *range(20261001, 20261031), 20261127]
        columns = ["date", "open", "high", "low", "close", "pct_chg", "volume", "amount",
                   "zge_white_line", "zge_yellow_line"]
        anchors = {
            "last_n_high": ["event_date", "confirmed_at", "price"],
            "last_n_low": ["event_date", "confirmed_at", "price"],
            "last_b1_or_key_k": ["date", "rule_ids", "high", "low", "close"],
            "frozen_asof": [str(i) for i in range(13)],
        }
        scope = {key: value for key, value in self.request.items() if key != "expires_at"}
        shared = {
            **scope, "QFQ_ASOF": contract.DATE, "rule_hash": "a" * 64, "rule_hashes": {"canonical": "a" * 64},
            "safety": contract.SAFETY, "input_binding": {"r02": contract.R02_SHA},
            "payload_contract": {"trade_days": dates, "daily_bar_columns": columns, "out_of_window_anchor_columns": anchors},
        }
        stocks = []
        for symbol in ("000001.SZ", "600001.SH"):
            stocks.append({
                "symbol": symbol, "daily_bars": [[day, *([None] * 9)] for day in dates],
                "out_of_window_anchors": {**dict.fromkeys(anchors), "frozen_asof": [None] * 13},
                "supply_mode": "OHLCV_ONLY", "anchor_status": "ANCHOR_UNKNOWN",
            })
        parts, entries, mapping = contract.encode_parts([[stocks[0]], [stocks[1]]], shared)
        projection = contract.encode({"scope": scope, "fixture": "仓位"})
        self.manifest = {**shared, "parts": entries, "part_count": len(entries), "symbol_to_part": mapping,
                         "symbol_count": len(mapping), "five_day_file": {
                             "path": contract.PROJECTION, **contract.descriptor(projection),
                         }}
        for filename, raw in {**parts, contract.PROJECTION: projection}.items():
            (self.output / filename).write_bytes(raw)
        draft = contract.encode(self.manifest)
        (self.output / contract.DRAFT).write_bytes(draft)
        upload_map = {
            item["path"]: {**item, "drive_id": f"fixtureDriveId_{index}"}
            for index, item in enumerate([*entries, self.manifest["five_day_file"]])
        }
        info = finalize(self.output, contract.sha256(draft), upload_map)
        self.digest = info["sha256"]
        self.manifest = contract.decode(Path(info["path"]).read_bytes())

    def amend_part(self, mutate):
        entry = self.manifest["parts"][1]
        path = self.output / entry["path"]
        part = contract.decode(path.read_bytes())
        mutate(part)
        changed = contract.encode(part)
        path.write_bytes(changed)
        entry.update(contract.descriptor(changed))
        manifest = contract.encode(self.manifest)
        (self.output / contract.MANIFEST).write_bytes(manifest)
        self.digest = contract.sha256(manifest)

    def expect_refusal(self, reason, request=None):
        with self.assertRaisesRegex(contract.Refused, f"^{reason}$"):
            contract.validate(self.output, self.digest, request or self.request, self.now)

    def test_missing_part_refuses_version(self):
        (self.output / contract.part_name(2)).unlink()
        self.expect_refusal("MISSING_PART")

    def test_one_byte_change_refuses_version(self):
        part = self.output / contract.part_name(2)
        raw = part.read_bytes()
        self.assertEqual(raw[-1:], b"\n")
        part.write_bytes(raw[:-1] + b" ")
        self.expect_refusal("PART_SHA256")

    def test_duplicate_symbol_refuses_version(self):
        self.amend_part(lambda data: data["rows"][0].update(symbol="000001.SZ"))
        self.expect_refusal("DUPLICATE_SYMBOL")

    def test_mixed_generation_refuses_version(self):
        self.amend_part(lambda data: data.update(generation="b" * 64))
        self.expect_refusal("MIXED_GENERATION")

    def test_expired_request_refuses_version(self):
        self.expect_refusal("EXPIRED_REQUEST", {**self.request, "expires_at": self.now})

    def test_part_over_two_mib_refuses_version(self):
        self.amend_part(lambda data: data.update(extra="宽" * (contract.PART_LIMIT // 3)))
        self.expect_refusal("PART_TOO_LARGE")

    def test_complete_version_consumes_both_parts(self):
        rows = contract.validate(self.output, self.digest, self.request, self.now)
        self.assertEqual([row["symbol"] for row in rows], ["000001.SZ", "600001.SH"])
        with self.assertRaisesRegex(contract.Refused, "^IMMUTABLE_MANIFEST_EXISTS$"):
            finalize(self.output, "", {})


if __name__ == "__main__":
    unittest.main()
