"""Deterministic R4/R5 isolation, boundary and custody checks."""

from datetime import date, timedelta
from fractions import Fraction
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "inputs/modules")]

import bull_patch as v12
import gate_a
import gate_b
import rules_rev1 as v11
import split_patch as candidate
from ohlcv_proxy import Quote
from stats_aggregation import STAGE


def check_r4_boundaries():
    names = "ABCDEF"
    universe = {
        name: {
            "ret20": rank, "vol20": 1.0, "amp20": rank, "amt20": 150000000,
            "market_fact_valid": True, "max20_exact": (
                Fraction(19, 200) if name == "A" else None if name == "C" else Fraction(9, 100)
            ),
            "M03": name == "E", "M04": False, "F4": False, "stage": "SYNTHETIC",
        }
        for rank, name in enumerate(names, start=1)
    }
    ranked = candidate._r4_cross_section("BULL", universe)
    assert ranked == v11.cross_section("RANGE", universe)
    assert ranked["range"]["p20"] == 2 and ranked["range"]["p80"] == 5
    assert list(ranked["range"]["clipped"].values()) == [2, 2, 3, 4, 5, 5]
    assert list(ranked["range"]["q"].values()) == [
        Fraction(1, 6), Fraction(1, 6), Fraction(5, 12), Fraction(7, 12), Fraction(5, 6), Fraction(5, 6),
    ]
    rows, audit = candidate._r4_t12_scores("BULL", universe, ranked)
    assert [audit[name]["score"] for name in names] == [
        Fraction(13, 24), Fraction(11, 24), Fraction(1, 2),
        Fraction(1, 2), Fraction(13, 24), Fraction(11, 24),
    ]
    assert audit["A"]["state_admission"] is False and audit["A"]["T12_data_eligible"]
    assert audit["C"]["state_admission"] is None and not audit["C"]["T12_data_eligible"]
    assert audit["B"]["T1_eligible"] and audit["F"]["T1_eligible"]
    assert not audit["E"]["T1_eligible"]
    slate = v11.assemble("BULL", [{"symbol": name} for name in names], rows, [])["slate"]
    assert [(row["symbol"], row["tier_source"]) for row in slate] == [
        ("D", "T1"), ("B", "T1"), ("F", "T1"), ("A", "T2"), ("E", "T2"),
    ]
    print(json.dumps({"test": "R6_R4_EXACT_RANGE_CLIP_RETAINED_MAX20_VETO_AND_TIE_RULE", "status": "PASS"}))


def fixture():
    sessions = tuple(candidate.ANCHOR + timedelta(days=d - 65) for d in range(71)) + (date(2024, 12, 31),)
    symbols = tuple(f"60000{i}.SH" for i in range(1, 8))
    stocks = {}
    for i, symbol in enumerate(symbols, 1):
        stocks[symbol] = []
        for d in range(len(sessions)):
            close = 100 + d * .01 + i + (-1) ** (d % 3) * (i % 2) * .2
            if d > 65:
                close *= .5
            o, h, l = (close, close, close) if i == 6 and d == 65 else (close - .04, close + .04, close - .06)
            amount = 149999999 if i == 7 else 150000000 if i == 6 else 350000000 + i
            stocks[symbol].append({
                "D": d, "O": o, "H": h, "L": l, "C": close,
                "V": 50000000.0 + d * 1000, "amount": amount, "halt": False,
            })
    return sessions, symbols, stocks


def check_r5_boundaries():
    universe = {
        name: {
            "ret20": rank, "amp20": rank, "amt20": 200000000,
            "market_fact_valid": True, "max20_exact": Fraction(19, 200) if name == "B" else Fraction(9, 100),
            "M03": False, "M04": False, "F4": False, "stage": "SYNTHETIC",
        }
        for rank, name in enumerate("ABCDE", start=1)
    }
    ranked = v12.cross_section("BULL", universe)
    _, audit = v12.t12_scores("BULL", universe, ranked)
    assert audit["C"]["bull_t1_q_ret20"] == Fraction(1, 2) and audit["C"]["T1_eligible"]
    assert audit["D"]["bull_t1_q_ret20"] > Fraction(1, 2) and not audit["D"]["T1_eligible"]
    assert not audit["B"]["T1_eligible"] and audit["B"]["T12_data_eligible"]


