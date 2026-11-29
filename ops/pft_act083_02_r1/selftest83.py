"""No-data synthetic checks for the actual ACT-083-02 candidate."""
from copy import deepcopy
from io import BytesIO
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

from act83_contracts import (INDEX, REPS, ROOT, EvidenceIO, Series, admitted,
                            cutoff_index_dates, evaluation_apis, require)
from features import (HYST, INVALID, M1, M2, M5, P, RESIDUAL, UNKNOWN, aligned_axes,
                      bucket_cross_section, build_features, hysteresis, market_states, trajectory)
from statistics83 import (M, decide, inference, launch_worker_shards, make_weights, multipletests,
                          tail_bounds, worker)


def test_prefix_and_future_perturb():
    def fixture(n=771, perturb_after=None, scale=1.0):
        source = {}
        for symbol in range(41):
            code = INDEX if symbol == 0 else f"TOY_{symbol:02}"
            i = np.arange(n, dtype=float)
            close = (50 + symbol * 0.51 + i * (0.04 + symbol / 7000) + np.sin(i / (5 + symbol / 25))) * scale
            opening = close + 0.05 * np.cos(i) * scale
            high, low = np.maximum(close, opening) + 0.8 * scale, np.minimum(close, opening) - 0.8 * scale
            volume = 1100 + (i % 7) * (symbol + 13)
            if perturb_after is not None:
                # Independent, valid, deliberately large changes in each future OHLCV coordinate.
                q = slice(perturb_after, None)
                close[q] *= 10 + symbol
                opening[q] *= 8 + symbol
                high[q] *= 15 + symbol
                low[q] *= 3
                volume[q] *= 1000 + symbol * 31
            if symbol == 6:
                volume[239] = 0  # genuine synthetic missing-stock challenge before every D
            bars = tuple(SimpleNamespace(trade_date=f"{k:04}", open=o, high=h, low=l, close=c, volume=v,
                                          positive_ohlc=min(o, h, l, c) > 0)
                         for k, (o, h, l, c, v) in enumerate(zip(opening, high, low, close, volume, strict=True)))
            source[code] = Series(bars, lambda q: q.positive_ohlc and q.volume > 0)
        return build_features(source, None)

    def assert_prefix(a, b, end, scale):
        exact = (scale == 1)
        for index in (0, 2, 3, 7):
            require(a[index][:end] == b[index][:end], f"D-only journal #{index} has a prefix/scale difference")
        require(a[1] == b[1] and np.array_equal(a[6][:end], b[6][:end]),
                "the full 40-stock cross-section changed before or at D")
        def same(left, right, factor=1.0):
            x, y = left[:end], right[:end]
            if x.dtype.kind in "OUSb":
                return np.array_equal(x, y)
            return (np.array_equal(x, y, equal_nan=True) if exact
                    else np.allclose(x * factor, y, rtol=1e-12, atol=1e-12, equal_nan=True))
        for i in (4, 5):
            for original, observed in zip(a[i], b[i], strict=True):
                for k in original:
                    require(same(original[k], observed[k]), f"{k} has a future prefix/scale difference")
        for i in (8, 9, 10):
            require(same(a[i], b[i], scale), "price-level state intermediate has a future/scale difference")

    all_ = fixture()
    for endpoint in (254, 761, 766):
        assert_prefix(all_, fixture(n=endpoint), endpoint, 1.0)
        assert_prefix(all_, fixture(perturb_after=endpoint), endpoint, 1.0)
    for mult in (2.0, .5):
        assert_prefix(all_, fixture(scale=mult), 771, mult)


def test_sufficient_window_and_hysteresis():
    x = np.linspace(20, 40, 254)
    states, _, _, _ = market_states(x, np.ones_like(x))
    require(all(s == INVALID for s in states[:253]) and states[-1] != INVALID,
            "254-bar gate is off by one")
    raw = [M1, M1, M1, M2, M2, M2, RESIDUAL, M1, M1, INVALID, M1, M1, M1, M5]
    j = hysteresis(raw)
    require([s[3] for s in j] == [UNKNOWN, UNKNOWN, M1, M1, M1, M2, UNKNOWN,
                                   UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN, M1, M1],
            "3D confirmation backfilled or bridged a reset")
    require(j[3][4] and j[-1][4] and j[6][5] == "RESIDUAL_RAW" and j[9][5] == "INVALID_RAW",
            "3D journal audit fields inconsistent")


