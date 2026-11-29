"""D29 scheduled source faults stay terminal without dirty downstream writes."""
import json

import pytest

from test_v4_r16_authoritative_slots import DAY, a_daily_entry, at, snapshot
from v4_core.config import V4Config
from v4_core.runner.cli import run_scheduled_window
from v4_core.storage.db import V4Store


def _bar(**fields):
    return {"trade_date": DAY, "symbol": "00001.HK", "open": 1, "high": 2, "low": 1,
            "close": 2, "amount": 300, "volume": 100, **fields}


@pytest.mark.parametrize("payload,mode,reason", [
    (b'[{"symbol":"HK.00001"', 0o600, "HK_NATIVE_INPUT_INVALID"),
    (b'', 0o600, "HK_NATIVE_INPUT_INVALID"),
    (b'[]', 0, "HK_NATIVE_INPUT_UNREADABLE"),
    ([{"symbol": "HK.00001"}], 0o600, "HK_NATIVE_INPUT_INVALID"),
    ([_bar(), _bar(symbol="00002.HK", volume=5_645_792_859),
      {key: value for key, value in _bar(symbol="00003.HK").items() if key != "open"}],
     0o600, "HK_NATIVE_INPUT_INVALID"),
    ([_bar(), _bar(symbol="00003.HK", volume="BAD")], 0o600, "HK_NATIVE_INPUT_INVALID"),
    ([_bar(), _bar(symbol="00003.HK", amount="NaN")], 0o600, "HK_NATIVE_INPUT_INVALID"),
])
def test_hk_1720_bad_source_is_cannot_confirm_without_bar_or_quarantine_writes(tmp_path, payload, mode, reason):
    source = tmp_path / "hk.json"
    source.write_bytes(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    source.chmod(mode)
    cfg = V4Config.from_env(tmp_path / "sandbox")
    cfg.ensure_dirs()
    store = V4Store(cfg.db_path)
    try:
        result = run_scheduled_window(cfg, at(17, 20, 10), hk_bars_json=source)
    finally:
        source.chmod(0o600)
    assert result["schedule_status"] == "CANNOT_CONFIRM" and result["execution_mode"] == "DRY_RUN"
    assert result["workload"]["detail"]["reason"] == reason
    assert not store.get_date_bars("HK", DAY)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM quarantine_events WHERE market='HK'").fetchone()[0] == 0
    saved = [json.loads(line) for line in (cfg.logs_dir / "daily_windows" / f"{DAY}_1720.jsonl").read_text().splitlines()]
    assert [record["schedule_status"] for record in saved] == ["RUNNING", "CANNOT_CONFIRM"]


def test_hk_1720_preserves_same_date_filter_and_existing_overflow_quarantine(tmp_path):
    cfg = V4Config.from_env(tmp_path)
    source = tmp_path / "hk.json"
    source.write_text(json.dumps([_bar(), _bar(symbol="03033.HK", volume=5_645_792_859),
                                  _bar(symbol="HK.00002", market="HK", name="真实公司"),
                                  _bar(symbol="00003.HK", trade_date="2026-11-24")]))
    result = run_scheduled_window(cfg, at(17, 20, 10), hk_bars_json=source)
    assert result["schedule_status"] == "PARTIAL"
    assert result["workload"]["detail"]["hk_ingested_accepted"] == 2
    assert result["workload"]["detail"]["hk_ingested_quarantined"] == 1
    assert [bar["symbol"] for bar in V4Store(cfg.db_path).get_date_bars("HK", DAY)] == ["00001.HK", "HK.00002"]


@pytest.mark.parametrize("late_row", [
    _bar(symbol="\ud800"),
    _bar(symbol="00003.HK", volume=5_645_792_859, metadata={"name": "\ud800"}),
    _bar(symbol="invalidHKsymbol"),
    pytest.param(_bar(market="A"), id="conflicting-market"),
])
def test_hk_1720_late_invalid_record_prevents_earlier_quarantine(tmp_path, late_row):
    cfg = V4Config.from_env(tmp_path)
    source = tmp_path / "hk.json"
    source.write_text(json.dumps([_bar(symbol="03033.HK", volume=5_645_792_859), late_row]))

    result = run_scheduled_window(cfg, at(17, 20, 10), hk_bars_json=source)

    assert result["schedule_status"] == "CANNOT_CONFIRM"
    assert result["workload"]["detail"]["reason"] == "HK_NATIVE_INPUT_INVALID"
    store = V4Store(cfg.db_path)
    assert not store.get_date_bars("HK", DAY)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM quarantine_events").fetchone()[0] == 0


def test_a_1610_selection_read_denial_preserves_only_independent_authority(tmp_path):
    cfg = V4Config.from_env(tmp_path / "sandbox")
    _, initial = snapshot(tmp_path)
    inputs, _ = snapshot(tmp_path, a_daily=a_daily_entry(initial.directory))
    selected = tmp_path / "selected.json"
    selected.write_text("[]")
    selected.chmod(0)
    try:
        result = run_scheduled_window(cfg, at(16, 10, 10), evidence_dir=inputs,
                                      completion_clock=lambda: at(16, 45, 30), selections_json=selected)
    finally:
        selected.chmod(0o600)
    assert result["schedule_status"] == "PARTIAL" and result["execution_mode"] == "DRY_RUN"
    assert result["workload"]["downstream"] == {
        "status": "CANNOT_CONFIRM", "reason": "A_SELECTION_SOURCE_UNREADABLE",
        "factor_identity": result["workload"]["downstream"]["factor_identity"],
    }
    with V4Store(cfg.db_path).connect() as db:
        assert db.execute("SELECT count(*) FROM a_daily_publications").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM daily_bars WHERE market='A'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM workbench_selections").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM top200_daily").fetchone()[0] == 0
