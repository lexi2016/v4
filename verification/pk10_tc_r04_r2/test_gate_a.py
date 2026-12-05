"""Test the anchor witness obligations with synthetic stock and market tapes."""

from datetime import date, timedelta
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "inputs/modules")]

from gate_a import GateAError, prove_anchor, validate_calendar


def fixture():
    sessions = [date(2024, 10, 1) + timedelta(days=i) for i in range(72)]
    market = [{"D": d, "state": 3 if d <= 65 else 4, "coverage": .95} for d in range(72)]
    symbols = tuple(f"60000{s}.SH" for s in range(1, 7))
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
    return sessions, market, symbols, stocks


def main():
    sessions, market, symbols, stocks = fixture()
    calendar, ordinal = validate_calendar(sessions)
    result = prove_anchor(calendar, ordinal[sessions[65]], symbols, stocks, market)
    assert result["status"] == "PASS" and result["market_stage"] == "RANGE"
    assert len(result["top5"]) == 5 and result["genuine_future_input"]
    assert result["prefix_input"]["selector_stock_future_relative_to_D"] == 0
    assert result["full_window_input"]["selector_stock_future_relative_to_D"] == 36
    assert result["full_window_input"]["market_input_future_relative_to_D"] == 6
    assert all(witness["byte_equal"] for witness in result["byte_comparisons"].values())
    missing_future_market = prove_anchor(calendar, 65, symbols, stocks, market[:66])
    assert missing_future_market["status"] == "FAIL"

    stocks[symbols[0]].append({"D": len(calendar)})
    try:
        prove_anchor(calendar, 65, symbols, stocks, market)
    except GateAError:
        pass
    else:
        raise AssertionError("Out-of-calendar selector row reached the frozen scorer")
    print(json.dumps({"test": "R2_GATE_A_DISTINCT_PREFIX_FULL", "status": "PASS",
                      "comparisons": sorted(result["byte_comparisons"]), "future_stock_rows": 36}))


if __name__ == "__main__":
    main()