def test_active_stock_axis_and_ties():
    n = 125
    x = np.linspace(10, 30, n)
    y = aligned_axes(x, x, x * 2)
    require(np.isnan(y["ER120"][119]) and y["ER120"][120] == 1.0
            and abs(y["Beta120"][120] - 1) < 1e-12, "aligned 121-row stock profile differs")
    with_gap = x.copy()
    with_gap[50] = np.nan
    require(np.isnan(aligned_axes(with_gap, x, x * 2)["Vol120"]).all(), "missing bar was forward-filled")
    almost = [dict(Vol120=np.array([2.0]), ER120=np.array([0.1])) for _ in range(19)]
    buckets, j = bucket_cross_section(almost)
    require(set(buckets.ravel()) == {"UNKNOWN_XS_LT20"} and j[0][0] == 19, "19-stock median executed")
    buckets, j = bucket_cross_section(almost + [dict(Vol120=np.array([2.0]), ER120=np.array([0.1]))])
    require(set(buckets.ravel()) == {P[0]} and j[0] == (20, 20, 20, 20, 0, 0, 0), "ties or empty buckets changed")


def test_trajectory_guards():
    falling = np.linspace(100, 80, 21)
    increasing = np.linspace(99, 150, 21)
    empty = np.full(len(falling), "", dtype="<U32")
    g = trajectory(increasing, falling, empty)
    require(g["quadrant"][-1] == UNKNOWN and g["reason"][-1] == "RECOVERY_UNOBSERVABLE",
            "unobservable D trough entered Q1..Q4")
    g = trajectory(increasing, increasing, empty)
    require(g["quadrant"][-1] == UNKNOWN and g["reason"][-1] == "FEW_DOWN_DAYS"
            and g["DD_DENOM_CLAMPED"][-1], "resilience proxy entered Q1..Q4")
    invalid = increasing.copy()
    invalid[0] = np.nan
    empty[0] = "ADJ_BREAK"
    g = trajectory(invalid, falling, empty)
    require(g["reason"][-1] == "ADJ_BREAK", "baseline adjustment break forward-filled")
    empty[0] = "INVALID_PRICE"
    require(trajectory(invalid, falling, empty)["reason"][-1] == "INVALID_PRICE", "invalid base reason lost")


def test_resample_indices_and_FDR():
    sw, dw, key = make_weights(43, 40)
    again1, again2, key2 = make_weights(43, 40)
    require(key == key2 and np.array_equal(sw, again1) and np.array_equal(dw, again2)
            and (sw.sum(axis=1) == 40).all() and (dw.sum(axis=1) == 43).all(), "shared indices not deterministic")
    run, _ = worker((0, sw[:6], dw[:6], np.array([0, 1]), np.array([0, 0]), np.array([0, 0]), np.array([1., 1.])))
    require(np.array_equal(run[:, 0], run[:, 1], equal_nan=True) and np.isnan(run[:, 2:]).all(),
            "common index weighting or empty-cell behavior violated")
    p = np.array([.01, .04, .03, .05])
    require(np.allclose(multipletests(p), [.04, .05, .05, .05]), "BH incorrect")
    require(np.all(multipletests(p, by=True) >= multipletests(p)), "BY is not at least BH")
    table = [dict(observed_n=30 if j == 0 else 0, t10_stocks=12 if j == 0 else 0, mean=.1 if j == 0 else None)
             for j in range(M)]
    reps = np.full((REPS, M), np.nan)
    reps[:, 0] = .1
    inference(table, reps)
    require(table[0]["cross_resampling"]["p"] == 1 / (REPS + 1), "centered single-sided p formula incorrect")
    require(all(row["cross_resampling"]["p"] == 1 for row in table[1:]), "NOT_TESTABLE cells removed from full family")
    reps[0, 0] = np.nan
    inference(table, reps)
    require(table[0]["cross_resampling"]["status"] == "NOT_TESTABLE", "999/1000 incorrectly tested")


