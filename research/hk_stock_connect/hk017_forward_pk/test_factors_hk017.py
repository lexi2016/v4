import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from statistics import mean, pvariance
import math

import numpy as np
import pytest

from factors import (HKT, Calendar, CustodyPrint, DailyBar, FACTOR_NAMES, ShortPrint,
                     _custody_rows, _legacy_z, edge, edge_tau, snapshot)
from forward_pk import (ACTIVATION, BLACKLIST, OutcomeBar, TailObservation, SOURCE_STATUSES,
                        _top, activation_allowed, blacklist_matrix, blacklist_overlap, evaluate_path,
                        legacy_status, net_excess, nuke_threshold, rank_snapshot)

SHA = "c" * 64


def stamp(day, hour, minute=0, second=0):
    return datetime.combine(day, time(hour, minute, second), HKT)


@pytest.fixture
def panel():
    first = date(2027, 1, 4)  # Synthetic schedule, not an official market-day roster.
    days = tuple(first + timedelta(days=j) for j in range(140) if (first + timedelta(days=j)).weekday() < 5)
    cal = Calendar(days, days, days, SHA)
    amount = 11_000_000.0
    bars, shorts, custody = [], [], []
    c = 2
    for i, d in enumerate(days):
        c *= 1 + (0.009, -0.014, 0.025, 0.0, -0.008, 0.012, -0.01)[i % 7]
        op = c * (0.99 + 0.02 * ((i + 2) % 7) / 6)
        hi = max(op, c) * (1.025 + i % 6 * 0.004)
        lo = min(op, c) * (0.945 + i % 5 * 0.007)
        amt = amount + i * 120_000 + i % 7 * 210_000
        bars.append(DailyBar(d, stamp(d, 17), SHA, SHA, c, amt, 100_000 + i * 99, (op, hi, lo, c),
                             False, True, "BUYABLE", True, True, 0.002 + (i % 13) * 0.001,
                             raw_high=hi, raw_low=lo, raw_quote_verified=True,
                             range_comparability_start=days[i-19] if i >= 19 else None,
                             range_comparability_sha256=SHA, range_comparability_verified=True))
        shorts.append(ShortPrint(d, stamp(d, 18), SHA, True, amt * (0.02 + 0.001 * i + i % 7 * 0.004)))
        if i >= 2:
            book = (("A00003", 1_000_000.0 + 13_000 * i + i % 7 * 12_000),
                    ("A00004", 1_510_000.0 + 3_000 * i),
                    ("A01203", 2_200_000.0 + i * 500_000),
                    ("A01001", 1_500_000.0 + i * 130_000),
                    ("A02203", 3_000_000.0))
            custody.append(CustodyPrint(d, days[i-2], stamp(d, 23, 35), SHA, True, 100_000_000.0, book, True))
    return cal, bars, shorts, custody, days[55]


