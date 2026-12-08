"""Integration and fail-closed tests for V4-036 active scheduler solidification."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ops import research_panel_qfq as qfq
from ops import selector_pointer_contract as spc


def _write_test_panel(path: Path, *, trade_dates: list[int], asof_date: int, generation_id: str, manifest_path: Path | None = None) -> None:
    df = pd.DataFrame(
        {
            "trade_date": trade_dates,
            "ts_code": ["000001.SZ"] * len(trade_dates),
            "open": [10.0] * len(trade_dates),
            "close": [10.2] * len(trade_dates),
        }
    )
    table = pa.Table.from_pandas(df, preserve_index=False)
    meta_payload: dict[str, object] = {
        "asof_date": asof_date,
        "generation_id": generation_id,
    }
    if manifest_path is not None:
        meta_payload["generation_manifest_path"] = {
            "path": str(manifest_path),
            "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        }
    table = table.replace_schema_metadata(
        {**(table.schema.metadata or {}), qfq.META_KEY: json.dumps(meta_payload).encode()}
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)


def test_default_calendar_resolves_20261208_to_20261209() -> None:
    cal_path = Path(qfq.__file__).resolve().parents[1] / "contracts" / "market_calendar_2026.json"
    assert cal_path.is_file()
    assert spc.next_trading_day("20261208", cal_path) == "20261209"


def test_publish_pair_writes_canonical_json_contract_before_txt_and_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("V4_REVIEW_CORE_CALENDAR_PATH", raising=False)
    ptr_dir = tmp_path / "pointers"
    ptr_dir.mkdir()
    selector_ptr = ptr_dir / "CURRENT_SELECTOR_READY_PANEL.txt"
    backtest_ptr = ptr_dir / "CURRENT_BACKTEST_BASE_PANEL.txt"

    old_sel = tmp_path / "old_sel.parquet"
    old_bt = tmp_path / "old_bt.parquet"
    old_sel.write_bytes(b"old-sel")
    old_bt.write_bytes(b"old-bt")
    old_sel_bytes = f"{old_sel}\n".encode()
    old_bt_bytes = f"{old_bt}\n".encode()
    selector_ptr.write_bytes(old_sel_bytes)
    backtest_ptr.write_bytes(old_bt_bytes)

    manifest = tmp_path / "candidate_receipt.json"
    manifest.write_text('{"ok":true}', encoding="utf-8")
    gen_id = "e2bce473eba28710faef869551aded6640875dd0d5ddaf748202978b6e65f17e"
    new_sel = tmp_path / "new_sel.parquet"
    new_bt = tmp_path / "new_bt.parquet"
    _write_test_panel(new_sel, trade_dates=[20261207, 20261208], asof_date=20261208, generation_id=gen_id, manifest_path=manifest)
    _write_test_panel(new_bt, trade_dates=[20261207, 20261208], asof_date=20261208, generation_id=gen_id, manifest_path=manifest)

    journal = tmp_path / "qfq_publication.json"
    pointers = {"selector": selector_ptr, "backtest": backtest_ptr}
    candidates = {"selector": new_sel, "backtest": new_bt}
    expected = {"selector": old_sel_bytes, "backtest": old_bt_bytes}

    qfq.publish_pair(pointers, candidates, expected, journal)

    contract_json = spc.canonical_contract_path(selector_ptr)
    assert contract_json.is_file()
    for drift in spc.forbidden_drift_sidecars(selector_ptr):
        assert not drift.exists()
    data = json.loads(contract_json.read_text(encoding="utf-8"))
    assert data["source_date"] == "20261208"
    assert data["target_trade_date"] == "20261209"
    assert data["cutoff"] == "2026-12-08T17:30:00+08:00"
    assert data["generation"] == gen_id
    assert data["selector_sha256"] == qfq.sha(new_sel)
    assert selector_ptr.read_text(encoding="utf-8").strip() == str(new_sel)
    assert backtest_ptr.read_text(encoding="utf-8").strip() == str(new_bt)
    assert json.loads(journal.read_text(encoding="utf-8"))["status"] == "COMMITTED"

    # Negative: drift sidecar causes fail-closed rejection without changing pointers
    drift_sidecar = selector_ptr.with_name(selector_ptr.name + ".json")
    drift_sidecar.write_text("{}", encoding="utf-8")
    try:
        with pytest.raises(spc.SelectorContractError):
            qfq.publish_pair(
                pointers,
                candidates,
                {"selector": f"{new_sel}\n".encode(), "backtest": f"{new_bt}\n".encode()},
                journal,
            )
    finally:
        drift_sidecar.unlink(missing_ok=True)

    # Negative: simulated backtest pointer write failure rolls back both selector.txt and selector.json
    prev_contract_bytes = contract_json.read_bytes()
    new_gen = "f" * 64
    newer_sel = tmp_path / "newer_sel.parquet"
    newer_bt = tmp_path / "newer_bt.parquet"
    _write_test_panel(newer_sel, trade_dates=[20261208], asof_date=20261208, generation_id=new_gen, manifest_path=manifest)
    _write_test_panel(newer_bt, trade_dates=[20261208], asof_date=20261208, generation_id=new_gen, manifest_path=manifest)

    orig_write = qfq._write

    def failing_write(path: Path, content: bytes) -> None:
        if path == backtest_ptr and content == f"{newer_bt}\n".encode():
            raise OSError("injected backtest write failure")
        orig_write(path, content)

    monkeypatch.setattr(qfq, "_write", failing_write)
    with pytest.raises(OSError, match="injected backtest write failure"):
        qfq.publish_pair(
            pointers,
            {"selector": newer_sel, "backtest": newer_bt},
            {"selector": f"{new_sel}\n".encode(), "backtest": f"{new_bt}\n".encode()},
            journal,
        )
    assert selector_ptr.read_text(encoding="utf-8").strip() == str(new_sel)
    assert backtest_ptr.read_text(encoding="utf-8").strip() == str(new_bt)
    assert contract_json.read_bytes() == prev_contract_bytes
    assert json.loads(journal.read_text(encoding="utf-8"))["status"] == "ROLLED_BACK"


def test_v192_selector_uses_logical_parquet_wrapper() -> None:
    repo_root = Path(qfq.__file__).resolve().parents[1]
    for rel in (
        "upstreams/v3_shared_data/shared_data/v192_selector.py",
        "v3_shared_data/shared_data/v192_selector.py",
        "components/hk_rollup_shared/shared_data/v192_selector.py",
        "v5_morning_shared/shared_data/v192_selector.py",
    ):
        target = repo_root / rel
        if not target.is_file():
            continue
        text = target.read_text(encoding="utf-8")
        assert "import pyarrow.parquet as parquet" not in text, str(target)
        assert "from ops.research_panel_logical import parquet" in text, str(target)