def test_tail_bounds_and_frozen_verdict():
    t = tail_bounds([True, None, False, None])
    require((t["lower_bound"], t["conservative_upper_bound"]) == (.25, .75), "tail unknowns were treated as safe")
    row = dict(cell_id="L1/test", observed_n=30, t10_stocks=12, mean=.03,
               after_top3_exclusion={"mean": .01}, early={"observed_n": 15, "mean": .01},
               late={"observed_n": 15, "mean": .01}, standard_tail={"conservative_upper_bound": .20},
               cross_resampling={"CI95": [.001, .05], "BY_q": .20})
    expect = {None: "INCONCLUSIVE_HOLD", .251: "REJECT_FRAMEWORK", .25: "CONTINUE_TO_PREREG_VALIDATION"}
    for ratio, status in expect.items():
        require(decide([deepcopy(row)], ratio)["status"] == status, "verdict order or inclusive thresholds changed")
    row["after_top3_exclusion"]["mean"] = 0.0
    require(decide([row], .2)["status"] == "REJECT_FRAMEWORK", "all adequate cells removal gate missed")


def test_index_gate_signed_member_with_trailing_rows():
    retained = b"D,close,volume\n2025-09-29,100,10\n2025-09-30,101,11\n"
    # Poisoned trailing non-date bytes must remain unconsumed, even with a hash over the envelope.
    sentinel = b"2025-10-01"
    stream = BytesIO(retained + sentinel + b",\xff,\xfe\n2025-10-02,130,40\n")
    require(cutoff_index_dates(stream) == ["2025-09-29", "2025-09-30"],
            "post-cutoff row leaked into projected index dates")
    require(stream.tell() == len(retained) + len(sentinel) and stream.read(2) == b",\xff",
            "index date-only gate consumed post-cutoff quote bytes")


def test_spawn_after_frozen_helper_import(audit, r2):
    frozen = r2["input_hashes"]["S2B_07_switch_cooldown"]
    engine = frozen["frozen_feature_engine"]
    evaluation = frozen["bound_scripts"]["evaluation.py"]
    audit.from_receipt("spawn fixture frozen feature_engine source only", engine)
    audit.from_receipt("spawn fixture frozen evaluation source only", evaluation)
    original_path = tuple(sys.path)
    evaluation_apis(Path(engine["path"]).parent, audit)
    require(tuple(sys.path) == original_path, "frozen helper import leaked into spawn sys.path")
    task = (0, np.array([[1, 0], [0, 1]]), np.array([[1], [1]]), np.array([0, 0]),
            np.array([0, 1]), np.array([0, 0]), np.array([0.25, -0.125]))
    (values, worker_receipt), = launch_worker_shards([task], 1)
    require(values.shape == (2, M) and np.array_equal(values[:, 0], [0.25, -0.125])
            and np.isnan(values[:, 1:]).all(), "spawn minishard did not return exact fixture weighted means")
    require(worker_receipt["pid"] != os.getpid()
            and worker_receipt["process_start_method"] == "spawn"
            and Path(worker_receipt["worker_module"]) == ROOT / "statistics83.py"
            and Path(worker_receipt["contracts_module"]) == ROOT / "act83_contracts.py",
            "fixture worker did not spawn with the exact R1 namespace")
    return {**worker_receipt, "parent_pid": os.getpid(), "parent_sys_path_restored": True,
            "fixture_means": values[:, 0].tolist(), "opens_real_quote_sources": 0}


def run_synthetic(audit=None, r2=None):
    tests = (test_prefix_and_future_perturb, test_sufficient_window_and_hysteresis,
             test_active_stock_axis_and_ties, test_trajectory_guards, test_resample_indices_and_FDR,
             test_tail_bounds_and_frozen_verdict, test_index_gate_signed_member_with_trailing_rows)
    for t in tests:
        t()
    if audit is None:
        audit = EvidenceIO()
    if r2 is None:
        r2 = admitted(audit)
    spawn_receipt = test_spawn_after_frozen_helper_import(audit, r2)
    statuses = [{"test": t.__name__, "status": "PASS"} for t in tests]
    statuses.append({"test": test_spawn_after_frozen_helper_import.__name__, "status": "PASS"})
    return dict(status="PASS", synthetic_only=True, tests=statuses, tests_n=len(statuses),
                spawn_worker_minishard=spawn_receipt,
                actual_quote_reads=0, actual_forward_outcomes=0, fit_actual=0,
                H3_prefix_days_in_fixture=[254, 761, 766], H3_cross_section_stock_count=40,
                H3_future_perturbed_coordinates=["open", "high", "low", "close", "volume"],
                H3_full_state_branch_journal_axis_quadrant_bucket_prefix_differences=0,
                H3_common_price_scales=[2.0, 0.5])
