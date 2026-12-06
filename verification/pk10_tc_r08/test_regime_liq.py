"""Synthetic proofs of route reuse, signed EDGE, and the isolated T1 mask."""

from datetime import date, timedelta
from fractions import Fraction
from hashlib import sha256
import json
from math import log, sqrt
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
SAFE = HERE.parents[2] / "inputs/modules"
sys.path[:0] = [str(HERE), str(SAFE)]

import edge_shadow
import gate_a
import gate_b
from ohlcv_proxy import Quote
import qliq_patch as v14
import regime_liq as candidate
import split_patch as v13


def passed(name):
    print(json.dumps({"test": name, "status": "PASS"}, sort_keys=True))


def fixture(anchor, amounts):
    sessions = tuple(anchor + timedelta(days=d - 65) for d in range(72)) + (date(2024, 12, 31),)
    symbols = tuple(f"60000{i}.SH" for i in range(1, len(amounts) + 1))
    stocks = {}
    for i, (symbol, amount) in enumerate(zip(symbols, amounts, strict=True), 1):
        records = []
        for d in range(len(sessions)):
            current = 100 + d * .01 + i + (-1) ** (d % 3) * (i % 2) * .2
            if d > 65:
                current *= .5
            records.append({
                "D": d, "O": current - .04, "H": current + .04, "L": current - .06, "C": current,
                "V": 50_000_000 + d * 1000, "amount": amount, "halt": False,
            })
        stocks[symbol] = records
    return sessions, symbols, stocks


def check_frozen_routes():
    for name, expected in (
        ("PK10_TC_EXECUTION_DICTIONARY_V1_3_R4R5_SPLIT.json",
         "89c790dee1cbc8aaed482e503439e57f59f0dc7bba0f84e43b8cc3dfd1db402a"),
        ("PK10_TC_EXECUTION_DICTIONARY_V1_4_QLIQ25.json",
         "bf3a11e41aae08af871c7ad8f19e33bfff08b67fcdf43f3ee02e2c5e366ad46c"),
    ):
        assert sha256((SAFE / name).read_bytes()).hexdigest() == expected
    _, symbols, features = fixture(date(2020, 7, 6), [40_000_000] * 5 + [160_000_000] * 2)
    for state, coverage, parent, route, pool in (
        (1, .95, v14, "BEAR", symbols),
        (2, .95, v14, "BEAR", symbols),
        (3, .95, v13, "RANGE", symbols[5:]),
        (4, .95, v14, "BULL", symbols),
        (5, .95, v14, "BULL", symbols),
        (4, .79, v13, "UNKNOWN", symbols[5:]),
    ):
        market = ({"D": 65, "state": state, "coverage": coverage},)
        expected = parent.select_at_close(65, symbols, features, market)
        got = candidate.select_at_close(65, symbols, features, market)
        assert got["market_stage"] == route
        # The five equal low names tie above the 25th percentile by frozen midrank.
        assert got["U_liq"] == pool, (route, got["U_liq"])
        assert gate_a._bytes(expected) == gate_a._bytes(got)
        if route == "UNKNOWN":
            assert all(item["tier_source"] == "T3" for item in got["slate"])
    passed("ALL_REGIME_AND_UNKNOWN_SELECTOR_BYTES")


def check_two_anchors():
    for anchor, state, stage in (
        (date(2020, 7, 6), 4, "BULL"),
        (date(2022, 10, 31), 1, "BEAR"),
    ):
        calendar, symbols, stocks = fixture(anchor, [200_000_000] * 6)
        market = tuple(
            {"D": d, "state": state if d <= 65 else 3, "coverage": .95}
            for d in range(len(calendar))
        )
        receipt = candidate.prove_anchor(calendar, 65, symbols, stocks, market)
        assert receipt["status"] == "PASS" and receipt["genuine_future_input"]
        assert receipt["market_stage"] == stage and receipt["anchor"] == anchor.isoformat()
        assert len(receipt["byte_comparisons"]) == 7
        assert all(v["byte_equal"] for v in receipt["byte_comparisons"].values())
    passed("BOTH_FROZEN_ANCHORS_GENUINE_FUTURE_PREFIX_PARITY")


def quote(symbol, day):
    price = 100 if day == 66 else 102
    return Quote(price, price + 2, price - 5, price + 1, 400), 100


