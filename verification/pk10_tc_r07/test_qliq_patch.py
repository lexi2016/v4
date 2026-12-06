"""Synthetic proofs of qliq25 boundaries and frozen route/referee reuse."""

from datetime import date, timedelta
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
SAFE = HERE.parents[2] / "inputs/modules"
sys.path[:0] = [str(HERE), str(SAFE)]

import bull_patch as v12
import gate_a
import gate_b
from ohlcv_proxy import Quote
import qliq_patch as candidate
import rules_rev1 as v11
import split_patch as v13
from stats_aggregation import PRIMARY, STAGE


def passed(test):
    print(json.dumps({"test": test, "status": "PASS"}))


def features(entries):
    return {
        symbol: {"market_fact_valid": is_valid, "amt20": amount}
        for symbol, amount, is_valid in entries
    }


def check_rank_gate():
    data = features((symbol, amount, True) for symbol, amount in zip(
        "ABCDEF", (20_000_000, 30_000_000, 45_000_000, 60_000_000, 75_000_000, 90_000_000),
        strict=True,
    ))
    data.update(features([
        ("invalid", 1_000_000_000, False), ("missing", None, True), ("nan", float("nan"), True),
        ("inf", float("inf"), True), ("bool", True, True),
    ]))
    assert v11.finite_rank({k: data[k]["amt20"] for k in "ABCDEF"})["B"] == Fraction(1, 4)
    assert tuple(candidate.qliq25(data)) == tuple("BCDEF")
    data["B"]["amt20"] = 29_999_999
    assert tuple(candidate.qliq25(data)) == tuple("CDEF")

    tied = features((symbol, amount, True) for symbol, amount in zip(
        "ABCD", (30_000_000, 30_000_000, 60_000_000, 90_000_000), strict=True,
    ))
    assert tuple(candidate.qliq25(tied)) == tuple("ABCD")
    assert candidate.qliq25(features([("poor", 29_999_999, True)])) == {}
    passed("QLIQ25_FIXED_MIDRANK_THEN_ABSOLUTE_GATE_AND_TIES")


def fixture(amounts):
    sessions = tuple(candidate.ANCHOR + timedelta(days=d - 65) for d in range(71)) + (date(2024, 12, 31),)
    symbols = tuple(f"60000{i}.SH" for i in range(1, len(amounts) + 1))
    stocks = {}
    for i, (symbol, amount) in enumerate(zip(symbols, amounts, strict=True), 1):
        records = []
        for d in range(len(sessions)):
            close = 100 + d * .01 + i + (-1) ** (d % 3) * (i % 2) * .2
            if d > 65:
                close *= .5
            records.append({
                "D": d, "O": close - .04, "H": close + .04, "L": close - .06, "C": close,
                "V": 50_000_000 + d * 1000, "amount": amount, "halt": False,
            })
        stocks[symbol] = records
    return sessions, symbols, stocks


def check_frozen_routes_and_prefix():
    pinned = SAFE / "PK10_TC_EXECUTION_DICTIONARY_V1_3_R4R5_SPLIT.json"
    assert sha256(pinned.read_bytes()).hexdigest() == (
        "89c790dee1cbc8aaed482e503439e57f59f0dc7bba0f84e43b8cc3dfd1db402a"
    )
    assert candidate.select_at_close.__code__ is v13.select_at_close.__code__
    assert candidate._select_r4.__globals__["cross_section"] is v13._r4_cross_section
    assert candidate._select_r4.__globals__["t12_scores"] is v13._r4_t12_scores
    assert candidate._select_r5.__globals__["cross_section"] is v12.cross_section
    assert candidate._select_r5.__globals__["t12_scores"] is v12.t12_scores
    assert candidate._select_base.__globals__["t3_scores"] is v11.t3_scores
    assert candidate._assemble.__globals__["layer_order"] is v11.assemble.__globals__["layer_order"]
    sessions, symbols, stocks = fixture([200_000_000] * 7)
    for state, coverage, stage in (
        (1, .95, "BEAR"), (3, .95, "RANGE"), (4, .95, "BULL"), (5, .95, "BULL"), (4, .79, "UNKNOWN"),
    ):
        market = ({"D": 65, "state": state, "coverage": coverage},)
        inherited = v13.select_at_close(65, symbols, stocks, market)
        actual = candidate.select_at_close(65, symbols, stocks, market)
        assert actual["market_stage"] == stage
        assert actual["U_liq"] == symbols and len(actual["slate"]) == 5
        assert gate_a._bytes(inherited) == gate_a._bytes(actual)

    market = tuple({"D": d, "state": 4 if d <= 65 else 5, "coverage": .95} for d in range(len(sessions)))
    anchor = candidate.prove_anchor(sessions, 65, symbols, stocks, market)
    assert anchor["status"] == "PASS" and anchor["regime_code"] == 4 and anchor["genuine_future_input"]
    assert len(anchor["byte_comparisons"]) == 7
    assert all(check["byte_equal"] for check in anchor["byte_comparisons"].values())
    passed("V13_FOUR_ROUTES_AND_UNKNOWN_BYTE_PARITY_ON_SAME_POOL_AND_R4_PREFIX")


