"""Synthetic gates for the price-only identity and drift experiment."""
from collections import Counter
from pathlib import Path
import struct

import numpy as np

from ..qgqm_act105.engine import Tape
from ..qgqm_act105.local_daily import packed_day_index, raw_day_records, rehab_prefix
from ..qgqm_act105.source import FIRST, LAST, GateError, require
from .engine import Drift, Profile, derangements, long_profile, market_regimes, risk_groups, settle_profile, upper_shadow, wrong_identity


def check_gates(ids, allow_path):
    cases = {"T1": window_and_groups(), "T2": shuffle_and_drift(), "T3": data_boundaries(ids, allow_path)}
    return {key: {"status": "PASS" if all(result.values()) else "FAIL", "checks": {check: bool(passed) for check, passed in result.items()}}
            for key, result in cases.items()}


def window_and_groups():
    history = np.full((285, 4), np.nan)
    history[:252, 0] = .3
    history[252:, 0] = .7
    history[:147, 1] = .1
    history[147:161, 1] = .1
    history[:168, 2] = .4
    for block in range(10):
        history[block * 21:block * 21 + 16, 3] = .5
    history[210:224, 3] = .5
    p, blocks, count = long_profile(history, 271)
    ids = np.array([f"{i:06d}.SZ" for i in range(120)])
    regime = np.full(len(ids), "L10")
    vector = np.arange(len(ids), dtype=float)
    _, fallback1, groups1, audit = risk_groups(ids, regime, vector, vector, vector >= 0)
    _, fallback2, groups2, _ = risk_groups(ids, regime, vector, vector, vector < 49)
    _, fallback3, _, _ = risk_groups(ids, regime, vector, vector, vector < 20)
    _, fallback0, groups0, _ = risk_groups(ids, regime, vector, np.tile([0., 1., 2.], 40), vector >= 0)
    permuted = np.array([index % 9 * 24 + index // 9 for index in range(216)], dtype=float)
    wide_ids = np.array([f"{i:06d}.SZ" for i in range(216)])
    _, retained, wide, _ = risk_groups(wide_ids, np.full(216, "L10"), np.arange(216), permuted,
                                       np.ones(216, dtype=bool))
    tape = Tape.empty(["2018-06-01"], ["000001.SZ", "000002.SZ"], [None, None])
    tape.high[0] = [6, 5]
    tape.opening[0] = [4, 5]
    tape.close[0] = [5, 5]
    tape.low[0] = [2, 5]
    lag_tape = Tape.empty(["2020-03-31"] * len(history), ids, [None] * len(ids))
    lag_tape.amount[:] = np.arange(len(ids)) + 20
    u = np.repeat(history[:, :1], len(ids), axis=1)
    amp = np.repeat(vector[None, :], len(history), axis=0)
    baseline = settle_profile(lag_tape, u, amp, 271)
    lag_tape.amount[271:] = -1
    amp[271:] = np.nan
    lagged = settle_profile(lag_tape, u, amp, 271)
    return {
        "lagged_risk_groups_unchanged_by_anchor_and_future": bool(
            len(baseline.groups) and np.array_equal(baseline.group, lagged.group)),
        "right_exact_252_and_recent_20_excluded": bool(np.isclose(p[0], .3) and count[0] == 252),
        "minimum_blocks_and_days": bool(blocks[2] == 8 and count[2] == 168 and np.isclose(p[2], .4)),
        "failing_block_days_excluded": bool(blocks[3] == 10 and count[3] == 160 and np.isnan(p[3])),
        "seven_blocks_fail": bool(blocks[1] == 7 and np.isnan(p[1])),
        "amount_dimension_merge": bool(np.all(fallback1 == 1) and len(groups1) == 3 and
                                       audit[0]["merged_amount_amp_terciles"] == [1, 2, 3]),
        "amp_dimension_merge": bool(np.all(fallback2[:49] == 2) and len(groups2) == 1),
        "unsupported_regime_kept_unknown": bool(np.all(fallback3 == -1)),
        "retains_nine_supported_cells": bool(np.all(retained == 0) and len(wide) == 9),
        "small_cells_are_not_retained": bool(np.all(fallback0 == 1) and len(groups0) == 3),
        "groups_mutually_exclusive": len(set(np.concatenate(list(wide.values())))) == 216,
        "chinext_effective_date_is_historical": (market_regimes(("300001.SZ",), "2020-08-21")[0] == "L10"
                                                 and market_regimes(("300001.SZ",), "2020-08-24")[0] == "L20"),
        "upper_shadow_and_flat_rejection": bool(np.isclose(upper_shadow(tape)[0, 0], .25)
                                               and np.isnan(upper_shadow(tape)[0, 1])),
    }


def shuffle_and_drift():
    rng = np.random.default_rng(107)
    n = 24
    donors = derangements(n, rng)
    indices = np.arange(n)
    base = np.linspace(.2, .6, n)
    raw = np.linspace(.3, .5, n)
    p = Profile(raw, None, None, None, None, {}, [], base, np.full(n, .5), None)
    wrong = wrong_identity(p, indices, donors)

    groups = {"test": indices}
    drift = Drift(n, np.random.default_rng(107))
    before, fired, recoveries, shadows = [], [], [], []
    stresses = [.16, .15, .16, .17, .09, np.nan, .09, .10, .09, .09, .09]
    for month, stress in enumerate(stresses):
        distances = np.full(n, .05)
        distances[:2] = stress
        alerts, recovered, random = drift.update(month, distances, groups)
        before.append(drift.active.copy())
        fired.append(alerts.copy())
        recoveries.append(recovered.copy())
        shadows.append(random.copy())
    return {
        "199_derangements_never_fixed": bool(donors.shape == (199, n) and np.all(donors != indices)),
        "each_donor_row_is_a_permutation": bool(np.all(np.sort(donors, axis=1) == indices)),
        "receiver_baseline_is_unchanged": bool(np.allclose(wrong - base, (.5 * (raw - base))[donors])),
        "alerts_only_on_two_strict_high_checks": bool(np.all(fired[3][:2]) and sum(x.sum() for x in fired) == 2),
        "missing_interruption_and_threshold_equality_keep_active": bool(
            all(np.all(row[:2]) for row in before[3:10])),
        "recovery_on_three_strict_low_checks": bool(np.all(recoveries[10][:2]) and
                                                   sum(x.sum() for x in recoveries) == 2),
        "matched_shadow_persists_and_never_duplicates_or_self_pairs": bool(
            shadows[3].sum() == 2 and not shadows[3][:2].any() and
            all(np.array_equal(row, shadows[3]) for row in shadows[3:10]) and not shadows[10].any()),
    }


def denied(path, allow_path):
    try:
        allow_path(path)
    except GateError:
        return True
    return False


def data_boundaries(ids, allow_path):
    require(len(set(ids)) == len(ids) == 3875, "SYNTHETIC_POOL_SIZE_PRECONDITION")
    legal = struct.pack("<IIIIIfII", 20231229, 102, 110, 100, 103, 1.0, 1, 0)
    # Invalid OHLC in the future record must never become a numeric array element.
    future = struct.pack("<I", 20240102) + bytes([255]) * 28
    a = Counter()
    # TDX .day records have 32 bytes including the four-byte date.
    rows = raw_day_records(legal + future, packed_day_index((FIRST, LAST)), a)
    factor = (b'{"code":"SZ.000001","rows":[{"ex_div_date":"2023-12-29","backward_adj_factorA":1,'
              b'"backward_adj_factorB":0},{"ex_div_date":"2024-01-02","backward_adj_factorA":!INVALID}]}')
    rh = Counter()
    rehab = rehab_prefix(factor, "000001.SZ", 2, rh)
    return {
        "PFT_source_path_rejected": denied(Path("/synthetic/PFT_V4/blocked"), allow_path),
        "minute_source_path_rejected": denied(Path("/synthetic/research_panel_minute"), allow_path),
        "Ventoy_source_path_rejected": denied(Path("/Volumes/Ventoy"), allow_path),
        "exact_signed_allowlist_cardinality": len(ids) == len(set(ids)) == 3875,
        "unknown_id_outside_allowlist": "999999.SZ" not in ids,
        "day_payload_future_ohlcv_not_decoded": set(rows) == {1} and a["daily_numeric_records_decoded"] == 1,
        "day_header_future_record_skipped": a["predecode_noncalendar_records_skipped"] == 1,
        "future_malformed_rehab_numeric_payload_not_parsed": rehab == [(LAST, 1., 0.)],
        "future_rehab_record_counted_as_skipped": rh["rehab_later_rows_skipped_before_value_decode"] == 1,
    }
