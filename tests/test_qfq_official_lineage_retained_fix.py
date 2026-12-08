"""Positive and negative fail-closed tests for retained-history official lineage admission."""
from __future__ import annotations

import hashlib
import json
import struct
import zipfile
from pathlib import Path

from ops import research_panel_adjustment_inputs as rpai
from ops._a_share_daily_sync_parts.official_daily_package import SOURCE_KIND


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _day_bytes(dates: list[int]) -> bytes:
    return b"".join(struct.pack("<I28x", d) for d in dates)


def test_official_symbol_admission_accepts_merged_retained_native_with_verified_hashes(tmp_path: Path) -> None:
    tdx_root = tmp_path / "tdx"
    live_day = tdx_root / "vipdoc/sz/lday/sz000001.day"
    live_day.parent.mkdir(parents=True)
    live_day.write_bytes(_day_bytes([20261204, 20261207, 20261208]))

    merged_day = tmp_path / "native_daily_history/000001.SZ.merged.day"
    merged_day.parent.mkdir(parents=True)
    merged_day.write_bytes(_day_bytes([20240102, 20261204, 20261207, 20261208]))
    receipt_file = merged_day.with_suffix(".receipt.json")
    receipt_file.write_text(json.dumps({"policy": "FROZEN_NATIVE_WHOLE_ROW_THEN_DAILY_MISSING_KEYS_V1"}))

    pkg_zip = tmp_path / "official.zip"
    with zipfile.ZipFile(pkg_zip, "w") as zf:
        zf.writestr("sz261208.md1", b"m")
    input_ref_file = tmp_path / "input.json"
    input_ref_file.write_text("{}")

    live_ref = {"path": str(live_day.resolve()), "sha256": _sha256(live_day)}
    merged_ref = {
        "path": str(merged_day),
        "sha256": _sha256(merged_day),
        "source_role": "native",
        "original_ref": {
            "policy": "FROZEN_NATIVE_WHOLE_ROW_THEN_DAILY_MISSING_KEYS_V1",
            "current_native": live_ref,
        },
        "native_update_receipt": {"path": str(receipt_file), "sha256": _sha256(receipt_file)},
    }
    binding = {"raw_files": [merged_ref], "history_end_date": 20261208}

    lineage = {
        "source_kind": SOURCE_KIND,
        "source_url": "https://example.invalid/g4.zip",
        "package": {"path": str(pkg_zip), "sha256": _sha256(pkg_zip)},
        "input_ref": {"path": str(input_ref_file), "sha256": _sha256(input_ref_file)},
        "calendar": "cal",
        "calendar_adapter": "adapter",
        "previous_session": 20261207,
        "record": {"code": "000001", "market": 0},
        "target_date": 20261208,
        "market": 0,
        "code": "000001",
    }

    class FakePkg:
        def __init__(self, ref: dict) -> None:
            self.input_ref = ref
        def lineage(self, market: int, code: str) -> dict:
            assert market == 0 and code == "000001"
            return dict(lineage)

    pkg = FakePkg(lineage["input_ref"])

    sync_rows = {
        "000001.SZ": {
            "market": 0,
            "classification": "ACCEPTED",
            "quarantine": False,
            "target_date_ready": True,
            "last_date_after": 20261208,
            "path": live_ref["path"],
            "source_sha256_after": live_ref["sha256"],
            "source_kind": SOURCE_KIND,
            "source_lineage": dict(lineage),
        }
    }
    admission_inputs = (sync_rows, pkg, [lineage["input_ref"]])

    res = rpai._official_symbol_admission("000001.SZ", binding, 20261208, 20261208, admission_inputs, [lineage["input_ref"]])
    assert res["history_end_date"] == 20261208
    merged_symbol = {**binding, **res, "events": [], "source_method": "RESEARCH_CACHE_CARRY_FORWARD", "event_coverage_complete": True}
    assert merged_symbol["history_end_date"] == 20261208
    ev_paths = {e["path"] for e in res["accepted_evidence"]}
    assert str(merged_day) in ev_paths
    assert str(receipt_file) in ev_paths

    # Negative 1: wrong history_end fails closed
    assert rpai._official_symbol_admission("000001.SZ", binding, 20261207, 20261208, admission_inputs, [lineage["input_ref"]]) == {}

    # Negative 2: mismatched current_native SHA fails closed
    bad_live = dict(merged_ref, original_ref={"policy": "FROZEN_NATIVE_WHOLE_ROW_THEN_DAILY_MISSING_KEYS_V1", "current_native": {"path": live_ref["path"], "sha256": "0" * 64}})
    assert rpai._official_symbol_admission("000001.SZ", {"raw_files": [bad_live], "history_end_date": 20261208}, 20261208, 20261208, admission_inputs, [lineage["input_ref"]]) == {}

    # Negative 3: tampered merged day file fails SHA verification in _source
    merged_day.write_bytes(_day_bytes([20240102, 20261208]))
    try:
        rpai._official_symbol_admission("000001.SZ", binding, 20261208, 20261208, admission_inputs, [lineage["input_ref"]])
        raise AssertionError("Expected QfqGateError on tampered merged .day file")
    except rpai.QfqGateError:
        pass
