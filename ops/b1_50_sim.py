"""Research-only daily-bar simulation with the frozen R1 preopen lot convention."""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from math import isfinite

import numpy as np

from b1_47_eval import _price_factor
from b1_49_exec_bridge import _quantity, dec


RESEARCH_ONLY_SIMULATION = True
HISTORICAL_ST = "STATIC_PROXY"
LIMIT_UP_HOLD_PROFIT = "OFF"
INITIAL_CASH = Decimal("1000000.00")
TICK = Decimal("0.01")
MAX_BUYS = 5
LOT_UNIT = 100
FEES = (40, 60)
HORIZONS = (5, 3)
EXECUTION_MODES = ("CAP_2PCT", "NO_CAP_CAUSAL")


@dataclass(frozen=True)
class Intent:
    code: int
    lane: int
    signal_idx: int
    session_idx: int
    quantity: int
    signal_close: Decimal
    cap: Decimal | None
    reserved: Decimal


@dataclass
class Holding:
    order: Intent
    opening_raw: Decimal
    entry_basis: float
    scale_shift: tuple[float, float]
    principal: Decimal
    buy_fee: Decimal
    mark: Decimal
    action_proxy: bool = False


@dataclass(frozen=True)
class ClosedTrade:
    code: int
    signal_idx: int
    entry_idx: int
    exit_idx: int
    quantity: int
    entry_raw: float
    exit_raw: float
    entry_principal: float
    exit_proceeds: float
    fees: float
    net_return: float
    deferred_sessions: int
    action_proxy: bool


def _money(amount):
    return amount.quantize(TICK, rounding=ROUND_HALF_UP)


def _native(data, field, code, day):
    basis = float(data[field][code, day])
    scale, shift = (float(data[key][code, day]) for key in ("action_scale", "action_shift"))
    raw = basis * scale + shift
    if isfinite(raw) and raw > 0 and isfinite(scale) and scale > 0:
        # The signed OHLC is native to the exchange cent; the inverse affine
        # encoding can differ from the original cent in floating-point storage.
        return _money(dec(raw)), basis, (scale, shift)
    return None, basis, (scale, shift)


def _value(data, field, holding, day):
    raw, basis, transform = _native(data, field, holding.order.code, day)
    if raw is None:
        return None, None
    if holding.scale_shift == transform:
        return _money(raw * holding.order.quantity), raw
    factor = _price_factor(data, holding.order.code, day, holding.entry_basis, basis)
    # Signed affine return projection for ex-date carry, without claiming actual
    # share entitlement, cash distribution, or executable native position size.
    if factor is None:
        return None, raw
    holding.action_proxy = True
    return _money(holding.principal * dec(factor)), raw


def _freeze(data, selected, cash, held, lane, day, mode, side, stats, *, nav_name_cap=None):
    if not selected:
        return []
    quota = (cash / len(selected)).quantize(TICK, rounding=ROUND_FLOOR)
    intents = []
    held_marks = Counter()
    for item in held:
        held_marks[item.order.code] += item.mark
    slots = max(MAX_BUYS, len(selected)) - len(held)
    for rank, code in enumerate(selected):
        if nav_name_cap is None and rank >= slots:
            stats["COHORT_SLOT_UNAVAILABLE"] += 1
            continue
        if code is None or not 0 <= code < len(data["codes"]):
            stats["SYMBOL_NOT_IN_SIGNED_MARKS"] += 1
            continue
        if nav_name_cap is None and code in held_marks:
            stats["ALREADY_HELD_IN_COHORT"] += 1
            continue
        reserve = quota
        if nav_name_cap is not None:
            reserve = min(quota, nav_name_cap - held_marks[code])
            if reserve <= 0:
                stats["NO_PRIOR_NAV_SYMBOL_HEADROOM"] += 1
                continue
        close, _, _ = _native(data, "market_close", code, day - 1)
        if not close:
            stats["MISSING_SIGNED_SIGNAL_CLOSE"] += 1
            continue
        size_price = (close * Decimal("1.02")).quantize(TICK, rounding=ROUND_FLOOR)
        cap = size_price if mode == "CAP_2PCT" else None
        quantity = _quantity(reserve, size_price, side, LOT_UNIT)
        if quantity == 0:
            stats["INSUFFICIENT_WHOLE_LOT_BUDGET"] += 1
            continue
        # Both modes receive the full frozen name allocation. Neither can
        # borrow another order's headroom or resize at the observed opening.
        intents.append(Intent(code, lane, day - 1, day, quantity, close, cap, reserve))
    if sum((item.reserved for item in intents), Decimal(0)) > cash:
        raise RuntimeError("B150_PREOPEN_OVER_RESERVATION")
    return intents