def test_edge_independent_scalar_oracle_and_stale():
    # One genuine flat-range gap, two stale duplicates. Pick varying in-range closes
    # so the previous midpoint can differ from its close on the inactive pair.
    bars = ((10, 12, 9, 11.5), (11.5, 11.5, 11.5, 11.5), (12.5, 12.5, 12.5, 12.5),
            (12.2, 13.4, 11, 12.0), (11.9, 13.2, 10.3, 11.2),
            (11.2, 11.2, 11.2, 11.2), (11.5, 13.1, 10.9, 12.8),
            (12.7, 14.3, 12.2, 13.5), (14.6, 15, 13.1, 14.5))
    inputs = list(zip(*bars))
    mask = edge_tau(*inputs)
    assert list(mask) == [False, False, True, True, True, False, True, True, True]
    data = [tuple(map(math.log, dat)) for dat in bars]
    residuals = []
    tau, p_op, p_cl = [], [], []
    for old, cur in zip(data[:-1], data[1:], strict=True):
        p, ph, pl, pc = old
        o, h, l, c = cur
        m0, m1 = (ph + pl) / 2, (h + l) / 2
        active = h != l or l != pc
        tau.append(active)
        p_op.append(active * (int(o != h) + int(o != l)))
        p_cl.append(active * (int(pc != ph) + int(pc != pl)))
        residuals.append([m1 - o, o - m0, m1 - pc, pc - m0, o - pc])
    center = {k: mean(row[k] for row, a in zip(residuals, tau, strict=True) if a) for k in (0, 2, 4)}
    samples = []
    for row, a in zip(residuals, tau, strict=True):
        r1, r2, r3, r4, r5 = (x - center.get(k, 0) * a for k, x in enumerate(row))
        samples.append((-4 * r1 * r2 / mean(p_op) - 4 * r3 * r4 / mean(p_cl),
                        -4 * r1 * r5 / mean(p_op) - 4 * r4 * r5 / mean(p_cl)))
    x, y = map(tuple, zip(*samples))
    var_x, var_y = pvariance(x), pvariance(y)
    sq = (var_y * mean(x) + var_x * mean(y)) / (var_x + var_y)
    assert edge(*inputs) == pytest.approx(math.sqrt(abs(sq)), abs=5e-15)
    assert edge(*inputs, signed=True) == pytest.approx(math.copysign(math.sqrt(abs(sq)), sq), abs=5e-15)
    assert np.isnan(edge(*inputs, min_valid=7))


def test_all_eight_factors_and_all_legacy_seats_are_causal(panel):
    cal, bars, shorts, custody, day = panel
    later = stamp(day, 23, 50)
    base = snapshot(day, cal, bars, shorts, custody, financial_cutoff=later)
    assert np.isfinite(base.values).all()
    corrupted_bars = [replace(x, adjusted_ohlc=(99, 99, 99, 99), amount=9e12, source_sha256="invalid")
                      if x.day > day else x for x in bars]
    corrupted_shorts = [replace(x, short_amount=1e12, available_at=stamp(day, 0))
                        if x.day > day else x for x in shorts]
    corrupted_custody = [replace(x, issued_shares=1, aligns_execution_date=day)
                         if x.settlement_date > day else x for x in custody]
    changed = snapshot(day, cal, corrupted_bars, corrupted_shorts, corrupted_custody, financial_cutoff=later)
    np.testing.assert_array_equal(base.values, changed.values)
    assert legacy_status(base, True) == legacy_status(changed, True)
    assert base.legacy_z_score == changed.legacy_z_score
    assert base.range_20d == changed.range_20d


@pytest.mark.parametrize("change", (
    {"raw_close": 0.9999}, {"amount": 9_999_999.99}, {"suspended": True},
    {"ordinary_equity": False}, {"ordinary_equity": None}, {"sfc_clear_365": False},
    {"sfc_complete_365": False}, {"southbound_status": "SELL_ONLY"},
))
def test_a_hard_pool_fails_closed(panel, change):
    cal, bars, _, _, day = panel
    assert snapshot(day, cal, bars).hard_pool
    bars = [replace(x, **change) if x.day == day else x for x in bars]
    assert not snapshot(day, cal, bars).hard_pool


def test_boundary_exact_and_no_late_price_injection(panel):
    cal, bars, _, _, day = panel
    near = [replace(x, raw_close=1.0, raw_high=1.0, raw_low=1.0, amount=10_000_000.0, available_at=stamp(day, 19, 30))
            if x.day == day else x for x in bars]
    assert snapshot(day, cal, near).hard_pool
    late = [replace(x, available_at=stamp(day, 19, 30, 1)) if x.day == day else x for x in near]
    assert not snapshot(day, cal, late, financial_cutoff=stamp(day, 23, 50)).hard_pool


def test_short_ineligible_vs_genuine_missing_and_late(panel):
    cal, bars, shorts, _, day = panel
    assert np.isfinite(snapshot(day, cal, bars, shorts).values[5])
    non = [replace(x, is_designated_short=False) if x.day == day else x for x in shorts]
    s_non = snapshot(day, cal, bars, non)
    missing = [replace(x, short_amount=np.nan) if x.day == day else x for x in shorts]
    s_missing = snapshot(day, cal, bars, missing)
    assert np.isnan(s_non.values[5]) and not s_non.short_designated
    assert np.isnan(s_missing.values[5]) and s_missing.short_designated
    late = [replace(x, available_at=stamp(day, 22)) if x.day == day else x for x in shorts]
    assert np.isnan(snapshot(day, cal, bars, late).values[5])
    assert np.isfinite(snapshot(day, cal, bars, late, financial_cutoff=stamp(day, 23, 50)).values[5])


