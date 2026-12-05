"""Deterministic ACT-126 parity, boundary, prefix and execution checks."""

from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "inputs/modules")]

import bull_patch as candidate
import gate_a
import gate_b
import rules_rev1 as v11
from ohlcv_proxy import Quote
from stats_aggregation import STAGE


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
            stocks[symbol].append({
                "D": d, "O": close - .04, "H": close + .04, "L": close - .06, "C": close,
                "V": 50000000.0 + d * 1000, "amount": 350000000.0 + i, "halt": False,
            })
    return sessions, symbols, stocks


def check_bull_boundaries():
    universe = {
        key: {
            "ret20": value, "amp20": amp, "amt20": 200000000, "market_fact_valid": True,
            "max20_exact": max20, "M03": False, "M04": False, "F4": False, "stage": "SYNTHETIC",
        }
        for key, value, amp, max20 in (
            ("A", 1, 4, Fraction(19, 200)),
            ("B", 2, 1, Fraction(9, 100)),
            ("C", 3, 3, Fraction(9, 100)),
            ("D", 4, 2, Fraction(9, 100)),
            ("E", 5, 5, Fraction(9, 100)),
        )
    }
    ranked = candidate.cross_section("BULL", universe)
    rows, audits = candidate.t12_scores("BULL", universe, ranked)
    assert [audits[symbol]["score"] for symbol in universe] == [
        Fraction(3, 5), Fraction(4, 5), Fraction(1, 2), Fraction(1, 2), Fraction(1, 10),
    ]
    assert audits["C"]["bull_t1_q_ret20"] == Fraction(1, 2) and audits["C"]["T1_eligible"]
    assert audits["D"]["bull_t1_q_ret20"] == Fraction(7, 10) and not audits["D"]["T1_eligible"]
    assert not audits["A"]["T1_eligible"] and all(audit["T12_data_eligible"] for audit in audits.values())
    chosen = v11.assemble("BULL", [{"symbol": key} for key in universe], rows, [])["slate"]
    assert [(row["symbol"], row["tier_source"]) for row in chosen] == [
        ("B", "T1"), ("C", "T1"), ("A", "T2"), ("D", "T2"), ("E", "T2"),
    ]
    print(json.dumps({"test": "R5_BULL_T1_BOUNDARIES_AND_EXACT_RANK", "status": "PASS"}))


def check_non_bull_and_prefix():
    dates, symbols, stocks = fixture()

    def get_quote(symbol, ordinal):
        if ordinal == 66 and symbol == symbols[2]:
            return None, 100
        price = 100 + ordinal - 65
        return Quote(price, price + 1, price - 1, price + .02, 200), price - 1

    executor = gate_b.make_execution_cache(dates, get_quote)
    for state, regime in ((1, "BEAR"), (3, "RANGE"), (0, "UNKNOWN")):
        market = {"D": 65, "state": state, "coverage": .95}
        frozen = v11.select_at_close(65, symbols, stocks, (market,))
        patched = candidate.select_at_close(65, symbols, stocks, (market,))
        assert frozen["market_stage"] == patched["market_stage"] == regime
        assert gate_a._bytes(frozen) == gate_a._bytes(patched)
        feature_rows = {symbol: tape[:66] for symbol, tape in stocks.items()}
        baseline = gate_b.evaluate_day(dates, 65, symbols, feature_rows, market, (), (), {}, executor)
        new = candidate.evaluate_day(dates, 65, symbols, feature_rows, market, executor)
        assert gate_a._bytes(baseline["stage_seats"]) == gate_a._bytes(new["stage_seats"])
        assert gate_a._bytes(baseline["arms"][STAGE]["metrics"]) == gate_a._bytes(
            new["arms"][candidate.STRATEGY]["metrics"],
        )
    market_rows = tuple({"D": d, "state": 4 if d <= 65 else 2, "coverage": .95} for d in range(len(dates)))
    proof = candidate.prove_anchor(dates, 65, symbols, stocks, market_rows)
    assert proof["status"] == "PASS" and proof["market_stage"] == "BULL"
    assert len(proof["top5"]) == 5 and proof["genuine_future_input"]
    assert proof["prefix_input"]["selector_stock_future_relative_to_D"] == 0
    assert proof["full_window_input"]["selector_stock_future_relative_to_D"] > 0
    assert all(section["byte_equal"] for section in proof["byte_comparisons"].values())
    print(json.dumps({"test": "R5_NON_BULL_BYTE_PARITY_AND_BULL_PREFIX", "status": "PASS",
                      "regimes": ["BEAR", "RANGE", "UNKNOWN"], "comparisons": len(proof["byte_comparisons"])}))


if __name__ == "__main__":
    check_bull_boundaries()
    check_non_bull_and_prefix()
