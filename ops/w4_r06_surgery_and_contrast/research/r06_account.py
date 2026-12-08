"""Incumbent W2 strict replay with a local ticket-budget intervention.

The unchanged accounting loop is adapted from frozen whitebox_account.py
SHA-256 7e35e6fcb0deb66557638b4d83230c93ade8f06c02b12b0fb297f37bea112c7e.
The original implementation still runs the baseline and serves as the exact
ledger oracle for the intervention-disabled synthetic test.
"""
from itertools import islice
from math import isfinite

import numpy as np

from whitebox_account import Book, Lot, SLOTS, TIERS


def normalize_tilt(raw):
    """Proportional redistribution after a 2x cap, preserving total demand."""
    raw = np.asarray(raw, dtype=float)
    target = len(raw)
    scaled = raw * (target / raw.sum())
    capped = scaled > 2.
    while capped.any():
        fixed = int(capped.sum())
        scaled[capped] = 2.
        scaled[~capped] = raw[~capped] * ((target - 2 * fixed) / raw[~capped].sum())
        more = scaled > 2.
        if not more.any():
            break
        capped |= more
    return scaled


def ticket_budgets(regime, sleeve, signal, original, budget, r3_scale, tilt):
    if regime == "R3" and sleeve == "B1":
        budget *= r3_scale
    if regime != "R1" or tilt is None or not original:
        return (budget,) * len(original)
    symbols = [code for _, code in original]
    amount, volume, white, position = (tilt[key][signal, symbols] for key in (
        "AMT20_PCT", "VR20", "WHITE_BIAS", "POS250",
    ))
    # Prior autopsy categories. Overextension takes precedence over the 1.5x boost.
    boosted = (amount <= 1 / 3) | (volume >= 1.5)
    overextended = (white > .12) & (position > .6)
    raw = np.where(overextended, .5, np.where(boosted, 1.5, 1.))
    return budget * normalize_tilt(raw)


def replay_surgery(stage, arm, cost_bp, plan, legs, horizons, *, weights, r3_scale=1., tilt=None):
    if cost_bp not in (40, 60, 100) or not stage.start < stage.stop <= len(stage.tape.days):
        raise ValueError("UNREGISTERED_ACCOUNT_SCOPE")
    if r3_scale not in (0., .5, 1.):
        raise ValueError("UNREGISTERED_R3_BUDGET")
    rate = cost_bp / 20_000
    tape = stage.tape
    start, stop = stage.start, stage.stop
    dynamic = True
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
                budgets = ticket_budgets(stage.raw_regimes[signal], sleeve, signal, original, budget,
                                         r3_scale, tilt)
                for (rank, code), ticket_budget in zip(original, budgets, strict=True):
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
                    elif len(positions) >= SLOTS or not ticket_budget:
                        event["status"] = "REJECT_SLOT_OR_CASH"
                    else:
                        shares = ticket_budget / price
                        fee = ticket_budget * rate
                        cash[leg][slot] -= ticket_budget + fee
                        buys += ticket_budget
                        fees += fee
                        event.update(entry_date=get_day(d), entry_notional=ticket_budget, entry_fee=fee,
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

