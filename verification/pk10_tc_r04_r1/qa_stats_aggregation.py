"""T1–T3 frozen statistical oracles on deterministic synthetic data."""

import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stats_aggregation as stats


def emit(test, **evidence):
    print(json.dumps({"test": test, "status": "PASS", **evidence}, sort_keys=True))


def _filled(*nets):
    return stats.Seat(
        stats.FILLABLE,
        {
            horizon: stats.HorizonOutcome(stats.MATURE, net)
            for horizon, net in zip(stats.HORIZONS, nets)
        },
    )


def t1(contract):
    daily = stats.aggregate_day(
        stats.STAGE,
        [
            _filled(20, 40, 21),
            _filled(30, 21, 20),
            _filled(0, 1, 0),
            _filled(-5, 2, -1),
            stats.Seat(stats.UNFILLABLE, {}),
        ],
    )
    assert contract["arms"] == {"stage": stats.STAGE, "controls": list(stats.CONTROLS)}
    config = contract["metrics"]
    assert (config["primary"], config["cost_stress"], config["auxiliary"]) == (
        "HR_H5_40BP", "HR_H5_60BP", "HR_EQ_H345_AUX"
    )
    assert config["aliases"] == {"HR": "HR_H5_40BP", "HR_PRIMARY": "HR_H5_40BP"}
    assert config["net_unit"] == "basis_points"
    assert daily["HR"] == daily["HR_PRIMARY"] == daily["HR_H5_40BP"] == 0.4
    assert daily["HR_H5_60BP"] == 0.2
    horizons = daily["horizons"]
    assert [horizons[h]["hr_40bp"] for h in stats.HORIZONS] == [0.4, 0.8, 0.4]
    assert math.isclose(daily["HR_EQ_H345_AUX"], 1.6 / 3)
    names = ("HR", "HR_PRIMARY", stats.PRIMARY, stats.STRESS, stats.AUXILIARY)
    emit("T1", **{name: daily[name] for name in names})


def t2(contract):
    unfillable = stats.Seat(stats.UNFILLABLE, {})
    daily = stats.aggregate_day(
        stats.STAGE,
        [
            _filled(10, 20, 60),
            unfillable,
            stats.Seat(stats.UNKNOWN, {}),
            stats.Seat(stats.FILLABLE, {"H5": stats.HorizonOutcome(stats.MISSING)}),
            stats.Seat(stats.FILLABLE, {"H5": stats.HorizonOutcome(stats.IMMATURE)}),
        ],
    )
    h5 = daily["horizons"]["H5"]
    assert daily["attempted_seats"] == contract["daily"]["stage_original_attempted_seats"] == 5
    assert daily["fillable_open_seats"] == 3
    assert daily["fillable_rate"] == 3 / 5
    assert h5["matured_rate"] == 1 / 5
    assert h5["status_counts"] == {
        "MATURE_EXECUTABLE": 1, "KNOWN_UNFILLABLE": 1, "UNKNOWN_TICKET": 1,
        "DATA_MISSING": 1, "NOT_MATURED": 1,
    }
    assert daily[stats.PRIMARY] is daily[stats.STRESS] is daily[stats.AUXILIARY] is None
    assert h5["mean_net_40bp_bps"] == h5["median_net_40bp_bps"] == 60
    all_unfillable = stats.aggregate_day(stats.STAGE, [unfillable] * 5)
    assert all_unfillable[stats.PRIMARY] == all_unfillable[stats.STRESS] == 0
    assert all_unfillable[stats.AUXILIARY] == 0
    assert all_unfillable["horizons"]["H5"]["mean_net_40bp_bps"] is None
    h3_missing = stats.Seat(stats.FILLABLE, {"H5": stats.HorizonOutcome(stats.MATURE, 50)})
    h5_only = stats.aggregate_day(stats.STAGE, [h3_missing, *([unfillable] * 4)])
    assert h5_only[stats.PRIMARY] == 0.2 and h5_only[stats.AUXILIARY] is None
    assert list(stats.ENTRY_STATUSES) == contract["daily"]["entry_ticket_statuses"]
    after_cutoff = stats.Seat(None, {}, pre_entry_outcome=stats.IMMATURE)
    no_entry = stats.aggregate_day(stats.STAGE, [after_cutoff, *([unfillable] * 4)])
    assert no_entry["attempted_seats"] == 5 and no_entry["fillable_rate"] == 0
    assert no_entry[stats.PRIMARY] is no_entry[stats.STRESS] is no_entry[stats.AUXILIARY] is None
    for horizon in no_entry["horizons"].values():
        assert horizon["status_counts"]["NOT_MATURED"] == 1
        assert horizon["status_counts"]["DATA_MISSING"] == 0
        assert horizon["matured_rate"] == 0
        assert horizon["hr_40bp"] is None
        assert horizon["mean_net_40bp_bps"] is horizon["median_net_40bp_bps"] is None
    try:
        stats.aggregate_day(stats.STAGE, [stats.Seat(None, {}), *([unfillable] * 4)])
    except ValueError:
        pass
    else:
        raise AssertionError("An absent ticket without explicit outcome was accepted.")
    try:
        stats.aggregate_day(stats.STAGE, [unfillable] * 4)
    except ValueError:
        pass
    else:
        raise AssertionError("Stage accepted a shortened denominator.")
    emit(
        "T2",
        original_attempted_seats=daily["attempted_seats"],
        fillable_rate=daily["fillable_rate"],
        matured_rate=h5["matured_rate"],
        h5_status_counts=h5["status_counts"],
        h5_hr_40bp=daily[stats.PRIMARY],
        h5_observed_mean_net_40bp_bps=h5["mean_net_40bp_bps"],
        all_unfillable_hr=all_unfillable[stats.PRIMARY],
        no_entry_ticket_status=after_cutoff.entry_ticket,
        no_entry_seat_outcome=after_cutoff.pre_entry_outcome,
        no_entry_horizon_hr={key: value["hr_40bp"] for key, value in no_entry["horizons"].items()},
        no_entry_horizon_net={key: value["mean_net_40bp_bps"] for key, value in no_entry["horizons"].items()},
    )


