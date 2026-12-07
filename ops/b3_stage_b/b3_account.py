"""Deterministic, independent long-only account for the frozen Stage B research."""

from collections import Counter
from dataclasses import dataclass
from math import fsum, isfinite
from typing import Protocol

OPEN_KNOWN = "OPEN_KNOWN"
STAGE_A_PROXY = "STAGE_A_DAY_BAR_PROXY"
REGIMES = frozenset(("R1", "R2", "R3", "R4", "R5"))
STRATEGIES = {
    "R4_H20": (frozenset(("R4",)), 20),
    "R3_R4_H20": (frozenset(("R3", "R4")), 20),
    "R3_R4_H10": (frozenset(("R3", "R4")), 10),
    "ALL_STATES_H20": (REGIMES, 20),
}


@dataclass(frozen=True, slots=True)
class Opening:
    raw: float
    prior_raw_close: float
    adjusted: float


@dataclass(frozen=True, slots=True)
class StageAFlags:
    tradable: bool
    upper: bool
    lower: bool


class Quotes(Protocol):
    def at_open(self, day: int, code: str) -> Opening: ...
    def at_close(self, day: int, code: str) -> float: ...
    def stage_a_flags(self, day: int, code: str) -> StageAFlags: ...


@dataclass(frozen=True, slots=True)
class Candidate:
    code: str
    q_pool_amt20: float


@dataclass(frozen=True, slots=True)
class Order:
    signal: int
    candidate: Candidate


@dataclass(slots=True)
class Position:
    shares: float
    entry: int
    mark: float


@dataclass(frozen=True, slots=True)
class Event:
    day: int
    code: str
    status: str
    signal: int | None = None
    due: int | None = None
    reason: str = ""
    notional: float = 0.0
    fee: float = 0.0
    reference_lag: int | None = None


@dataclass(slots=True)
class Account:
    daily: list[dict]
    events: list[Event]
    counts: Counter


def positive(value):
    return isfinite(value) and value > 0


def board_band(code, date):
    """Nominal A-share band percent. Pre-reform ChiNext uses 10 percent."""
    prefix, _, market = code.rpartition(".")
    if market == "BJ":
        return 30
    if market == "SZ" and prefix.startswith(("300", "301")):
        return 20 if date >= "2020-08-24" else 10
    if market == "SH" and prefix.startswith(("688", "689")):
        return 20
    if (market == "SH" and prefix.startswith(("600", "601", "603", "605"))) or (
        market == "SZ" and prefix.startswith(("000", "001", "002", "003"))
    ):
        return 10
    return None


def _raw_cents(value):
    if not positive(value) or value >= 2**53 / 100:
        return None
    scaled = value * 100
    cents = round(scaled)
    if abs(scaled - cents) >= 1e-5 or cents <= 0:
        return None
    return cents


