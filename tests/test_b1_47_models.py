from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

import b1_47_models as models
import b1_47_source as source


def test_peer_median_self_exclusion_and_lexical_ties():
    row = np.arange(60, dtype=float)
    repeated = np.repeat(row[None, :], 12, axis=0)
    recent = np.array([0., 1, 2, 3, 4, 5, 6, 7, 8, 9, 100, 1000])
    got = source.peer_spread(repeated, recent, np.arange(12))
    assert got[0] == 5.5
    assert got[11] == 4.5 - 1000
    assert np.isnan(source.peer_spread(repeated, recent, np.arange(10))).all()


def test_causal_rank_has_nan_tie_and_singleton_support():
    actual = source.rank_block(np.array([[1, np.nan], [1, 5.], [2., np.nan], [np.nan, np.nan]]))
    np.testing.assert_allclose(actual, [[.25, np.nan], [.25, .5], [1., np.nan], [np.nan, np.nan]], equal_nan=True)


def test_feature_path_does_not_look_past_signal_date():
    paths = np.arange(300, dtype=float)[:, None] * .003 + np.array([10., 10.2, 9.9, 10.1])
    volume = np.ones(300) * 50000
    amount = np.ones(300) * 1e8
    scale = np.ones(300)
    shift = np.zeros(300)
    original, amount0 = source.instrument_features(paths, volume, amount, scale, shift)
    paths[281:] *= 2
    volume[281:] *= 3
    amount[281:] *= 4
    updated, amount1 = source.instrument_features(paths, volume, amount, scale, shift)
    np.testing.assert_array_equal(original[:281], updated[:281])
    np.testing.assert_array_equal(amount0[:281], amount1[:281])


def test_scheduled_limit_down_defers_to_open_with_exact_affine_basis_and_fees():
    opened = np.array([10, 10, 11, 9, 8, 9.], dtype=float)
    close = opened + .7
    scale = np.array([1., 1., 1., .5, .5, .5])
    shift = np.array([0., 0., 0., 2., 2., 2.])
    buy = np.ones(6, dtype=bool)
    sell = np.array([True, True, False, True, True, True])
    net, actual, execution = source._net_label(opened, close, scale, shift, buy,
                                                sell, sell, np.array([0]), np.array([2]), False)
    assert actual[0] == 3
    assert execution[0] == 9
    np.testing.assert_allclose(net[0], (9 * .5 + 2) / (10 * .5 + 2) * source.ROUND_TRIP_40 - 1)


def test_purged_design_excludes_actual_candidate_and_benchmark_exit_and_keeps_D_scores():
    prior = np.arange(20220001, 20220101)
    calendar = np.r_[prior, [20230103, 20230104]]
    sig = np.repeat(np.arange(len(calendar)), 10)
    is_bear = np.tile(np.array([.2, .5]), len(calendar) // 2)
    market = np.zeros((len(calendar), 8))
    market[:, 2] = is_bear
    event_exit = sig + 2
    b_exit = np.arange(len(calendar)) + 2
    event_exit[1] = 90
    b_exit[2] = 90
    outcome = np.tile(np.arange(10) / 100 - .04, len(calendar))
    data = {"calendar": calendar, "signal": sig, "market": market,
            "returns": {2: outcome}, "exit": {2: event_exit}, "benchmark": {2: np.zeros(len(calendar))},
            "benchmark_exit": {2: b_exit}}
    tr, tests, target, labels, details = models._fit_matrix(data, 2, 2023, "BEAR")
    assert len(tests) == 10
    assert 0 in tr and 1 not in tr and 20 not in tr
    assert details["latest_allowed_exit_idx"] == 89
    assert event_exit[tr].max() <= 89 and b_exit[sig[tr]].max() <= 89
    assert sorted(set(labels)) == [0, 1]
    assert np.all((target >= 0) & (target <= 1))


def test_static_name_veto_is_strictly_after_observation_before_pool_and_does_not_edit_source():
    calendar = np.array([20260811, 20260812, 20260813, 20261203])
    days = np.arange(4)
    xs = np.arange(12).reshape(4, 3)
    turnover = np.arange(4) + 1e8
    positions = dict.fromkeys(range(3), (days, xs, turnover))
    codes = ("603843.SH", "600001.SH", "600002.SH")
    names = {"603843.SH": "*ST正平", "600001.SH": "ST华缘", "600002.SH": "STOCK A"}
    result, proof = source._static_veto(
        positions, codes, calendar, names, {"vintage": 20260812, "sha256": "fixture"})
    np.testing.assert_array_equal(result[0][0], np.array([0, 1]))
    np.testing.assert_array_equal(result[1][0], np.array([0, 1]))
    assert result[2] is positions[2]
    np.testing.assert_array_equal(positions[0][0], days)
    assert proof["oldest_affected_signal_date"] == 20260813
    assert proof["removed_rows"] == 4
    assert proof["by_date"] == [{"date": 20260813, "count": 2}, {"date": 20261203, "count": 2}]


def test_recovery_missing_weight_fails_before_creating_a_new_fit(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(models.os, "cpu_count", lambda: 18)
    data = {"x": np.zeros((1, len(models.FEATURES)), np.float32),
            "feature_names": models.FEATURES, "calendar": np.array([20261201])}
    missing = tmp_path / "must_not_create"
    with pytest.raises(RuntimeError, match="INVENTORY_INCOMPLETE_DO_NOT_REFIT"):
        models.train(data, missing, recover=True)
    assert not missing.exists()
