"""Fixed ACT-088-GO ablation gates and fixed-horizon mechanical book."""
from collections import Counter
from dataclasses import dataclass
from datetime import date
from math import ceil, fsum, nextafter
import hashlib
import json

import numpy as np

from bound_data import HORIZON, UNKNOWN, rank_key
from golden import TACTICS

INITIAL = 1_000_000.0
SLOTS = 10
SLOTS_PER_L2 = 3
MIN_AMPLITUDE = .022
MAX_LEG_RATIO = .85
COOLDOWN = 10
R2_HIGH_THRESHOLD = .554590
PULLBACK_MASK = sum(1 << j for j, k in enumerate(TACTICS) if k.startswith(("T01", "T03", "T06")))
ARMS = {
    "V4.1-BASE": (False, False),
    "V4.2-IND": (True, False),
    "V4.2-QGQM": (False, True),
    "V4.2-COMBO": (True, True),
}
COSTS = {20: (.0005, .0015), 40: (.001, .003)}


@dataclass(slots=True)
class Position:
    d: int
    units: float
    basis: float
    entry: float
    mark: float


def net_ratio(ratio, fees):
    buy, sell = fees
    return ratio * (1.0 - sell) / (1.0 + buy) - 1.0


def shortlist(batch, d, active, prices, mapping, last_selected, ind, qgqm, rejected):
    """Close D order plan. The next opening is never inspected here."""
    eligible = []
    for order in batch:
        _, code, mask, tight = order
        if code in active:
            rejected["ALREADY_HELD"] += 1
            continue
        q = prices[code]
        if ind and not (q["amplitude"][d] >= MIN_AMPLITUDE):
            rejected["AMPLITUDE_BELOW_OR_UNKNOWN"] += 1
            continue
        if qgqm:
            if q["s1_recent"][d] or not q["qgqm_known"][d]:
                rejected["RECENT_S1_OR_UNKNOWN"] += 1
                continue
            if d - last_selected.get(code, -100) <= COOLDOWN:
                rejected["COOLDOWN"] += 1
                continue
            if mask & PULLBACK_MASK and not (q["leg"][d] <= MAX_LEG_RATIO):
                mask &= ~PULLBACK_MASK
                rejected["PULLBACK_TAG_PRUNED"] += 1
                if not mask:
                    rejected["LEG_RATIO_OR_UNKNOWN"] += 1
                    continue
        eligible.append((d, code, mask, tight))
    eligible.sort(key=rank_key)
    names = Counter(mapping.get(c, UNKNOWN) for c in active)
    chosen = []
    slots = SLOTS - len(active)
    for order in eligible:
        if len(chosen) >= slots:
            break
        l2 = mapping.get(order[1], UNKNOWN)
        if ind and names[l2] >= SLOTS_PER_L2:
            rejected["L2_THREE_SLOT_CAP"] += 1
            continue
        names[l2] += 1
        chosen.append(order)
    return chosen


def exposure(positions, mapping, nav, marks):
    counts = Counter(mapping.get(c, UNKNOWN) for c in positions)
    vals = Counter()
    for c, p in positions.items():
        vals[mapping.get(c, UNKNOWN)] += p.units * marks[c]
    l2 = min(counts, key=lambda k: (-counts[k], k), default=None)
    mark_l2 = min(vals, key=lambda k: (-vals[k], k), default=None)
    return (counts[l2], l2, vals[mark_l2]/nav, mark_l2, counts[UNKNOWN])


