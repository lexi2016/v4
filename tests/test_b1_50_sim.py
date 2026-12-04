"""Targeted synthetic checks for B1-50's order, ledger and audit contracts."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

from b1_50_eval import (
    A4, SHORT_ARMS, _cash_bootstrap, _distinct_longest_run, _trim,
    pick_set_overlap, rebuild_daily_overlap, update_daily_pick_overlap,
)
from b1_50_sim import replay


def _data(n=9):
    shape = (2, n)
    return {"codes": ("000001.SZ", "000002.SZ"),
            "market_open": np.full(shape, 10.),
            "market_close": np.full(shape, 10.),
            "action_scale": np.ones(shape), "action_shift": np.zeros(shape),
            "buy_open": np.ones(shape, dtype=bool), "sell_open": np.ones(shape, dtype=bool)}


def _run(data, picks, *, fee=40, mode="CAP_2PCT", horizon=5):
    return replay(data, list(range(len(picks))), picks, horizon=horizon, fee_bp=fee, mode=mode)


def test_reserve_same_lot_below_cap_and_reject_above_limit():
    data = _data()
    picks = [[0]] + [[] for _ in range(8)]
    data["market_open"][0, 1] = 10.21
    capped = _run(data, picks)
    comparator = _run(data, picks, mode="NO_CAP_CAUSAL")
    assert capped["orders"][0] == 1 and capped["filled"][0] == 0
    assert capped["reject_reasons"] == {"ABOVE_FROZEN_LIMIT": 1}
    assert comparator["trades"][0].quantity == 19500
    assert comparator["gap_over_cap_n"][0] == 1
    data["market_open"][0, 1] = 10.20
    same = _run(data, picks)
    relaxed = _run(data, picks, mode="NO_CAP_CAUSAL")
    assert same["trades"] == relaxed["trades"]
    assert same["trades"][0].quantity % 100 == 0


def test_static_one_price_flags_and_unreplaced_allocation():
    data = _data()
    data["buy_open"][0, 1] = False
    data["sell_open"][1, 5] = False
    book = _run(data, [[0, 1]] + [[] for _ in range(8)])
    assert book["opening_rejects"][0] == 1 and book["filled"][0] == 1
    assert book["orders_by_session"][1] == 2
    trade = book["trades"][0]
    assert trade.quantity == 9700
    assert trade.code == 1 and trade.signal_idx == 0 and trade.entry_idx == 1 and trade.exit_idx == 6
    assert trade.deferred_sessions == 1


def test_same_open_sale_never_funds_next_signal():
    data = _data()
    data["sell_open"][0, 5] = False
    data["market_close"][1, 5] = 60.
    data["market_open"][1, 6] = 60.
    book = _run(data, [[0], [], [], [], [], [1], [], [], []])
    assert book["orders"][5] == book["filled"][5] == 0
    assert book["reject_reasons"].get("INSUFFICIENT_WHOLE_LOT_BUDGET") == 1
    assert book["trades"][0].exit_idx == 6 and book["sells"][6] > 0


@pytest.mark.parametrize(("fee", "entry_fee"), [(40, 390.), (60, 585.)])
def test_fees_and_signal_d_plus_three_exit(fee, entry_fee):
    data = _data()
    book = _run(data, [[0]] + [[] for _ in range(8)], fee=fee, horizon=5)
    trade = book["trades"][0]
    assert book["fees"][1] == pytest.approx(entry_fee)
    assert trade.exit_idx == 5
    assert trade.net_return == pytest.approx((1 - fee / 20000) / (1 + fee / 20000) - 1)
    h3 = _run(data, [[0]] + [[] for _ in range(8)], fee=fee, horizon=3)
    assert h3["trades"][0].exit_idx == 3


def test_native_signal_through_inverted_signed_affine_and_proxy_exit():
    data = _data()
    data["market_open"][0, 1] = 5.
    data["market_close"][0, 0:2] = 5.
    data["action_scale"][0, 0:2] = 2.
    data["market_open"][0, 5] = 5.
    data["market_close"][0, 2:] = 5.
    book = _run(data, [[0]] + [[] for _ in range(8)])
    trade = book["trades"][0]
    assert trade.entry_raw == 10 and trade.exit_raw == 5 and trade.action_proxy
    assert trade.net_return == pytest.approx((1 - .002) / (1 + .002) - 1)


def test_partial_source_unknown_is_distinct_from_known_empty_coverage():
    assert _distinct_longest_run([True, True, False, True]).tolist() == [0, 1]
    assert _distinct_longest_run([False, False]).tolist() == []


def test_matured_trade_trim_uses_actual_exit_date():
    data = _data(n=7)
    data["market_open"][0, 5] = data["market_close"][0, 5] = 20.
    picks = [[0]] + [[] for _ in range(6)]
    book = _run(data, picks)
    dates = [20230103, 20230104, 20230105, 20230106, 20230109, 20230110, 20230111]
    audit = _trim(book, np.arange(len(dates)), np.array(dates))
    assert audit["1"]["removed_dates"] == ["2023-01-10"]
    assert audit["1"]["matured_n"] == 0
    assert audit["1"]["mean_trade_net_bp"] is None


def test_log_bootstrap_bounds_and_constant_returns():
    series = np.column_stack((np.full(947, .001), np.full(947, -.001), np.zeros(947)))
    lower, p, q = _cash_bootstrap(series)
    assert lower == pytest.approx(np.expm1(np.log1p([.001, -.001, 0.]) * 252))
    assert (p[0] < .001 and p[1] == 1. and p[2] == 1.)
    assert (q >= p).all()

def test_all_eight_native_v193_hits_are_retained():
    data = _data()
    data["codes"] = [f"{i:06d}.SZ" for i in range(1, 9)]
    for key, values in data.items():
        if isinstance(values, np.ndarray):
            data[key] = np.tile(values, (4, 1))
    book = _run(data, [list(range(8))] + [[] for _ in range(8)])
    assert book["orders"][0] == book["filled"][0] == len(book["trades"]) == 8
    assert {trade.quantity for trade in book["trades"]} == {2400}


def test_overlap_canonicalizes_native_suffix_and_preserves_checkpoint_inputs():
    source = []
    for day, ret in enumerate((.01, -.02, .03), start=3):
        row = {"date": f"2023-01-0{day}", "b60": .25}
        for arm in SHORT_ARMS:
            raw = {A4: "000001|600001", "V192_RAW": "000001.SZ|600002.SH",
                   "V193_RAW": ""}.get(arm)
            row[f"{arm}_picks"] = raw
            row[f"{arm}_source_known"] = raw is not None
            row[f"{arm}_h5_40bp_capped_return"] = ret if arm == A4 else ret * .5 if arm == "V192_RAW" else None
        row["V192_RAW_intersection"] = 0
        row["V192_RAW_jaccard"] = 0.
        source.append(row)

    coverage = {arm: {"status": "FULL_OOS" if arm == "V192_RAW" else "PARTIAL_OOS"}
                for arm in SHORT_ARMS}
    daily, overlap = rebuild_daily_overlap(source, coverage)
    assert source[0]["V192_RAW_intersection"] == 0
    assert daily[0]["V192_RAW_intersection"] == 1
    assert daily[0]["V192_RAW_jaccard"] == pytest.approx(1/3)
    assert daily[0]["V192_RAW_picks"] == "000001.SZ|600002.SH"
    assert daily[0]["V193_RAW_jaccard"] == 0.
    assert daily[0]["V192_KB_TIMING_jaccard"] is None
    assert overlap[0]["mean_jaccard_observed"] == pytest.approx(1/3)
    assert overlap[0]["full_pearson_h5_40bp"] == pytest.approx(1.)
    assert pick_set_overlap([], []) == (0, None)
    assert pick_set_overlap([], None) == (None, None)

    live = {f"{A4}_picks": "000001", "V192_RAW_picks": "000001.SZ"}
    update_daily_pick_overlap(live)
    assert live["V192_RAW_jaccard"] == 1.
