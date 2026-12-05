"""Deterministic checks for fixed paired days and the ACT-127 Holm family."""

from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "inputs/modules")]

from split_patch import DIAGNOSTIC, STRATEGY
from paired_family import FAMILY, R6_CONTROLS, compare_family, holm_primary
from stats_aggregation import NET_MEAN, PRIMARY, RESAMPLES, SEED


def metric(hit, net):
    return {PRIMARY: hit, "horizons": {"H5": {NET_MEAN: net}}}


def fixture():
    first = date(2015, 1, 5)
    total_days = (date(2024, 12, 31) - first).days
    calendar = [(first + timedelta(days=i * total_days // 2430)).isoformat() for i in range(2431)]
    excluded = set(calendar[20:760:20])
    fixed = [day for day in calendar if day not in excluded]
    rows = {
        name: {day: metric(hit, net) for day in calendar}
        for name, hit, net in zip((STRATEGY, *R6_CONTROLS), (.60, .50, .58, .62), (5, 1, 2, 3), strict=True)
    }
    for day in excluded:
        rows[R6_CONTROLS[0]][day] = metric(None, 1)
    rows[STRATEGY][fixed[11]] = metric(.60, None)
    return calendar, rows, fixed


def check_holm():
    raw = dict(zip(FAMILY, (.04, .001, .03), strict=True))
    a, b, c = FAMILY
    assert holm_primary(raw) == {a: .06, b: .003, c: .06}
    assert holm_primary({a: .01, b: None, c: .02}) == {a: .03, b: None, c: .04}


def check_pairing():
    calendar, rows, fixed = fixture()
    result = compare_family(calendar, rows, fixed)
    assert result["formal_primary_family"] == list(FAMILY) and result["holm_m"] == 3
    assert result["fixed_common_eval_dates"] == fixed
    assert result["exchange_days"] == 2431 and result["common_primary_days"] == 2394
    assert result["bootstrap"]["original_block_sizes"] == [20] * 121 + [11]
    assert result["bootstrap"]["draw_indices_shape"] == [9999, 122]
    draws = np.random.Generator(np.random.PCG64(SEED)).integers(0, 122, size=(RESAMPLES, 122))
    assert result["bootstrap"]["draw_indices_sha256_int64le"] == sha256(draws.astype("<i8").tobytes()).hexdigest()
    for name, expected in zip(FAMILY, (.10, .02, -.02), strict=True):
        primary = result["primary"][name]
        assert primary["paired_days"] == 2394 and primary["bootstrap_valid_draws"] == 9999
        assert primary["usable_days_per_original_block"][:3] == [20, 19, 19]
        np.testing.assert_allclose(primary["ci95"], [expected, expected], rtol=0, atol=1e-14)
        assert primary["p_holm"] == .00030000000000000003
    for comparison in result["secondary_mean_net_40bp_bps"].values():
        assert comparison["coverage"]["paired_days"] == 2393

    try:
        compare_family(calendar, {**rows, DIAGNOSTIC: rows[R6_CONTROLS[0]]}, fixed)
    except ValueError as exc:
        assert "candidate and the three fixed ACT-125 arms" in str(exc)
    else:
        raise AssertionError("The read-only liquidity diagnostic entered the formal family")

    rows[STRATEGY][fixed[0]] = metric(None, 5)
    try:
        compare_family(calendar, rows, fixed)
    except ValueError as exc:
        assert "Candidate loses 1 fixed ACT-125 paired days" in str(exc)
    else:
        raise AssertionError("Missing candidate label on a fixed date was silently accepted")


if __name__ == "__main__":
    check_holm()
    check_pairing()
    print(json.dumps({"test": "R6_FIXED_PAIRING_SHARED_DRAWS_AND_HOLM_M3", "status": "PASS"}))