def run_book(name, bp, days, breadth, candidates, prices, mapping):
    ind, qgqm = ARMS[name]
    buy_fee, sell_fee = fees = COSTS[bp]
    cash = INITIAL
    realized = 0.0
    positions = {}
    last_selected = {}
    orders = []
    attempts = Counter()
    rejected = Counter()
    daily = []
    closed, fills, selected_per_day, bought_per_d = [], [], [], Counter()
    trade_days_deferred = 0
    decision_hash = hashlib.sha256()
    n = len(days)
    largest_identity_error = 0.
    for d, _ in enumerate(days):
        opening_marks = {c: prices[c]["open"][d] if prices[c]["good"][d] else p.mark for c, p in positions.items()}
        opening_nav = cash + fsum(positions[c].units * x for c, x in opening_marks.items())
        target = opening_nav / SLOTS
        for signal, code, _, _ in orders:
            q = prices[code]
            attempts["ORDERS_ATTEMPTED"] += 1
            if signal+1 != d or code in positions or len(positions) >= SLOTS:
                raise ValueError("opening order violates frozen chronology or capacity")
            if not q["buy"][d]:
                if q["one_price_up"][d]:
                    attempts["ONE_PRICE_UP_BUY_BLOCK"] += 1
                else:
                    attempts["OPEN_UNOBSERVED_OR_INELIGIBLE"] += 1
                continue
            if cash <= 1e-8:
                attempts["NO_SPENDABLE_CASH"] += 1
                continue
            entry = float(q["open"][d])
            gross = min(target, cash/(1.0+buy_fee))
            if gross + gross*buy_fee > cash:
                gross = nextafter(gross, 0.)
            basis = gross + gross*buy_fee
            cash -= basis
            positions[code] = Position(signal, gross/entry, basis, entry, entry)
            opening_marks[code] = entry
            bought_per_d[signal] += 1
            attempts["BOUGHT"] += 1
            fills.append((signal, code, entry))
        start_nav = cash + fsum(positions[c].units * x for c, x in opening_marks.items())
        at_open = exposure(positions, mapping, start_nav, opening_marks)
        for c in sorted(tuple(positions)):
            p = positions[c]
            q = prices[c]
            if d < p.d + HORIZON:
                continue
            if not q["sell"][d]:
                attempts["CLOSE_RETRY_NEEDED"] += 1
                continue
            close = float(q["close"][d])
            proceeds = p.units * close * (1.0-sell_fee)
            cash += proceeds
            realized += proceeds - p.basis
            delay = d - p.d - HORIZON
            trade_days_deferred += delay
            attempts["CLOSED_DELAYED"] += int(delay > 0)
            closed.append((p.d, d, proceeds / p.basis - 1.0))
            del positions[c]
        for c, p in positions.items():
            q = prices[c]
            if q["good"][d]:
                p.mark = float(q["close"][d])
        marked = fsum(p.units*p.mark for p in positions.values())
        unrealized = fsum(p.units*p.mark-p.basis for p in positions.values())
        close_nav = cash + marked
        err = abs(close_nav - (INITIAL + realized + unrealized))
        largest_identity_error = max(largest_identity_error, err)
        if not (cash >= -1e-7 and 0 < close_nav and err < 1e-5):
            raise ValueError("self-financing NAV or cash invariant violated")
        at_close = exposure(positions, mapping, close_nav, {c: p.mark for c,p in positions.items()})
        if ind and max(at_open[0], at_close[0]) > SLOTS_PER_L2:
            raise ValueError("physical L2 slot cap violated")
        slots = at_open if at_open[0] >= at_close[0] else at_close
        weight = at_open if at_open[2] >= at_close[2] else at_close
        daily.append((close_nav, slots[0], slots[1], weight[2], weight[3], max(at_open[4], at_close[4]), len(positions)))
        orders = []
        if d < n-1 and breadth[d] < R2_HIGH_THRESHOLD:
            orders = shortlist(candidates[d], d, positions, prices, mapping, last_selected, ind, qgqm, rejected)
        for order in orders:
            code = order[1]
            if qgqm and code in last_selected and d-last_selected[code] <= COOLDOWN:
                raise ValueError("shortlist violated own causal cooldown")
            last_selected[code] = d
        selected_per_day.append(len(orders))
        decision_hash.update(json.dumps(orders, separators=(",", ":")).encode() + b"\n")
    if attempts["BOUGHT"] != len(closed)+len(positions):
        raise ValueError("opening fills and terminal inventory do not reconcile")
    nominal = [[] for _ in days]
    for signal, code, entry in fills:
        expiry = signal + HORIZON
        if expiry >= n:
            attempts["BOUGHT_RIGHT_CENSORED"] += 1
        elif prices[code]["sell"][expiry]:
            nominal[signal].append((code, float(net_ratio(prices[code]["close"][expiry] / entry, fees))))
        else:
            attempts["BOUGHT_NOMINAL_EXIT_UNAVAILABLE"] += 1
    if attempts["BOUGHT"] != sum(map(len, nominal))+attempts["BOUGHT_RIGHT_CENSORED"]+attempts["BOUGHT_NOMINAL_EXIT_UNAVAILABLE"]:
        raise ValueError("nominal return outcomes do not reconcile")
    if attempts["ORDERS_ATTEMPTED"] != sum(selected_per_day):
        raise ValueError("shortlist and actual opening attempts do not reconcile")
    return dict(daily=daily, nominal=nominal, closed=closed, bought_per_d=bought_per_d,
                attempts=dict(attempts), rejected=dict(rejected), selected_per_day=selected_per_day,
                largest_cash_identity_error=largest_identity_error,
                closing_inventory_count=len(positions), delayed_total_sessions=trade_days_deferred,
                shortlist_sha256=decision_hash.hexdigest())


