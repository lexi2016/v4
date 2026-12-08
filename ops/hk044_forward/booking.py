"""Deterministic paper matching and HKD accounting for the three independent books."""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

from .evidence import positive, quote_state, require, stamp

CENT = Decimal("0.01")
ZERO = Decimal(0)


def money(value):
    return Decimal(str(value))


def fees(notional, model):
    if notional == 0:
        return ZERO
    rates = model["fee_rates"]
    stamp_duty = (notional * money(rates["stamp"])).quantize(Decimal("1"), rounding=ROUND_CEILING)
    levies = [
        (notional * money(rates[name])).quantize(CENT, rounding=ROUND_HALF_UP)
        for name in ("trading", "sfc", "afrc", "settlement")
    ]
    return stamp_duty + sum(levies)


def affordable(cap, price, lot, model):
    lo, hi = 0, int(cap // (price * lot))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        notional = price * mid * lot
        if notional + fees(notional, model) <= cap:
            lo = mid
        else:
            hi = mid - 1
    return lo


def levels(quote, side):
    raw = quote.get(side)
    require(isinstance(raw, list), "executable side must contain price / size levels")
    previous = None
    result = []
    for level in raw:
        price, size = level["price_hkd"], level["shares"]
        require(positive(price) and type(size) is int and size >= 0, "invalid order book level")
        price = money(price)
        if previous is not None:
            ordered = previous < price if side == "asks" else previous > price
            require(ordered, "executable levels must be strictly price ordered")
        result.append([price, size])
        previous = price
    return result


def match_asks(book, cap, lot, model):
    if not book:
        return 0, []
    requested = affordable(cap, book[0][0], lot, model) * lot
    fills = []
    total_notional = ZERO
    filled = 0
    for price, size in book:
        available = min(size, requested - filled) // lot

        # Fees are calculated on the combined modeled ticket, including the incremental level.
        lo, hi = 0, available
        while lo < hi:
            mid = (lo + hi + 1) // 2
            notional = total_notional + mid * lot * price
            if notional + fees(notional, model) <= cap:
                lo = mid
            else:
                hi = mid - 1
        if lo:
            shares = lo * lot
            fills.append({"price_hkd": str(price), "shares": shares})
            total_notional += shares * price
            filled += shares
        if filled >= requested:
            break
    return requested, fills


def match_bids(book, desired, lot):
    fills = []
    remaining = desired
    for level in book:
        price, size = level
        shares = min(remaining, size) // lot * lot
        if shares:
            fills.append({"price_hkd": str(price), "shares": shares})
            level[1] -= shares
            remaining -= shares
        if not remaining:
            break
    return fills


def fill_totals(fills):
    return (
        sum(fill["shares"] for fill in fills),
        sum((money(fill["price_hkd"]) * fill["shares"] for fill in fills), ZERO),
    )


def fill_status(shares, requested):
    if shares == 0:
        return "NO_FILL"
    return "FILLED" if shares == requested else "PARTIAL_FILL"


def entry(book_id, picks, quotes, session, now, cash, nav, service_index, model):
    orders, positions = [], []
    for pick in picks:
        code = pick["code"]
        ticket = f"{book_id}:{session}:{code}"
        quote = quotes.get(code)
        state, reason = quote_state(quote, session, now, model["entry_start"],
                                    model["entry_end_exclusive"], model["max_depth_age_seconds"])
        lot = pick.get("board_lot")
        cap = money(model["fixed_ticket_max_hkd"])
        if book_id.endswith("_SHADOW"):
            rate = model["dual_nav_rate"] if len(pick["legs"]) == 2 else model["single_nav_rate"]
            cap = nav * money(rate) if nav is not None else None
        event = {**pick, "ticket_id": ticket, "status": state, "reason": reason,
                 "fill_label": model["fill_label"], "execution_session": session,
                 "quote": quote, "previous_close_nav_hkd": str(nav) if nav is not None else None,
                 "ticket_cap_hkd": str(cap) if cap is not None else None, "available_cash_hkd": str(cash),
                 "entry_delay_bps": None, "requested_shares": None, "shares": 0, "fills": [],
                 "fee_hkd": "0", "debit_hkd": "0"}
        if state == "VALID_DEPTH":
            if cap is None:
                event.update(status="NO_FILL", reason="PREVIOUS_CLOSE_NAV_UNKNOWN")
            elif type(lot) is not int or lot <= 0:
                event.update(status="NO_FILL", reason="BOARD_LOT_UNKNOWN")
            else:
                requested, fills = match_asks(levels(quote, "asks"), max(ZERO, min(cash, cap)), lot, model)
                shares, notional = fill_totals(fills)
                fee = fees(notional, model)
                debit = notional + fee
                cash -= debit
                event.update(status=fill_status(shares, requested), requested_shares=requested,
                             shares=shares, fills=fills, fee_hkd=str(fee), debit_hkd=str(debit))
                if shares:
                    event["entry_delay_bps"] = str((notional / shares / money(pick["iep_hkd"]) - 1) * 10000)
                    positions.append({"ticket_id": ticket, "code": code, "shares": shares, "board_lot": lot,
                                      "entry_session": session, "entry_debit_hkd": str(debit),
                                      "due_index": service_index + model["holding_service_days_including_entry"] - 1})
                else:
                    event["reason"] = "NO_AFFORDABLE_OR_EXECUTABLE_LOT"
        orders.append(event)
    return {"orders": orders, "opened": positions, "cash_after_entry_hkd": str(cash)}


def exits(positions, quotes, intent_at, session, now, model):
    remaining_books = {}
    results, credit = [], ZERO
    for position in positions:
        code, desired = position["code"], position["shares"]
        quote = quotes.get(code)
        state, reason = quote_state(quote, session, now, model["exit_observation_start"],
                                    model["exit_observation_end_exclusive"], model["max_depth_age_seconds"],
                                    exit_model=model)
        if state == "VALID_DEPTH" and stamp(quote["event_at"]) <= stamp(intent_at):
            state, reason = "STALE_QUOTE", "DEPTH_PRECEDES_EXIT_INTENT"
        fills = []
        if state == "VALID_DEPTH":
            if code not in remaining_books:
                remaining_books[code] = levels(quote, "bids")
            fills = match_bids(remaining_books[code], desired, position["board_lot"])
            state = fill_status(sum(fill["shares"] for fill in fills), desired)
            reason = "NO_EXECUTABLE_EXIT_LOT" if state == "NO_FILL" else None
        shares, notional = fill_totals(fills)
        fee = fees(notional, model)
        if notional < fee:
            shares, notional, fee, fills = 0, ZERO, ZERO, []
            state, reason = "NO_FILL", "EXIT_FEES_EXCEED_PROCEEDS"
        credit += notional - fee
        results.append({"ticket_id": position["ticket_id"], "code": code, "status": state,
                        "reason": reason, "quote": quote, "fill_label": model["fill_label"],
                        "fills": fills, "requested_shares": desired, "shares": shares,
                        "fee_hkd": str(fee), "credit_hkd": str(notional - fee),
                        "remaining_shares": desired - shares, "deferred": shares < desired})
    return {"orders": results, "credit_hkd": str(credit)}
