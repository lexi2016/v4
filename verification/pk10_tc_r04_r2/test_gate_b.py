"""Synthetic integration checks without reading a real Reader payload."""

import ast
from datetime import date, timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
from scipy.stats import rankdata

HERE = Path(__file__).resolve().parent
PINS = HERE.parents[2] / "inputs/modules"
sys.path[:0] = [str(HERE), str(PINS)]

from gate_b import (
    REFERENCE, SIDES, STAGE, UNIVERSE, _summarize, evaluate_day,
    make_execution_cache, require_gate_a,
)
from ohlcv_proxy import Quote
from reference_arms import FEATURE_OUTPUTS, LANE, _program, reference_memberships


def check_reference_parity():
    source = PINS / "signals117.py"
    bounded, receipt = _program(source)
    # Execute only the known pure fixture functions from the pinned source.
    tree = ast.parse(source.read_bytes())
    kept = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name != "source_b2"
        or isinstance(node, ast.Assign)
    ]
    full = {"np": np, "rankdata": rankdata}
    exec(compile(ast.Module(body=kept, type_ignores=[]), str(source), "exec"), full)
    width = 8
    n = 160
    random = np.random.default_rng(311)
    closes = 100 * np.cumprod(1 + random.uniform(-.003, .012, (width, n)), axis=1)
    opens = closes * (1 + random.uniform(-.009, .009, (width, n)))
    highs = np.maximum(opens, closes) + .1
    lows = np.minimum(opens, closes) - .1
    volumes = random.uniform(2e7, 5e7, (width, n))
    amounts = volumes * closes
    flags = np.ones((width, n), dtype=np.bool_)
    zero = np.zeros_like(flags)
    fake = SimpleNamespace(
        op=opens, cl=closes, hi=highs, low=lows, volume=volumes, amount=amounts,
        n=n, board=np.zeros(width, dtype=np.int8), age=np.broadcast_to(np.arange(1, n + 1), (width, n)),
        valid=flags, locked_down=zero, unknown_one_limit=zero, locked_up=zero,
        limit_known=zero, lu_close_exact=zero, lu_touch=zero,
    )
    original_features = full["features"](fake)
    extracted_features = bounded["features"](fake)
    assert set(extracted_features) == set(FEATURE_OUTPUTS)
    for field in FEATURE_OUTPUTS:
        np.testing.assert_equal(extracted_features[field], original_features[field])
    original = full["select"](fake, original_features, {}, full["base_groups"](fake), 100)[LANE]
    dates = tuple(date(2023, 1, 1) + timedelta(days=i) for i in range(n))
    symbols = tuple(f"60000{i}.SH" for i in range(width))
    extracted, _ = reference_memberships(
        dates, symbols, source, open_prices=opens, highs=highs, lows=lows, closes=closes,
        volumes=volumes, amounts=amounts, common=flags, valid=flags,
        first_observed=[dates[0]] * width, start=100,
    )
    for branch in SIDES:
        assert original[branch]
        assert extracted[branch] == {d: tuple(symbols[j] for j in ids) for d, ids in original[branch].items()}
    print(json.dumps({"test": "R2_M1_M2_FROZEN_PARITY", "status": "PASS", "lane": receipt["lane"]}))


def check_execution_and_summary():
    warm = [date(2024, 10, 1) + timedelta(days=d) for d in range(62)]
    tail = [date(2024, 12, d) for d in (23, 24, 25, 26, 27, 30, 31)]
    sessions = (*warm, *tail)
    day = len(warm)
    symbols = tuple(f"60000{i}.SH" for i in range(1, 7))
    history = {}
    for index, symbol in enumerate(symbols):
        history[symbol] = [
            {"D": d, "O": 101 + index / 2 + d / 100, "H": 102 + index / 2 + d / 100,
             "L": 100 + index / 2 + d / 100, "C": 101.1 + index / 2 + d / 100, "V": 1000.0 + d,
             "amount": 300000000.0 + index, "halt": False}
            for d in range(day + 1)
        ]

    def get_quote(symbol, ordinal):
        if ordinal == day + 1 and symbol == symbols[1]:
            return None, 100
        if ordinal == day + 4 and symbol == symbols[0]:
            return None, 100
        px = 100 + ordinal - day
        return Quote(px, px + 1, px - 1, px + .02, 100), px - 1

    bound_execution = make_execution_cache(sessions, get_quote)
    result = evaluate_day(
        sessions, day, symbols, history, {"D": day, "state": 3, "coverage": .95},
        symbols[:2], symbols[1:3], {symbols[-1]: ("amount",)}, bound_execution,
    )
    assert result["market_stage"] == "RANGE"
    assert len(result["stage_seats"]) == 5
    assert result["pool_quality"]["pool_completeness_status"] == "FULL_5_WITH_POOL_MISSING"
    assert result["pool_quality"]["pool_missing_count"] == 1
    assert result["arms"][REFERENCE]["member_count"] == 3
    assert result["arms"][SIDES[0]]["member_count"] == result["arms"][SIDES[1]]["member_count"] == 2
    aggregate = _summarize([result])
    assert aggregate["arms"][UNIVERSE]["HR_H5_40BP"] == 5 / 6
    assert aggregate["arms"][REFERENCE]["HR_H5_40BP"] == 2 / 3
    assert aggregate["arms"][REFERENCE]["fillable_rate"] == 2 / 3
    assert aggregate["arms"][REFERENCE]["horizons"]["H5"]["matured_rate"] == 2 / 3
    assert aggregate["arms"][STAGE]["attempted_seats"] == 5
    universe_h3 = [
        {"H_actual": 3, "exit_delay_days": 0, "count": 4},
        {"H_actual": 4, "exit_delay_days": 1, "count": 1},
    ]
    assert result["arms"][UNIVERSE]["exit_timing_joint"]["H3"] == universe_h3
    assert aggregate["arms"][UNIVERSE]["horizons"]["H3"]["exit_timing_joint"] == universe_h3
    assert result["arms"][SIDES[0]]["exit_timing_joint"]["H3"] == [
        {"H_actual": 4, "exit_delay_days": 1, "count": 1},
    ]
    assert result["arms"][SIDES[1]]["exit_timing_joint"]["H3"] == [
        {"H_actual": 3, "exit_delay_days": 0, "count": 1},
    ]
    for arm, record in result["arms"].items():
        for horizon, buckets in record["exit_timing_joint"].items():
            assert sum(bucket["count"] for bucket in buckets) == record["net_samples"][horizon].size

    def deny_payload(*_):
        raise AssertionError("terminal entry should not reach lookup")

    terminal = evaluate_day(
        sessions, len(sessions) - 1, symbols, history,
        {"D": len(sessions) - 1, "state": 3, "coverage": .95},
        symbols[:2], (), {}, deny_payload,
    )
    assert terminal["arms"][UNIVERSE]["entry_counts"]["NOT_MATURED_PRE_ENTRY"] == 6
    assert terminal["arms"][UNIVERSE]["metrics"]["HR_H5_40BP"] is None
    assert terminal["arms"][UNIVERSE]["exit_timing_joint"]["H5"] == []
    try:
        require_gate_a({"status": "PASS", "passed": 5, "anchors": []})
    except RuntimeError:
        pass
    else:
        raise AssertionError("Gate B accepted a summary without the five anchor witnesses")
    print(json.dumps({"test": "R2_GATE_B_FROZEN_INTEGRATION", "status": "PASS",
                      "ref_union": 3, "joint_members": 6, "terminal_pre_entry": 6, "H3_exit_timing_joint": universe_h3}))


if __name__ == "__main__":
    check_reference_parity()
    check_execution_and_summary()
