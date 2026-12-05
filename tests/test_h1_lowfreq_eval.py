"""Checks for the additive wallet policy and fixed H1 diagnostics."""

from collections import Counter
from decimal import Decimal
from pathlib import Path
import sys

import numpy as np
import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
from b1_50_sim import Holding, Intent, _freeze, replay
from h1_lowfreq_eval import BEAR, BOOTSTRAP_BLOCK, _bootstrap, _trim_returns


def _market(n_symbols, n_dates, price=10.):
    marks = np.full((n_symbols, n_dates), price)
    yes = np.ones_like(marks, dtype=bool)
    return {"codes": [str(index) for index in range(n_symbols)],
            "market_open": marks.copy(), "market_close": marks.copy(),
            "action_scale": np.ones_like(marks), "action_shift": np.zeros_like(marks),
            "buy_open": yes.copy(), "sell_open": yes.copy()}


def test_pooled_reserve_is_fee_inclusive_after_existing_mark():
    market = _market(3, 3)
    old = Intent(0, 0, 0, 1, 1_000, Decimal("10"), Decimal("10.20"), Decimal("12000"))
    lots = [Holding(old, Decimal("10"), 10., (1., 0.), Decimal("10000"), Decimal("20"), Decimal("10500"))]
    stats = Counter()
    orders = _freeze(market, (0, 1), Decimal("100000"), lots, 0, 2, "CAP_2PCT", Decimal(".002"),
                     stats, nav_name_cap=Decimal("16666.66"))
    assert [row.reserved for row in orders] == [Decimal("6166.66"), Decimal("16666.66")]
    assert orders[0].quantity % 100 == 0 and not stats
    cap_cost = orders[0].cap * orders[0].quantity * Decimal("1.002")
    next_lot = orders[0].cap * (orders[0].quantity + 100) * Decimal("1.002")
    assert cap_cost <= orders[0].reserved < next_lot


def test_pooled_repeated_name_cannot_add_above_prior_nav_cap():
    market = _market(1, 6)
    market["market_close"][0, 1] = 12.
    book = replay(market, range(6), [(0,), (0,), (), (), (), ()], horizon=3, fee_bp=40,
                  mode="CAP_2PCT", pooled_nav_cap_divisor=6)
    assert book["buys"][1] > 0 and book["buys"][2] == 0
    assert book["reject_reasons"]["NO_PRIOR_NAV_SYMBOL_HEADROOM"] == 1
    assert len(book["trades"]) == 1 and book["trades"][0].exit_idx == 3


def test_pooled_orders_cannot_reuse_same_open_sells_and_cash_is_conserved():
    market = _market(9, 7)
    market["market_close"][6:, :] = 1_000.
    market["market_open"][6:, :] = 1_000.
    picks = [(0, 1, 2), (3, 4, 5), (), (), (6, 7, 8), (), ()]
    book = replay(market, range(7), picks, horizon=5, fee_bp=40, mode="CAP_2PCT", pooled_nav_cap_divisor=6)
    assert book["sells"][5] > 400_000 and book["buys"][5] == 0
    assert book["reject_reasons"]["INSUFFICIENT_WHOLE_LOT_BUDGET"] == 3
    assert book["allocation"]["peak_daily_frozen_reserve_over_prior_nav"] <= .5
    assert book["allocation"]["peak_new_name_reserve_over_prior_nav"] <= 1 / 6
    assert book["cash_end"] == pytest.approx(1_000_000 + book["sells"].sum() - book["buys"].sum() - book["fees"].sum())


def test_pooled_allocation_rejects_too_many_names():
    with pytest.raises(ValueError, match="POOLED_NAV_BUDGET"):
        replay(_market(4, 2), range(2), [(0, 1, 2, 3), ()], horizon=3, fee_bp=40,
               mode="CAP_2PCT", pooled_nav_cap_divisor=6)


def test_paired_block_matches_explicit_circular_dates_and_scope_filtering():
    n = 43
    raw = np.linspace(-.004, .008, n)
    paired = raw - np.sin(np.arange(n)) * .003
    paths = np.column_stack((raw, raw - paired))
    keep = np.arange(n) % 3 == 0
    starts = np.random.default_rng(20261204).integers(0, n, size=(800, 3))
    moments = []
    point = paths[keep].mean(axis=0)
    for row in starts:
        sampled = ((row[:, None] + np.arange(BOOTSTRAP_BLOCK)) % n).ravel()[:n]
        retained = sampled[keep[sampled]]
        moments.append(paths[retained].mean(axis=0) - point)
    expected = np.expm1(252 * (point - np.quantile(moments, .95, axis=0)))
    result = _bootstrap(paths, keep, starts)
    np.testing.assert_allclose([r["lower_95"] for r in result], expected, atol=1e-14)
    assert all(r["observed_scope_sessions"] == int(keep.sum()) and r["valid_resamples"] == len(starts) for r in result)


def test_trim_tracks_best_positive_days_only_inside_scope_and_ties_follow_calendar():
    assert BEAR == "BEAR_B60_LT35"
    r = np.array([.90, .03, .02, .03, -.04, 0.])
    dates = np.array([20230103, 20230104, 20230105, 20230106, 20230109, 20230110])
    out = _trim_returns(r, dates, np.array([False, True, True, True, True, True]))
    assert out["1"]["removed_dates"] == ["2023-01-04"]
    assert out["3"]["removed_dates"] == ["2023-01-04", "2023-01-06", "2023-01-05"]
    assert out["3"]["cagr"] == pytest.approx(np.expm1(126 * np.log1p(-.04)))
