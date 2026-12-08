"""Independent budget replay preserving the signed R07 strict-open ledger semantics."""
from itertools import islice

import numpy as np

from budget import ARMS, Signal, determine
from r07_account import AUDIT_COUNTS, GATES, Position, SLOTS, Book, buffer_allowed, close_shares, positive


def replay_budget(stage, arm, cost_bp, ranks, risk):
    horizon = 10
    if arm not in ARMS or cost_bp not in (60, 40) or len(ranks) != stage.stop - stage.start or not ranks:
        raise ValueError('R02_ACCOUNT_SCOPE_INVALID')
    tape = stage.tape
    day = lambda d: str(tape.days[d]) if d < stage.stop else None
    rate = cost_bp / 20_000
    cash = np.full(horizon, 1. / horizon)
    slots = [[] for _ in range(horizon)]
    daily, trades = [], []
    previous_nav = 1.
    pending = ()
    extensions = 0
    signal = Signal(state="FOLD_START")
    liquidity = arm.startswith("V2_LIQ")
    for d in range(stage.start, stage.stop):
        date = day(d)
        slot = (d - stage.start) % horizon
        lots = [lot for positions in slots for lot in positions]
        for lot in lots:
            if positive(tape.open[d, lot.code]):
                lot.mark = tape.open[d, lot.code]
        exposure = sum(lot.value for lot in lots)
        nav_open = sum(cash) + exposure
        tolerance = 1e-12 * nav_open
        buy = sell = fees = 0.
        audit = dict.fromkeys(AUDIT_COUNTS, 0)
        audit['buffer_extensions'] = extensions
        extensions = 0
        cap = GATES['G1_BALANCED'][stage.raw_regimes[d - 1]] if d > stage.start else 0.
        blocked = set()
        for lot in lots:
            if d < lot.due:
                continue
            if stage.exit_blocked[d, lot.code]:
                lot.event['delayed_exit_sessions'] += 1
                lot.event['status'] = 'UNRESOLVED_EXIT_PENDING'
                audit['blocked_expiry_lots'] += 1
                blocked.add(id(lot))
            else:
                notional, fee = close_shares(lot, lot.value, cash, rate, date)
                exposure -= notional
                sell += notional
                fees += fee
        excess = exposure - cap * (nav_open - fees)
        if excess > tolerance:
            # Newest cohorts and lower-ranked tickets yield first. Due exits above retain priority.
            for lot in sorted(lots, key=lambda item: (item.entry, item.rank), reverse=True):
                if not lot.shares:
                    continue
                if stage.exit_blocked[d, lot.code]:
                    audit['blocked_cap_lots'] += 1
                    blocked.add(id(lot))
                    continue
                needed = excess / (1. - cap * rate)
                amount = lot.value if lot.value <= needed + tolerance else needed
                notional, fee = close_shares(lot, amount, cash, rate, date)
                audit['cap_trim_events'] += 1
                audit['buffer_cap_trim_events'] += int(lot.extended)
                exposure -= notional
                sell += notional
                fees += fee
                excess = exposure - cap * (nav_open - fees)
                if excess <= tolerance:
                    break
        residual = max(0., excess) if excess > tolerance else 0.
        audit['cap_breach_opens'] = int(residual > tolerance)
        audit['blocked_sell_freeze_opens'] = int(bool(residual))
        if residual and not blocked:
            raise ArithmeticError(f'CAP_RESIDUAL_WITHOUT_BLOCKED_SELL {date}')
        micro = risk.micro[d - 1] if liquidity and d > stage.start else None
        micro_exposure = sum(lot.value for lot in lots if micro is not None and micro[lot.code])
        micro_trim, micro_blocked = 0., 0
        ticket_ceiling = previous_nav * cap / horizon / SLOTS
        fee_reserve = 0.
        if signal.micro_total:
            # Non-micro fills have their original budget. Their fees still reduce
            # the NAV denominator of the micro cap.
            viable_nonmicro = sum(not micro[code] and not stage.missing[d, code]
                                  and not stage.entry_blocked[d, code] and not stage.entry_unknown[d, code]
                                  and positive(tape.open[d, code]) for _, code in pending)
            fee_reserve = viable_nonmicro * ticket_ceiling * rate
            for lot in sorted(lots, key=lambda item: (item.entry, item.rank), reverse=True):
                gap = micro_exposure - signal.micro_total * (nav_open - fees - fee_reserve)
                if gap <= tolerance:
                    break
                if not lot.shares or not micro[lot.code]:
                    continue
                if stage.exit_blocked[d, lot.code]:
                    micro_blocked += 1
                    continue
                needed = gap / (1. - signal.micro_total * rate)
                amount = lot.value if lot.value <= needed + tolerance else needed
                notional, fee = close_shares(lot, amount, cash, rate, date)
                micro_exposure -= notional
                exposure -= notional
                micro_trim += notional
                sell += notional
                fees += fee
        for positions in slots:
            positions[:] = [lot for lot in positions if lot.shares]
        micro_slot_left = signal.micro_slot * previous_nav
        base_ticket = min(ticket_ceiling, cash[slot] / SLOTS / (1. + rate))
        base_ticket *= signal.multiplier
        open_rejections = 0
        for rank, code in pending:
            price = tape.open[d, code]
            available = (cap * (nav_open - fees) - exposure) / (1. + cap * rate)
            budget = min(base_ticket, available)
            is_micro = micro is not None and bool(micro[code])
            unconstrained = max(0., budget)
            if is_micro and signal.micro_total:
                room = (signal.micro_total * (nav_open - fees - fee_reserve) - micro_exposure)
                room /= 1. + signal.micro_total * rate
                budget = min(budget, room, micro_slot_left)
            event = dict(arm=arm, cost_bp=cost_bp, leg='WHITEBOX', horizon=horizon,
                         signal_date=day(d - 1), market_regime=str(stage.raw_regimes[d - 1]),
                         code=str(tape.codes[code]), rank=rank, signal_index=d - 1, code_index=code,
                         scheduled_entry=date, scheduled_exit=day(d + horizon),
                         entry_date=None, exit_date=None, entry_notional=0., exit_notional=0.,
                         entry_fee=0., exit_fee=0., delayed_exit_sessions=0, net_return=None)
            if stage.missing[d, code] or not positive(price):
                event['status'] = 'REJECT_MISSING_OR_SUSPENDED_OPEN'
            elif stage.entry_blocked[d, code]:
                event['status'] = 'REJECT_UP_OPEN'
            elif stage.entry_unknown[d, code]:
                event['status'] = 'REJECT_UNKNOWN_OPEN'
            elif residual or budget <= tolerance or len(slots[slot]) >= SLOTS:
                event['status'] = 'REJECT_SLOT_OR_CASH'
            else:
                fee = rate * budget
                cash[slot] -= budget + fee
                exposure += budget
                buy += budget
                fees += fee
                event.update(entry_date=date, entry_notional=budget, entry_fee=fee,
                             status='UNRESOLVED_EXIT_PENDING' if d + horizon < stage.stop
                             else 'UNRESOLVED_HORIZON')
                slots[slot].append(Position(code, budget / price, price, d + horizon, slot, d, rank, event))
                if is_micro:
                    micro_exposure += budget
                    micro_slot_left -= budget
                else:
                    fee_reserve = max(0., fee_reserve - fee)
            open_rejections += int(event['status'].startswith('REJECT_'))
            if is_micro:
                adv = risk.amount_median[d - 1, code]
                event.update(adv20_native=float(adv) if np.isfinite(adv) else None,
                             capacity_state=signal.state, pre_micro_budget=unconstrained,
                             signal_nav=previous_nav)
            trades.append(event)
        nav_after_open = nav_open - fees
        breach = max(0., exposure - cap * nav_after_open)
        micro_residual = max(0., micro_exposure - signal.micro_total * nav_after_open) if signal.micro_total else 0.
        if micro_residual > tolerance and not micro_blocked:
            raise ArithmeticError(f'MICRO_CAP_RESIDUAL_WITHOUT_BLOCKED_EXIT {date}')
        if min(cash) < -tolerance or breach > residual + tolerance:
            raise ArithmeticError(f'OPEN_CASH_OR_CAP_RECONCILIATION_FAILED {date}')

        close_move = 0.
        missing_marks = 0
        lots = [lot for positions in slots for lot in positions]
        for lot in lots:
            mark = tape.close[d, lot.code]
            if positive(mark):
                close_move += lot.shares * (mark - lot.mark)
                lot.mark = mark
            else:
                missing_marks += 1
        cash_end = sum(cash)
        market = sum(lot.value for lot in lots)
        nav = cash_end + market
        error = abs(nav - (nav_after_open + close_move))
        if nav <= 0 or error > 1e-10 * max(1., nav):
            raise ArithmeticError(f'ACCOUNT_RECONCILIATION_FAILED {date} {error}')
        daily.append(dict(arm=arm, cost_bp=cost_bp, trade_date=date, market_regime=str(stage.raw_regimes[d]),
                          nav=nav, cash=cash_end, holdings_value=market, fee=fees, buy_notional=buy,
                          sell_notional=sell, positions=len(lots), stale_marks=missing_marks,
                          daily_return=nav / previous_nav - 1., two_way_turnover=(buy + sell) / previous_nav,
                          reconciliation_error=error, open_exposure_cap=cap,
                          open_invested_fraction=exposure / nav_after_open,
                          open_cap_residual_fraction=residual / nav_after_open,
                          budget_multiplier=signal.multiplier, budget_state=signal.state,
                          effective_new_ticket_fraction=base_ticket / previous_nav,
                          sigma20=signal.sigma20, micro_trim_fraction=micro_trim / nav_after_open,
                          micro_open_fraction=micro_exposure / nav_after_open if liquidity else None,
                          micro_residual_fraction=micro_residual / nav_after_open,
                          micro_blocked_lots=micro_blocked, rejected_open=open_rejections,
                          signal_date=day(d - 1) if d > stage.start else None, **audit))
        previous_nav = nav

        picks, top20 = ranks[d - stage.start]
        if d + 1 >= stage.stop:
            # Record the last close intent as a boundary, never as an opening order.
            trades.extend(dict(status='UNRESOLVED_ENTRY_BOUNDARY', entry_date=None, exit_date=None,
                               net_return=None, code=str(tape.codes[code])) for code in picks)
            break
        next_positions = slots[(slot + 1) % horizon]
        for lot in next_positions:
            if lot.due == d + 1 and buffer_allowed(stage, d, lot, top20):
                lot.due += horizon
                lot.extended = True
                extensions += 1
                lot.event.update(buffer_signal=date, buffer_deferred_exit=day(lot.due),
                                 status='UNRESOLVED_EXIT_PENDING' if lot.due < stage.stop
                                 else 'UNRESOLVED_HORIZON')
        signal = determine(arm, risk, d, stage.raw_regimes[d], daily)
        available_slots = SLOTS - sum(lot.due > d + 1 for lot in next_positions)
        pending = tuple(islice(enumerate(picks, 1), available_slots))
    return Book(daily, trades)