def test_custody_ex_sb_and_shock_and_release(panel):
    cal, bars, shorts, custody, day = panel
    late = stamp(day, 23, 45)
    base = snapshot(day, cal, bars, shorts, custody, financial_cutoff=late)
    assert base.ccass_deposit_shock and np.isfinite(base.values[6:]).all()
    assert np.isnan(snapshot(day, cal, bars, shorts, custody).values[6:]).all()
    raw = next(x for x in custody if x.settlement_date == day)
    assert not _custody_rows([replace(raw, available_at=stamp(day, 22))], cal, late)
    assert not _custody_rows([replace(raw, aligns_execution_date=day)], cal, late)
    ex = _custody_rows([raw], cal, late)[day]
    tweak = replace(raw, participants=tuple((p, s + 5_000 if p in {"A00003", "A00004"} else s)
                                            for p, s in raw.participants))
    assert _custody_rows([tweak], cal, late)[day][:2] == ex[:2]
    assert not _custody_rows([replace(raw, action_window_certified=False)], cal, late)
    only_sell = [replace(x, southbound_status="SELL_ONLY") if x.day == day else x for x in bars]
    assert np.isnan(snapshot(day, cal, only_sell, shorts, custody, financial_cutoff=late).values[7])


def test_zcore_preserves_eight_points_only(panel):
    cal, bars, shorts, custody, day = panel
    i = cal.market.index(day)
    closes = [3.0, 2.60, 2.4, 2.0, 1.7, 1.75]
    new = bars[:]
    for j, c in zip(range(i - 5, i + 1), closes, strict=True):
        new[j] = replace(bars[j], raw_close=c, raw_high=c * 1.1, raw_low=c * 0.9, volume=30.0 if j == i else 100.0,
                         adjusted_ohlc=(c, c * 1.1, c * 0.9, c))
    row = snapshot(day, cal, new)
    assert legacy_status(row, True)["Z_LEGACY_8_POINTS"][1] == 55
    new[i - 2] = replace(new[i - 2], source_sha256="missing")
    assert legacy_status(snapshot(day, cal, new), True)["Z_LEGACY_8_POINTS"][1] is None


def test_q5_ties_pricebands_and_exact_five_equal(panel):
    cal, bars, _, _, day = panel
    row = snapshot(day, cal, bars)
    m = []
    for i in range(45):
        q = replace(row, range_20d=i / 100 + 0.1, amount_proxy=1_000_000.0 * (1 + (i % 3)),
                    raw_close=10.0 if i % 2 else 20.0, turnover_rate=(i % 7) / 9,
                    values=(i, i % 3, i % 5, i % 7, i % 4, np.nan, np.nan, np.nan),
                    legacy_z_score=55 if i in (12, 40) else np.nan, short_designated=False if i % 2 else None)
        m.append((str(i + 1), q))
    ranks = rank_snapshot(list(reversed(m)), complete_authority_manifest=True)
    assert len(ranks["q5"]) == 9
    assert ranks["seats"]["Z_LEGACY_8_POINTS"] == ("00041",)
    assert len(ranks["seats"]["q5_stealth_ohlcv_score"]) == 5
    for k, value in ranks["q5_stealth_ohlcv_score"].items():
        assert value == pytest.approx(sum(ranks["gemini_rank"][k][:5]) / 5)
    assert all(not ranks["seats"][f] for f in FACTOR_NAMES[5:])
    assert np.isfinite(ranks["chatgpt_rank_z"]["00045"][:5]).all()
    assert ranks["neutral_fusion_diagnostic"]["00044"][5] == 0.5
    assert np.isnan(ranks["neutral_fusion_diagnostic"]["00045"][5])
    assert not rank_snapshot(m)["seats"]
    tie = [(str(i), replace(row, range_20d=i / 100 if i < 36 else 0.6, values=(1.0,) * 8))
           for i in range(1, 46)]
    r = rank_snapshot(list(reversed(tie)), complete_authority_manifest=True)
    assert r["seats"]["q5_stealth_ohlcv_score"] == tuple(f"{i:05d}" for i in range(36, 41))


