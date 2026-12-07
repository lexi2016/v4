"""Unified T-close / T+1-open quote proxy and NTB cash/position accounting.

The raw price limit adapter derives from ACT-133 execution.py/ohlcv_proxy.py.
Monetary compounding uses the ACT-132 fixed gross-minus-round-trip basis
(commit 505b61a616f0973b26ab3f3947ed356231436731) and float64 notionals.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from features import valid_quotes

COSTS = (0, 40, 60)
OPEN, BLOCK, AMBIGUOUS, MISSING = range(4)
PRICE_STATES = {OPEN: "OPEN_QUOTE_PROXY", BLOCK: "KNOWN_UNFILLABLE_PROXY",
                AMBIGUOUS: "UNKNOWN_TICKET_PROXY", MISSING: "DATA_MISSING"}
EMPTY = np.empty(0, dtype=np.int32)
FIRST_FIVE_LIMITED = date(2020, 8, 24)


def bands(codes, chinext_reform):
    result = np.zeros(len(codes), dtype=np.int16)
    for i, code in enumerate(codes):
        prefix, market = code.split(".")
        if market == "BJ":
            result[i] = 30
        elif market == "SZ" and prefix.startswith(("300", "301")):
            result[i] = 20 if chinext_reform else 10
        elif market == "SH" and prefix.startswith(("688", "689")):
            result[i] = 20
        elif ((market == "SH" and prefix.startswith(("600", "601", "603", "605"))) or
              (market == "SZ" and prefix.startswith(("000", "001", "002", "003")))):
            result[i] = 10
    return result


def classify(q, previous, band, observed):
    """Unknown missing bars stay unknown. A present zero-volume quote is a suspension proxy."""
    raw = q[:, 6:10]
    o, h, low, close = raw.T
    raw_valid = (np.isfinite(raw).all(axis=1) & (low > 0)
                 & (low <= np.minimum(o, close)) & (h >= np.maximum(o, close)))
    valid = valid_quotes(q) & raw_valid
    flat = valid & (o == h) & (o == low) & (o == close)
    entry = np.full(len(q), MISSING, dtype=np.int8)
    exit_ = entry.copy()
    observed_halt = raw_valid & (q[:, 4] == 0.0)
    entry[observed_halt] = exit_[observed_halt] = BLOCK
    entry[valid] = exit_[valid] = OPEN

    prior = previous[:, 9]
    factor, prior_factor = q[:, 10], previous[:, 10]
    comparable = (np.isfinite(prior) & (prior > 0) & np.isfinite(factor) & (factor > 0)
                  & np.isfinite(prior_factor) & (prior_factor > 0)
                  & np.isclose(factor, prior_factor, rtol=1e-10, atol=0))
    ref_cents = np.rint(np.where(comparable, prior, 0) * 100).astype(np.int64)
    open_cents = np.rint(np.where(valid, o, 0) * 100).astype(np.int64)
    raw_cents = ((np.abs(prior * 100 - ref_cents) < 1e-5)
                 & (np.abs(o * 100 - open_cents) < 1e-5))
    upper = (ref_cents * (100 + band) + 50) // 100
    lower = (ref_cents * (100 - band) + 50) // 100
    admissible = valid & comparable & raw_cents & (band > 0) & (observed > 5)
    upper_open = admissible & (open_cents >= upper) & (open_cents > ref_cents)
    lower_open = admissible & (open_cents <= lower) & (open_cents < ref_cents)
    ret = np.divide(o, prior, out=np.full(len(q), np.nan), where=comparable) - 1
    screen = 0.048 - 1e-12
    entry[flat & (~comparable | (ret >= screen))] = AMBIGUOUS
    exit_[flat & (~comparable | (ret <= -screen))] = AMBIGUOUS
    entry[upper_open] = AMBIGUOUS
    exit_[lower_open] = AMBIGUOUS
    entry[flat & upper_open & (open_cents == upper)] = BLOCK
    exit_[flat & lower_open & (open_cents == lower)] = BLOCK
    return entry, exit_


class Execution:
    def __init__(self, market):
        empty = np.full((len(market.codes), market.cube.shape[2]), np.nan)
        shape = (len(market.sessions), len(market.codes))
        self.entry = np.empty(shape, dtype=np.int8)
        self.exit = np.empty(shape, dtype=np.int8)
        before = bands(market.codes, False)
        after = bands(market.codes, True)
        observed = np.isfinite(market.cube[:, :market.first_session, 3]).sum(axis=1, dtype=np.int32)
        for day, session in enumerate(market.sessions):
            idx = market.row(day)
            quotes = market.cube[:, idx]
            previous = market.cube[:, idx - 1] if idx else empty
            observed += valid_quotes(quotes)
            nominal = after if session.date() >= FIRST_FIVE_LIMITED else before
            self.entry[day], self.exit[day] = classify(quotes, previous, nominal, observed)


@dataclass(frozen=True)
class Line:
    owner: str
    seats: int
    weight: float
    horizon: int
    renew: bool
    ranks: np.ndarray
    buy_limit: int = 5


@dataclass
class Position:
    symbol: int
    owner: str
    origin: str
    opened: int
    signal_regime: int
    due: int
    entry: float
    last_mark: float
    basis: float
    uncertainty: bool = False
    sticky_exit: bool = False
    slot: int = -1

    def mark(self, price, half):
        return self.basis * (price / self.entry - half)

    def proceeds(self, price, cost):
        return self.basis * (price / self.entry - cost)


@dataclass
class Result:
    name: str
    cost_bps: int
    curve: pd.DataFrame
    trades: pd.DataFrame
    states: dict
    complete: bool


def merged_top15(lines):
    best = {}
    for line in lines.values():
        for i, symbol in enumerate(line.ranks[:15], 1):
            best[symbol] = min(best.get(symbol, 16), i)
    ordered = sorted(best, key=lambda symbol: (best[symbol], symbol))
    return frozenset(ordered[:15])


def settle(market, execution, day_plan, regime, name, cost_bps, *, start=0, stop=None,
           effective_regime):
    """Self-financing T+1 open rebalancing, quoted close marks, and observable/complete paths."""
    stop = len(market.sessions) if stop is None else stop
    if not 0 <= start < stop <= len(market.sessions):
        raise RuntimeError("Invalid settlement window")
    cost = float(cost_bps) / 10_000
    half = cost / 2
    cash = prev_nav = 1.0
    positions = {}
    counts = Counter()
    daily = []
    slot_daily = []
    trades = []
    ambiguous_ledger = False
    # Each DayPlan at T is consumed once at T+1. Stop bounds signal/settlement separately.
    prior_plan = ()
    for day in range(start, stop):
        prior_signal = day - 1
        offers = {line.owner: line for line in prior_plan if line.seats and line.weight > 0}
        merged = merged_top15(offers)
        row = market.row(day)
        open_ = market.cube[:, row, 0]
        active_due = Counter(pos.owner for pos in positions.values() if day < pos.due)
        exit_attempts = 0
        renewals = transfers = 0
        sell_value = buy_value = fee = 0.0
        available_sale = {}
        for symbol, pos in list(positions.items()):
            if day < pos.due:
                continue
            line = offers.get(pos.owner)
            # Renew at signal close only. Once a sale has been delayed, its order stays live.
            renewed = (not pos.sticky_exit and line is not None
                       and active_due[pos.owner] < line.seats
                       and (symbol in line.ranks[:15] or symbol in merged)
                       and pos.basis * pos.last_mark / pos.entry <= .15 * prev_nav + 1e-14
                       and (not np.isfinite(open_[symbol])
                            or pos.basis * open_[symbol] / pos.entry <= .15 * prev_nav + 1e-14)
                       and execution.exit[prior_signal, symbol] == OPEN)
            if renewed:
                pos.due = day + line.horizon
                active_due[pos.owner] += 1
                renewals += 1
                continue
            pos.sticky_exit = True
            exit_attempts += 1
            status = int(execution.exit[day, symbol])
            if status == OPEN:
                available_sale[symbol] = pos
            else:
                counts["exit_" + PRICE_STATES[status]] += 1
                if status != BLOCK:
                    pos.uncertainty = ambiguous_ledger = True

        # Slot ownership remains with not-yet-due/blocked slots. Due executable
        # positions are provisionally released so another line can request a cross.
        retained = {s: pos for s, pos in positions.items() if s not in available_sale}
        held_by = Counter(pos.owner for pos in retained.values())
        reserved = set(retained)
        proposals = []
        for line in offers.values():
            free = min(line.seats - held_by[line.owner], line.buy_limit,
                       10 - len(reserved))
            if free <= 0:
                continue
            for symbol in line.ranks:
                if symbol in reserved:
                    continue
                # Track exits that are already booked can cross into a different book.
                exiting = available_sale.get(symbol)
                if exiting is not None and exiting.owner == line.owner:
                    continue
                proposals.append((int(symbol), line))
                reserved.add(symbol)
                free -= 1
                if not free:
                    break

        for symbol, line in proposals:
            pos = available_sale.pop(symbol, None)
            if pos is not None:
                maximum = min(.15, line.weight / line.seats) * prev_nav
                if pos.basis * open_[symbol] / pos.entry <= maximum + 1e-14:
                    pos.owner = line.owner
                    pos.due = day + line.horizon
                    pos.sticky_exit = False
                    transfers += 1
                else:
                    # If drift took the exposure above the cap, its scheduled
                    # open sale proceeds. A cross cannot create an oversized slot.
                    available_sale[symbol] = pos
        for symbol, pos in available_sale.items():
            price = float(market.cube[symbol, row, 0])
            cash += pos.proceeds(price, cost)
            sell_value += pos.basis * price / pos.entry
            fee += pos.basis * half
            trades.append({"closed": day, "opened": pos.opened, "origin": pos.origin,
                           "owner": pos.owner, "regime": pos.signal_regime,
                           "symbol": symbol, "gross": price / pos.entry - 1,
                           "net": price / pos.entry - 1 - cost,
                           "complete": not pos.uncertainty})
            del positions[symbol]

        entry_attempts = 0
        used_slots = {pos.slot for pos in positions.values()}
        for symbol, line in proposals:
            if symbol in positions:
                continue  # Successful zero-fee cross.
            entry_attempts += 1
            status = int(execution.entry[day, symbol])
            counts["entry_" + PRICE_STATES[status]] += 1
            if status != OPEN:
                ambiguous_ledger |= status != BLOCK
                continue
            # Each slot's allocation uses prior close NAV and the route cap.
            basis = min(cash, prev_nav * min(line.weight / line.seats, .15))
            if basis <= 0:
                counts["eligible_slot_no_cash"] += 1
                continue
            price = float(market.cube[symbol, row, 0])
            slot = next(i for i in range(10) if i not in used_slots)
            used_slots.add(slot)
            positions[symbol] = Position(symbol, line.owner, line.owner, day,
                                         int(regime[prior_signal]), day + line.horizon,
                                         price, price, basis, slot=slot)
            cash -= basis
            buy_value += basis
            fee += basis * half

        missing_marks = 0
        values = []
        close = market.cube[:, row, 3]
        for symbol, pos in positions.items():
            if np.isfinite(close[symbol]) and close[symbol] > 0:
                pos.last_mark = float(close[symbol])
            else:
                missing_marks += 1
            values.append(pos.mark(pos.last_mark, half))
        nav = cash + sum(values)
        if not np.isfinite(nav) or nav <= 0:
            raise RuntimeError("Non-positive/nonfinite quote-proxy NAV")
        counts["missing_close_marks"] += missing_marks
        counts["renewals"] += renewals
        counts["internal_crosses"] += transfers
        denom = (buy_value + sell_value) / prev_nav
        offset_legs = 2 * (renewals + transfers)
        opportunities = entry_attempts + exit_attempts - transfers + offset_legs
        if not 0 <= len(positions) <= 10 or len({p.slot for p in positions.values()}) != len(positions):
            raise RuntimeError("Invalid physical slot allocation")
        # Signal allocation acts next session; existing inventory exits naturally.
        action_regime = int(effective_regime[prior_signal]) if day > start else 0
        if action_regime == 5:
            if buy_value or renewals or transfers:
                raise RuntimeError("R5 generated a new or renewed position")
            counts["r5_residual_position_days"] += bool(positions)
        counts["max_simultaneous_lots"] = max(counts["max_simultaneous_lots"], len(positions))
        slots = [None] * 10
        drift = 0
        for symbol, pos in positions.items():
            exposure = pos.basis * pos.last_mark / pos.entry / nav
            slots[pos.slot] = f"{market.codes[symbol]}|{pos.owner}|{exposure:.8f}"
            drift += int(exposure > .15 + 1e-12)
        counts["close_mark_over_15pct_drift_lot_days"] += drift
        slot_daily.append((action_regime, drift, *slots))
        daily.append((market.sessions[day], int(regime[day]), nav, nav / prev_nav - 1,
                      denom, fee / prev_nav, cash / nav, len(positions), renewals,
                      transfers, offset_legs / opportunities if opportunities else 0,
                      missing_marks, not ambiguous_ledger and missing_marks == 0))
        prev_nav = nav
        prior_plan = bounded_plan(day_plan, day, market.signal_stop, stop, counts)
    result = package_result(name, cost_bps, daily, trades, counts, start, stop,
                            len(positions), ambiguous_ledger)
    slots = pd.DataFrame(slot_daily, columns=["execution_confirmed_regime", "close_mark_over_15pct",
                                              *[f"slot_{i:02d}" for i in range(1, 11)]],
                         index=result.curve.index)
    result.curve = result.curve.join(slots)
    return result


def bounded_plan(day_plan, day, signal_stop, stop, counts):
    if day >= signal_stop:
        counts["purge_excluded_sessions"] += 1
        return ()
    proposed = tuple(day_plan(day))
    eligible = tuple(line for line in proposed if day + 1 + line.horizon < stop)
    censored = len(proposed) - len(eligible)
    counts["right_censored_signal_lines"] += censored
    counts["right_censored_signal_dates"] += bool(censored)
    return eligible


def package_result(name, cost_bps, daily, trades, counts, start, stop, terminal, ambiguous_ledger):
    curve = pd.DataFrame(daily, columns=[
        "trade_date", "regime", "observed_nav", "observed_daily_return", "turnover", "fees", "cash_share",
        "positions", "renewals", "internal_crosses", "offset_ratio", "missing_marks", "path_known",
    ])
    curve.index = pd.RangeIndex(start, stop, name="exchange_day")
    trade_columns = ["closed", "opened", "origin", "owner", "regime", "symbol", "gross", "net", "complete"]
    ledger = pd.DataFrame(trades, columns=trade_columns)
    counts["unresolved_terminal_positions"] = terminal
    counts["complete_closed_trades"] = int(ledger.complete.sum())
    counts["observed_closed_trades"] = len(ledger)
    complete = not ambiguous_ledger and not terminal and not counts["missing_close_marks"]
    return Result(name, cost_bps, curve, ledger, dict(counts), complete)


def settle_standalone(market, execution, day_plan, regime, name, cost_bps, *,
                      start=0, stop=None, number_of_sleeves):
    """Rotate H independently funded sleeves with up to five symbols per sleeve.

    A sleeve is the fixed (day - evaluation_start) mod H ID. Skipped/unusable
    slots stay in cash, and blocked inventory remains in its sleeve. Renewal
    keeps its original basis. No new lot can consume another sleeve's cash.
    """
    stop = len(market.sessions) if stop is None else stop
    if not 0 <= start < stop <= len(market.sessions) or number_of_sleeves not in (5, 10):
        raise RuntimeError("Invalid single-line settlement window or funding horizon")
    cost = float(cost_bps) / 10_000
    half = cost / 2
    cash = np.full(number_of_sleeves, 1.0 / number_of_sleeves)
    positions = [dict() for _ in cash]
    prev_nav = 1.0
    counts = Counter()
    daily = []
    trades = []
    ambiguous_ledger = False
    prior_plan = ()
    for day in range(start, stop):
        current_sleeve = (day - start) % number_of_sleeves
        route = prior_plan[0] if prior_plan else None
        today = market.row(day)
        open_, close = market.cube[:, today, 0], market.cube[:, today, 3]
        buy = sell = fees = 0.0
        renew = missing_marks = 0

        for sleeve, book in enumerate(positions):
            for symbol, pos in list(book.items()):
                if day < pos.due:
                    continue
                # A previously delayed exit is not retroactively renewed.
                if (route and sleeve == current_sleeve and route.renew and not pos.sticky_exit
                        and symbol in route.ranks[:15] and execution.exit[day-1, symbol] == OPEN):
                    pos.due = day + route.horizon
                    renew += 1
                    continue
                pos.sticky_exit = True
                status = int(execution.exit[day, symbol])
                if status == OPEN:
                    price = float(open_[symbol])
                    cash[sleeve] += pos.proceeds(price, cost)
                    sell += pos.basis * price / pos.entry
                    fees += pos.basis * half
                    trades.append({"closed": day, "opened": pos.opened, "origin": pos.origin,
                                   "owner": pos.owner, "regime": pos.signal_regime, "symbol": symbol,
                                   "gross": price / pos.entry - 1, "net": price / pos.entry - 1 - cost,
                                   "complete": not pos.uncertainty})
                    del book[symbol]
                else:
                    counts["exit_" + PRICE_STATES[status]] += 1
                    if status != BLOCK:
                        pos.uncertainty = ambiguous_ledger = True

        orders = 0
        if route is not None:
            book = positions[current_sleeve]
            free = min(route.seats - len(book), route.buy_limit)
            if free > 0:
                # Existing non-NTB benchmarks permit the same stock in distinct
                # independently funded cohorts. NTB enforces one lot per stock.
                invested = set().union(*(set(b) for b in positions)) if route.renew else set(book)
                targets = [symbol for symbol in route.ranks if symbol not in invested][:free]
                budget = min(cash[current_sleeve] / free,
                             prev_nav * (route.weight / number_of_sleeves / route.seats))
                for symbol in targets:
                    orders += 1
                    status = int(execution.entry[day, symbol])
                    counts["entry_" + PRICE_STATES[status]] += 1
                    if status != OPEN:
                        ambiguous_ledger |= status != BLOCK
                        continue
                    if budget <= 0:
                        counts["eligible_slot_no_cash"] += 1
                        continue
                    price = float(open_[symbol])
                    book[symbol] = Position(symbol, route.owner, route.owner, day,
                                            int(regime[day-1]), day + route.horizon,
                                            price, price, budget)
                    cash[current_sleeve] -= budget
                    buy += budget
                    fees += budget * half
        if np.any(cash < -1e-12):
            raise RuntimeError("Single-line sleeve cash became negative")
        values = []
        for book in positions:
            for symbol, pos in book.items():
                if np.isfinite(close[symbol]) and close[symbol] > 0:
                    pos.last_mark = float(close[symbol])
                else:
                    missing_marks += 1
                values.append(pos.mark(pos.last_mark, half))
        nav = float(cash.sum()) + sum(values)
        if not np.isfinite(nav) or nav <= 0:
            raise RuntimeError("Non-positive/nonfinite quote-proxy sleeve NAV")
        counts["missing_close_marks"] += missing_marks
        counts["renewals"] += renew
        sell_orders = sum(t["closed"] == day for t in trades[-5 * number_of_sleeves:])
        opportunities = orders + sell_orders + renew
        daily.append((market.sessions[day], int(regime[day]), nav, nav / prev_nav - 1,
                      (buy + sell) / prev_nav, fees / prev_nav, float(cash.sum()) / nav,
                      len(values), renew, 0, renew / opportunities if opportunities else 0,
                      missing_marks, not ambiguous_ledger and missing_marks == 0))
        prev_nav = nav
        counts["max_simultaneous_lots"] = max(counts["max_simultaneous_lots"], len(values))
        prior_plan = bounded_plan(day_plan, day, market.signal_stop, stop, counts)
        if len(prior_plan) > 1 or any(line.seats != 5 for line in prior_plan):
            raise RuntimeError("Standalone sleeve requires one line with exactly five candidate seats")
    terminal = sum(map(len, positions))
    counts["funded_sleeves"] = number_of_sleeves
    return package_result(name, cost_bps, daily, trades, counts, start, stop, terminal, ambiguous_ledger)
