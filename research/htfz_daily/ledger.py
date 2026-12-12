"""One self-financing daily ledger, two queue-cut times. Whole lots only."""
import math
from collections import Counter
from dataclasses import dataclass, field

from .io import pd

FEES = {60: (.003, .003), 75: (.0045, .003)}
N = 10


def opening(v, i, day, buy):
    if not v.live[i, day] or (buy and v.resume[i, day]):
        return "HALT"
    if not v.ok[i, day]:
        return "INVALID_OPEN"
    if buy and v.lu[i, day]:
        return "LIMIT_UP"
    if not buy and v.ld[i, day]:
        return "LIMIT_DOWN"
    return "FILLED"


def slots(clock, held, sold):
    if clock not in ("R08", "R03") or not 0 <= sold <= held <= N:
        raise ValueError("bad clock or capacity")
    return N - held + (sold if clock == "R03" else 0)


@dataclass
class Lot:
    i: int
    anchor: int
    decision: int
    start: int
    rank: int
    kind: str
    entry: float
    mark: float
    qty: float
    cost: float
    due: int | None
    reason: str
    support: float | None
    buy_fee: float
    sell_fee: float = 0.
    halt_days: int = 0
    streak: int = 0
    long_halt: bool = False
    end: int = -1
    exit_price: float | None = None
    state: str = "OPEN_MTM"
    net: float | None = None
    pnl: dict = field(default_factory=dict)

    def change(self, d, price):
        self.pnl[d] = self.pnl.get(d, 0.) + (price - self.mark) * self.qty
        self.mark = price


class Book:
    def __init__(self, frame, policy, clock, bp, record=True):
        self.market, self.policy, self.clock, self.bp = frame, policy, clock, bp
        self.buy_fee, self.sell_fee = FEES[bp]
        self.record = record
        self.nav = self.cash = self.peak = 1.
        self.held, self.flags = {}, Counter()
        self.queue, self.lots, self.days, self.orders, self.candidates = [], [], [], [], []
        self.max_error = 0.

    def log(self, d, i, side, result, decision, rank):
        self.flags[side + "_" + result] += 1
        if self.record:
            self.orders.append((decision, d, i, rank, side, result))

    def sell(self, lot, d, price):
        assert d > lot.start and price > 0
        gross = lot.qty * price
        lot.sell_fee = gross * self.sell_fee
        proceeds = gross - lot.sell_fee
        self.cash += proceeds
        self.sales += gross
        self.fees += lot.sell_fee
        lot.end, lot.exit_price = d, price
        lot.state = "CLOSED"
        lot.net = proceeds / lot.cost - 1
        lot.pnl[d] -= lot.sell_fee
        assert abs(math.fsum(lot.pnl.values()) - (proceeds - lot.cost)) < 1e-11
        self.closed.add(lot.i)
        del self.held[lot.i]
        self.log(d, lot.i, "SELL", lot.state, lot.decision, lot.rank)

    def sell_open(self, d):
        v = self.market
        for i, lot in list(self.held.items()):
            live = v.live[i, d]
            lot.streak = 0 if live else lot.streak + 1
            lot.halt_days += int(not live)
            self.halts += int(not live)
            lot.long_halt |= bool(v.resume[i, d] or lot.streak >= 19)
            if lot.reason == "DELIST_UNSETTLED":
                continue
            if live and v.o[i, d] > 0:
                lot.change(d, float(v.o[i, d]))
            if lot.due is None or d < lot.due:
                continue
            status = opening(v, i, d, False)
            if status == "FILLED":
                self.sell(lot, d, lot.mark)
            else:
                self.log(d, i, "SELL", status, lot.decision, lot.rank)

    def buy_open(self, d, limit):
        v = self.market
        budget = (self.cash + sum(x.qty * x.mark for x in self.held.values())) / N
        for rank, (i, a, kind, (due, reason), support) in enumerate(self.queue, 1):
            if rank > limit:
                status = "NO_SLOT"
            elif self.cash <= 1e-15:
                status = "NO_CASH"
            else:
                status = opening(v, i, d, True)
            self.log(d, i, "BUY", status, d - 1, rank)
            if status != "FILLED":
                continue
            assert i not in self.held and i not in self.closed and len(self.held) < N
            allocation = min(self.cash, budget)
            gross = allocation / (1 + self.buy_fee)
            fee = allocation - gross
            price = float(v.o[i, d])
            assert price > 0 and allocation > 0
            self.cash -= allocation
            self.buys += gross
            self.fees += fee
            lot = Lot(i, a, d - 1, d, rank, kind, price, price, gross / price,
                      allocation, due, reason, support, fee, pnl={d: -fee})
            self.lots.append(lot)
            self.held[i] = lot

    def run(self):
        v = self.market
        for d in range(v.nd):
            before, start = self.cash, len(self.held)
            self.buys = self.sales = self.fees = 0.
            self.closed, self.halts = set(), 0
            prior = list(self.held.values())
            self.sell_open(d)
            capacity = slots(self.clock, start, len(self.closed))
            self.buy_open(d, capacity)
            for i, lot in list(self.held.items()):
                if lot.reason == "DELIST_UNSETTLED":
                    continue
                if v.live[i, d] and v.c[i, d] > 0:
                    lot.change(d, float(v.c[i, d]))
                if v.term[i] == d:
                    # A final quoted mark is not settled cash. Keep the inventory and slot.
                    lot.due, lot.reason = None, "DELIST_UNSETTLED"
                elif lot.due is None:
                    signal = self.policy.exit_at_close(lot, d)
                    if signal:
                        lot.due, lot.reason = d + 1, signal
            invested = sum(x.qty * x.mark for x in self.held.values())
            nav = self.cash + invested
            assert nav > 0 and self.cash >= -1e-13 and len(self.held) <= N
            delta = math.fsum(x.pnl.get(d, 0.) for x in prior)
            delta += math.fsum(x.pnl[d] for x in self.held.values() if x.start == d)
            error = max(abs(nav - self.nav - delta), abs(self.cash - before - self.sales + self.buys + self.fees))
            self.max_error = max(self.max_error, error)
            assert error < 1e-10 * max(nav, 1.)
            self.peak = max(nav, self.peak)
            self.days.append((v.dates[d], nav, self.cash / nav, len(self.held), 1 - nav / self.peak,
                              math.log(nav / self.nav), (self.buys + self.sales) / self.nav, self.fees,
                              self.halts, start, capacity))
            self.nav = nav
            cooldown = self.closed if self.clock == "R08" else set()
            self.queue = self.policy.offer(d, self.held, cooldown)
            if self.record:
                self.candidates.extend((d, i, rank, a) for rank, (i, a, *_) in enumerate(self.queue, 1))
        self.days = pd.DataFrame(self.days, columns="date nav cash_ratio positions drawdown logret turnover fees halted prior_slots_used buy_limit".split())
        assert abs(math.fsum(math.fsum(x.pnl.values()) for x in self.lots) - (self.nav - 1)) < 1e-10
        return self