def _day_with_hits(arm, hits):
    return stats.aggregate_day(arm, [_filled(40, 40, 40)] * hits + [_filled(-10, -10, -10)] * (5 - hits))


def _check_bootstrap(observed, blocks, block_choices):
    fixture_values = [value for block in blocks for value in block]
    estimate = sum(fixture_values) / len(fixture_values)
    means = []
    for choices in block_choices:
        selected = [value for index in choices for value in blocks[index]]
        if selected:
            means.append(sum(selected) / len(selected))
    exceedances = sum(abs(value - estimate) >= abs(estimate) for value in means)
    assert observed["estimate"] == estimate
    assert observed["paired_days"] == len(fixture_values)
    assert observed["usable_days_per_original_block"] == list(map(len, blocks))
    assert observed["bootstrap_valid_draws"] == len(means)
    assert observed["bootstrap_zero_usable_draws"] == 9999 - len(means)
    assert observed["ci95"] == np.percentile(means, [2.5, 97.5], method="linear").tolist()
    if "p_raw" in observed:
        assert observed["p_raw"] == (exceedances + 1) / (len(means) + 1)


def t3(contract):
    sop = contract["paired_sop"]
    assert sop["formal_primary_test_names"] == list(stats.FORMAL_TEST_NAMES) == [
        "PK_TC_V1_STAGE_vs_BASE_UNIVERSE_EW",
        "PK_TC_V1_STAGE_vs_BASE_ACT117_REF",
    ]
    assert (sop["rng"], sop["seed"], sop["resamples"], sop["block_length_exchange_dates"]) == (
        "NumPy PCG64", 20261205, 9999, 20
    )
    assert sop["holm"]["m"] == 2 and sop["holm"]["familywise_alpha"] == 0.05
    assert sop["ci"] == {"percentiles": [2.5, 97.5], "method": "linear"}

    start = date(2024, 10, 1)
    calendar = [
        (start + timedelta(days=index)).isoformat()
        for index in range(64)
        if (start + timedelta(days=index)).weekday() < 5
    ][:45]
    stage, universe, ref = stats.ARMS
    by_arm = {arm: {} for arm in stats.ARMS}
    for index, arm_hits in ((1, (5, 0, 5)), (19, (None, 5, 0)), (21, (5, 0, 0)), (39, (5, 0, 0)), (42, (5, 0, 0))):
        for arm, hits in zip(stats.ARMS, arm_hits):
            if (index, arm) == (39, ref):
                continue
            if (index, arm) == (42, stage):
                seats = [stats.Seat(stats.UNKNOWN, {})] * 5
                by_arm[arm][calendar[index]] = stats.aggregate_day(arm, seats)
            elif hits is None:
                seats = [stats.Seat(stats.UNFILLABLE, {})] * 5
                by_arm[arm][calendar[index]] = stats.aggregate_day(arm, seats)
            else:
                by_arm[arm][calendar[index]] = _day_with_hits(arm, hits)

    result = stats.compare_arms(calendar, by_arm)
    assert result["exchange_days"] == 45 and result["common_primary_days"] == 3
    assert result["bootstrap"]["original_block_sizes"] == [20, 20, 5]
    assert result["annualized_cumulative_approximation_reference_only"]
    names = stats.FORMAL_TEST_NAMES
    first, second = (result["primary"][name] for name in names)
    block_choices = np.random.Generator(np.random.PCG64(20261205)).integers(0, 3, size=(9999, 3))
    _check_bootstrap(first, ((1, -1), (1,), ()), block_choices)
    _check_bootstrap(second, ((0, 0), (1,), ()), block_choices)
    assert first["estimate"] == 1 / 3 and first["estimate"] != 0.5
    assert first["usable_days_per_original_block"] != [3, 0, 0]
    assert first["bootstrap_zero_usable_draws"] > 0
    for control, original_net_blocks in (
        (universe, ((50,), (50,), ())),
        (ref, ((0,), (50,), ())),
    ):
        secondary = result["secondary_mean_net_40bp_bps"][control]
        _check_bootstrap(secondary, original_net_blocks, block_choices)
        assert secondary["coverage"] == {
            "paired_days": 2, "common_primary_days": 3, "fraction_of_common_primary_days": 2 / 3
        }
        assert "p_raw" not in secondary and "p_holm" not in secondary

    by_arm[ref] = {}
    empty = stats.compare_arms(calendar, by_arm)
    assert empty["common_primary_days"] == 0
    for comparison in empty["primary"].values():
        assert comparison["estimate"] is comparison["ci95"] is None
        assert comparison["p_raw"] is comparison["p_holm"] is None
        assert comparison["bootstrap_valid_draws"] == 0
        assert comparison["bootstrap_zero_usable_draws"] == 9999
    for comparison in empty["secondary_mean_net_40bp_bps"].values():
        assert comparison["estimate"] is comparison["ci95"] is None
        assert comparison["coverage"]["fraction_of_common_primary_days"] is None

    ordered = sorted((item["p_raw"], name) for name, item in result["primary"].items())
    small, large = ordered
    assert result["primary"][small[1]]["p_holm"] == min(1.0, 2 * small[0])
    assert result["primary"][large[1]]["p_holm"] == min(1.0, max(2 * small[0], large[0]))
    assert stats.holm_primary(dict(zip(names, (0.03, 0.04)))) == dict(zip(names, (0.06, 0.06)))
    assert stats.holm_primary(dict(zip(names, (0.03, None)))) == dict(zip(names, (0.06, None)))

    emit(
        "T3",
        formal_primary_test_names=list(result["primary"]),
        exchange_days=result["exchange_days"],
        original_block_sizes=result["bootstrap"]["original_block_sizes"],
        primary_usable_days_per_block=first["usable_days_per_original_block"],
        compressed_counterexample=[3, 0, 0],
        seed=result["bootstrap"]["seed"],
        resamples=result["bootstrap"]["resamples"],
        bootstrap_valid_draws=first["bootstrap_valid_draws"],
        bootstrap_zero_usable_draws=first["bootstrap_zero_usable_draws"],
        primary_p_raw=[first["p_raw"], second["p_raw"]],
        primary_p_holm=[first["p_holm"], second["p_holm"]],
        secondary_coverage=result["secondary_mean_net_40bp_bps"][universe]["coverage"],
        no_common_day_estimate=None,
    )


if __name__ == "__main__":
    contract = json.loads((HERE / "PK10_STATS_AGGREGATION_V1_0.json").read_text(encoding="utf-8"))
    t1(contract)
    t2(contract)
    t3(contract)
