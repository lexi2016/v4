"""Frozen ACT-105 decision features and matched daily exit simulation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd

TRADE, HALT, UNKNOWN = 1, 2, 0
ARMS = ("E0_STATIC_T10", "E1_STATIC_S1", "E2_REGIME_EXIT", "E3_INDUSTRY_EXIT",
        "E4_PERSONALITY", "E5_UNIFIED_QGQM")
DEFENSIVE_L2 = frozenset(("银行", "电力", "水务", "燃气", "公用事业", "交通运输",
                          "港口码头", "高速公路", "铁路运输", "房地产"))
LOW_CUT, HIGH_CUT = 0.349120, 0.554590
PRICE_LIMIT = 0.095


@dataclass
class Tape:
    dates: tuple[str, ...]
    ids: tuple[str, ...]
    l2: tuple[str | None, ...]
    opening: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    amount: np.ndarray
    state: np.ndarray

    @classmethod
    def empty(cls, dates, ids, l2):
        shape = (len(dates), len(ids))
        return cls(tuple(dates), tuple(ids), tuple(l2),
                   *(np.full(shape, np.nan, order="F") for _ in range(6)),
                   np.zeros(shape, dtype=np.uint8, order="F"))


@dataclass
class Features:
    white: np.ndarray
    yellow: np.ndarray
    ma60: np.ndarray
    medvol: np.ndarray
    amount20: np.ndarray
    j: np.ndarray
    prior_close: np.ndarray
    prior_traded_close: np.ndarray
    amp60: np.ndarray
    s1_price: np.ndarray


def compute_features(tape):
    shape = tape.close.shape
    output = Features(*(np.full(shape, np.nan, order="F") for _ in range(9)),
                      np.zeros(shape, dtype=bool, order="F"))
    for col in range(len(tape.ids)):
        states = tape.state[:, col]
        valid = states == TRADE
        traded = np.flatnonzero(valid)
        if not len(traded):
            continue
        c, h, l, v, a = (pd.Series(array[traded, col]) for array in
                         (tape.close, tape.high, tape.low, tape.volume, tape.amount))
        calendar_rows = np.arange(len(states))
        previous_trade = np.maximum.accumulate(np.where(valid, calendar_rows, -1))[:-1]
        previous_gap = np.maximum.accumulate(np.where(states == UNKNOWN, calendar_rows, -1))[:-1]
        quote_supported = previous_trade > previous_gap
        output.prior_traded_close[1:, col] = np.where(
            quote_supported, tape.close[previous_trade, col], np.nan)
        output.prior_close[1:, col] = np.where(valid[:-1], tape.close[:-1, col], np.nan)
        output.s1_price[traded, col] = ((c.to_numpy() < tape.opening[traded, col])
                                         | (c.to_numpy() < output.prior_close[traded, col]))
        amplitude = (tape.high[:, col] - tape.low[:, col]) / output.prior_close[:, col]
        output.amp60[:, col] = pd.Series(amplitude).shift(1).rolling(60).mean().to_numpy()
        # Rolling windows cross known halts. An unexplained gap breaks them.
        broken = (tape.state[:, col] == UNKNOWN).cumsum()
        splits = np.flatnonzero(np.diff(broken[traded])) + 1
        for span in np.split(np.arange(len(traded)), splits):
            rows = traded[span]
            cs, hs, ls, vs, amounts = (values.iloc[span] for values in (c, h, l, v, a))
            output.yellow[rows, col] = sum(cs.rolling(n).mean() for n in (14, 28, 57, 114))
            output.yellow[rows, col] /= 4
            output.ma60[rows, col] = cs.rolling(60).mean().to_numpy()
            output.medvol[rows, col] = vs.rolling(20).median().to_numpy()
            output.amount20[rows, col] = amounts.rolling(20).mean().to_numpy()
            if span[0] != 0:
                # A recursive value cannot be reconstructed after a source gap.
                continue
            output.white[rows, col] = cs.ewm(span=10, adjust=False).mean().ewm(
                span=10, adjust=False).mean().to_numpy()
            lowest, highest = ls.rolling(9).min(), hs.rolling(9).max()
            diff = highest - lowest
            rsv = (100 * (cs - lowest) / diff).mask(diff == 0, 50).dropna()
            k = d = 50.0
            for j_row, value in zip(rows[8:], rsv, strict=True):
                k = (2 * k + value) / 3
                d = (2 * d + k) / 3
                output.j[j_row, col] = 3 * k - 2 * d
    return output


def breadth(tape, f):
    qualified = (tape.state == TRADE) & np.isfinite(f.ma60)
    above = qualified & (tape.close > f.ma60)
    n = qualified.sum(axis=1)
    pooled = np.divide(above.sum(axis=1), n, where=n > 0, out=np.full(len(n), np.nan))
    grouped = {}
    for label in sorted({label for label in tape.l2 if label}):
        cols = np.asarray([i for i, value in enumerate(tape.l2) if value == label])
        count = qualified[:, cols].sum(axis=1)
        grouped[label] = np.divide(above[:, cols].sum(axis=1), count, where=count > 0,
                                   out=np.full(len(count), np.nan))
    return pooled, n, grouped


def stage(value):
    if not np.isfinite(value):
        return None
    if value < LOW_CUT:
        return "LOW"
    return "MID" if value < HIGH_CUT else "HIGH"


def amp_bucket(value):
    if not np.isfinite(value):
        return None
    return "LOW" if value < .022 else "MID" if value < .045 else "HIGH"


def month_groups(dates):
    months = {}
    for index, date in enumerate(dates):
        months.setdefault(date[:7], []).append(index)
    return months


def seasonal_lift(tape, years):
    """Use completed 2019+ months with both exact exchange month-end closes."""
    months = month_groups(tape.dates)
    labels = sorted({label for label in tape.l2 if label})
    monthly = {}
    prev_end = None
    for month, rows in months.items():
        end = rows[-1]
        year = int(month[:4])
        if prev_end is not None and 2019 <= year < max(years):
            current, prior = tape.close[end], tape.close[prev_end]
            usable = ((tape.state[end] == TRADE) & (tape.state[prev_end] == TRADE)
                      & np.isfinite(current) & np.isfinite(prior) & (prior > 0))
            cols = np.flatnonzero(usable)
            if len(cols):
                perf = current[cols] / prior[cols] - 1.0
                # Tape columns are sorted canonical IDs, supplying the tie break.
                top = cols[np.argsort(-perf, kind="stable")[:200]]
                base_n = Counter(tape.l2[col] for col in cols)
                top_n = Counter(tape.l2[col] for col in top)
                monthly[month] = (len(cols), len(top), base_n, top_n)
        prev_end = end
    result = {}
    for year in years:
        if year == 2019:
            continue
        hist = {key: value for key, value in monthly.items() if int(key[:4]) < year}
        for label in labels:
            values = []
            for m in range(1, 13):
                group = [row for key, row in hist.items() if int(key[5:]) == m]
                pool_n = sum(row[0] for row in group)
                top200_n = sum(row[1] for row in group)
                base_n = sum(row[2][label] for row in group)
                top_n = sum(row[3][label] for row in group)
                values.append((top_n / top200_n) / (base_n / pool_n)
                              if top200_n and base_n else np.nan)
            # An annual mean represents 12 months of support.
            baseline = np.mean(values)
            for m, value in enumerate(values, 1):
                result[year, m, label] = (float(value / baseline) if np.isfinite(baseline)
                                          and baseline > 0 else None)
    return result


def season_tag(date, label, row, pool_breadth, industry_breadth, lifts):
    year, month = int(date[:4]), int(date[5:7])
    ratio = lifts.get((year, month, label))
    if label is None:
        return None, ratio
    if label in DEFENSIVE_L2:
        return "COLD", ratio
    group = industry_breadth[label][row]
    if not np.isfinite(group):
        return None, ratio
    if group < pool_breadth[row]:
        return "COLD", ratio
    if year == 2019:
        return "HOT", None
    if ratio is None:
        return None, None
    return ("HOT" if ratio >= 1.15 else "COLD"), ratio


def buy_pattern(tape, f, day, col, regime):
    if tape.state[day, col] != TRADE or regime not in ("LOW", "MID"):
        return None
    c = tape.close[day, col]
    white, yellow, med, amount, prior = (field[day, col] for field in
        (f.white, f.yellow, f.medvol, f.amount20, f.prior_close))
    if not (amount >= 50_000 and white > yellow and prior > 0 and c / prior < 1 + PRICE_LIMIT):
        return None
    proximity = c / white - 1
    vol = tape.volume[day, col]
    if regime == "LOW" and abs(proximity) <= .04 and (vol <= .85 * med or f.j[day, col] <= 25):
        return "LOW_REBOUND_B1B2"
    if regime == "MID" and c > white and 0 <= proximity <= .05 and vol <= 1.20 * med:
        return "MID_RELAY_B3"
    return None


def buy_fill(tape, decision_day, col):
    day = decision_day + 1
    if day == len(tape.dates):
        return "ENTRY_RIGHT_CENSORED"
    if tape.state[day, col] == HALT:
        return "UNFILLABLE_HALT"
    if tape.state[day, col] != TRADE:
        return "ENTRY_SOURCE_UNKNOWN"
    if tape.opening[day, col] / tape.close[decision_day, col] >= 1 + PRICE_LIMIT:
        return "UNFILLABLE_HIGH_LIMIT"
    return "FILLED"


@dataclass(frozen=True)
class Rule:
    cap: int
    k: float | None = None
    break_line: str | None = None
    drawdown: bool = False


def arm_rules(regime, season, amp):
    low = regime == "LOW"
    hot = season == "HOT"
    e0, e1 = Rule(10), Rule(10, 2.5, "Y")
    e2 = Rule(7, 2.2, "W") if low else Rule(15, 2.5, "Y")
    e3 = None if season is None else Rule(15, 3, "Y") if hot else Rule(7, 2.2, "W")
    e4 = {"LOW": Rule(7, 2, "W"), "MID": Rule(10, 2.5, "Y"),
          "HIGH": Rule(10, 3, drawdown=True)}.get(amp)
    e5 = None
    if amp is not None and season is not None:
        k = 2 if low or amp == "LOW" else 2.5 if amp == "MID" else 3
        e5 = Rule(7 if low else 20 if hot else 15, k, "W" if low or not hot else "Y", amp == "HIGH")
    return e0, e1, e2, e3, e4, e5


@dataclass(frozen=True)
class Exit:
    status: str
    day: int | None = None
    phase: str | None = None
    price: float | None = None
    signal_day: int | None = None
    reason: str | None = None
    delays: int = 0


def simulate_exit(tape, f, decision_day, col, rule):
    if rule is None:
        return Exit("FEATURE_UNKNOWN")
    entry, cap = decision_day + 1, decision_day + rule.cap
    peak = tape.opening[entry, col]
    signal = reason = None
    delays = 0
    for day in range(entry, len(tape.dates)):
        if tape.state[day, col] == HALT:
            if signal is not None or day >= cap:
                delays += 1
            continue
        if tape.state[day, col] != TRADE:
            return Exit("EXIT_SOURCE_UNKNOWN", signal_day=signal, reason=reason, delays=delays)
        if signal is not None:
            previous = f.prior_traded_close[day, col]
            open_price = tape.opening[day, col]
            if open_price / previous > 1 - PRICE_LIMIT:
                return Exit("EXIT_FILLED", day, "OPEN", open_price, signal, reason, delays)
            delays += 1
            continue
        close = tape.close[day, col]
        if day > cap:
            return Exit("EXIT_FILLED", day, "CLOSE", close, reason="TIME_CAP", delays=delays)
        peak = max(peak, tape.high[day, col])
        if rule.k is not None:
            if f.s1_price[day, col] and tape.volume[day, col] >= rule.k * f.medvol[day, col]:
                reason = "S1"
            elif rule.break_line == "W" and close < f.white[day, col]:
                reason = "BREAK_WHITE"
            elif rule.break_line == "Y" and close < f.yellow[day, col]:
                reason = "BREAK_YELLOW"
            elif rule.drawdown and close <= .92 * peak:
                reason = "DRAWDOWN_8PCT"
        if reason:
            signal = day
        elif day == cap:
            return Exit("EXIT_FILLED", day, "CLOSE", close, reason="TIME_CAP", delays=delays)
    return Exit("EXIT_RIGHT_CENSORED", signal_day=signal, reason=reason, delays=delays)


@dataclass(frozen=True)
class Event:
    col: int
    day: int
    pattern: str
    regime: str
    season: str | None
    amp: str | None
    lift: float | None
    entry_status: str
    exits: tuple[Exit, ...]


def event_tape(tape, f, pool_breadth, industry_breadth):
    lifts = seasonal_lift(tape, (2019, 2020, 2021, 2022, 2023))
    regimes = [stage(value) for value in pool_breadth]
    events = []
    for col, label in enumerate(tape.l2):
        previous_entry = -100
        for day, regime in enumerate(regimes):
            date = tape.dates[day]
            if date < "2019-01-01" or day - previous_entry < 10:
                continue
            pattern = buy_pattern(tape, f, day, col, regime)
            if pattern is None:
                continue
            season, lift = season_tag(date, label, day, pool_breadth, industry_breadth, lifts)
            amp = amp_bucket(f.amp60[day, col])
            fill = buy_fill(tape, day, col)
            exits = ()
            if fill == "FILLED":
                previous_entry = day + 1
                exits = tuple(simulate_exit(tape, f, day, col, rule)
                              for rule in arm_rules(regime, season, amp))
            events.append(Event(col, day, pattern, regime, season, amp, lift, fill, exits))
    return sorted(events, key=lambda entry: (entry.day, entry.col))


def benchmark(tape, f):
    qualified = (tape.state == TRADE) & (f.prior_traded_close > 0)
    gross_close = np.divide(tape.close, f.prior_traded_close, where=qualified,
                            out=np.full(tape.close.shape, np.nan))
    gross_open = np.divide(tape.opening, f.prior_traded_close, where=qualified,
                           out=np.full(tape.close.shape, np.nan))
    n = qualified.sum(axis=1)
    # On known halts the stock is unavailable for the day's rebalanced equal weight.
    daily_close = np.divide(np.nansum(gross_close, axis=1), n, where=n > 0,
                            out=np.ones(len(n)))
    daily_open = np.divide(np.nansum(gross_open, axis=1), n, where=n > 0,
                           out=np.full(len(n), np.nan))
    close_index = np.cumprod(daily_close)
    open_index = np.concatenate(([1.0], close_index[:-1])) * daily_open
    return open_index, close_index


def net_return(gross_return, bps):
    side = bps / 20_000
    return (1 + gross_return) * (1 - side) / (1 + side) - 1
