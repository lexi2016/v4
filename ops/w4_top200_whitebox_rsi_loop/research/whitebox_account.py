"""Open-to-open replay on independent, daily-marked, long-only cash slots."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from math import isfinite, sqrt

import numpy as np


SLOTS = 5
TIERS = (1., .5, 0., .5, 0.)
DAYS_PER_YEAR = 252


@dataclass(slots=True)
class Book:
    daily: list
    trades: list


@dataclass(slots=True)
class Lot:
    code: int
    shares: float
    mark: float
    due: int
    event: dict


def replay(stage, arm, cost_bp, plan, legs, horizons, *, reference="STANDALONE", gate=None, weights=None):
    if cost_bp not in (40, 60, 100) or not stage.start < stage.stop <= len(stage.tape.days):
        raise ValueError("UNREGISTERED_ACCOUNT_SCOPE")
    rate = cost_bp / 20_000
    tape = stage.tape
    start, stop = stage.start, stage.stop
    dynamic = reference == "W2"
    allocations = [1.] if len(legs) == 1 else [1., 0.]
    cash = [[allocation / h] * h for allocation, h in zip(allocations, horizons, strict=True)]
    holdings = [[[] for _ in range(h)] for h in horizons]
    daily, trades = [], []
    previous_nav = 1.
    pending = ()
    get_day = lambda d: str(tape.days[d]) if 0 <= d < stop else None
    for d in range(start, stop):
        buys = sells = fees = released = 0.
        close_move = 0.
        mark_missing = 0
        for slots in holdings:
            for positions in slots:
                for lot in positions:
                    price = tape.open[d, lot.code]
                    if isfinite(price) and price > 0:
                        lot.mark = price
        open_nav = sum(map(sum, cash)) + sum(lot.shares * lot.mark for slots in holdings
                                             for positions in slots for lot in positions)
        for leg, slots in enumerate(holdings):
            for slot, positions in enumerate(slots):
                keep = []
                for lot in positions:
                    if d < lot.due:
                        keep.append(lot)
                        continue
                    if stage.exit_blocked[d, lot.code]:
                        lot.event["delayed_exit_sessions"] += 1
                        lot.event["status"] = "UNRESOLVED_EXIT_PENDING"
                        keep.append(lot)
                        continue
                    amount = lot.shares * lot.mark
                    fee = amount * rate
                    sells += amount
                    fees += fee
                    if dynamic:
                        released += amount - fee
                    else:
                        cash[leg][slot] += amount - fee
                    event = lot.event
                    event.update(exit_date=get_day(d), exit_notional=amount, exit_fee=fee, status="CLOSED",
                                 net_return=(amount - fee) / (event["entry_notional"] + event["entry_fee"]) - 1)
                positions[:] = keep

        slots_today = tuple((d - start) % h for h in horizons)
        if d > start:
            signal = d - 1
            tier = TIERS[stage.confirmed[signal] - 1] if legs[0] == "B1" else 1.
            pft_active = stage.raw_regimes[signal] == "R1"
            if dynamic:
                base_slot, pft_slot = slots_today
                pft_fraction = .5 if pft_active else 0.
                base_cash = cash[0][base_slot]
                committed = base_cash * tier
                available = released + (base_cash - committed)
                retained = sum(lot.shares * lot.mark for positions in holdings[1] for lot in positions)
                pft_budget = min(available, max(0., open_nav * pft_fraction - retained))
                cash[0][base_slot] = base_cash + released - pft_budget
                cash[1][pft_slot] += pft_budget
            for leg in reversed(range(len(legs))) if dynamic else range(len(legs)):
                slot = slots_today[leg]
                positions = holdings[leg][slot]
                horizon = horizons[leg]
                sleeve = legs[leg]
                original = pending[leg]
                if sleeve == "B1":
                    weight = tier / horizon / SLOTS
                    if dynamic and pft_active:
                        weight *= .5
                elif sleeve == "PFT":
                    weight = (pft_fraction if dynamic else float(pft_active)) / horizon / SLOTS
                else:
                    weight = 1. / horizon / SLOTS
                if weights is not None and weights[signal - start][leg] is not None:
                    official = weights[signal - start][leg]
                    if abs(official - weight) > 1e-10:
                        raise ValueError(f"W2_NATIVE_PER_TICKET_WEIGHT_MISMATCH {signal=} {leg=}")
                    weight = official
                divisor = max(len(original), 1) if sleeve in ("B1", "PFT") else SLOTS
                budget = min(previous_nav * weight, cash[leg][slot] / divisor / (1 + rate))
                # Silence residual floating-point dust without liquidating a marked lot.
                if budget <= 1e-15 * open_nav:
                    budget = 0.
                for rank, code in original:
                    if gate is not None and not gate[signal, code]:
                        continue
                    waiting = d + horizon < stop
                    event = {
                        "arm": arm, "cost_bp": cost_bp, "leg": sleeve, "horizon": horizon,
                        "signal_date": get_day(signal), "market_regime": str(stage.raw_regimes[signal]),
                        "code": str(tape.codes[code]), "rank": rank, "signal_index": signal,
                        "code_index": int(code), "scheduled_entry": get_day(d), "scheduled_exit": get_day(d + horizon),
                        "entry_date": None, "exit_date": None, "entry_notional": 0., "exit_notional": 0.,
                        "entry_fee": 0., "exit_fee": 0., "delayed_exit_sessions": 0, "net_return": None,
                    }
                    price = tape.open[d, code]
                    missing = getattr(stage, "missing", None)
                    if (missing is not None and missing[d, code]) or not isfinite(price) or price <= 0:
                        event["status"] = "REJECT_MISSING_OR_SUSPENDED_OPEN"
                    elif stage.entry_blocked[d, code]:
                        event["status"] = "REJECT_UP_OPEN"
                    elif stage.entry_unknown[d, code]:
                        event["status"] = "REJECT_UNKNOWN_OPEN"
                    elif len(positions) >= SLOTS or not budget:
                        event["status"] = "REJECT_SLOT_OR_CASH"
                    else:
                        shares = budget / price
                        fee = budget * rate
                        cash[leg][slot] -= budget + fee
                        buys += budget
                        fees += fee
                        event.update(entry_date=get_day(d), entry_notional=budget, entry_fee=fee,
                                     status="UNRESOLVED_EXIT_PENDING" if waiting else "UNRESOLVED_HORIZON")
                        positions.append(Lot(code, shares, price, d + horizon, event))
                    trades.append(event)
                if dynamic and leg == 1:
                    cash[0][slots_today[0]] += cash[1][slot]
                    cash[1][slot] = 0.
        elif released:
            raise ArithmeticError("NONFLAT_INITIAL_BOOK")

        positions = 0
        for slots in holdings:
            for lots in slots:
                positions += len(lots)
                for lot in lots:
                    price = tape.close[d, lot.code]
                    if isfinite(price) and price > 0:
                        close_move += lot.shares * (price - lot.mark)
                        lot.mark = price
                    else:
                        mark_missing += 1
        cash_close = sum(map(sum, cash))
        market_value = sum(lot.shares * lot.mark for slots in holdings for lots in slots for lot in lots)
        nav = cash_close + market_value
        reconciliation = abs(nav - (open_nav - fees + close_move))
        if min(value for row in cash for value in row) < -1e-10 or nav <= 0 or reconciliation > 1e-10 * max(1., nav):
            raise ArithmeticError(f"ACCOUNT_RECONCILIATION_FAILED {get_day(d)} {reconciliation}")
        daily.append({"arm": arm, "cost_bp": cost_bp, "trade_date": get_day(d),
                      "market_regime": str(stage.raw_regimes[d]), "nav": nav, "cash": cash_close,
                      "holdings_value": market_value, "fee": fees, "buy_notional": buys,
                      "sell_notional": sells, "positions": positions, "stale_marks": mark_missing,
                      "daily_return": nav / previous_nav - 1,
                      "two_way_turnover": (buys + sells) / previous_nav,
                      "reconciliation_error": reconciliation})
        previous_nav = nav

        orders = plan[d - start]
        if len(orders) != len(legs):
            raise ValueError("PLAN_LEGS_MISMATCH")
        pending = []
        # Construct the next-open intent at this close. Observed next-session
        # prices, rejections and forced delays never refill denied places.
        for leg, (sleeve, horizon) in enumerate(zip(legs, horizons, strict=True)):
            next_slot = (d + 1 - start) % horizon
            remaining = SLOTS - sum(lot.due > d + 1 for lot in holdings[leg][next_slot])
            occupied = {lot.code for lots in holdings[leg] for lot in lots} if sleeve == "B1" else set()
            full_order = orders[leg]
            if sleeve == "B1" and not TIERS[stage.confirmed[d] - 1]:
                full_order = ()
            if sleeve == "PFT" and stage.raw_regimes[d] != "R1":
                full_order = ()
            possible = ((rank, code) for rank, code in enumerate(full_order, 1) if code not in occupied)
            pending.append(tuple(islice(possible, remaining)))

    # The last close generates an intent whose opening is outside this phase.
    for leg, (sleeve, horizon) in enumerate(zip(legs, horizons, strict=True)):
        for rank, code in pending[leg]:
            if gate is not None and not gate[stop - 1, code]:
                continue
            trades.append({
                "arm": arm, "cost_bp": cost_bp, "leg": sleeve, "horizon": horizon,
                "signal_date": get_day(stop - 1), "market_regime": str(stage.raw_regimes[stop - 1]),
                "code": str(tape.codes[code]), "rank": rank, "signal_index": stop - 1,
                "code_index": int(code), "scheduled_entry": None, "scheduled_exit": None,
                "entry_date": None, "exit_date": None, "entry_notional": 0., "exit_notional": 0.,
                "entry_fee": 0., "exit_fee": 0., "delayed_exit_sessions": 0,
                "net_return": None, "status": "UNRESOLVED_ENTRY_BOUNDARY",
            })
    return Book(daily, trades)


def stats(book, *, baseline=None):
    revenues = np.array([x["daily_return"] for x in book.daily], dtype=float)
    nav = np.r_[1., [x["nav"] for x in book.daily]]
    dd = nav / np.maximum.accumulate(nav) - 1
    cagr = nav[-1] ** (DAYS_PER_YEAR / len(revenues)) - 1
    maxdd = float(dd.min())
    sd = float(revenues.std(ddof=1)) if len(revenues) > 1 else 0.
    traded = np.array([x["net_return"] for x in book.trades if x["net_return"] is not None])
    statuses = [x["status"] for x in book.trades]
    actual_opens = len(statuses) - statuses.count("UNRESOLVED_ENTRY_BOUNDARY")
    correlation = None
    if baseline is not None:
        compare = np.array([x["daily_return"] for x in baseline.daily])
        if len(compare) != len(revenues):
            raise ValueError("DAILY_COMPARISON_AXIS_MISMATCH")
        if sd > 0 and compare.std() > 0:
            correlation = float(np.corrcoef(compare, revenues)[0, 1])
    return {
        "sessions": len(revenues), "ending_nav": float(nav[-1]), "cagr": float(cagr),
        "sharpe": float(revenues.mean() / sd * sqrt(DAYS_PER_YEAR)) if sd > 0 else None,
        "maxdd": maxdd, "calmar": float(cagr / -maxdd) if maxdd < 0 else None,
        "annualized_two_way_turnover": float(sum(x["two_way_turnover"] for x in book.daily)
                                             / len(revenues) * DAYS_PER_YEAR),
        "win_rate": float((traded > 0).mean()) if len(traded) else None,
        "p5": float(np.quantile(traded, .05)) if len(traded) else None,
        "p5_daily_return": float(np.quantile(revenues, .05)),
        "correlation_vs_dualcore": correlation,
        "actual_open_intents": actual_opens, "closed_trades": len(traded),
        "filled_trades": sum(x["entry_date"] is not None for x in book.trades),
        "up_open_rejections": statuses.count("REJECT_UP_OPEN"),
        "up_open_rejection_rate": statuses.count("REJECT_UP_OPEN") / actual_opens if actual_opens else None,
        "unknown_open_rejections": statuses.count("REJECT_UNKNOWN_OPEN"),
        "missing_open_rejections": statuses.count("REJECT_MISSING_OR_SUSPENDED_OPEN"),
        "slot_cash_rejections": statuses.count("REJECT_SLOT_OR_CASH"),
        "unresolved_open_lots": statuses.count("UNRESOLVED_EXIT_PENDING") + statuses.count("UNRESOLVED_HORIZON"),
        "unresolved_entry_boundary": statuses.count("UNRESOLVED_ENTRY_BOUNDARY"),
        "total_cost": sum(x["fee"] for x in book.daily),
        "max_accounting_error": max(x["reconciliation_error"] for x in book.daily),
    }


def annual(book):
    grouped = {}
    prior = 1.
    for day in book.daily:
        year = day["trade_date"][:4]
        bucket = grouped.setdefault(year, {"year": int(year), "start_nav": prior, "end_nav": prior,
                                           "turnover": 0., "sessions": 0, "peak": prior, "maxdd": 0.})
        nav = day["nav"]
        bucket["sessions"] += 1
        bucket["end_nav"] = nav
        bucket["turnover"] += day["two_way_turnover"]
        bucket["peak"] = max(nav, bucket["peak"])
        bucket["maxdd"] = min(bucket["maxdd"], nav / bucket["peak"] - 1)
        prior = nav
    for bucket in grouped.values():
        bucket["annual_return"] = bucket["end_nav"] / bucket["start_nav"] - 1
        del bucket["peak"]
    return list(grouped.values())