def test_early_late_cohort_mix_is_rejected(panel):
    cal, bars, _, _, day = panel
    a, b = snapshot(day, cal, bars), snapshot(day, cal, bars, financial_cutoff=stamp(day, 23, 50))
    with pytest.raises(ValueError, match="information-time"):
        rank_snapshot([("12", a), ("34", b)], complete_authority_manifest=True)


@pytest.mark.parametrize("status", (None, True, {"activation": "tomorrow"}))
def test_never_activate(status):
    assert ACTIVATION is None and not activation_allowed(status)


def test_blacklist_has_all_72_real_predicates():
    cells = blacklist_matrix()
    assert len({(c["factor"], c["blacklist"]) for c in cells}) == 72
    assert all(c["mechanical_status"] == "NO_STRUCTURAL_MATCH" for c in cells)
    assert len(BLACKLIST) == 9
    for banned, atoms in BLACKLIST.items():
        assert blacklist_overlap({"benign_other", *atoms}) == {banned: sorted(atoms)}
    assert sum(v == "CLEAN_READY" for v in SOURCE_STATUSES.values()) == 5
    assert sum(v == "BLOCKED_MISSING_FEED" for v in SOURCE_STATUSES.values()) == 3


def test_maturity_path_dynamic_cost_touch_and_no_reweighting(panel):
    cal, _, _, _, day = panel
    days = [d for d in cal.market if d > day]
    b = [OutcomeBar(d, 100.0, 110.0 + i, 95.0, 100.0 + i, True, True, 0.0004, 0.002, 110.0 + i, 100.0 + i, SHA)
         for i, d in enumerate(days)]
    ex = evaluate_path(day, cal, b, min_one_side_slip=0.0005, pre_frozen_nuke_threshold=-0.04)
    assert ex["H5"]["net"] == pytest.approx((105 * (1-0.0014)) / (100 * (1+0.0014)) - 1)
    assert ex["nuke"] is True and ex["MFE10"] == pytest.approx(0.2)
    assert ex["H2"]["touch_5pct"] and ex["H3"]["touch_2pct"]
    # A split halves all raw quotes after entry, but the certified adjusted path stays invariant.
    split = [b[0]] + [replace(x, raw_open=x.raw_open / 2, raw_high=x.raw_high / 2,
                              raw_low=x.raw_low / 2, raw_close=x.raw_close / 2) for x in b[1:]]
    assert evaluate_path(day, cal, split, min_one_side_slip=0.0005)["H5"] == ex["H5"]
    missing_basis = split[:]
    missing_basis[3] = replace(missing_basis[3], action_basis_sha256=None)
    unqualified = evaluate_path(day, cal, missing_basis, min_one_side_slip=0.0005)
    assert unqualified["H5"] is None and unqualified["MFE10"] is None
    assert unqualified["next_open_to_low"] == ex["next_open_to_low"]
    m = evaluate_path(day, cal, b[:4] + b[5:], min_one_side_slip=0.0005)
    assert m["H2"] is not None and m["H5"] is None and m["MFE10"] is None
    assert net_excess({"a": ex, "b": m}, ["a"], ["a", "b"]) is None
    assert net_excess({"a": ex, "b": ex}, ["a"], ["a", "b"]) == 0


def test_nuke_uses_prior_available_history_only(panel):
    cal, _, _, _, day = panel
    hist = [TailObservation(d, stamp(d, 18), SHA, -0.01 - 0.001 * i) for i, d in enumerate(cal.market)]
    reference = nuke_threshold(day, stamp(day, 19, 30), hist)
    assert np.isfinite(reference)
    mutated = [replace(x, open_to_low=-0.999) if x.day >= day else x for x in hist]
    assert nuke_threshold(day, stamp(day, 19, 30), mutated) == reference


