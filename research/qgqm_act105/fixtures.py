"""T1–T3 use synthetic bytes only and the exact production policy functions."""
from __future__ import annotations

from datetime import date, timedelta
import struct
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .engine import (HALT, TRADE, UNKNOWN, Rule, Tape, arm_rules, buy_fill, compute_features,
                     breadth, event_tape, seasonal_lift, simulate_exit)
from .local_daily import hfq_affine, packed_day_index, raw_day_records, rehab_prefix
from .source import DecodeFence, GateError


def make_dates(first, last):
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return tuple(day.isoformat() for day in days if day.weekday() < 5)


def _confirm(condition, evidence, name):
    if not condition:
        raise AssertionError(name)
    evidence.append(name)


def t1(evidence):
    dates = make_dates(date(2018, 6, 1), date(2022, 12, 30))
    size = 210
    rng = np.random.default_rng(105)
    ids = tuple(f"{i:06}.SZ" for i in range(size))
    labels = tuple(("甲", "乙", "丙")[i % 3] for i in range(size))
    tape = Tape.empty(dates, ids, labels)
    shape = tape.close.shape
    tape.close[:] = 50 * np.exp(rng.normal(.0003, .015, shape).cumsum(axis=0))
    tape.opening[:] = tape.close * rng.uniform(.98, 1.02, shape)
    tape.high[:] = np.maximum(tape.opening, tape.close) * 1.01
    tape.low[:] = np.minimum(tape.opening, tape.close) * .99
    tape.volume[:] = rng.lognormal(8, 1, shape)
    tape.amount[:] = tape.volume * tape.close
    tape.state[:] = TRADE

    original = compute_features(tape)
    pooled, valid, groups = breadth(tape, original)
    lift = seasonal_lift(tape, (2019, 2020, 2021, 2022, 2023))
    cutoff = dates.index("2021-01-04")
    original_s1 = original.s1_price & (tape.volume >= 2.5 * original.medvol)
    for name in ("opening", "close", "volume", "amount"):
        array = getattr(tape, name)
        array[cutoff + 1:] *= rng.uniform(.02, 100, array[cutoff + 1:].shape)
    post = slice(cutoff + 1, None)
    tape.high[post] = np.maximum(tape.opening[post], tape.close[post]) * 1.01
    tape.low[post] = np.minimum(tape.opening[post], tape.close[post]) * .99
    tape.state[cutoff + 2::5] = HALT
    tape.state[cutoff + 3::5] = UNKNOWN

    new = compute_features(tape)
    new_pool, new_valid, new_groups = breadth(tape, new)
    new_lift = seasonal_lift(tape, (2019, 2020, 2021, 2022, 2023))
    prefix = slice(0, cutoff + 1)
    for name in ("white", "yellow", "amp60"):
        old_values, new_values = getattr(original, name), getattr(new, name)
        _confirm(np.isfinite(old_values[prefix]).any()
                 and np.array_equal(old_values[prefix], new_values[prefix], equal_nan=True),
                 evidence, f"{name.upper()}_PREFIX_IDENTICAL")
    _confirm(np.array_equal(pooled[prefix], new_pool[prefix], equal_nan=True)
             and np.array_equal(valid[prefix], new_valid[prefix])
             and all(np.array_equal(groups[name][prefix], new_groups[name][prefix], equal_nan=True)
                     for name in groups), evidence, "POOL_AND_INDUSTRY_MA60_BREADTH_PREFIX_IDENTICAL")
    new_s1 = new.s1_price & (tape.volume >= 2.5 * new.medvol)
    _confirm(original_s1[prefix].any() and np.array_equal(original_s1[prefix], new_s1[prefix]),
             evidence, "S1_PREFIX_IDENTICAL")
    _confirm(any(value is not None for key, value in lift.items() if key[0] == 2021)
             and all(value == new_lift[key] for key, value in lift.items() if key[0] <= 2021),
             evidence, "SEASONAL_ASOF_2021_IDENTICAL")
    _confirm(any(value != new_lift[key] for key, value in lift.items() if key[0] >= 2022),
             evidence, "FUTURE_MUTATION_POSITIVE_CONTROL")


