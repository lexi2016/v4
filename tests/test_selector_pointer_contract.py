"""Unit and fail-closed integration tests for selector pointer contract publication."""
from __future__ import annotations

from datetime import datetime
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ops.publish_selector_pointer_contract import main as cli_main, publish_from_metadata
from ops.selector_pointer_contract import (
    SCHEMA_VERSION,
    SelectorContractError,
    build_selector_pointer_contract,
    canonical_contract_path,
    compute_file_sha256,
    forbidden_drift_sidecars,
    next_trading_day,
    validate_selector_pointer_contract,
    write_selector_pointer_contract_atomic,
)


GEN_HEX = "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79"
GEN_SHORT = "7a20cf5e2065fdb1"


def _write_sample_parquet(path: Path, trade_dates: list[str]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table(
        {
            "trade_date": pa.array(trade_dates, type=pa.string()),
            "ts_code": pa.array([f"00000{i}.SZ" for i in range(1, len(trade_dates) + 1)], type=pa.string()),
            "close": pa.array([10.0 + i for i in range(len(trade_dates))], type=pa.float64()),
        }
    )
    pq.write_table(table, path)
    return compute_file_sha256(path)


def _write_calendar(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "v3_5.market_calendar_2026.v1",
                "year": 2026,
                "markets": {
                    "a_share": {
                        "holiday_periods": [
                            {"name": "清明节", "start": "20260404", "end": "20260406"}
                        ]
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _load_review_core_macos_daily():
    review_app_root = os.environ.get("REVIEW_CORE_TEST_APP_ROOT")
    if not review_app_root:
        pytest.skip("REVIEW_CORE_TEST_APP_ROOT not set")
    app_path = Path(review_app_root)
    if not (app_path / "review_core" / "macos_daily.py").is_file():
        pytest.skip("review_core.macos_daily not present in REVIEW_CORE_TEST_APP_ROOT")
    if str(app_path) not in sys.path:
        sys.path.insert(0, str(app_path))
    return importlib.import_module("review_core.macos_daily")


def _make_fixture_panel(tmp_path: Path, *, source_date: str = "20261207", target_trade_date: str = "20261208"):
    panel_dir = tmp_path / "panels" / f"selector_ready_current_to_{source_date}_qfq_{GEN_SHORT}"
    parquet_path = panel_dir / f"selector_ready_current_to_{source_date}.parquet"
    parquet_sha = _write_sample_parquet(parquet_path, ["20261204", source_date])
    pointer_dir = tmp_path / "data_layer_interface_current"
    pointer_dir.mkdir(parents=True, exist_ok=True)
    pointer = pointer_dir / "CURRENT_SELECTOR_READY_PANEL.txt"
    contract = build_selector_pointer_contract(
        selector_path=parquet_path,
        source_date=source_date,
        target_trade_date=target_trade_date,
        cutoff=f"{source_date[:4]}-{source_date[4:6]}-{source_date[6:8]}T17:30:00+08:00",
        generation=GEN_HEX,
        producer="test.producer",
        expected_sha256=parquet_sha,
    )
    return pointer, parquet_path, parquet_sha, contract


def test_atomic_publish_order_contract_before_pointer_and_no_drift_sidecars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pointer, parquet_path, parquet_sha, contract = _make_fixture_panel(tmp_path)
    replace_order: list[str] = []
    real_replace = os.replace

    def tracked_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replace_order.append(Path(dst).name)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", tracked_replace)
    receipt = write_selector_pointer_contract_atomic(pointer, parquet_path, contract)

    assert replace_order == ["CURRENT_SELECTOR_READY_PANEL.json", "CURRENT_SELECTOR_READY_PANEL.txt"]
    assert canonical_contract_path(pointer).is_file()
    assert pointer.is_file()
    assert pointer.read_text(encoding="utf-8").strip() == str(parquet_path.resolve())
    for drift in forbidden_drift_sidecars(pointer):
        assert not drift.exists()
    assert receipt["selector_sha256"] == parquet_sha
    assert receipt["generation"] == GEN_HEX

    checked = validate_selector_pointer_contract(
        pointer,
        expected_source_date="20261207",
        expected_target_trade_date="20261208",
        expected_sha256=parquet_sha,
        expected_generation=GEN_HEX,
    )
    assert checked["ready"] is True
    assert checked["reason"] == "SELECTOR_EXACT_PIT_READY"


def test_refuses_drift_sidecar_if_already_present(tmp_path: Path) -> None:
    pointer, parquet_path, _, contract = _make_fixture_panel(tmp_path)
    drift = pointer.with_name(pointer.name + ".json")
    drift.write_text("{}", encoding="utf-8")
    with pytest.raises(SelectorContractError) as exc_info:
        write_selector_pointer_contract_atomic(pointer, parquet_path, contract)
    assert exc_info.value.reason == "SELECTOR_DRIFT_SIDECAR_PRESENT"


def test_fail_closed_when_filename_guessed_date_disagrees_with_parquet(tmp_path: Path) -> None:
    # Filename claims 20261208, but actual parquet rows end at 20261207.
    panel_dir = tmp_path / f"selector_ready_current_to_20261208_qfq_{GEN_SHORT}"
    parquet_path = panel_dir / "selector_ready_current_to_20261208.parquet"
    sha = _write_sample_parquet(parquet_path, ["20261204", "20261207"])
    with pytest.raises(SelectorContractError) as exc_info:
        build_selector_pointer_contract(
            selector_path=parquet_path,
            source_date="20261208",
            target_trade_date="20261209",
            cutoff="2026-12-08T17:30:00+08:00",
            generation=GEN_HEX,
            producer="test.producer",
            expected_sha256=sha,
        )
    assert exc_info.value.reason == "SELECTOR_PARQUET_MAX_DATE_MISMATCH"


def test_fail_closed_negative_cases_missing_date_hash_generation_path(tmp_path: Path) -> None:
    pointer, parquet_path, parquet_sha, contract = _make_fixture_panel(tmp_path)
    write_selector_pointer_contract_atomic(pointer, parquet_path, contract)
    contract_file = canonical_contract_path(pointer)

    # 1. Wrong date
    res_wrong_date = validate_selector_pointer_contract(pointer, expected_source_date="20261208")
    assert res_wrong_date["ready"] is False
    assert res_wrong_date["reason"] == "SELECTOR_SOURCE_DATE_MISMATCH"

    # 2. Wrong generation
    res_wrong_gen = validate_selector_pointer_contract(pointer, expected_generation="0" * 64)
    assert res_wrong_gen["ready"] is False
    assert res_wrong_gen["reason"] == "SELECTOR_GENERATION_MISMATCH"

    # 3. Missing generation in contract
    mutated = dict(contract)
    mutated["generation"] = ""
    mutated["generation_id"] = ""
    contract_file.write_text(json.dumps(mutated), encoding="utf-8")
    res_missing_gen = validate_selector_pointer_contract(pointer)
    assert res_missing_gen["ready"] is False
    assert res_missing_gen["reason"] == "SELECTOR_GENERATION_MISSING"

    # 4. Wrong cutoff date
    mutated = dict(contract)
    mutated["cutoff"] = "2026-12-08T17:30:00+08:00"
    contract_file.write_text(json.dumps(mutated), encoding="utf-8")
    res_bad_cutoff = validate_selector_pointer_contract(pointer)
    assert res_bad_cutoff["ready"] is False
    assert res_bad_cutoff["reason"] == "SELECTOR_CUTOFF_MISMATCH"

    # 5. Wrong hash
    mutated = dict(contract)
    mutated["selector_sha256"] = "a" * 64
    contract_file.write_text(json.dumps(mutated), encoding="utf-8")
    res_bad_hash = validate_selector_pointer_contract(pointer)
    assert res_bad_hash["ready"] is False
    assert res_bad_hash["reason"] == "SELECTOR_SHA_MISMATCH"

    # 6. Pointer-vs-sidecar path mismatch
    other_parquet = parquet_path.with_name("other.parquet")
    _write_sample_parquet(other_parquet, ["20261207"])
    mutated = dict(contract)
    mutated["selector_path"] = str(other_parquet)
    contract_file.write_text(json.dumps(mutated), encoding="utf-8")
    res_path_mismatch = validate_selector_pointer_contract(pointer)
    assert res_path_mismatch["ready"] is False
    assert res_path_mismatch["reason"] == "SELECTOR_POINTER_PATH_MISMATCH"

    # 7. Missing contract JSON
    contract_file.unlink()
    res_missing_contract = validate_selector_pointer_contract(pointer)
    assert res_missing_contract["ready"] is False
    assert res_missing_contract["reason"] == "SELECTOR_POINTER_METADATA_MISSING"
    assert parquet_sha != "a" * 64


def test_calendar_next_trading_day_skips_weekends_and_holidays(tmp_path: Path) -> None:
    cal = _write_calendar(tmp_path / "calendar.json")
    assert next_trading_day("20261207", cal) == "20261208"
    assert next_trading_day("20261204", cal) == "20261207"
    assert next_trading_day("20260403", cal) == "20260407"


def test_cli_publish_from_metadata_and_fail_closed_exit_2(tmp_path: Path) -> None:
    pointer, parquet_path, parquet_sha, _ = _make_fixture_panel(tmp_path)
    cal = _write_calendar(tmp_path / "calendar.json")
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(
        json.dumps(
            {
                "status": "READY",
                "final_status": "PASS_QFQ_FULL_HISTORY",
                "asof_date": 20261207,
                "generation_id": GEN_HEX,
                "selector": str(parquet_path),
                "candidate_sha256": {"selector": parquet_sha},
            }
        ),
        encoding="utf-8",
    )
    shared_manifest = tmp_path / "shared_manifest.json"
    shared_manifest.write_text(
        json.dumps(
            {
                "signal_date": "20261207",
                "trade_date": "20261208",
                "cutoff_at": "17:30:00",
                "provenance": {"panel_sha256": parquet_sha},
            }
        ),
        encoding="utf-8",
    )
    rc = cli_main(
        [
            "--pointer", str(pointer),
            "--meta-json", str(meta_path),
            "--shared-manifest-json", str(shared_manifest),
            "--calendar-json", str(cal),
        ]
    )
    assert rc == 0
    doc = json.loads(canonical_contract_path(pointer).read_text(encoding="utf-8"))
    assert doc["schema_version"] == SCHEMA_VERSION
    assert doc["generation"] == GEN_HEX
    assert doc["target_trade_date"] == "20261208"
    assert doc["cutoff"] == "2026-12-07T17:30:00+08:00"

    # Negative CLI test: corrupt meta status -> fail closed exit 2
    meta_path.write_text(json.dumps({"status": "FAILED"}), encoding="utf-8")
    rc_bad = cli_main(
        [
            "--pointer", str(pointer),
            "--meta-json", str(meta_path),
            "--calendar-json", str(cal),
            "--cutoff", "2026-12-07T17:30:00+08:00",
        ]
    )
    assert rc_bad == 2


def test_review_core_macos_daily_positive_and_negative_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    macos_daily = _load_review_core_macos_daily()
    pointer, parquet_path, parquet_sha, contract = _make_fixture_panel(tmp_path)
    write_selector_pointer_contract_atomic(pointer, parquet_path, contract)

    # Positive: real consumer inspect_selector_pointer accepts our single canonical JSON contract
    ok_res = macos_daily.inspect_selector_pointer(pointer, "20261207")
    assert ok_res["ready"] is True
    assert ok_res["reason"] == "SELECTOR_EXACT_PIT_READY"
    assert ok_res["selector_sha256"] == parquet_sha
    assert ok_res["target_trade_date"] == "20261208"

    # Negative 1: wrong date -> fail closed exit 2 in run_daily / main
    data_root = tmp_path / "rc_data"
    public_root = tmp_path / "public_data"
    tdx_root = tmp_path / "tdx_root"
    receipt_root = tmp_path / "rc_receipts"
    for d in (data_root, public_root, tdx_root, receipt_root):
        d.mkdir(parents=True, exist_ok=True)

    paths = macos_daily.DailyPaths(
        data_root=data_root,
        selector_pointer=pointer,
        selector_path=None,
        public_source_root=public_root,
        tdx_root=tdx_root,
        source_root=Path(macos_daily.__file__).resolve().parent,
        receipt_root=receipt_root,
        funasr_path=None,
        ffmpeg_path=None,
        ytdlp_path=None,
        python_path=Path(sys.executable),
    )

    rc_wrong_date = macos_daily.main(
        [
            "--date", "20261208",
            "--data-root", str(data_root),
            "--selector-pointer", str(pointer),
            "--public-source-root", str(public_root),
            "--tdx-root", str(tdx_root),
            "--receipt-root", str(receipt_root),
            "--origin", "manual",
        ]
    )
    assert rc_wrong_date == 2

    # Negative 2: missing contract -> fail closed exit 2
    contract_file = canonical_contract_path(pointer)
    saved_contract_bytes = contract_file.read_bytes()
    contract_file.unlink()
    rc_missing = macos_daily.main(
        [
            "--date", "20261207",
            "--data-root", str(data_root),
            "--selector-pointer", str(pointer),
            "--public-source-root", str(public_root),
            "--tdx-root", str(tdx_root),
            "--receipt-root", str(receipt_root),
            "--origin", "manual",
        ]
    )
    assert rc_missing == 2

    # Negative 3: tampered hash -> fail closed exit 2
    bad_hash_doc = json.loads(saved_contract_bytes.decode("utf-8"))
    bad_hash_doc["selector_sha256"] = "f" * 64
    contract_file.write_text(json.dumps(bad_hash_doc), encoding="utf-8")
    rc_bad_hash = macos_daily.main(
        [
            "--date", "20261207",
            "--data-root", str(data_root),
            "--selector-pointer", str(pointer),
            "--public-source-root", str(public_root),
            "--tdx-root", str(tdx_root),
            "--receipt-root", str(receipt_root),
            "--origin", "manual",
        ]
    )
    assert rc_bad_hash == 2

    # Restore valid contract and test Positive E2E run_daily -> passes selector gate & produces formal bundle (exit 0)
    contract_file.write_bytes(saved_contract_bytes)
    captured_calls: list[dict[str, object]] = []

    def fake_run_once(trade_date: str, **kwargs):
        captured_calls.append({"trade_date": trade_date, **kwargs})
        bundle_dir = Path(kwargs["data_root"]) / "review_bundle" / trade_date
        bundle_dir.mkdir(parents=True, exist_ok=True)
        out_bundle = bundle_dir / "review_bundle.json"
        out_bundle.write_text(
            json.dumps(
                {
                    "trade_date": trade_date,
                    "status": "READY",
                    "selector_sha256": kwargs["selector_sha256"],
                    "production_allowed": False,
                    "buy_gate_updated": False,
                    "orders_sent": False,
                }
            ),
            encoding="utf-8",
        )
        return {
            "status": "READY",
            "scheduler_run_id": "test-run-20261207",
            "receipt_path": str(out_bundle),
            "network_used": False,
            "results": [{"review_attempted": True, "acquisition_count": 0, "asr_execution_count": 0}],
        }

    monkeypatch.setattr(macos_daily.scheduler, "run_once", fake_run_once)
    monkeypatch.setattr(macos_daily, "review_bundle_is_ready", lambda *_a, **_kw: False)
    rc_ok = macos_daily.main(
        [
            "--date", "20261207",
            "--data-root", str(data_root),
            "--selector-pointer", str(pointer),
            "--public-source-root", str(public_root),
            "--tdx-root", str(tdx_root),
            "--receipt-root", str(receipt_root),
            "--origin", "manual",
        ]
    )
    assert rc_ok == 0
    assert len(captured_calls) == 1
    assert captured_calls[0]["selector_sha256"] == parquet_sha
    assert captured_calls[0]["selector_target_trade_date"] == "20261208"
    assert (data_root / "review_bundle" / "20261207" / "review_bundle.json").is_file()


def test_plain_pointer_line_remains_compatible_with_data_layer_reader(tmp_path: Path) -> None:
    """Existing Data Layer readers decode CURRENT_SELECTOR_READY_PANEL.txt as a single path line."""
    pointer, parquet_path, _, contract = _make_fixture_panel(tmp_path)
    write_selector_pointer_contract_atomic(pointer, parquet_path, contract)
    raw = pointer.read_bytes()
    decoded_path = Path(raw.decode("utf-8-sig", errors="strict").strip().lstrip("\ufeff").strip().strip('"'))
    assert decoded_path == parquet_path.resolve()
    assert decoded_path.is_file()


def test_fail_closed_symlinks_non_forward_target_and_invalid_cutoff(tmp_path: Path) -> None:
    pointer, parquet_path, parquet_sha, contract = _make_fixture_panel(tmp_path)
    write_selector_pointer_contract_atomic(pointer, parquet_path, contract)
    contract_file = canonical_contract_path(pointer)

    # 1. Non-forward target_trade_date <= source_date
    with pytest.raises(SelectorContractError) as exc_nf:
        build_selector_pointer_contract(
            selector_path=parquet_path,
            source_date="20261207",
            target_trade_date="20261207",
            cutoff="2026-12-07T17:30:00+08:00",
            generation=GEN_HEX,
            producer="test.producer",
            expected_sha256=parquet_sha,
        )
    assert exc_nf.value.reason == "SELECTOR_TARGET_TRADE_DATE_NOT_FORWARD"

    # 2. Naive / invalid cutoff
    for bad_cutoff, expected_reason in (
        ("2026-12-07T17:30:00", "SELECTOR_CUTOFF_TZ_MISSING"),
        ("17:30:00", "SELECTOR_CUTOFF_INVALID"),
    ):
        with pytest.raises(SelectorContractError) as exc_co:
            build_selector_pointer_contract(
                selector_path=parquet_path,
                source_date="20261207",
                target_trade_date="20261208",
                cutoff=bad_cutoff,
                generation=GEN_HEX,
                producer="test.producer",
                expected_sha256=parquet_sha,
            )
        assert exc_co.value.reason == expected_reason

    # 3. Symlinked target rejected
    sym_target = parquet_path.with_name("sym_target.parquet")
    sym_target.symlink_to(parquet_path)
    with pytest.raises(SelectorContractError) as exc_st:
        build_selector_pointer_contract(
            selector_path=sym_target,
            source_date="20261207",
            target_trade_date="20261208",
            cutoff="2026-12-07T17:30:00+08:00",
            generation=GEN_HEX,
            producer="test.producer",
            expected_sha256=parquet_sha,
        )
    assert exc_st.value.reason == "SELECTOR_PATH_NOT_REGULAR"

    # 4. Symlinked contract rejected
    real_contract_backup = contract_file.read_bytes()
    contract_file.unlink()
    sym_contract_target = tmp_path / "elsewhere.json"
    sym_contract_target.write_bytes(real_contract_backup)
    contract_file.symlink_to(sym_contract_target)
    res_sc = validate_selector_pointer_contract(pointer)
    assert res_sc["ready"] is False
    assert res_sc["reason"] == "SELECTOR_CONTRACT_SYMLINK_FORBIDDEN"
    contract_file.unlink()
    contract_file.write_bytes(real_contract_backup)

    # 5. Symlinked pointer rejected
    sym_pointer = pointer.with_name("SYM_POINTER.txt")
    sym_pointer.symlink_to(pointer)
    res_sp = validate_selector_pointer_contract(sym_pointer)
    assert res_sp["ready"] is False
    assert res_sp["reason"] == "SELECTOR_POINTER_SYMLINK_FORBIDDEN"


def test_cli_malformed_non_dict_json_emits_structured_blocked_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pointer, _, _, _ = _make_fixture_panel(tmp_path)
    bad_meta = tmp_path / "bad_meta.json"
    bad_meta.write_text("[1, 2, 3]", encoding="utf-8")
    rc = cli_main(["--pointer", str(pointer), "--meta-json", str(bad_meta)])
    assert rc == 2
    captured = capsys.readouterr()
    err_payload = json.loads(captured.err.strip())
    assert err_payload["status"] == "BLOCKED"
    assert err_payload["reason"] == "SELECTOR_META_INVALID_TYPE"


def test_v4_logical_panel_v1_supported_by_contract_and_review_core(tmp_path: Path) -> None:
    base_dir = tmp_path / "base_panel"
    base_pq = base_dir / "base.parquet"
    _write_sample_parquet(base_pq, ["20261204"])
    delta_pq = tmp_path / "delta_blocks" / "batch.parquet"
    delta_dir = delta_pq.parent
    delta_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "trade_date": pa.array(["20261207"], type=pa.string()),
                "ts_code": pa.array(["000001.SZ"], type=pa.string()),
                "name": pa.array(["平安银行"], type=pa.string()),
                "pct_chg": pa.array([1.5], type=pa.float64()),
                "amount": pa.array([1000000.0], type=pa.float64()),
                "bar_close_pos": pa.array([0.8], type=pa.float64()),
                "tdx_industry_code": pa.array(["880471"], type=pa.string()),
                "tdx_industry_name": pa.array(["银行"], type=pa.string()),
            }
        ),
        delta_pq,
    )
    # Recreate base_pq with matching columns for logical schema
    pq.write_table(
        pa.table(
            {
                "trade_date": pa.array(["20261204"], type=pa.string()),
                "ts_code": pa.array(["000001.SZ"], type=pa.string()),
                "name": pa.array(["平安银行"], type=pa.string()),
                "pct_chg": pa.array([0.5], type=pa.float64()),
                "amount": pa.array([900000.0], type=pa.float64()),
                "bar_close_pos": pa.array([0.4], type=pa.float64()),
                "tdx_industry_code": pa.array(["880471"], type=pa.string()),
                "tdx_industry_name": pa.array(["银行"], type=pa.string()),
            }
        ),
        base_pq,
    )
    import base64

    schema_b64 = base64.b64encode(pq.ParquetFile(base_pq).schema_arrow.serialize()).decode()
    logical_dir = tmp_path / "panels" / f"selector_ready_current_to_20261207_qfq_{GEN_SHORT}"
    logical_dir.mkdir(parents=True, exist_ok=True)
    logical_file = logical_dir / "selector_ready_current_to_20261207.parquet"
    logical_payload = {
        "schema_version": "v4.original_panel.arrow_blocks.v1",
        "arrow_schema": schema_b64,
        "rows": 2,
        "excluded_symbols": [],
        "projection": {},
        "blocks": [
            {"path": str(base_pq), "row_groups": 1, "rows": 1, "symbols": ["000001.SZ"]},
            {"path": str(delta_pq), "row_groups": 1, "rows": 1, "symbols": ["000001.SZ"]},
        ],
    }
    logical_file.write_bytes(b"V4_LOGICAL_PANEL_V1\n" + json.dumps(logical_payload).encode("utf-8") + b"\n")
    logical_sha = compute_file_sha256(logical_file)

    pointer = tmp_path / "data_layer_interface_current" / "CURRENT_SELECTOR_READY_PANEL.txt"
    contract = build_selector_pointer_contract(
        selector_path=logical_file,
        source_date="20261207",
        target_trade_date="20261208",
        cutoff="2026-12-07T17:30:00+08:00",
        generation=GEN_HEX,
        producer="test.logical",
        expected_sha256=logical_sha,
    )
    write_selector_pointer_contract_atomic(pointer, logical_file, contract)

    macos_daily = _load_review_core_macos_daily()
    ok = macos_daily.inspect_selector_pointer(pointer, "20261207", expected_generation=GEN_HEX)
    assert ok["ready"] is True
    assert ok["reason"] == "SELECTOR_EXACT_PIT_READY"
    assert ok["generation"] == GEN_HEX

    bad_gen = macos_daily.inspect_selector_pointer(pointer, "20261207", expected_generation="0" * 64)
    assert bad_gen["ready"] is False
    assert bad_gen["reason"] == "SELECTOR_GENERATION_MISMATCH"

    # Also verify review_pipeline._load_selector_rows reads V4_LOGICAL_PANEL_V1 cleanly
    review_pipeline = importlib.import_module("review_core.review_pipeline")
    rows, names = review_pipeline._load_selector_rows(logical_file, "20261207")
    assert len(rows) == 1
    assert rows[0]["ts_code"] == "000001.SZ"
    assert rows[0]["sector_name"] == "银行"
    assert names["000001"] == "平安银行"


