"""Focused acceptance fixtures for the isolated ensemble evaluator."""

from dataclasses import replace
from hashlib import sha256
import json

import numpy as np
import pandas as pd
import pytest

from research.ensemble import v4_ensemble_evaluator as evaluator


def sample_tape(n=13, c=2):
    empty = np.ones((n, c), dtype=bool)
    return evaluator.Tape(pd.Index([f"600{i:03}.SH" for i in range(c)]),
                          np.ones((n, c)), np.ones((n, c)), empty.copy(), empty.copy(), empty.copy())


def test_spearman_ties_and_common_keys():
    s = evaluator.DayScore(np.array([3, 2, 1, 0]), np.array([9., 4., 1., 1.]), np.array([3]))
    t = evaluator.DayScore(np.array([0, 1, 2, 4]), np.array([2., 2., 3., 8.]), np.array([4]))
    n, rho, state = evaluator.rank_correlation(s, t)
    assert n == 3 and rho == pytest.approx(1) and state == "OK"
    assert evaluator.rank_correlation(s, replace(t, values=np.ones(4)))[2] == "CONSTANT_COMMON_SCORE"


def test_event_horizon_uses_same_signal_date_and_separates_immature():
    tape = sample_tape(n=8, c=4)
    tape.opening[6, 0] = 1.1
    tape.opening[6, 1] = 1.2
    tape.tradable[1, 2] = False
    tape.tradable[6, 3] = False
    base = pd.DataFrame({"day": [0, 0, 0, 3, 0], "code": [0, 1, 2, 0, 3],
                         "resonance": [True, False, True, True, True]})
    f = evaluator.attach_outcomes(base, tape, [3, 4, 5])
    result = evaluator.paired_event_rows(f, 5, 40)
    assert f.loc[3, "status_5"] == "NOT_MATURED"
    assert result["matched_signal_days"] == 1
    assert result["resonance_n"] == result["exclusive_n"] == 1
    assert result["delta_mean"] == pytest.approx(-.1)
    assert result["entry_one_price_stock_days"] == 1
    assert result["exit_one_price_stock_days"] == 1
    assert f.loc[4, "status_5"] == "EXIT_ONE_PRICE_PROXY_EXCLUDED"


def test_funded_cycle_preserves_failed_entry_cash_and_delays_exit():
    tape = sample_tape()
    tape.tradable[1, 1] = False
    tape.tradable[6, 0] = False
    tape.opening[7, 0] = 1.2
    d = evaluator.replay_curve(tape, {0: [0, 1], 5: [1]}, 0, 12, np.ones(13, dtype=bool), 40)
    notional = .04 / 1.002
    assert d.loc[1, "entry_excluded"] == 1
    assert d.loc[1, "cash"] == pytest.approx(.96)
    assert d.loc[6, "due_exit_still_missing"] == d.loc[6, "reuse_blocked"] == 1
    assert d.loc[6, "due_exit_one_price"] == 1
    assert d.loc[6, "stale_marks"] == 0
    assert d.loc[7, "sold"] == 1
    assert d.loc[7, "nav"] == pytest.approx(1 + notional * (.2 - .004))
    assert d.loc[12, "open_positions"] == 0
    assert (d["cash"] >= 0).all()


def test_native_gap_cannot_fill_dual_slate():
    a = np.arange(30)
    b = np.arange(20, -1, -1)
    assert evaluator.ensemble_order([a, b]) == [1, 2, 3, 4, 5]
    assert evaluator.ensemble_order([a, np.array([], dtype=int)]) == []


def fixture_file(directory, name, content):
    path = directory / name
    path.write_bytes(content)
    return {"path": str(path), "bytes": len(content), "sha256": sha256(content).hexdigest()}


def test_config_enabled_third_fills_pairwise_slots_without_changing_dual_policy(tmp_path, monkeypatch):
    assets = {label: fixture_file(tmp_path, label, label.encode()) for label in evaluator.ASSETS}
    models = []
    for identity in ("B1", "PFT", "THIRD"):
        score = fixture_file(tmp_path, identity + "_2008.parquet", identity.encode()) | {"year": 2008, "rows": 25}
        receipt = fixture_file(tmp_path, f"{identity}.json", json.dumps({
            "binding": assets, "independent": {"status": "PASS"},
            "pit_certified": False, "exports": [score]}).encode())
        models.append({"id": identity, "enabled": identity != "THIRD", "root": str(tmp_path),
                       "receipt": identity + ".json", "receipt_sha256": receipt["sha256"],
                       "authority_section": "binding", "annual_scores_section": "exports",
                       "independent_verdict_path": ["independent", "status"], "independent_verdict": "PASS",
                       "file_pattern": identity + "_{year}.parquet", "model_tag": identity, "gap_section": None})
    registry = {"schema_version": 1, "window": {"start": "2008-01-01", "end": "2008-12-31"},
                "assets": assets, "models": models, "rules": {
                    "fusion_models": ["B1", "PFT"], "primary": "B1",
                    "r1_ensemble": "COMMON_TOP10_THEN_COMMON_TOP20_THEN_ROUND_ROBIN",
                    "portfolio_sleeves": 5, "top_k": [10, 20], "event_horizons": [3, 4, 5],
                    "round_trip_bp": [40, 60], "annualization_sessions": 252}}
    axis = evaluator.Axis(pd.to_datetime(["2008-01-02"]), np.array(["R1"]), 0, {}, {2008: (0, 0)})
    tape = sample_tape(n=1, c=25)
    codes = np.arange(25)
    def mock_year(model, year, tape, axis):
        row = evaluator.DayScore(codes, codes.astype(float), np.roll(codes, {"B1": 0, "PFT": 1, "THIRD": 4}[model.model_id]))
        return {0: row}, []
    monkeypatch.setattr(evaluator, "load_model_year", mock_year)
    _, two = evaluator.pin_inputs(registry)
    original = evaluator.daily_evidence(two, tape, axis, registry)
    registry["models"][-1]["enabled"] = True
    _, three = evaluator.pin_inputs(registry)
    enriched = evaluator.daily_evidence(three, tape, axis, registry)
    assert set(enriched[0]["pair"]) == {"B1+PFT", "B1+THIRD", "PFT+THIRD"}
    assert "B1+PFT+THIRD" in enriched[-1]
    assert enriched[4]["A_ICE_FUSION"] == original[4]["A_ICE_FUSION"]
    assert enriched[4]["B_ICE_ONLY"] == original[4]["B_ICE_ONLY"]
    (tmp_path / "THIRD_2008.parquet").write_bytes(b"broken")
    with pytest.raises(ValueError, match="SHA-256"):
        evaluator.pin_inputs(registry)