def es05(values):
    m = len(values)
    if not m:
        return None
    a = np.asarray(values)
    k = ceil(.05*m)
    return float(np.mean(np.partition(a, k-1)[:k]))


def summarize(result, days, bench, bp, first):
    start = days.index(first)
    matched = [(d, fsum(v for _,v in rr)/len(rr), float(bench[d]))
               for d, rr in enumerate(result["nominal"]) if d >= start and rr]
    if not matched or any(not np.isfinite(b) for _,_,b in matched):
        raise ValueError("signal dates lack paired all-A benchmark")
    at = np.array([(x,y) for _,x,y in matched])
    trades = [v for rr in result["nominal"][start:] for _,v in rr]
    av = np.asarray([x[0] for x in result["daily"][start:]])
    base_nav = INITIAL if start == 0 else result["daily"][start-1][0]
    calendar_years = (date.fromisoformat(str(days[-1])) - date.fromisoformat(str(days[start]))).days / 365.2425
    with_anchor = np.r_[base_nav,av]
    drawdown = 1 - with_anchor / np.maximum.accumulate(with_anchor)
    slot_i = max(range(start, len(days)), key=lambda i: result["daily"][i][1])
    equity_i = max(range(start, len(days)), key=lambda i: result["daily"][i][3])
    latest_slots, latest_mark = result["daily"][slot_i], result["daily"][equity_i]
    sale_returns = [v for d, _, v in result["closed"] if d >= start]
    selected = result["selected_per_day"][start:]
    buy = sum(y for d,y in result["bought_per_d"].items() if d>=start)
    bought_right = sum(y for d,y in result["bought_per_d"].items() if d>=len(days)-HORIZON and d>=start)
    avmean, bmean = np.mean(at, axis=0)
    return dict(
        first=first, last=days[-1], cost_round_trip_bp=bp,
        net_return_T10=float(avmean), benchmark_T10=float(bmean),
        excess_vs_all_A_T10=float(np.mean(at[:,0]-at[:,1])),
        ES05_daily_T10=es05(at[:,0]), ES05_trade_T10=es05(trades),
        ES05_nav_daily=es05(np.diff(with_anchor)/with_anchor[:-1]),
        win_rate_trade_T10=sum(v>0 for v in trades)/len(trades),
        completed_account_return_ES05_trade=es05(sale_returns),
        MaxDD=float(np.max(drawdown)), account_total_return=float(av[-1]/base_nav-1),
        account_CAGR=float((av[-1]/base_nav)**(1.0/calendar_years)-1.0),
        start_NAV=base_nav, final_NAV=float(av[-1]),
        max_single_L2_slots=latest_slots[1], max_single_L2_slot_fraction=latest_slots[1]/SLOTS,
        max_single_L2_slots_day=days[slot_i], max_single_L2_slots_label=latest_slots[2],
        max_single_L2_nav_weight=latest_mark[3], max_single_L2_nav_day=days[equity_i],
        max_single_L2_nav_label=latest_mark[4], max_unknown_L2_slots=max(x[5] for x in result["daily"][start:]),
        signal_dates_paired=len(matched), nominal_exits=len(trades), signals_shortlisted=sum(selected),
        signal_dates_shortlisted=sum(bool(x) for x in selected), history_sessions=len(days)-start,
        no_nominal_exit_after_buy=buy-len(trades)-bought_right, bought=buy,
        right_censored_buy_count=bought_right, right_censored_signal_dates=HORIZON,
        sum_over_paired_days_excess=float(np.sum(at[:,0]-at[:,1])),
    )