def test_contract_matches_code_and_freeze():
    cfg = json.loads(Path(__file__).with_name("HK017_UNIFIED_FORWARD_PK_CONTRACT.json").read_text())
    assert cfg["activation"] is None and cfg["factor_statuses"] == SOURCE_STATUSES
    assert cfg["blacklist"] == list(BLACKLIST)
    assert cfg["blacklist_matrix"] == blacklist_matrix()



def test_top_filters_non_finite_before_ordering():
    codes = [f"{i:05d}" for i in range(1, 10)]
    scores = [1, np.nan, 4, 3, np.nan, 6, 5, 7, 8]
    assert _top(codes, scores) == ("00009", "00008", "00006", "00007", "00003")


def test_zcore_stop_drop_price_edge_is_inclusive():
    close = np.array([100.0, 95.0, 90.0, 86.0, 80.0, 84.0])
    high = np.array([101.0, 104.0, 102.0, 100.0, 98.0, 96.0])
    low = np.array([99.0, 80.0, 85.0, 82.0, 80.0, 82.0])
    volume = np.array([10.0, 10.0, 10.0, 10.0, 10.0, 4.0])
    traded = np.ones(6, dtype=bool)
    assert _legacy_z((close, high, low, close), volume, traded) == 55
    above = close.copy()
    above[-1] = 84.00001
    assert _legacy_z((above, high, low, above), volume, traded) == 45


@pytest.mark.parametrize(("reference", "strict_edge"), ((100.0, 90.0), (180.0, 90.0)))
def test_zcore_ret5_excludes_exact_strict_edges(reference, strict_edge):
    close = np.array([reference, 97.0, 94.0, 90.0, 87.0, strict_edge])
    high = np.array([200.0, 105.0, 102.0, 100.0, 98.0, 96.0])
    low = np.array([90.0, 80.0, 85.0, 82.0, 80.0, 82.0])
    volume = np.array([10.0, 10.0, 10.0, 10.0, 10.0, 4.0])
    traded = np.ones(6, dtype=bool)
    assert _legacy_z((close, high, low, close), volume, traded) == 40



@pytest.mark.parametrize("change", ({"suspended": True}, {"volume": 0.0, "amount": 0.0}))
def test_q5_ignores_past_stale_or_suspended_quote_but_keeps_today_pool(panel, change):
    cal, bars, shorts, custody, day = panel
    ix = cal.market.index(day) - 3
    bars[ix] = replace(bars[ix], raw_high=bars[ix].raw_high * 10, **change)
    row = snapshot(day, cal, bars, shorts, custody)
    assert row.hard_pool and np.isnan(row.range_20d)
    cross = rank_snapshot([("12", row)], complete_authority_manifest=True)
    assert cross["hard_pool"] == ("00012",) and cross["q5"] == ()


@pytest.mark.parametrize("field", ("range_comparability_start", "range_comparability_sha256", "range_comparability_verified"))
def test_q5_requires_exact_raw_window_proof_without_excluding_a_pool(panel, field):
    cal, bars, shorts, custody, day = panel
    ix = cal.market.index(day)
    bars[ix] = replace(bars[ix], **{field: None})
    row = snapshot(day, cal, bars, shorts, custody)
    assert row.hard_pool and np.isnan(row.range_20d)


def test_q5_uses_certified_raw_hl_not_the_adjusted_factor_amplitude(panel):
    cal, bars, shorts, custody, day = panel
    ix = cal.market.index(day)
    previous = snapshot(day, cal, bars, shorts, custody)
    bars[ix - 1] = replace(bars[ix - 1], raw_high=20.0)
    changed = snapshot(day, cal, bars, shorts, custody)
    assert changed.range_20d == pytest.approx(20 / min(row.raw_low for row in bars[ix-19:ix+1]) - 1)
    assert changed.range_20d != previous.range_20d
    np.testing.assert_array_equal(changed.values, previous.values)