def t2(evidence):
    dates = make_dates(date(2023, 1, 2), date(2023, 2, 2))
    tape = Tape.empty(dates, ("SYNTHETIC",), ("甲",))
    tape.state[:] = TRADE
    tape.opening[:] = tape.close[:] = 100
    tape.high[:] = 101
    tape.low[:] = 99
    tape.volume[:] = 100
    tape.amount[:] = 100_000
    values = compute_features(tape)
    values.medvol[:] = 100
    values.white[:] = 94
    values.yellow[:] = 92
    tape.opening[1, 0] = 101
    _confirm(buy_fill(tape, 0, 0) == "FILLED" and tape.opening[1, 0] == 101, evidence,
             "BUY_SIGNAL_DAY_PLUS_ONE_OPEN_101")
    tape.opening[1, 0] = 109.5
    _confirm(buy_fill(tape, 0, 0) == "UNFILLABLE_HIGH_LIMIT", evidence, "OPENING_9_5_PERCENT_REJECTED")
    tape.opening[1, 0] = 101
    tape.state[1, 0] = HALT
    _confirm(buy_fill(tape, 0, 0) == "UNFILLABLE_HALT", evidence, "HALTED_BUY_DISCARDED")
    tape.state[1, 0] = TRADE

    tape.opening[3, 0] = 95
    tape.close[3, 0] = 90
    values.s1_price[3, 0] = True
    tape.volume[3, 0] = 250
    tape.opening[4, 0] = 92
    x = simulate_exit(tape, values, 0, 0, Rule(10, 2.5, "Y"))
    _confirm((x.day, x.phase, x.price, x.signal_day, x.reason) == (4, "OPEN", 92, 3, "S1"),
             evidence, "SIGNAL_AT_CLOSE_FILLED_FOLLOWING_OPEN")
    tape.state[4, 0] = HALT
    values.prior_traded_close[5, 0] = 90
    tape.opening[5, 0] = 90 * .905
    values.prior_traded_close[6, 0] = 85
    tape.opening[6, 0] = 90
    x = simulate_exit(tape, values, 0, 0, Rule(10, 2.5, "Y"))
    _confirm((x.day, x.phase, x.price, x.signal_day, x.delays) == (6, "OPEN", 90, 3, 2),
             evidence, "OPEN_SELL_DELAYED_FOR_HALT_AND_9_5_PERCENT_DOWN_LIMIT")

    x = simulate_exit(tape, values, 0, 0, Rule(10))
    _confirm((x.day, x.phase, x.price, x.reason) == (10, "CLOSE", 100, "TIME_CAP"),
             evidence, "E0_T_PLUS_10_CLOSE")
    tape.state[10, 0] = HALT
    tape.state[11, 0] = HALT
    tape.opening[12, 0] = 90.5
    tape.close[12, 0] = 93
    x = simulate_exit(tape, values, 0, 0, Rule(10))
    _confirm((x.day, x.phase, x.price, x.delays) == (12, "CLOSE", 93, 2),
             evidence, "TIME_CAP_HALT_SLIDES_TO_FIRST_RESUMED_CLOSE")
    tape.state[3, 0] = UNKNOWN
    _confirm(simulate_exit(tape, values, 0, 0, Rule(10)).status == "EXIT_SOURCE_UNKNOWN",
             evidence, "UNKNOWN_OBSERVATION_NEVER_SKIPPED_AS_HALT")
    tape.state[3, 0] = TRADE
    x = simulate_exit(tape, values, 0, 0, Rule(3, 2.5, "Y"))
    _confirm((x.day, x.phase, x.signal_day) == (6, "OPEN", 3), evidence, "S1_PRIORITY_ON_TIME_CAP_DAY")
    x = simulate_exit(tape, values, len(dates) - 2, 0, Rule(10))
    _confirm(x.status == "EXIT_RIGHT_CENSORED", evidence, "BOUNDARY_EXIT_CENSORED")
    low = arm_rules("LOW", "HOT", "HIGH")
    mid = arm_rules("MID", "HOT", "HIGH")
    cold = arm_rules("MID", "COLD", "LOW")
    _confirm(low == (Rule(10), Rule(10, 2.5, "Y"), Rule(7, 2.2, "W"), Rule(15, 3, "Y"),
                     Rule(10, 3, drawdown=True), Rule(7, 2, "W", True))
             and mid[-1] == Rule(20, 3, "Y", True) and cold[-1] == Rule(15, 2, "W"),
             evidence, "SIX_FROZEN_ARM_RULES")
    tape.high[1, 0] = 112
    values.s1_price[1, 0] = False
    tape.opening[2, 0] = 101
    x = simulate_exit(tape, values, 0, 0, Rule(10, 3, drawdown=True))
    _confirm((x.day, x.phase, x.price, x.reason) == (2, "OPEN", 101, "DRAWDOWN_8PCT"),
             evidence, "HIGH_AMP_PEAK_DRAWDOWN_EXITS_FOLLOWING_OPEN")
    # Give the first signal an unfillable open, followed by valid close signals.
    tape.opening[:] = tape.close[:] = 100
    tape.high[:] = 101
    tape.low[:] = 99
    tape.volume[:] = 80
    tape.state[:] = TRADE
    tape.opening[2, 0] = 109.5
    values.prior_close[:] = 100
    values.white[:] = 101
    values.yellow[:] = 97
    values.amount20[:] = 50_000
    pool = np.full(len(dates), .25)
    signals = event_tape(tape, values, pool, {"甲": pool})
    actual = [(e.day, e.entry_status) for e in signals[:3]]
    _confirm(actual == [(0, "FILLED"), (11, "FILLED"), (22, "FILLED")],
             evidence, "TEN_EXCHANGE_SESSIONS_SINCE_LAST_EXECUTED_ENTRY")
    tape.opening[1, 0] = 109.5
    tape.opening[2, 0] = 101
    signals = event_tape(tape, values, pool, {"甲": pool})
    _confirm([(e.day, e.entry_status) for e in signals[:3]]
             == [(0, "UNFILLABLE_HIGH_LIMIT"), (1, "FILLED"), (12, "FILLED")],
             evidence, "UNFILLED_SIGNAL_DOES_NOT_START_COOLDOWN")
    tape.opening[5, 0] = tape.close[5, 0] = 98
    tape.state[4, 0] = UNKNOWN
    values = compute_features(tape)
    _confirm(np.isnan(values.prior_traded_close[5, 0]) and not values.s1_price[5, 0],
             evidence, "NO_PRIOR_CLOSE_BRIDGE_ACROSS_UNKNOWN_DAY")
    tape.state[4, 0] = HALT
    values = compute_features(tape)
    _confirm(values.prior_traded_close[5, 0] == 100 and np.isnan(values.prior_close[5, 0])
             and not values.s1_price[5, 0], evidence, "LIMIT_REFERENCE_BRIDGES_ONLY_CONFIRMED_HALT")


