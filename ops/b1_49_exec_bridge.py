"""Research-only B1-49 order contract; no broker, network, fits, or data readers.

The adapter in b1_49_eval.py supplies the pinned legacy ranks and policies.
Missing execution evidence halts a replay with an unresolved order, not a zero
fill or a synthetic cash return. All input quotes are RAW execution-day prices.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal, ROUND_FLOOR
import math
from zoneinfo import ZoneInfo

import numpy as np


def dec(value):
    value = Decimal(str(value))
    if not value.is_finite():
        raise ValueError("NON_FINITE_DECIMAL")
    return value


class ExecutionEvidenceMissing(RuntimeError):
    """An identified unknown stops NAV publication, preserving its reservation."""

    def __init__(self, reason, *, order=None, ledger=None):
        self.reason = reason
        self.order = order
        self.ledger = ledger
        self.audit = {
            "status": "UNKNOWN", "reason": reason,
            "order_id": order.intent.order_id if order else None,
            "order_status": order.status if order else None,
            "filled_quantity": None if order is None or order.unresolved else order.filled,
            "cash_reserved": str(order.reserved) if order else None,
            "nav_publishable": False, "orders_sent": False,
        }
        super().__init__(reason)


def require(condition, reason):
    if not condition:
        raise ExecutionEvidenceMissing(reason)


def _aware(value):
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _sha256(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True)
class SessionRule:
    """Signed PIT metadata known by the order freeze; reference is ex-date aware."""

    session: int
    symbol: int
    reference_raw: Decimal
    lower_limit_raw: Decimal
    upper_limit_raw: Decimal
    known_at: datetime
    source_sha256: str
    tick: Decimal = Decimal("0.01")
    buy_unit: int = 100
    price_space: str = "RAW_EXECUTION_SESSION"
    st_asof: str = "UNKNOWN"
    eligible: bool | None = None
    inventory_action: str = "UNKNOWN"

    def validate(self, day, code, freeze):
        require(self.session == day and self.symbol == code, "RULE_IDENTITY_OR_SESSION_MISMATCH")
        require(_aware(self.known_at) and self.known_at <= freeze, "RULE_NOT_KNOWN_AT_FREEZE")
        require(self.price_space == "RAW_EXECUTION_SESSION", "MIXED_ADJUSTED_RAW_PRICE_SPACE")
        require(len(self.source_sha256) == 64 and all(x in "0123456789abcdef" for x in self.source_sha256),
                "RULE_SOURCE_HASH_MISSING")
        require(self.st_asof in ("NON_ST", "ST") and self.eligible is not None,
                "PIT_ST_OR_ELIGIBILITY_UNKNOWN")
        require(self.inventory_action in ("IDENTITY_VERIFIED", "SIGNED_ACTION_REQUIRED"),
                "CORPORATE_ACTION_STATUS_UNKNOWN")
        require(dec(self.reference_raw) > 0 and dec(self.tick) > 0
                and type(self.buy_unit) is int and self.buy_unit > 0,
                "INVALID_PRICE_OR_LOT_UNIT")
        require(dec(self.lower_limit_raw) > 0 and dec(self.upper_limit_raw) >= dec(self.lower_limit_raw),
                "INVALID_PIT_PRICE_BAND")


@dataclass(frozen=True)
class OpenEvidence:
    session: int
    symbol: int
    raw_price: Decimal
    source_kind: str
    timestamp: datetime
    source_sha256: str
    price_taking_capacity: int | None = None


@dataclass(frozen=True)
class CancelEvidence:
    confirmed_at: datetime
    cumulative_fill_quantity: int
    terminal_state: str
    source_sha256: str
    order_id: str | None = None
    session: int | None = None
    symbol: int | None = None


@dataclass(frozen=True)
class FrozenIntent:
    order_id: str
    account: tuple[int, int]
    symbol: int
    session: int
    side: str
    quantity: int
    limit_raw: Decimal
    frozen_at: datetime
    auction_cutoff: datetime
    signal_session: int
    source_row: int
    lot_id: str | None = None
    trade_date: int | None = None
    lower_limit_raw: Decimal | None = None
    upper_limit_raw: Decimal | None = None
    signal_known_at: datetime | None = None


@dataclass
class OrderState:
    intent: FrozenIntent
    reserved: Decimal
    status: str = "ACTIVE"
    filled: int = 0
    unresolved: bool = False


@dataclass
class Position:
    lot_id: str
    account: tuple[int, int]
    row: int
    code: int
    signal_idx: int
    entry_idx: int
    entry: Decimal
    quantity: int
    budget: Decimal
    target_day: int
    current_mark: Decimal
    retained_sessions: int = 0
    early: bool = False
    wait_open: bool = False
    close_reason: str = "FIXED_OPEN"


class Ledger:
    """One central reservation ledger; each unit of cash has exactly one owner."""

    def __init__(self, balances, fee_rate):
        self.cash = {k: dec(v) for k, v in balances.items()}
        self.fee_rate = dec(fee_rate)
        self.orders: dict[str, OrderState] = {}
        self.positions: dict[str, Position] = {}
        self.locked: list[tuple[tuple[int, int], Decimal, int]] = []
        self.cash_flows = []
        self.auction_used = Counter()
        self.initial_cash = sum(self.cash.values(), Decimal(0))
        self.last_event_at = None

    def available(self, account):
        return self.cash[account] - sum((o.reserved for o in self.orders.values()
                                       if o.intent.account == account), Decimal(0))

    def reserve(self, intent):
        require(intent.order_id not in self.orders, "DUPLICATE_ORDER_ID")
        require(intent.side in ("BUY", "SELL") and type(intent.quantity) is int
                and intent.quantity > 0, "INVALID_ORDER")
        require(_aware(intent.frozen_at) and _aware(intent.auction_cutoff)
                and intent.frozen_at < intent.auction_cutoff, "ORDER_NOT_FROZEN_BEFORE_AUCTION")
        local_cutoff = intent.auction_cutoff.astimezone(ZoneInfo("Asia/Shanghai"))
        require(intent.trade_date == int(local_cutoff.strftime("%Y%m%d"))
                and local_cutoff.time().replace(tzinfo=None) == time(9, 25),
                "ORDER_CALENDAR_OR_AUCTION_CUTOFF_MISMATCH")
        require(intent.lower_limit_raw is not None and intent.upper_limit_raw is not None
                and dec(intent.lower_limit_raw) <= intent.limit_raw <= dec(intent.upper_limit_raw),
                "ORDER_PIT_BAND_MISSING_OR_INVALID")
        require(intent.signal_session < intent.session, "SAME_SESSION_SIGNAL_LOOKAHEAD")
        require(_aware(intent.signal_known_at) and intent.signal_known_at <= intent.frozen_at,
                "SIGNAL_NOT_KNOWN_AT_ORDER_FREEZE")
        require(self.last_event_at is None or intent.frozen_at >= self.last_event_at,
                "ORDER_BACKDATED_AFTER_OBSERVED_EXECUTION")
        amount = Decimal(0)
        if intent.side == "BUY":
            amount = intent.limit_raw * intent.quantity * (1 + self.fee_rate)
            require(self.available(intent.account) >= amount, "PREOPEN_CASH_UNAVAILABLE")
        else:
            require(intent.lot_id in self.positions, "SELL_LOT_MISSING")
            lot = self.positions[intent.lot_id]
            require(lot.account == intent.account and lot.code == intent.symbol,
                    "SELL_LOT_OWNERSHIP_MISMATCH")
            require(lot.entry_idx < intent.session, "T_PLUS_1_INVENTORY_LOCK")
            require(intent.quantity == lot.quantity, "FULL_LOT_SELL_ONLY")
            already = sum(o.intent.quantity - o.filled for o in self.orders.values()
                          if o.intent.side == "SELL" and o.intent.lot_id == intent.lot_id
                          and o.status not in ("FILLED", "CANCELLED"))
            require(already + intent.quantity <= lot.quantity, "DOUBLE_RESERVED_INVENTORY")
        state = OrderState(intent, amount)
        self.orders[intent.order_id] = state
        self.check()
        return state

    def unknown(self, state, reason):
        state.unresolved = True
        if state.status != "ACTIVE":
            state.status = "UNKNOWN"
        raise ExecutionEvidenceMissing(reason, order=state, ledger=self)

    def check(self):
        require(all(x >= 0 for x in self.cash.values()), "NEGATIVE_CASH")
        require(all(self.available(a) >= 0 for a in self.cash), "OVER_RESERVED_CASH")
        expected = self.initial_cash + sum((x[1] for x in self.cash_flows), Decimal(0))
        actual = sum(self.cash.values(), Decimal(0)) + sum((x[1] for x in self.locked), Decimal(0))
        require(actual == expected, "CASH_CONSERVATION_BROKEN")

    def cancel(self, order_id, proof, not_before):
        state = self.orders[order_id]
        if state.status != "ACTIVE" or state.unresolved:
            raise ExecutionEvidenceMissing("CANCEL_TERMINAL_OR_UNRESOLVED_ORDER", order=state, ledger=self)
        it = state.intent
        if (not isinstance(proof, CancelEvidence) or not _aware(proof.confirmed_at)
                or proof.confirmed_at < not_before or proof.terminal_state != "CANCELLED"
                or proof.cumulative_fill_quantity != state.filled
                or not _sha256(proof.source_sha256)
                or (proof.order_id, proof.session, proof.symbol) != (it.order_id, it.session, it.symbol)):
            self.unknown(state, "CANCEL_OR_CUMULATIVE_FILL_UNCONFIRMED")
        local = proof.confirmed_at.astimezone(ZoneInfo("Asia/Shanghai"))
        prior = not_before.astimezone(ZoneInfo("Asia/Shanghai"))
        if (local.date() != prior.date() or not (time(9, 30) <= local.time().replace(tzinfo=None) <= time(11, 30)
                or time(13) <= local.time().replace(tzinfo=None) < time(14, 57))):
            self.unknown(state, "CANCEL_ACK_OUTSIDE_LEGAL_CONTINUOUS_SESSION")
        state.status = "CANCELLED"
        state.reserved = Decimal(0)
        state.unresolved = False
        self.last_event_at = max(self.last_event_at or proof.confirmed_at, proof.confirmed_at)
        self.check()

    def auction(self, order_id, quote, *, horizon, cancel_proof=None, early_lock=False):
        state = self.orders[order_id]
        it = state.intent
        if state.status != "ACTIVE" or state.filled != 0 or state.unresolved:
            raise ExecutionEvidenceMissing("ORDER_TERMINAL_OR_UNRESOLVED", order=state, ledger=self)
        if not isinstance(quote, OpenEvidence):
            self.unknown(state, "OPENING_EVIDENCE_MISSING")
        if quote.session != it.session or quote.symbol != it.symbol:
            self.unknown(state, "OPENING_IDENTITY_MISMATCH")
        if (quote.source_kind != "OPENING_AUCTION" or not _aware(quote.timestamp)
                or quote.timestamp != it.auction_cutoff or not _sha256(quote.source_sha256)):
            self.unknown(state, "DAILY_OPEN_IS_NOT_VERIFIED_AUCTION")
        price = dec(quote.raw_price)
        if price <= 0:
            self.unknown(state, "INVALID_OPEN_PRICE")
        if not dec(it.lower_limit_raw) <= price <= dec(it.upper_limit_raw):
            self.unknown(state, "OPEN_PRICE_OUTSIDE_PIT_BAND")
        self.last_event_at = max(self.last_event_at or quote.timestamp, quote.timestamp)
        if price == it.limit_raw:
            self.unknown(state, "AT_LIMIT_QUEUE_FILL_UNKNOWN")
        crosses = price < it.limit_raw if it.side == "BUY" else price > it.limit_raw
        if not crosses:
            # A normal DAY limit order is still live after a missed opening.
            # It cannot be converted to cash-without-exposure without a receipt.
            if cancel_proof is None:
                self.unknown(state, "MISSED_AUCTION_DAY_ORDER_STILL_ACTIVE")
            self.cancel(order_id, cancel_proof, quote.timestamp)
            return None
        auction_key = (it.symbol, it.session)
        if (quote.price_taking_capacity is None
                or quote.price_taking_capacity < it.quantity + self.auction_used[auction_key]):
            self.unknown(state, "AUCTION_CAPACITY_OR_PRICE_TAKING_ASSUMPTION_MISSING")
        self.auction_used[auction_key] += it.quantity
        notional = price * it.quantity
        fee = notional * self.fee_rate
        if it.side == "BUY":
            self.cash[it.account] -= notional + fee
            self.cash_flows.append((it.order_id, -notional - fee))
            pos = Position(it.order_id, it.account, it.source_row, it.symbol, it.signal_session,
                           it.session, price, it.quantity, notional + fee,
                           it.signal_session + horizon, notional)
            self.positions[pos.lot_id] = pos
        else:
            pos = self.positions[it.lot_id]
            proceeds = notional - fee
            self.cash_flows.append((it.order_id, proceeds))
            if early_lock:
                self.locked.append((it.account, proceeds, it.session))
            else:
                self.cash[it.account] += proceeds
            del self.positions[it.lot_id]
        state.reserved = Decimal(0)
        state.status = "FILLED"
        state.filled = it.quantity
        self.check()
        return {"position": pos, "notional": notional, "fee": fee,
                "proceeds": notional - fee if it.side == "SELL" else None,
                "fill_status": "SIMULATED_PRICE_TAKING_AUCTION"}


@dataclass
class ExecutionBundle:
    rules: dict[tuple[int, int], SessionRule]
    opening: dict[tuple[int, int], OpenEvidence]
    raw_close: dict[tuple[int, int], Decimal]
    freeze_time: dict[int, datetime]
    auction_cutoff: dict[int, datetime]
    signal_known_at: dict[int, datetime] = field(default_factory=dict)
    cancellations: dict[str, CancelEvidence] = field(default_factory=dict)
    evidence_id: str = ""
    price_taking_assumption: bool = False
    research_only: bool = True
    orders_sent: bool = False

    def rule(self, code, day, trade_date=None):
        require(day in self.freeze_time and day in self.auction_cutoff, "ORDER_TIMESTAMPS_MISSING")
        freeze, cutoff = self.freeze_time[day], self.auction_cutoff[day]
        require(_aware(freeze) and _aware(cutoff) and freeze < cutoff, "INVALID_FREEZE_CUTOFF")
        local_cutoff = cutoff.astimezone(ZoneInfo("Asia/Shanghai"))
        require(trade_date is not None and int(local_cutoff.strftime("%Y%m%d")) == int(trade_date)
                and local_cutoff.time().replace(tzinfo=None) == time(9, 25),
                "BUNDLE_CALENDAR_OR_AUCTION_CUTOFF_MISMATCH")
        require((code, day) in self.rules, "PIT_EXECUTION_RULES_MISSING")
        rule = self.rules[code, day]
        rule.validate(day, code, freeze)
        return rule

    def mark(self, code, day):
        require((code, day) in self.raw_close, "RAW_CLOSE_MARK_MISSING")
        value = dec(self.raw_close[code, day])
        require(value > 0, "INVALID_RAW_CLOSE_MARK")
        return value


def _limit(rule, side):
    if side == "SELL":
        return dec(rule.lower_limit_raw)
    ceiling = min(dec(rule.reference_raw) * Decimal("1.02"), dec(rule.upper_limit_raw))
    limit = (ceiling / dec(rule.tick)).to_integral_value(rounding=ROUND_FLOOR) * dec(rule.tick)
    require(limit >= dec(rule.lower_limit_raw), "BUY_CAP_OUTSIDE_PIT_BAND")
    return limit


def _quantity(quota, limit, side, unit):
    count = int((quota / (limit * (1 + side))).to_integral_value(rounding=ROUND_FLOOR))
    return count // unit * unit


def replay(*, data, ranks, policy, days, arm, horizon, fee, bundle, frozen, a4_stress=None):
    """Common execution for the five new arms plus the A4 execution bridge.

    No scoring/indicator computation is present here. Ranks, market states,
    NTB cutoff and age cap come directly from the pinned original module.
    """
    allowed = ("A4_EXEC_BRIDGE", "S0_STATIC_50_50", "A5", "A6", "A7_NO_SA", "A7_WITH_SA")
    require(arm in allowed and horizon in (3, 5) and fee in (40, 60), "STRICT_REPLAY_SCOPE")
    require(bundle.research_only and not bundle.orders_sent, "RESEARCH_BOUNDARY")
    require(bundle.evidence_id and bundle.price_taking_assumption, "EXECUTION_BUNDLE_NOT_PREREGISTERED")
    days = np.asarray(days, dtype=int)
    require(len(days) >= 1 and len(ranks) == len(days) and np.all(np.diff(days) == 1), "TRADING_SESSION_AXIS")
    require(len(set(map(int, data["calendar"][days]))) == len(days), "DUPLICATE_CALENDAR_SESSION")
    require(np.all(np.diff(data["calendar"][days]) > 0), "NON_MONOTONIC_TRADING_CALENDAR")
    static = arm == "S0_STATIC_50_50"
    bridge = arm == "A4_EXEC_BRIDGE"
    caps = arm in ("A6", "A7_NO_SA", "A7_WITH_SA")
    initial_state = int(policy.state[days[0]])
    require(initial_state in (0, 1), "INITIAL_ENGINE_UNKNOWN")
    side = Decimal(fee) / Decimal(20000)
    initial = dec(frozen.INITIAL)
    funded = [(b, s) for b in (0, 1) for s in range(horizon) if static or b == initial_state]
    each = (initial / len(funded)).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    balances = {(b, s): each if (b, s) in funded else Decimal(0)
                for b in (0, 1) for s in range(horizon)}
    balances[funded[0]] += initial - sum(balances.values(), Decimal(0))
    ledger = Ledger(balances, side)
    n = len(days)
    nav, buy, sell, paid, exposure = (np.zeros(n) for _ in range(5))
    filled = np.zeros(n, dtype=int)
    attempted = np.zeros(n, dtype=bool)
    records, successes, order_audit = [], [], []
    rejected = Counter()
    previous_active = initial_state
    transfers = Decimal(0)
    ntb = np.zeros(n, dtype=int)

    for local, day in enumerate(map(int, days)):
        prior = local - 1
        sleeve = prior % horizon
        active = int(policy.state[day - 1]) if local else initial_state
        require(active in (0, 1), "ENGINE_STATE_UNKNOWN")
        if bridge and local:
            breadth = float(data["market"][day - 1, 2])
            require(math.isfinite(breadth), "A4_SIGNAL_STATE_UNKNOWN")
            active = int(breadth >= frozen.BEAR)
        if local:
            kept = []
            for account, amount, released in ledger.locked:
                if account[1] == sleeve and released < day:
                    ledger.cash[account] += amount
                else:
                    kept.append((account, amount, released))
            ledger.locked = kept
        if not static:
            for s in range(horizon):
                inactive = (1 - active, s)
                require(not any(o.reserved for o in ledger.orders.values() if o.intent.account == inactive),
                        "CANNOT_ROUTE_RESERVED_CASH")
                moved = ledger.cash[inactive]
                ledger.cash[active, s] += moved
                ledger.cash[inactive] = Decimal(0)
                transfers += moved
        previous_active = active
        ledger.check()

        # Ex-date order prices may use a verified new reference. A held share
        # transformation needs its own signed inventory/cash projection; never
        # apply a revised adjusted price series to an unchanged share count.
        for pos in ledger.positions.values():
            rule = bundle.rule(pos.code, day, int(data["calendar"][day]))
            require(rule.inventory_action == "IDENTITY_VERIFIED", "HELD_CORPORATE_ACTION_LEDGER_REQUIRED")

        intents = []
        # PREOPEN: freeze all orders before *any* quote or sell receipt is used.
        if local:
            signal_date = int(data["calendar"][day - 1])
            signal_close = datetime.strptime(str(signal_date), "%Y%m%d").replace(
                hour=15, tzinfo=ZoneInfo("Asia/Shanghai"))
            known = bundle.signal_known_at.get(day - 1)
            require(_aware(known) and signal_close <= known <= bundle.freeze_time.get(day, signal_close),
                    "SIGNAL_CLOSE_OR_AVAILABLE_AT_AFTER_FREEZE")
            attempted[prior] = True
            for b in ((0, 1) if static else (active,)):
                combined = [p for p in ledger.positions.values() if p.account[1] == sleeve
                            and (not static or p.account[0] == b)]
                held = {p.code for p in combined}
                desired = 2 if bridge and bool(a4_stress[prior]) else 5
                capacity = min(5 - len(combined), desired)
                selected = list(ranks[prior][b].picks[:desired])
                chosen = [int(r) for r in selected if int(data["code"][r]) not in held][:max(0, capacity)]
                budget = ledger.available((b, sleeve))
                if bridge and desired == 2:
                    budget *= Decimal("0.5")
                if caps:
                    target = dec(policy.cap[day - 1]) / 100
                    equity = sum((p.current_mark for p in ledger.positions.values()), Decimal(0))
                    all_cash = sum(ledger.cash.values(), Decimal(0)) + sum((v for _, v, _ in ledger.locked), Decimal(0))
                    sleeve_equity = sum((p.current_mark for p in combined), Decimal(0))
                    sleeve_cash = sum((v for (engine, s), v in ledger.cash.items() if s == sleeve), Decimal(0))
                    sleeve_cash += sum((v for (_, s), v, _ in ledger.locked if s == sleeve), Decimal(0))
                    allowance = min((equity + all_cash) * target - equity,
                                    (sleeve_equity + sleeve_cash) * target - sleeve_equity)
                    budget = max(Decimal(0), min(budget, allowance * (1 + side) / (1 + target * side)))
                quota = budget / capacity if capacity > 0 else Decimal(0)
                for row in chosen:
                    require(0 <= row < len(data["signal"]) and int(data["signal"][row]) == day - 1,
                            "SOURCE_ROW_SIGNAL_SESSION_MISMATCH")
                    code = int(data["code"][row])
                    rule = bundle.rule(code, day, int(data["calendar"][day]))
                    if rule.eligible is False:
                        rejected["PIT_INELIGIBLE"] += 1
                        continue
                    limit = _limit(rule, "BUY")
                    quantity = _quantity(quota, limit, side, rule.buy_unit)
                    if quantity == 0:
                        rejected["INSUFFICIENT_PREOPEN_CASH_OR_LOT"] += 1
                        continue
                    oid = f"{arm}:{day}:{b}:{sleeve}:{row}:BUY"
                    it = FrozenIntent(oid, (b, sleeve), code, day, "BUY", quantity, limit,
                                      bundle.freeze_time[day], bundle.auction_cutoff[day], day - 1, row,
                                      trade_date=int(data["calendar"][day]),
                                      lower_limit_raw=dec(rule.lower_limit_raw), upper_limit_raw=dec(rule.upper_limit_raw),
                                      signal_known_at=known)
                    ledger.reserve(it)
                    intents.append(it)

        for pos in list(ledger.positions.values()):
            if day <= pos.entry_idx:
                continue
            if not pos.wait_open:
                if day != pos.target_day:
                    continue
                rank = ranks[prior][pos.account[0]] if local else None
                if (day < pos.signal_idx + frozen.HOLD_CAP and rank is not None
                        and rank.rank_of(pos.code) >= frozen.NTB_KEEP):
                    pos.retained_sessions += 1
                    pos.target_day += 1
                    ntb[local] += 1
                    continue
                pos.wait_open = True
            rule = bundle.rule(pos.code, day, int(data["calendar"][day]))
            oid = f"{arm}:{day}:{pos.lot_id}:SELL"
            it = FrozenIntent(oid, pos.account, pos.code, day, "SELL", pos.quantity,
                              _limit(rule, "SELL"), bundle.freeze_time[day], bundle.auction_cutoff[day],
                              day - 1, pos.row, pos.lot_id, trade_date=int(data["calendar"][day]),
                              lower_limit_raw=dec(rule.lower_limit_raw), upper_limit_raw=dec(rule.upper_limit_raw),
                              signal_known_at=bundle.signal_known_at.get(day - 1))
            ledger.reserve(it)
            intents.append(it)

        # All quantity/budget decisions are already immutable. Processing sell
        # outcomes before buy outcomes cannot increase any frozen buy quantity.
        for it in intents:
            state = ledger.orders[it.order_id]
            pos = ledger.positions.get(it.lot_id)
            result = ledger.auction(it.order_id, bundle.opening.get((it.symbol, day)), horizon=horizon,
                                    cancel_proof=bundle.cancellations.get(it.order_id),
                                    early_lock=bool(pos and pos.early))
            order_audit.append({"order_id": it.order_id, "session": day, "side": it.side,
                                "quantity_frozen": it.quantity, "limit_raw": str(it.limit_raw),
                                "frozen_at": it.frozen_at.isoformat(), "status": state.status,
                                "filled_quantity": state.filled, "cash_reserved": str(state.reserved)})
            if result is None:
                rejected["MISSED_AUCTION_CANCEL_CONFIRMED"] += 1
                continue
            paid[local] += float(result["fee"])
            if it.side == "BUY":
                buy[local] += float(result["notional"])
                filled[prior] += 1
                successes.append((it.source_row, day - 1))
            else:
                sell[local] += float(result["notional"])
                p = result["position"]
                received = result["proceeds"]
                records.append((p.row, p.signal_idx, p.entry_idx, day, float(p.budget),
                                float(received / p.budget - 1), None, float(result["fee"]),
                                p.close_reason, p.retained_sessions))

        for pos in ledger.positions.values():
            if day == pos.entry_idx:
                trigger = data["early_trigger"][pos.row]
                require(isinstance(trigger, (bool, np.bool_)) or trigger in (0, 1), "EARLY_TRIGGER_UNKNOWN")
                if bool(trigger):
                    pos.early = True
                    pos.wait_open = True
                    pos.close_reason = "BREAK_SIGNAL_LOW"
            pos.current_mark = pos.quantity * bundle.mark(pos.code, day)
        equity = sum((p.current_mark for p in ledger.positions.values()), Decimal(0))
        cash_total = sum(ledger.cash.values(), Decimal(0)) + sum((v for _, v, _ in ledger.locked), Decimal(0))
        nav[local] = float(equity + cash_total)
        exposure[local] = float(equity / (equity + cash_total))
        ledger.check()
    coverage = np.array([len(p[int(policy.state[d])].picks) if not static else min(map(lambda x: len(x.picks), p))
                         for d, p in zip(days, ranks, strict=True)])
    return {"daily": nav / np.r_[float(initial), nav[:-1]] - 1, "nav": nav,
            "buy": buy, "sell": sell, "paid": paid, "filled": filled, "attempted": attempted,
            "recorded": records, "successful": successes, "radar_counts": coverage,
            "order_targets": np.full(n, 5), "ntb": ntb, "first": int(days[0]),
            "close_exposure": exposure, "orders": order_audit,
            "ledger": {"initial_total": float(initial), "final_total_nav": float(nav[-1]),
                       "same_sleeve_cash_routed": float(transfers),
                       "fees_paid": float(paid.sum()), "rejection_reasons": dict(rejected),
                       "unknown_fills": 0, "integer_quantities": True,
                       "all_buy_cash_reserved_before_auction": True,
                       "original_hold_cap": frozen.HOLD_CAP,
                       "projection_id": bundle.evidence_id, "orders_sent": False,
                       "execution_status": "SIMULATED_PRICE_TAKING_AUCTION",
                       "final_cash": {str(k): str(v) for k, v in ledger.cash.items()}}}