def known_open_gate(raw_open, reference_raw_close, band, *, side):
    """Opening-only nominal price-limit test using integer-cent half-up rounding."""
    if side not in {"BUY", "SELL"}:
        raise ValueError("UNKNOWN_OPEN_SIDE")
    current = _raw_cents(raw_open)
    previous = _raw_cents(reference_raw_close)
    if current is None:
        return "OPEN_MISSING_NONPOSITIVE_OR_NOT_CENT_EXACT"
    if previous is None:
        return "UNKNOWN_PREV_CLOSE"
    if band not in {10, 20, 30}:
        return "UNKNOWN_BOARD_BAND"
    lower = max(1, (previous * (100 - band) + 50) // 100)
    upper = (previous * (100 + band) + 50) // 100
    if side == "BUY" and current >= upper:
        return "OPEN_AT_OR_ABOVE_LIMIT_UP"
    if side == "SELL" and current <= lower:
        return "OPEN_AT_OR_BELOW_LIMIT_DOWN"
    return "PASS"


def _gate(quotes, quote, day, date, code, execution, side):
    lag = None
    if execution == OPEN_KNOWN:
        lag = 1 if _raw_cents(quote.prior_raw_close) is not None else None
        reason = known_open_gate(quote.raw, quote.prior_raw_close, board_band(code, date), side=side)
    else:
        flags = quotes.stage_a_flags(day, code)
        if not (positive(quote.adjusted) and positive(quote.raw)):
            reason = "OPEN_MISSING_NONPOSITIVE_OR_UNPRICED"
        elif not flags.tradable:
            reason = "STAGE_A_UNKNOWN_OR_SUSPENDED"
        elif flags.lower:
            reason = "STAGE_A_ONE_PRICE_DOWN"
        elif side == "BUY" and flags.upper:
            reason = "STAGE_A_ONE_PRICE_UP"
        else:
            reason = "PASS"
    if reason == "PASS" and not (positive(quote.adjusted) and positive(quote.raw)):
        reason = "OPEN_MISSING_NONPOSITIVE_OR_UNPRICED"
    return reason, lag


def simulate(days, regimes, quotes, signals, *, start, stop, states, horizon, slots, cost_bp, execution):
    """Run one fresh capital path. Date indexes include warmup, but no legacy lots."""
    if not 0 <= start < stop <= len(days) == len(regimes):
        raise ValueError("INVALID_ACCOUNT_WINDOW")
    if any(a >= b for a, b in zip(days[start:stop], days[start + 1:stop])):
        raise ValueError("NONINCREASING_ACCOUNT_CALENDAR")
    if not states or not set(states) <= REGIMES or any(r not in REGIMES for r in regimes[start:stop]):
        raise ValueError("UNKNOWN_MARKET_REGIME")
    if horizon < 1 or slots < 1 or cost_bp not in (40, 60, 80) or execution not in (OPEN_KNOWN, STAGE_A_PROXY):
        raise ValueError("INVALID_ACCOUNT_VARIANT")
    rate = cost_bp / 20_000
    cash = last_nav = 1.0
    positions = {}
    pending = []
    rows, events, counts = [], [], Counter()

    def record(day, code, status, **details):
        events.append(Event(day, code, status, **details))
        counts[status] += 1

    for day in range(start, stop):
        date = days[day]
        start_cash = cash
        carried = {code: (p.shares, p.mark) for code, p in positions.items()}
        exits, buys, opening_quotes = {}, {}, {}
        deferred = []
        sell_fees, buy_fees = [], []
        sell_amounts, buy_amounts = [], []
        for code, position in sorted(positions.items()):
            quote = opening_quotes[code] = quotes.at_open(day, code)
            due = position.entry + horizon
            if day < due:
                continue
            reason, reference_lag = _gate(quotes, quote, day, date, code, execution, "SELL")
            if reason != "PASS":
                if reason == "UNKNOWN_PREV_CLOSE":
                    counts["SELL_UNKNOWN_PREV_CLOSE_SESSIONS"] += 1
                record(day, code, "EXIT_DEFERRED", due=due, reason=reason, reference_lag=reference_lag)
                continue
            notional = position.shares * quote.adjusted
            fee = notional * rate
            cash += notional - fee
            sell_amounts.append(notional)
            sell_fees.append(fee)
            exits[code] = quote.adjusted
            record(day, code, "EXIT_FILLED_AFTER_DELAY" if day > due else "EXIT_FILLED", due=due,
                   notional=notional, fee=fee, reference_lag=reference_lag)
            del positions[code]
        opening_marks = {
            code: quote.adjusted if positive(quote.raw) and positive(quote.adjusted) else positions[code].mark
            for code, quote in opening_quotes.items() if code in positions
        }
        opening_nav = fsum([cash] + [positions[k].shares * value for k, value in opening_marks.items()])
        budget = opening_nav / slots
        if not positive(budget):
            raise ArithmeticError("ACCOUNT_OPEN_NAV_INVALID")

        for order in pending:
            code = order.candidate.code
            due = order.signal + 1
            if code in positions:
                record(day, code, "SKIP_ALREADY_HELD", signal=order.signal, due=due)
                continue
            if code not in opening_quotes:
                opening_quotes[code] = quotes.at_open(day, code)
            quote = opening_quotes[code]
            reason, reference_lag = _gate(quotes, quote, day, date, code, execution, "BUY")
            if execution == STAGE_A_PROXY and (reason == "STAGE_A_ONE_PRICE_DOWN" or (
                day > due and reason in {"STAGE_A_UNKNOWN_OR_SUSPENDED", "OPEN_MISSING_NONPOSITIVE_OR_UNPRICED"}
            )):
                deferred.append(order)
                record(day, code, "ENTRY_DEFERRED_STAGE_A_PROXY", signal=order.signal, due=due, reason=reason)
                continue
            if reason != "PASS":
                status = ("SKIP_OPEN_AT_LIMIT_UP" if execution == OPEN_KNOWN else "SKIP_STAGE_A_OPEN")
                record(day, code, status, signal=order.signal, due=due, reason=reason, reference_lag=reference_lag)
                continue
            if len(positions) >= slots:
                record(day, code, "REJECT_NO_SLOT", signal=order.signal, due=due)
                continue
            counts["CASH_REQUESTS"] += 1
            if budget - cash > 1e-14:
                record(day, code, "REJECT_INSUFFICIENT_CASH", signal=order.signal, due=due)
                continue
            notional = budget / (1 + rate)
            fee = notional * rate
            shares = notional / quote.adjusted
            if not positive(shares):
                raise ArithmeticError("ACCOUNT_QUANTITY_INVALID")
            cash = max(0.0, cash - (notional + fee))
            buys[code] = (shares, quote.adjusted)
            positions[code] = Position(shares, day, quote.adjusted)
            buy_amounts.append(notional)
            buy_fees.append(fee)
            record(day, code, "ENTRY_FILLED_AFTER_DELAY" if day > due else "ENTRY_FILLED", signal=order.signal,
                   due=due, notional=notional, fee=fee, reference_lag=reference_lag)

        missing_marks = 0
        for code, position in positions.items():
            close = quotes.at_close(day, code)
            if positive(close):
                position.mark = close
            else:
                # Carried positions keep their last good close. Fresh positions
                # already use their fill mark until their first observed close.
                missing_marks += 1
        nav_holdings = fsum(p.shares * p.mark for p in positions.values())
        nav = cash + nav_holdings
        fees = fsum(buy_fees + sell_fees)
        buy_notional, sell_notional = fsum(buy_amounts), fsum(sell_amounts)
        cash_check = fsum([start_cash, sell_notional, -buy_notional, -fees])
        change = [qty * ((exits[code] if code in exits else positions[code].mark) - mark)
                  for code, (qty, mark) in carried.items()]
        change += [qty * (positions[code].mark - opening) for code, (qty, opening) in buys.items()]
        independently_implied_nav = fsum([last_nav, -fees] + change)
        accounting_error = max(abs(cash_check - cash), abs(independently_implied_nav - nav))
        if accounting_error >= 1e-12 or cash < -1e-14 or not positive(nav):
            raise ArithmeticError(f"ACCOUNT_RECONCILIATION_FAILED {date} {accounting_error:.17g}")
        counts["MISSING_CLOSE_MARKS"] += missing_marks
        rows.append(dict(trade_date=date, regime=regimes[day], nav=nav, cash=cash, holdings_value=nav_holdings,
                         net_return=nav / last_nav - 1, turnover=(buy_notional + sell_notional) / last_nav,
                         buy_notional=buy_notional, sell_notional=sell_notional, fee=fees,
                         open_sizing_nav=opening_nav, missing_close_marks=missing_marks,
                         accounting_error=accounting_error, held_codes=tuple(sorted(positions))))
        last_nav = nav

        pending = deferred
        if regimes[day] not in states:
            continue
        candidates = signals.get(day, ())
        if len({candidate.code for candidate in candidates}) != len(candidates):
            raise ValueError("DUPLICATE_SAME_DATE_CANDIDATE")
        if any(not isfinite(c.q_pool_amt20) or not 0 <= c.q_pool_amt20 <= 1 for c in candidates):
            raise ValueError("INVALID_SIGNAL_DAY_Q_POOL")
        for candidate in sorted(candidates, key=lambda c: (-c.q_pool_amt20, c.code)):
            counts["SIGNALS"] += 1
            if day + 1 == stop:
                record(day, candidate.code, "RIGHT_CENSORED_ENTRY_WINDOW", signal=day, due=day + 1)
            elif candidate.code in positions:
                record(day, candidate.code, "SKIP_ALREADY_HELD", signal=day, due=day + 1)
            else:
                pending.append(Order(day, candidate))

    for order in pending:
        record(stop - 1, order.candidate.code, "RIGHT_CENSORED_STAGE_A_DELAY", signal=order.signal, due=order.signal + 1)
    for code, pos in sorted(positions.items()):
        record(stop - 1, code, "RIGHT_CENSORED_POSITION", due=pos.entry + horizon)
    dispositions = ("ENTRY_FILLED", "ENTRY_FILLED_AFTER_DELAY", "SKIP_ALREADY_HELD", "SKIP_OPEN_AT_LIMIT_UP",
                    "SKIP_STAGE_A_OPEN", "REJECT_NO_SLOT", "REJECT_INSUFFICIENT_CASH",
                    "RIGHT_CENSORED_ENTRY_WINDOW", "RIGHT_CENSORED_STAGE_A_DELAY")
    if (sum(counts[key] for key in dispositions) != counts["SIGNALS"]
            or counts["ENTRY_FILLED"] + counts["ENTRY_FILLED_AFTER_DELAY"] + counts["REJECT_INSUFFICIENT_CASH"]
            != counts["CASH_REQUESTS"]):
        raise ArithmeticError("ACCOUNT_ORDER_DISPOSITIONS_DO_NOT_RECONCILE")
    return Account(rows, events, counts)