def check_shadow_mask_and_tickets():
    dates, symbols, stocks = fixture(date(2020, 7, 6), [200_000_000] * 5 + [31_000_000])
    stocks = {symbol: tape[:66] for symbol, tape in stocks.items()}
    row = {"D": 65, "state": 3, "coverage": .95}
    execution = gate_b.make_execution_cache(dates, quote)
    main = candidate.evaluate_main_day(dates, 65, symbols, stocks, row, execution)
    reference = v13.evaluate_day(dates, 65, symbols, stocks, row, execution)
    assert gate_a._bytes(main["stage_seats"]) == gate_a._bytes(reference["stage_seats"])
    assert gate_a._bytes(main["arms"][candidate.STRATEGY]["metrics"]) == gate_a._bytes(
        reference["arms"][v13.STRATEGY]["metrics"]
    )
    original = [pick["selection"] for pick in main["stage_seats"]]
    assert len(original) == 5 and original[0]["tier_source"] == "T1"
    flagged = original[0]["symbol"]
    estimates = {s: (1.0 if s == flagged else .0) for s in symbols[:5]}
    estimates[symbols[5]] = 100.0  # Outside RANGE's liquidity pool, no q contamination.
    accessed = []

    def low(symbol, ordinal):
        accessed.append((symbol, ordinal))
        return 95 if symbol == flagged else 95.000001

    result = candidate.evaluate_day(dates, 65, symbols, stocks, row, execution, estimates, execution_low=low)
    assert result["stage_seats"] == main["stage_seats"]
    assert result["edge_pool"] == {
        "qualifying_pool_size": 5, "edge_identified": 5, "edge_unidentified": 0,
        "wide_pool_members": 1, "otherwise_t1_eligible_blocked": 1,
    }
    for item in result["shadow_seats"]:
        selection = item["selection"]
        original_pick = next(pick for pick in original if pick["symbol"] == selection["symbol"])
        assert selection["tier_source"] == ("T2" if selection["symbol"] == flagged else original_pick["tier_source"])
        assert selection["q"] == original_pick["q"] and selection["score"] == original_pick["score"]
        assert item["execution"]["rank"] == selection["rank"]
    expected = {"observable_fillable_opens": 5, "crash_count": 1, "rate": .2}
    assert len(accessed) == len(set(accessed)) == 5
    assert {d for _, d in accessed} == {66}
    assert result["arms"][candidate.STRATEGY]["d1_crash"] == expected
    assert result["arms"][candidate.SHADOW]["d1_crash"] == expected

    tied = {symbol: (0.01 if i < 3 else .05) for i, symbol in enumerate(symbols[:5])}
    no_block = candidate.evaluate_day(dates, 65, symbols, stocks, row, execution, tied, execution_low=low)
    assert no_block["edge_pool"]["wide_pool_members"] == 0  # Upper tie at q=0.80 is retained.
    assert max(v13.v11.finite_rank(tied).values()) == Fraction(4, 5)
    assert no_block["shadow_seats"] == no_block["stage_seats"]
    unidentified = candidate.evaluate_day(
        dates, 65, symbols, stocks, row, execution, {flagged: float("nan")}, execution_low=low,
    )
    assert unidentified["edge_pool"]["edge_unidentified"] == 5
    assert unidentified["shadow_seats"] == unidentified["stage_seats"]
    passed("EDGE_T1_ONLY_MASK_SAME_AMOUNTS_RANKS_AND_SHARED_PROXY")


def scalar_signed_edge(obs):
    """Direct scalar estimator for independent synthetic agreement."""
    previous = [log(x) for x in obs[0]]
    rows = []
    for candle in obs[1:]:
        o, h, l, c = (log(x) for x in candle)
        _, old_h, old_l, old_c = previous
        mid, old_mid = (h + l) / 2, (old_h + old_l) / 2
        active = h != l or l != old_c
        rows.append((
            mid - o, o - old_mid, mid - old_c, old_c - old_mid, o - old_c,
            active, active * ((o != h) + (o != l)), active * ((old_c != old_h) + (old_c != old_l)),
        ))
        previous = [o, h, l, c]
    def mean(items):
        return sum(items) / len(items)

    probabilities = [mean([row[k] for row in rows]) for k in (5, 6, 7)]
    trade, opened, closed = probabilities
    average = [mean([row[i] for row in rows]) for i in (0, 2, 4)]
    moments1, moments2 = [], []
    for r1, r2, r3, r4, r5, active, *_ in rows:
        d1, d3, d5 = (r - e / trade * active for r, e in zip((r1, r3, r5), average, strict=True))
        moments1.append(-4 * d1 * r2 / opened - 4 * d3 * r4 / closed)
        moments2.append(-4 * d1 * r5 / opened - 4 * d5 * r4 / closed)
    a, b = mean(moments1), mean(moments2)
    var1 = mean([x * x for x in moments1]) - a * a
    var2 = mean([x * x for x in moments2]) - b * b
    variance = var1 + var2
    squared = (var2 * a + var1 * b) / variance if variance > 0 else (a + b) / 2
    return sqrt(abs(squared)) if squared >= 0 else -sqrt(abs(squared))


def check_edge_math():
    rng = np.random.default_rng(20261206)
    o = np.exp(rng.normal(0.03, 0.007, (32, 20)))
    c = o * np.exp(rng.normal(0.005, 0.012, (32, 20)))
    h = np.maximum(o, c) + rng.uniform(0, .03, (32, 20))
    l = np.minimum(o, c) - rng.uniform(0, .03, (32, 20))
    expected = np.array([scalar_signed_edge(list(zip(*batch, strict=True))) for batch in zip(o, h, l, c, strict=True)])
    assert np.any(expected < 0) and np.any(expected > 0)
    assert np.allclose(edge_shadow.edge20_batch(o, h, l, c), expected, rtol=1e-11, atol=1e-12)
    flat = np.ones((2, 20))
    assert np.isnan(edge_shadow.edge20_batch(flat, flat, flat, flat)).all()
    o[0, 0] = np.nan
    h[1, 0] = 0.0
    assert np.isnan(edge_shadow.edge20_batch(o, h, l, c)[:2]).all()
    try:
        edge_shadow.edge20_batch(o[:, :19], h[:, :19], l[:, :19], c[:, :19])
    except ValueError:
        pass
    else:
        raise AssertionError("Expected twenty observations per symbol")
    passed("SIGNED_EDGE_AUTHOR_MOMENTS_AND_UNIDENTIFIED_WINDOWS")


if __name__ == "__main__":
    check_frozen_routes()
    check_two_anchors()
    check_shadow_mask_and_tickets()
    check_edge_math()
