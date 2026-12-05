"""Regression tests for frozen dated opportunity matching and whole-session holds."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))

import v193_a4_matched_pk as study
from v193_a4_market_inputs import Open, SymbolTape, build_tape


DAYS = np.asarray([20240102, 20240103, 20240104, 20240105, 20240108, 20240109,
                   20240110, 20240111, 20240112, 20240115])


def tape(values=None, states=None, scale=None):
    prices = np.full(len(DAYS), 10.0) if values is None else np.asarray(values, dtype=float)
    state = np.full(len(DAYS), Open.OPEN, dtype=np.int8) if states is None else np.asarray(states, dtype=np.int8)
    transform = np.ones(len(DAYS)) if scale is None else np.asarray(scale, dtype=float)
    flags = np.where(state == Open.CONFIRMED_NONTRADABLE, 0, 1)
    return SymbolTape(prices, prices.copy(), transform, np.zeros(len(DAYS)), state, flags)


def test_holds_start_at_actual_delayed_entry_and_wait_on_known_exit_blocks():
    s = np.full(len(DAYS), Open.OPEN)
    s[1] = Open.CONFIRMED_NONTRADABLE
    s[5] = Open.ONE_PRICE_DOWN
    s[6] = Open.CONFIRMED_NONTRADABLE
    prices = np.full(len(DAYS), 10.0)
    prices[7] = 10.05
    t = tape(prices, s)
    entry = study._entry("600000.SH", t, 0, DAYS)
    assert entry["index"] == 2
    exits = [study._settle(t, 0, entry, h, DAYS) for h in study.HORIZONS]
    assert [x["scheduled_exit"] for x in exits] == [20240109, 20240110, 20240111]
    assert [x["exit"] for x in exits] == [20240111, 20240111, 20240111]
    assert [x["exit_lag"] for x in exits] == [2, 1, 0]
    assert exits[0]["net"]["40"] > 0 > exits[0]["net"]["60"]


def test_open_without_delay_uses_d_plus_four_five_six():
    t = tape()
    entry = study._entry("600000.SH", t, 0, DAYS)
    assert entry["index"] == 1
    assert [study._settle(t, 0, entry, h, DAYS)["exit"] for h in study.HORIZONS] == [
        20240108, 20240109, 20240110,
    ]


def test_unknown_intervening_witness_blocks_instead_of_searching_for_later_fill():
    states = np.full(len(DAYS), Open.OPEN)
    states[1] = Open.CONFIRMED_NONTRADABLE
    states[2] = Open.UNKNOWN
    entry = study._entry("600000.SH", tape(states=states), 0, DAYS)
    assert entry["state"] == "UNKNOWN"
    assert entry["entry_attempt"] == 20240104
    assert "ENTRY_UNKNOWN" == entry["reason"]

    states[1:3] = Open.OPEN
    states[4] = Open.CONFIRMED_NONTRADABLE
    states[5] = Open.AMBIGUOUS_ONE_PRICE
    t = tape(states=states)
    exit_row = study._settle(t, 0, study._entry("600000.SH", t, 0, DAYS), 3, DAYS)
    assert exit_row["state"] == "UNKNOWN"
    assert exit_row["exit_attempt"] == 20240109


def test_one_price_and_cap_nonfills_remain_known_but_rebased_caps_are_unknown():
    states = np.full(len(DAYS), Open.OPEN)
    states[1] = Open.ONE_PRICE_UP
    assert study._entry("600000.SH", tape(states=states), 0, DAYS)["reason"] == "ENTRY_ONE_PRICE_UP"
    prices = np.full(len(DAYS), 10.)
    prices[1] = 10.21
    assert study._entry("600000.SH", tape(prices), 0, DAYS)["reason"] == "ENTRY_D_CLOSE_CAP_REJECT"
    prices[1] = 10.20
    assert study._entry("600000.SH", tape(prices), 0, DAYS)["state"] == "ENTERED"
    transform = np.ones(len(DAYS))
    transform[1:] = .5
    unresolved = study._entry("600000.SH", tape(scale=transform), 0, DAYS)
    assert unresolved["state"] == "UNKNOWN"
    assert "CAP_UNATTESTED" in unresolved["reason"]


def test_tail_and_confirmed_suspension_past_cutoff_are_pending_separately():
    values = tape()
    d = len(DAYS) - 3
    settled = study._settle(values, d, study._entry("600000.SH", values, d, DAYS), 3, DAYS)
    assert settled["state"] == "PENDING"
    assert settled["reason"] == "ACTUAL_ENTRY_PLUS_HOLD_EXCEEDS_FROZEN_CALENDAR"
    states = np.full(len(DAYS), Open.OPEN)
    states[-2:] = Open.CONFIRMED_NONTRADABLE
    opening = study._entry("600000.SH", tape(states=states), d, DAYS)
    assert opening["state"] == "PENDING"
    assert "BEFORE_NEXT_OPEN" in opening["reason"]


def test_signed_native_projection_retains_conflict_and_confirmed_absence():
    close = np.asarray([10, 11, 9.9, 10])
    native = pd.DataFrame({k: close for k in ("open", "high", "low", "close")} | {"vol": 100},
                          index=DAYS[[0, 1, 2, 4]])
    flags = pd.DataFrame({"tradeable_basic": [1, 1, 1, 0, 0], "is_st_snapshot": 0,
                          "limit_up_approx": [0, 1, 0, 0, 0], "limit_down_approx": [0, 0, 1, 0, 0]},
                         index=DAYS[:5])
    cents = lambda a: np.floor(np.asarray(a) * 100 + .5)
    result = build_tape("600000.SH", DAYS, native, flags, np.ones(len(DAYS)), np.zeros(len(DAYS)), cents)
    assert result.opening[:6].tolist() == [
        Open.OPEN, Open.ONE_PRICE_UP, Open.ONE_PRICE_DOWN,
        Open.CONFIRMED_NONTRADABLE, Open.CONFLICT, Open.UNKNOWN,
    ]


def test_pair_intersection_keeps_underfill_missing_and_unknown_off_denominator(monkeypatch):
    monkeypatch.setattr(study, "_paired_bootstrap", lambda *_: (None, 0))
    no = {"state": "NO_FILL", "reason": "ENTRY_D_CLOSE_CAP_REJECT"}
    winning = {"state": "SETTLED", "net": {"40": .02, "60": .018}, "entry_lag": 1, "exit_lag": 0}
    losing = winning | {"net": {"40": -.01, "60": -.012}}
    unknown = {"state": "UNKNOWN", "reason": "EXIT_UNKNOWN"}
    records = {
        0: {h: {study.MODEL: [winning] * 5, study.INCUMBENT: [losing] * 5} for h in study.HORIZONS},
        2: {h: {study.MODEL: [no, winning, no, winning, no], study.INCUMBENT: [losing] * 5}
            for h in study.HORIZONS},
    }
    records[2][5][study.MODEL][0] = unknown
    stats = study._per_scope("test", np.ones(len(DAYS), bool), records, DAYS)
    assert stats["horizons"]["3"]["40"]["paired_days"] == 2
    arm = stats["horizons"]["3"]["40"][study.MODEL]
    assert arm["matched_opportunity_hit_rate"] == pytest.approx(.7)
    assert arm["matched_executed_hit_rate"] == 1
    assert stats["horizons"]["5"]["40"]["paired_days"] == 1
    assert stats["equal_three"]["40"]["paired_dates"] == [20240102]
    assert stats["equal_three"]["40"]["per_day_hit_difference_model_minus_a4"] == 1
    p = study.ListDay(tuple(f"{i:06}.SZ" for i in range(5)), "x", "model")
    stress = study.ListDay(p.picks[:2], "fixed", "fallback", stress=True)
    assert study._structure(None, p) == "MODEL_RANK_ARCHIVE_MISSING"
    assert study._structure(p, stress) == "TOP5_GATE_FAIL_A4_FROZEN_PRESSURE_UNDERFILL"


def test_circular_bootstrap_preserves_unobserved_session_positions():
    observed = np.asarray([True, False, False, True, False, True, True, False, True, False])
    values = np.linspace(-1, 1, 10)
    sizes = (3, 70, 12)
    calculated = study._paired_bootstrap(values, observed, block=sizes[0], draws=sizes[1], seed=sizes[2])
    random = np.random.default_rng(sizes[2])
    index = [(np.repeat(first, 3) + np.tile([0, 1, 2], 4))[:10] % 10
             for first in random.integers(0, 10, size=(sizes[1], 4))]
    retained = [values[s][observed[s]].mean() for s in index if observed[s].any()]
    assert calculated[0] == pytest.approx(np.quantile(retained, [.025, .975]))
    assert calculated[1] == len(retained)