def check_qualified_scoring_and_referee():
    dates, symbols, stocks = fixture([20_000_000, 30_000_000, 45_000_000, 60_000_000, 75_000_000, 90_000_000])
    r4 = {"D": 65, "state": 4, "coverage": .95}
    source = {symbol: tape[:66] for symbol, tape in stocks.items()}
    selected = candidate.select_at_close(65, symbols, source, (r4,))
    assert selected["U_liq"] == symbols[1:]
    assert v13.select_at_close(65, symbols, source, (r4,))["U_liq"] == ()
    valid = {s: selected["features"][s] for s in selected["U_liq"]}
    assert selected["cross_section"] == v13._r4_cross_section("BULL", valid)
    assert v13._r4_cross_section("BULL", selected["features"]) != selected["cross_section"]
    assert all(seat["tier_source"] in ("T1", "T2") for seat in selected["slate"])
    assert {seat["symbol"] for seat in selected["slate"]} == set(symbols[1:])

    read = []

    def quote(symbol, ordinal):
        read.append((symbol, ordinal))
        if symbol == symbols[2] and ordinal == 66:
            return None, 100
        price = 100 + ordinal - 65
        return Quote(price, price + 1, price - 1, price + .02, 200), price - 1

    execution = gate_b.make_execution_cache(dates, quote)
    day = candidate.evaluate_day(dates, 65, symbols, source, r4, execution)
    assert len(read) == len(set(read))
    assert all(symbol in symbols[1:] for symbol, _ in read)
    assert day["pool_capacity"] == 5
    reference = day["arms"][candidate.DIAGNOSTIC]
    stage = day["arms"][candidate.STRATEGY]
    assert stage["metrics"] == reference["metrics"]
    assert reference["entry_counts"]["KNOWN_UNFILLABLE"] == 1
    assert reference["metrics"][PRIMARY] == 4 / 5
    assert reference["net_samples"]["H5"].size == 4
    assert reference["membership_order_sha256"] == sha256(
        json.dumps(symbols[1:], separators=(",", ":")).encode()
    ).hexdigest()

    dates, same, tapes = fixture([200_000_000] * 6)
    tapes = {symbol: rows[:66] for symbol, rows in tapes.items()}
    baseline = v13.evaluate_day(dates, 65, same, tapes, r4, execution)
    unchanged = candidate.evaluate_day(dates, 65, same, tapes, r4, execution)
    expected_seats = baseline["stage_seats"]
    assert gate_a._bytes(expected_seats) == gate_a._bytes(unchanged["stage_seats"])
    assert baseline["arms"][v13.STRATEGY]["metrics"] == unchanged["arms"][candidate.STRATEGY]["metrics"]

    empty = candidate.evaluate_day(dates, 65, (), {}, r4, execution)
    assert empty["pool_capacity"] == 0 and empty["arms"][candidate.DIAGNOSTIC]["metrics"] is None
    passed("QUALIFIED_T12_RANK_ISOLATION_SUB_150M_ASSEMBLY_AND_EXACT_DIAGNOSTIC_TICKETS")


if __name__ == "__main__":
    check_rank_gate()
    check_frozen_routes_and_prefix()
    check_qualified_scoring_and_referee()