def check_route_and_prefix():
    dates, symbols, stocks = fixture()
    for state, regime, coverage in (
        (1, "BEAR", .95), (3, "RANGE", .95), (0, "UNKNOWN", .95), (4, "UNKNOWN", .79),
    ):
        market_rows = ({"D": 65, "state": state, "coverage": coverage},)
        baseline = v11.select_at_close(65, symbols, stocks, market_rows)
        actual = candidate.select_at_close(65, symbols, stocks, market_rows)
        assert actual["market_stage"] == regime
        assert gate_a._bytes(actual) == gate_a._bytes(baseline)

    r4_market = ({"D": 65, "state": 4, "coverage": .95},)
    r5_market = ({"D": 65, "state": 5, "coverage": .95},)
    r4 = candidate.select_at_close(65, symbols, stocks, r4_market)
    r5 = candidate.select_at_close(65, symbols, stocks, r5_market)
    inherited = v12.select_at_close(65, symbols, stocks, r5_market)
    assert r4["market_stage"] == r5["market_stage"] == "BULL"
    assert set(r4["cross_section"]["q"]) == {"rv_mom_clipped", "neg_amp20"}
    assert set(r5["cross_section"]["q"]) == {"neg_ret20", "neg_amp20"}
    assert gate_a._bytes(r5) == gate_a._bytes(inherited)
    assert r4["U_liq"] == r5["U_liq"] == symbols[:5]
    check_r5_boundaries()

    market_rows = tuple({"D": d, "state": 4 if d <= 65 else 5, "coverage": .95} for d in range(len(dates)))
    proof = candidate.prove_anchor(dates, 65, symbols, stocks, market_rows)
    assert proof["status"] == "PASS" and proof["market_stage"] == "BULL" and proof["regime_code"] == 4
    assert len(proof["top5"]) == 5 and proof["genuine_future_input"]
    assert proof["prefix_input"]["selector_stock_future_relative_to_D"] == 0
    assert proof["full_window_input"]["selector_stock_future_relative_to_D"] > 0
    assert len(proof["byte_comparisons"]) == 7
    assert all(section["byte_equal"] for section in proof["byte_comparisons"].values())
    print(json.dumps({"test": "R6_STATE_ROUTING_NONBULL_PARITY_R5_PARITY_R4_PREFIX", "status": "PASS"}))


def check_diagnostic_and_labels():
    dates, symbols, stocks = fixture()
    known = {"D": 65, "state": 1, "coverage": .95}
    feature_rows = {symbol: tape[:66] for symbol, tape in stocks.items()}
    baseline = v11.select_at_close(65, symbols, feature_rows, (known,))
    assert baseline["U_liq"] == symbols[:5]
    assert candidate._amount_only_members(baseline["features"]) == symbols[:6]

    calls = []

    def get_quote(symbol, ordinal):
        calls.append((symbol, ordinal))
        if ordinal == 66 and symbol == symbols[2]:
            return None, 100
        price = 100 + ordinal - 65
        return Quote(price, price + 1, price - 1, price + .02, 200), price - 1

    executor = gate_b.make_execution_cache(dates, get_quote)
    new = candidate.evaluate_day(dates, 65, symbols, feature_rows, known, executor)
    assert len(calls) == len(set(calls))
    frozen = gate_b.evaluate_day(dates, 65, symbols, feature_rows, known, (), (), {}, executor)
    assert gate_a._bytes(frozen["stage_seats"]) == gate_a._bytes(new["stage_seats"])
    assert gate_a._bytes(frozen["arms"][STAGE]["metrics"]) == gate_a._bytes(new["arms"][candidate.STRATEGY]["metrics"])
    diagnostic = new["arms"][candidate.DIAGNOSTIC]
    assert diagnostic["member_count"] == 6
    assert diagnostic["metrics"]["HR_H5_40BP"] == 5 / 6
    assert diagnostic["net_samples"]["H5"].size == 5
    assert diagnostic["entry_counts"]["KNOWN_UNFILLABLE"] == 1
    isolated = candidate.evaluate_day(dates, 65, (), {}, known, executor)
    assert isolated["arms"][candidate.DIAGNOSTIC]["metrics"] is None
    assert isolated["arms"][candidate.DIAGNOSTIC]["member_count"] == 0
    print(json.dumps({"test": "R6_AMOUNT_ONLY_DIAGNOSTIC_SELECTOR_INTACT_AND_FROZEN_LABELS", "status": "PASS"}))


if __name__ == "__main__":
    check_r4_boundaries()
    check_route_and_prefix()
    check_diagnostic_and_labels()