def replay(data, days, picks, *, horizon, fee_bp, mode, pooled_nav_cap_divisor=None):
    """Trade D+1 simulated open and common D+H simulated open/defer.

    The optional pooled allocation caps the fee-inclusive new reservation plus
    each symbol's prior-close marks at prior NAV divided by the supplied divisor.
    Legacy callers keep the original revolving sleeves and funding rules.
    """
    days = tuple(map(int, days))
    if (horizon not in HORIZONS or fee_bp not in FEES or mode not in EXECUTION_MODES
            or not days or len(days) != len(picks) or any(b != a + 1 for a, b in zip(days, days[1:]))):
        raise ValueError("B150_INVALID_SIM_SCOPE")
    if any(len(set(x for x in row if x is not None)) !=
           sum(x is not None for x in row) for row in picks):
        raise ValueError("B150_INVALID_RANKED_PICKS")
    pooled = pooled_nav_cap_divisor is not None
    if pooled and (type(pooled_nav_cap_divisor) is not int or pooled_nav_cap_divisor < 2
                   or any(2 * len(row) > pooled_nav_cap_divisor for row in picks)):
        raise ValueError("B150_INVALID_POOLED_NAV_BUDGET")
    side = Decimal(fee_bp) / Decimal(20_000)
    lanes = 1 if pooled else horizon
    piece = (INITIAL_CASH / lanes).quantize(TICK, rounding=ROUND_FLOOR)
    cash = [piece] * lanes
    cash[0] += INITIAL_CASH - sum(cash)
    holdings = [[] for _ in range(lanes)]
    closed = []
    rejects = Counter()
    n = len(days)
    nav, invested, buy, sell, fees = (np.zeros(n) for _ in range(5))
    source_pick_n = np.asarray([len(row) for row in picks], dtype=int)
    order_n, picked_n, filled_n, rejected_open_n = (np.zeros(n, dtype=int) for _ in range(4))
    close_carry_n = np.zeros(n, dtype=int)
    session_attempt_n = np.zeros(n, dtype=int)
    gap_sum, gap_positive_sum = np.zeros(n), np.zeros(n)
    gap_n, gap_over_cap_n = np.zeros(n, dtype=int), np.zeros(n, dtype=int)
    sell_defer = Counter()
    cash_flows = Decimal(0)
    prior_close_nav = INITIAL_CASH
    peak_reserve_ratio = Decimal(0)
    peak_name_reserve_ratio = Decimal(0)
    for local, day in enumerate(days):
        if local:
            lane = (local - 1) % lanes
            picked_n[local - 1] = len(picks[local - 1])
            name_cap = ((prior_close_nav / pooled_nav_cap_divisor).quantize(TICK, rounding=ROUND_FLOOR)
                        if pooled else None)
            intents = _freeze(data, picks[local - 1], cash[lane], holdings[lane], lane, day, mode, side,
                              rejects, nav_name_cap=name_cap)
            if pooled and intents:
                frozen_total = sum(item.reserved for item in intents)
                if frozen_total > prior_close_nav / 2:
                    raise RuntimeError("B150_DAILY_NAV_BUDGET_EXCEEDED")
                peak_reserve_ratio = max(peak_reserve_ratio, frozen_total / prior_close_nav)
                peak_name_reserve_ratio = max(peak_name_reserve_ratio,
                                              max(item.reserved for item in intents) / prior_close_nav)
        else:
            intents = []
        # Exit proceeds are unavailable to all opening buy decisions, including
        # the no-cap fixed-lot affordability check. Buy execution precedes sales.
        if local:
            order_n[local - 1] = len(intents)
        session_attempt_n[local] = len(intents)
        for order in intents:
            code = order.code
            opening, basis, transform = _native(data, "market_open", code, day)
            if opening:
                gap = float(opening / order.signal_close - 1)
                gap_sum[local - 1] += gap
                gap_positive_sum[local - 1] += max(gap, 0.)
                gap_n[local - 1] += 1
                gap_over_cap_n[local - 1] += opening > order.signal_close * Decimal("1.02")
            if not opening:
                reason = "MISSING_SIGNED_OPEN"
            elif not data["buy_open"][code, day]:
                reason = "SIGNED_BUY_OPEN_PROXY_BLOCKED"
            elif order.cap is not None and opening > order.cap:
                reason = "ABOVE_FROZEN_LIMIT"
            else:
                principal = opening * order.quantity
                fee = _money(principal * side)
                cost = principal + fee
                if cost > order.reserved:
                    if order.cap is not None:
                        raise RuntimeError("B150_CAP_FILL_EXCEEDS_RESERVED_CASH")
                    reason = "NO_CAP_FIXED_LOT_EXCEEDS_PREOPEN_RESERVATION"
                else:
                    reason = None
            if reason is not None:
                rejects[reason] += 1
                rejected_open_n[local - 1] += 1
                continue
            cash[order.lane] -= cost
            cash_flows -= cost
            holdings[order.lane].append(Holding(order, opening, basis, transform, principal, fee, principal))
            filled_n[local - 1] += 1
            buy[local] += float(principal)
            fees[local] += float(fee)

        marks = Decimal(0)
        for lane_no, lane_holdings in enumerate(holdings):
            remaining = []
            for holding in lane_holdings:
                order = holding.order
                target = order.signal_idx + horizon
                if day >= target:
                    if day <= order.session_idx:
                        raise RuntimeError("B150_T_PLUS_1_VIOLATION")
                    opening, _, _ = _native(data, "market_open", order.code, day)
                    if opening is None:
                        sell_defer["MISSING_SIGNED_OPEN"] += 1
                    elif not data["sell_open"][order.code, day]:
                        sell_defer["SIGNED_SELL_OPEN_PROXY_BLOCKED"] += 1
                    else:
                        notional, raw = _value(data, "market_open", holding, day)
                        if notional is None or notional <= 0:
                            sell_defer["UNAVAILABLE_SIGNED_ACTION_PROJECTION"] += 1
                        else:
                            fee = _money(notional * side)
                            proceeds = notional - fee
                            cash[lane_no] += proceeds
                            cash_flows += proceeds
                            sell[local] += float(notional)
                            fees[local] += float(fee)
                            base = holding.principal + holding.buy_fee
                            closed.append(ClosedTrade(order.code, order.signal_idx, order.session_idx,
                                                      day, order.quantity, float(holding.opening_raw),
                                                      float(raw), float(holding.principal), float(proceeds),
                                                      float(holding.buy_fee + fee), float(proceeds / base - 1),
                                                      day - target, holding.action_proxy))
                            continue
                mark, _ = _value(data, "market_close", holding, day)
                if mark is None or mark <= 0:
                    close_carry_n[local] += 1
                else:
                    holding.mark = mark
                marks += holding.mark
                remaining.append(holding)
            holdings[lane_no] = remaining
        closing_cash = sum(cash)
        if closing_cash != INITIAL_CASH + cash_flows or any(amount < 0 for amount in cash):
            raise RuntimeError("B150_CASH_CONSERVATION")
        invested[local] = float(marks)
        prior_close_nav = marks + closing_cash
        nav[local] = float(prior_close_nav)
        if np.count_nonzero(filled_n[max(local - 1, 0):local]) and not session_attempt_n[local]:
            raise RuntimeError("B150_FILL_WITHOUT_OPEN_ORDER")

    returns = nav / np.r_[float(INITIAL_CASH), nav[:-1]] - 1
    book = {"returns": returns, "nav": nav, "invested": invested, "buys": buy, "sells": sell, "fees": fees,
            "orders": order_n, "picks": picked_n, "source_picks": source_pick_n, "filled": filled_n, "opening_rejects": rejected_open_n,
            "orders_by_session": session_attempt_n, "gap_sum": gap_sum, "gap_n": gap_n,
            "positive_gap_sum": gap_positive_sum, "gap_over_cap_n": gap_over_cap_n,
            "trades": closed, "open_signal_idx": [item.order.signal_idx for lane in holdings for item in lane],
            "reject_reasons": dict(rejects), "sell_defer_reasons": dict(sell_defer),
            "carry_mark_days": int(np.count_nonzero(close_carry_n)), "carry_mark_positions": int(close_carry_n.sum()),
            "frozen_last_signal_count": len(picks[-1]), "cash_end": float(sum(cash))}
    if pooled:
        book["allocation"] = {"pooled_nav_cap_divisor": pooled_nav_cap_divisor,
                              "peak_daily_frozen_reserve_over_prior_nav": float(peak_reserve_ratio),
                              "peak_new_name_reserve_over_prior_nav": float(peak_name_reserve_ratio)}
    return book
