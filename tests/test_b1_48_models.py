"""Directional FIP, causal whiteboxes, exact pool and benchmark fit-input contracts."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

import b1_48_models as models
import b1_48_source as source


def test_dgw_id_counts_zero_in_60_day_denominator_and_excludes_future():
    raw = np.r_[.01 * np.ones(45), np.zeros(15), -.2, .4]
    before = source.fip60(raw)
    after = source.fip60(np.r_[raw[:60], .8, .6])
    assert np.isnan(before[:59]).all()
    assert before[59] == -.75
    assert after[59] == before[59]
    assert after[60] != before[60]
    broken = raw.copy()
    broken[0] = np.nan
    assert np.isnan(source.fip60(broken)[59])


def test_first_bullish_cross_requires_adjacent_known_observation():
    w = np.array([.9, 1.1, 1.2, np.nan, 1.3, 1., 1.2])
    y = np.ones(len(w))
    assert source.first_bull_flip(w, y).tolist() == [False, True, False, False, False, False, True]


def test_published_hot60_amount_and_return_tails_and_market_volatility_veto():
    codes = [f"{600000 + j}.SH" for j in range(50)]
    sector = {c: j // 10 for j, c in enumerate(codes)}
    within = np.arange(50) % 10
    amount = within[:, None] + 1.
    r20 = within[:, None] * .01
    r60 = np.repeat([.10, .40, .15, .20, .25], 10)[:, None]
    vol = np.full((50, 1), .03)
    vol[10:20, 0] = .01
    vol[10, 0] = .99
    trend = np.ones((50, 1))
    trend[11, 0] = 0
    hit = source._hot_lag_bits((amount, r20, r60, vol, trend), codes, sector, range(5))
    assert np.flatnonzero(hit[:, 0]).tolist() == [12, 13, 14]


def test_relative_target_ranks_after_actual_exit_embargo_without_market_outcome():
    days = pd.bdate_range("2022-11-01", "2023-01-20").strftime("%Y%m%d").astype(int).to_numpy()
    signal = np.repeat(np.arange(len(days)), 30)
    actual = signal + 5
    values = np.tile(np.linspace(-.1, .15, 30), len(days))
    market = np.zeros((len(days), 8))
    market[:, 2] = .1
    data = {"pool": "light", "calendar": days, "signal": signal, "market": market,
            "returns": {5: values}, "exit": {5: actual}}
    fit, test, target, proof = models.target_design(data, 2023, "BEAR")
    first = int(np.searchsorted(days, 20230101))
    assert np.max(actual[fit]) == first - 11
    assert proof["strict_intervening_sessions"] == 10
    assert np.all(days[signal[test]] >= 20230101)
    np.testing.assert_allclose(target[:30], np.linspace(0, 1, 30))
    revised = {**data, "returns": {5: np.where(actual > first - 11, -.99, values)}}
    _, _, safe_rank, revised_proof = models.target_design(revised, 2023, "BEAR")
    np.testing.assert_array_equal(safe_rank, target)
    assert revised_proof["target_excess_sha256"] == proof["target_excess_sha256"]


def test_reference_paths_cover_all_ntb_horizons_and_early_open_target():
    n = 20
    days = np.arange(20230501, 20230501 + n)
    o = np.stack((np.full(n, 10.), np.full(n, 20.)))
    c = o * np.linspace(1, 1.8, n)
    low = o - .3
    low[0, 0] = 11.
    able = np.ones((2, n), bool)
    data = {"calendar": days, "codes": np.array(("600000.SH", "000001.SZ")),
            "signal": np.array([0, 0]), "code": np.array([0, 1]),
            "market_open": o, "market_close": c, "market_low": low,
            "action_scale": np.ones_like(o), "action_shift": np.zeros_like(o),
            "buy_open": able, "sell_open": able, "sell_close": able}
    labels = source._cohort_labels(data, make_benchmark=True)
    assert set(labels["benchmark"]) == set(range(3, 11))
    assert labels["benchmark_exit"][7][0] == 7
    assert labels["benchmark_early_exit"][0] == 2
    assert labels["early_exit"][5][0] == 2
    assert labels["early_exit"][5][1] == 5
    assert labels["early_trigger"].tolist() == [True, False]


def test_fit_interface_fails_when_macro_column_or_missing_recovery_weight():
    with pytest.raises(RuntimeError, match="FEATURE_CONTRACT"):
        models._validate_matrix({"pool": "light", "x": np.zeros((1, 17), dtype=np.float32),
                                 "feature_names": source.FEATURES + ("B60",), "signal": [0]}, "light")
    with pytest.raises(RuntimeError, match="RECOVERY_INVENTORY_INCOMPLETE_DO_NOT_REFIT"):
        models.train({}, Path(__file__).resolve() / "absent-weights", recover=True)