def t3(evidence):
    ids = frozenset(f"{i:06}.SZ" for i in range(3875))
    code, denied = "000037.SZ", "999999.SZ"
    values = dict(ts_code=[code, denied], trade_date=["20180601", "20180601"],
                  open=[15., 9001.], high=[16., 9002.], low=[14., 9000.], close=[15., 9001.],
                  vol=[100., 9e6], amount=[50001., 9e6])
    sink = pa.BufferOutputStream()
    pq.write_table(pa.table(values), sink)
    raw = sink.getvalue()
    fence = DecodeFence(ids, frozenset({"20180601", "20231229"}))
    cols, projected = fence.decode("daily", "20180601", raw)
    _confirm(len(ids) == 3875 and cols.tolist() == [37] and projected["ts_code"].to_pylist() == [code]
             and projected["open"].to_pylist() == [15.] and fence.rows["daily"] == 1,
             evidence, "3875_ID_POOL_INTERSECTION_PREVENTS_DISALLOWED_APPLICATION_ROWS")
    for endpoint, day in (("daily", "20240102"), ("daily", "20231230"), ("minute", "20180601"),
                          ("trade_cal", "20180601"), ("daily", "20180531")):
        with patch("pyarrow.BufferReader", side_effect=AssertionError("Arrow called outside the fence")) as opened:
            try:
                fence.decode(endpoint, day, b"never handed to a decoder")
            except GateError:
                pass
            else:
                raise AssertionError("supposedly rejected decoder invocation passed")
            _confirm(opened.call_count == 0, evidence, f"NO_DECODER_CONSTRUCTOR_{endpoint}_{day}")
    _confirm(fence.rejected_later == 1, evidence, "2024_PLUS_FIXTURE_DECODE_0_BYTES")
    genuine = struct.pack("<IIIIIfII", 20180601, 900, 951, 899, 950, 50000000, 100, 0)
    out_of_window = struct.pack("<I", 20240102) + b"\xff" * 28
    report = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
              "rehab_later_rows_skipped_before_value_decode": 0}
    keys = packed_day_index(("2018-06-01", "2023-12-29"))
    values = raw_day_records(genuine + out_of_window, keys, report)
    _confirm(values == {0: (900, 951, 899, 950, 50000000.0, 100)}
             and report["daily_numeric_records_decoded"] == 1
             and report["predecode_noncalendar_records_skipped"] == 1,
             evidence, "TDX_FUTURE_RAW_DATE_KEY_NEVER_ENTERS_NUMERIC_UNPACK")
    raw = (b'{"code":"SZ.000037","rows":[{"ex_div_date":"2018-07-01",'
           b'"backward_adj_factorA":2,"backward_adj_factorB":3},'
           b'{"ex_div_date":"2024-01-02","backward_adj_factorA":FORBIDDEN_VALUE}]}')
    parsed = rehab_prefix(raw, code, 2, report)
    _confirm(parsed == [("2018-07-01", 2., 3.)] and report["rehab_later_rows_skipped_before_value_decode"] == 1,
             evidence, "REHAB_FUTURE_INVALID_VALUE_NEVER_DESERIALIZED")
    values = hfq_affine(("2018-06-01", "2018-07-01", "2018-08-01"),
                        parsed + [("2018-08-01", 1.5, .2)])
    _confirm(values == [(1., 0.), (2., 3.), (3., 3.4)],
             evidence, "BACKWARD_AFFINE_COMPOSES_ONLY_AT_EFFECTIVE_DATE")


def run_fixtures():
    report = {}
    for tag, fixture in (("T1", t1), ("T2", t2), ("T3", t3)):
        tests = []
        try:
            fixture(tests)
        except (AssertionError, GateError, ValueError, TypeError, RuntimeError) as exc:
            report[tag] = {"status": "FAIL", "passed_checks": tests,
                           "error": f"{type(exc).__name__}: {exc}"}
        else:
            report[tag] = {"status": "PASS", "passed_checks": tests}
    return report
