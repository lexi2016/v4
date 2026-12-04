"""Synthetic accounting and decision-clock fixtures for B1-48."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

from b1_48_eval import (DayRank, _close_exit, _open_exit, Lot, metrics, rank_days, replay,
                        sample_rows, stress_mask)
from b1_48_run import _match_month_reference


def projection(n=20, names=6):
    signal = np.repeat(np.arange(n), names)
    code = np.tile(np.arange(names), n)
    market = np.zeros((n, 8))
    market[:, 2] = .30
    value = {
        "calendar": np.arange(20261104, 20261104 + n),
        "signal": signal, "code": code, "market": market,
        "codes": np.asarray([f"{x}.SZ" for x in range(names)]), "names": np.asarray([""] * names),
        "names_source": np.asarray([""] * names),
        "fip_60": np.zeros(len(signal)),
        "fip_rank": np.tile(np.linspace(0, 1, names), n),
        "whitebox_bits": np.zeros(len(signal), np.uint8),
        "static_non_pit_whitebox_bits": np.zeros(len(signal), np.uint8),
        "amount20": np.full(len(signal), 90e6),
        "b60_change_1d": np.zeros(n), "market_ew_ret1": np.zeros(n),
        "benchmark": {i: np.zeros(n) for i in range(3, 11)},
        "benchmark_exit": {i: np.arange(n) + i for i in range(3, 11)},
        "benchmark_early": np.zeros(n), "benchmark_early_exit": np.arange(n) + 2,
        "early_trigger": np.zeros(len(signal), bool),
    }
    for k in ("market_open", "market_close"):
        value[k] = np.full((names, n), 100.)
    value["action_scale"] = np.ones((names, n))
    value["action_shift"] = np.zeros((names, n))
    for k in ("buy_open", "sell_open", "sell_close"):
        value[k] = np.ones((names, n), bool)
    return value, {"rank": np.tile(np.linspace(0, 1, names), n)}


def test_whitebox_precedence_and_fip_fallback_without_d1_mask():
    data, pred = projection()
    d = 1
    data["market"][d, 2] = .4
    data["whitebox_bits"][6 + 0] = 1
    data["whitebox_bits"][6 + 2] = 2
    data["static_non_pit_whitebox_bits"][:] = data["whitebox_bits"]
    data["static_non_pit_whitebox_bits"][6 + 1] = 4
    data["buy_open"][:, 2] = False
    primary = rank_days(data, pred, np.array([d]), True)[0]
    retro = rank_days(data, pred, np.array([d]), True, retrospective_sector=True)[0]
    assert data["code"][primary.picks].tolist() == [2, 0, 5, 4, 3]
    assert data["code"][retro.picks].tolist() == [2, 1, 0, 5, 4]
    assert primary.rank_of(5) == 1. and primary.rank_of(3) == .6


def test_stress_uses_strict_one_day_breadth_and_market_inequalities():
    data, _ = projection()
    days = np.arange(1, 6)
    data["market"][days, 2] = [.199, .20, .19, .19, .19]
    data["market"][days, 3] = -.20
    data["b60_change_1d"][days] = [-.001, -.001, .0, -.001, -.001]
    data["market_ew_ret1"][days] = [-.01, -.01, -.01, 0., np.nan]
    assert stress_mask(data, days).tolist() == [True, False, False, False, False]


def test_ntb_rechecks_previous_close_and_never_schedules_after_day_10():
    data, _ = projection()
    strong = DayRank(np.array([1.]), np.array([0]), np.array([.7]), np.array([0]), "BEAR_TREE")
    lot = Lot(6, 0, 1, 2, 100., 1., 1., 6)
    for day in range(6, 11):
        assert _close_exit(data, lot, day, strong, 1) is None
    assert (lot.target_day, lot.retained_sessions) == (11, 5)
    assert _close_exit(data, lot, 11, strong, 1) == 100.


def test_irrevocable_blocked_sale_ignores_fresh_ntb_rank():
    data, _ = projection()
    weak = DayRank(np.array([.6]), np.array([0]), np.array([.6]), np.array([0]), "BEAR_TREE")
    strong = DayRank(np.array([.95]), np.array([0]), np.array([.95]), np.array([0]), "BEAR_TREE")
    lot = Lot(6, 0, 1, 2, 100., 1., 1., 6)
    data["sell_close"][0, 6] = False
    data["sell_open"][0, 7] = False
    assert _close_exit(data, lot, 6, weak, 1) is None
    assert lot.wait_open and lot.close_reason == "FIXED_CLOSE_DEFERRED"
    assert _open_exit(data, lot, 7) is None
    assert _close_exit(data, lot, 7, strong, 1) is None
    assert _open_exit(data, lot, 8) == 100.
    assert lot.retained_sessions == 0


def test_five_position_sleeve_cap_and_no_same_symbol_buy_after_extension():
    data, pred = projection()
    days = np.arange(1, 18)
    ranks = rank_days(data, pred, days, False)
    # The two strongest old names renew. On the next cycle the same radar two
    # cannot be funded again and the recovered cash has only three new slots.
    book = replay(data, ranks, np.zeros(len(days), bool), days, 1, 5, 40)
    ledger = book["ledger"]
    assert ledger["inter_sleeve_transfers"] == 0 and ledger["min_sleeve_cash"] >= 0
    assert all(v <= 5 for v in ledger["final_sleeve_open_lots"])
    assert ledger["rejection_reasons"]["retained_same_symbol"] > 0
    assert book["filled"][5] == 3


def test_stress_half_cash_two_buys_and_early_trigger_precedence():
    data, pred = projection()
    days = np.arange(1, 8)
    ranks = rank_days(data, pred, days, True)
    stress = np.zeros(len(days), bool)
    stress[0] = True
    data["early_trigger"][11] = True
    data["sell_open"][5, 3] = False
    book = replay(data, ranks, stress, days, 4, 5, 40)
    assert book["radar_counts"][0] == 5 and book["filled"][0] == 2
    assert book["buy"][1] == pytest.approx(100_000 / 1.002)
    rec = next(x for x in book["recorded"] if x[0] == 11)
    assert rec[3] == 4 and rec[8] == "BREAK_SIGNAL_LOW" and rec[9] == 0
    rows = metrics(book, np.ones(len(days), bool), data["amount20"])
    assert rows["annual_two_way_turnover"] == pytest.approx(252 * np.mean((book["buy"] + book["sell"]) / book["nav"]))
    assert rows["annual_fee_nav_burden"] == pytest.approx(252 * np.mean(book["paid"] / book["nav"]))


def test_buy_lock_is_not_replaced_with_sixth_radar_candidate():
    data, pred = projection()
    days = np.array([1, 2])
    ranks = rank_days(data, pred, days, False)
    data["buy_open"][5, 2] = False
    book = replay(data, ranks, np.zeros(len(days), bool), days, 0, 5, 40)
    assert book["filled"][0] == 4
    assert [data["code"][row] for row, d in book["successful"] if d == 1] == [4, 3, 2, 1]


def test_sample_remains_shadow_and_pending_terminal():
    data, pred = projection(n=20)
    rows = sample_rows(data, pred, 4, 20261105, 20261108)
    tail = [r for r in rows if r["date"] == 20261108]
    assert len(tail) == 5
    assert all(r["outcome_basis"] == "INDEPENDENT_RADAR_SINGLE_LOT_SHADOW" for r in tail)
    assert all(r["maturity_status"] == "PENDING_MATURITY" and r["early_stop_triggered"] is None for r in tail)
    assert _match_month_reference(rows, rows, 20261201)["prior_verified_radar_rows_matched"] == len(rows)
    drifted = [dict(row) for row in rows]
    drifted[-1]["score"] += .01
    with pytest.raises(RuntimeError, match="B148_MONTH_NUMERIC_DRIFT"):
        _match_month_reference(rows, drifted, 20261201)
