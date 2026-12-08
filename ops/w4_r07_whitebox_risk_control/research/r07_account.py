"""Strict next-open position control for the frozen price-only whitebox."""

from dataclasses import dataclass
from itertools import islice
from math import isfinite

import numpy as np

from whitebox_account import Book, SLOTS

GATES = {
    'G1_BALANCED': {'R1': 1., 'R2': .75, 'R3': .5, 'R4': .5, 'R5': .25},
    'G2_DEFENSIVE': {'R1': 1., 'R2': .6, 'R3': .3, 'R4': .3, 'R5': 0.},
    'G3_DUALCORE_BUDGET': {'R1': .5, 'R2': .4, 'R3': .25, 'R4': .25, 'R5': .1},
}
DURATIONS = {'H10_BASE': 10, 'H15_SLOW': 15, 'H10_BUF20': 10}
GRID = {f'{gate}__{duration}': (gate, duration) for gate in GATES for duration in DURATIONS}
BASELINE = 'V4_DUALCORE'
BLEND = 'BLEND_50_50'
AUDIT_COUNTS = ('buffer_extensions', 'buffer_cap_trim_events', 'cap_trim_events',
                'blocked_expiry_lots', 'blocked_cap_lots', 'cap_breach_opens',
                'blocked_sell_freeze_opens')


@dataclass(slots=True)
class Position:
    code: int
    shares: float
    mark: float
    due: int
    slot: int
    entry: int
    rank: int
    event: dict
    extended: bool = False

    @property
    def value(self):
        return self.shares * self.mark


def positive(price):
    return isfinite(price) and price > 0.


def buffer_allowed(stage, d, lot, top20):
    flags = stage.legacy_limit
    code = lot.code
    return (not lot.extended and code in top20
            and flags.confirmed_bar[d, code] and not flags.known_suspended[d, code]
            and not flags.close_blocked[d, code] and not flags.close_unknown[d, code]
            and flags.limit_up_feature[d, code] == 0. and positive(stage.tape.close[d, code]))


def close_shares(lot, notional, cash, rate, date):
    full = notional >= lot.value
    if full:
        notional = lot.value
        lot.shares = 0.
    else:
        lot.shares -= notional / lot.mark
    fee = rate * notional
    cash[lot.slot] += notional - fee
    event = lot.event
    event['exit_notional'] += notional
    event['exit_fee'] += fee
    if full:
        event.update(exit_date=date, status='CLOSED',
                     net_return=(event['exit_notional'] - event['exit_fee'])
                     / (event['entry_notional'] + event['entry_fee']) - 1.)
    return notional, fee


def replay_control(stage, arm, cost_bp, ranks, *, hold_sessions=None, daily_cap_scale=None):
    gate, duration = GRID[arm]
    horizon = DURATIONS[duration] if hold_sessions is None else hold_sessions
    if horizon not in (5, 10, 15):
        raise ValueError('INVALID_HOLD_SESSIONS')
    if daily_cap_scale is not None and (
        len(daily_cap_scale) != len(ranks) or not np.isin(daily_cap_scale, (.5, 1.)).all()
    ):
        raise ValueError('INVALID_SIGNAL_DATE_CAP_SCALE')
    if cost_bp not in (60, 40) or len(ranks) != stage.stop - stage.start or not ranks:
        raise ValueError('R07_ACCOUNT_SCOPE_INVALID')
    tape = stage.tape
    day = lambda d: str(tape.days[d]) if d < stage.stop else None
    rate = cost_bp / 20_000
    cash = np.full(horizon, 1. / horizon)
    slots = [[] for _ in range(horizon)]
    daily, trades = [], []
    previous_nav = 1.
    pending = ()
    extensions = 0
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
        cap = GATES[gate][stage.raw_regimes[d - 1]] if d > stage.start else 0.
        if daily_cap_scale is not None and d > stage.start:
            cap *= daily_cap_scale[d - stage.start - 1]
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
        for positions in slots:
            positions[:] = [lot for lot in positions if lot.shares]
        base_ticket = min(previous_nav * cap / horizon / SLOTS, cash[slot] / SLOTS / (1. + rate))
        for rank, code in pending:
            price = tape.open[d, code]
            available = (cap * (nav_open - fees) - exposure) / (1. + cap * rate)
            budget = min(base_ticket, available)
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
            trades.append(event)
        nav_after_open = nav_open - fees
        breach = max(0., exposure - cap * nav_after_open)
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
                          open_cap_residual_fraction=residual / nav_after_open, **audit))
        previous_nav = nav

        picks, top20 = ranks[d - stage.start]
        if d + 1 >= stage.stop:
            # Record the last close intent as a boundary, never as an opening order.
            trades.extend(dict(status='UNRESOLVED_ENTRY_BOUNDARY', entry_date=None, exit_date=None,
                               net_return=None, code=str(tape.codes[code])) for code in picks)
            break
        next_positions = slots[(slot + 1) % horizon]
        if duration == 'H10_BUF20':
            for lot in next_positions:
                if lot.due == d + 1 and buffer_allowed(stage, d, lot, top20):
                    lot.due += horizon
                    lot.extended = True
                    extensions += 1
                    lot.event.update(buffer_signal=date, buffer_deferred_exit=day(lot.due),
                                     status='UNRESOLVED_EXIT_PENDING' if lot.due < stage.stop
                                     else 'UNRESOLVED_HORIZON')
        available_slots = SLOTS - sum(lot.due > d + 1 for lot in next_positions)
        pending = tuple(islice(enumerate(picks, 1), available_slots))
    return Book(daily, trades)


def blend(whitebox, baseline):
    daily = []
    previous_nav = 1.
    for left, right in zip(whitebox.daily, baseline.daily, strict=True):
        if left['trade_date'] != right['trade_date'] or left['cost_bp'] != right['cost_bp']:
            raise ValueError('BLEND_SLEEVE_AXIS_MISMATCH')
        summed = {key: .5 * (left[key] + right[key]) for key in (
            'nav', 'cash', 'holdings_value', 'fee', 'buy_notional', 'sell_notional', 'reconciliation_error')}
        nav = summed['nav']
        daily.append(dict(summed, arm=BLEND, cost_bp=left['cost_bp'], trade_date=left['trade_date'],
                          market_regime=left['market_regime'], positions=left['positions'] + right['positions'],
                          stale_marks=left['stale_marks'] + right['stale_marks'],
                          daily_return=nav / previous_nav - 1.,
                          two_way_turnover=(summed['buy_notional'] + summed['sell_notional']) / previous_nav))
        previous_nav = nav
    # Trade returns are scale-invariant. Pool the realized entry-lot returns of both sleeves.
    return Book(daily, whitebox.trades + baseline.trades)
