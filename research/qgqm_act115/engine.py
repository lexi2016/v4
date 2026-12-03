"""Frozen ACT-115 candidate cohorts and independently funded paper accounts."""
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from math import ceil, fsum, sqrt
from struct import pack

import numpy as np

from research.qgqm_act105.source import require
from research.qgqm_act107a.engine import terciles
from research.qgqm_act110b.evaluation import time_intervals
from research.qgqm_act111.engine import profile, regimes_at
from research.qgqm_act113.engine import EVENTS

DOMAINS = ("LOW_AMOUNT", "LOW_AMOUNT_HIGH_AMPLITUDE")
YEARS = ("2020", "2021", "2022", "2023")
ARMS = ("D2A_TOP_PICK", "D2A_VETO_Q1_RAND25", "ALL_RAND25", "D2A_BOTTOM_ANTI")
TOP, VETO, RAND, ANTI = ARMS
FEES = {"40": (0.001, 0.003), "20": (0.0005, 0.0015)}
SEEDS = tuple(range(107, 132))
INITIAL_CASH = 1_000_000.0
SLOTS = 10
HOLD = 5
COOLDOWN = 10

# Codes identify source/proxy outcomes, not exchange-confirmed execution.
OPEN_OK, OPEN_MISSING, OPEN_LIMIT, OPEN_UNKNOWN = range(4)
NO_FILL = {OPEN_MISSING: "missing_open", OPEN_LIMIT: "opening_limit_proxy", OPEN_UNKNOWN: "opening_rule_unknown"}
CLOSE_OK, CLOSE_MISSING, CLOSE_DOWN, CLOSE_UNKNOWN = range(4)
DEFERRED = {CLOSE_MISSING: "missing_trusted_close", CLOSE_DOWN: "directional_one_price_down_proxy",
            CLOSE_UNKNOWN: "one_price_no_direction_evidence"}


@dataclass(frozen=True)
class Day:
    all: np.ndarray
    top: np.ndarray
    bottom: np.ndarray
    veto: np.ndarray


def eligible_domains(market, date, d):
    regimes = regimes_at(market.regime_masks, date)
    low = np.zeros(len(market.ids), bool)
    high = np.zeros_like(low)
    for regime in ("L10", "L20"):
        for values, target, tier in ((market.amount[d], low, 1), (market.amp[d], high, 3)):
            valid = np.flatnonzero((regimes == regime) & np.isfinite(values) & (values > 0))
            if len(valid):
                tiers = terciles(values, valid, market.ids)
                target[valid] = tiers[valid] == tier
    return low, low & high


def split_day(members, scores, ids):
    scored = members[np.isfinite(scores[members])]
    order = scored[np.lexsort((ids[scored], -scores[scored]))]
    quota = len(order) // 5
    top = order[:quota]
    # Both tails come from a single total order so exact-score ties cannot overlap.
    bottom = order[len(order) - quota:]
    bottom = bottom[np.lexsort((ids[bottom], scores[bottom]))]
    veto = scored[~np.isin(scored, bottom)]
    return Day(members, top, bottom, veto)


def candidate_tapes(tape, market, plans, start, progress):
    result = {key: [] for key in product(EVENTS, DOMAINS)}
    support = {key: Counter() for key in result}
    keys = list(result)
    ids = np.asarray(tape.ids)
    for d in range(start, len(tape.dates)):
        if (d - start + 1) % 200 == 0:
            progress(f"CANDIDATE_SESSION={d - start + 1}")
        relevant = plans["E_SURGE"][d] | plans["E_PULLBACK"][d]
        scores = profile(tape, market, d).scores[1] if relevant.any() else np.full(len(ids), np.nan)
        domains = dict(zip(DOMAINS, eligible_domains(market, tape.dates[d], d), strict=True))
        for key in keys:
            event, domain = key
            accepted = np.flatnonzero(plans[event][d] & domains[domain])
            day = split_day(accepted, scores, ids)
            result[key].append(day)
            summary = support[key]
            summary["candidate_days"] += bool(len(accepted))
            summary["candidate_stock_days"] += len(accepted)
            summary["dna_known_stock_days"] += len(day.veto) + len(day.bottom)
            summary["dna_unknown_rand_only_stock_days"] += len(accepted) - len(day.veto) - len(day.bottom)
            summary["q5_stock_days"] += len(day.top)
            summary["q1_stock_days"] += len(day.bottom)
            summary["days_below_five_known"] += 0 < len(day.veto) + len(day.bottom) < 5
    return result, {key: dict(value) for key, value in support.items()}


@dataclass(frozen=True)
class Quotes:
    opens: np.ndarray
    closes: np.ndarray
    opening_state: np.ndarray
    closing_state: np.ndarray


def execution_quotes(tape, market, start):
    opening = np.full(market.opening.shape, OPEN_UNKNOWN, np.uint8)
    opening[market.missing_open] = OPEN_MISSING
    opening[market.at_limit] = OPEN_LIMIT
    opening[market.filled] = OPEN_OK
    closing = np.full(market.opening.shape, CLOSE_MISSING, np.uint8)
    trusted = market.trusted & np.isfinite(tape.high) & np.isfinite(tape.low) & (tape.high >= tape.low)
    closing[trusted] = CLOSE_OK
    flat = trusted & (tape.high == tape.low)
    row = np.arange(len(tape.dates), dtype=np.int32).reshape(-1, 1)
    current = np.maximum.accumulate(np.where(trusted, row, -1), axis=0)
    prev = np.full_like(tape.close, np.nan)
    prev[1:] = np.where(current[:-1] >= 0, np.take_along_axis(tape.close, np.maximum(current[:-1], 0), axis=0), np.nan)
    closing[flat & ~np.isfinite(prev)] = CLOSE_UNKNOWN
    closing[flat & (tape.close < prev)] = CLOSE_DOWN
    return Quotes(market.opening[start:], np.where(trusted[start:], tape.close[start:], np.nan),
                  opening[start:], closing[start:])


@dataclass
class Lot:
    entered: int
    units: float
    opening: float
    basis: float
    mark: float
    mark_day: int | None


@dataclass(frozen=True)
class Account:
    nav: np.ndarray
    trades: np.ndarray
    audit: dict


def orders(tape, seed=None):
    if seed is None:
        return tuple(day.top for day in tape), tuple(day.bottom for day in tape)
    random = np.random.Generator(np.random.PCG64(seed))
    veto, control = [], []
    for day in tape:
        shuffled = random.permutation(day.all)
        control.append(shuffled)
        veto.append(shuffled[np.isin(shuffled, day.veto)])
    return tuple(veto), tuple(control)


def run_account(choices, quotes, buy_fee, sell_fee):
    cash = INITIAL_CASH
    held = {}
    last_entry = {}
    trades = []
    nav = []
    audit = Counter()
    overdue = {}
    fingerprint = sha256()
    max_error = 0.0
    buy_costs, sell_proceeds = [], []
    for d, candidates in enumerate(choices):
        # Closing proceeds and slots from this date are unavailable at the opening.
        free = SLOTS - len(held)
        before = cash
        spent, collected = [], []
        if free and cash > 0:
            budget = cash / free
            eligible = (int(i) for i in candidates if i not in held and
                        d - last_entry.get(i, -COOLDOWN - 1) > COOLDOWN)
            for _ in range(free):
                i = next(eligible, None)
                if i is None:
                    break
                state = int(quotes.opening_state[d, i])
                audit["opening_attempts"] += 1
                fingerprint.update(pack(">BiiB", 0, d, i, state))
                if state != OPEN_OK:
                    audit[f"unfilled_{NO_FILL[state]}"] += 1
                    continue
                price = float(quotes.opens[d, i])
                require(np.isfinite(price) and price > 0, "filled opening lacks trusted price")
                units = budget / (price * (1 + buy_fee))
                debit = units * price * (1 + buy_fee)
                max_error = max(max_error, abs(debit - budget))
                spent.append(debit)
                held[i] = Lot(d, units, price, debit, price, None)
                last_entry[i] = d
                audit["buy_fills"] += 1
        cash -= fsum(spent)
        # Float dust is distinct from funding a negative-cash book.
        require(cash >= -1e-8 and len(held) <= SLOTS, "opening cash or slot invariant failed")
        cash = max(0.0, cash)
        audit["max_occupied_slots"] = max(audit["max_occupied_slots"], len(held))
        remaining_marks = []
        for i, lot in tuple(held.items()):
            price = float(quotes.closes[d, i])
            if np.isfinite(price):
                lot.mark = price
                lot.mark_day = d
            if d - lot.entered >= HOLD:
                state = int(quotes.closing_state[d, i])
                if state == CLOSE_OK:
                    require(np.isfinite(price) and price > 0, "legal sale lacks trusted close")
                    credit = lot.units * price * (1 - sell_fee)
                    trade = credit / lot.basis - 1
                    expected = price / lot.opening * (1 - sell_fee) / (1 + buy_fee) - 1
                    require(abs(trade - expected) <= 1e-12, "multiplicative fee identity breach")
                    collected.append(credit)
                    trades.append(trade)
                    audit["sell_fills"] += 1
                    if i in overdue:
                        audit["deferred_then_sold"] += 1
                        del overdue[i]
                    fingerprint.update(pack(">Biid", 1, d, i, credit))
                    del held[i]
                    continue
                if i not in overdue:
                    audit["positions_ever_deferred"] += 1
                    overdue[i] = d
                audit[f"exit_defer_position_days_{DEFERRED[state]}"] += 1
            if lot.mark_day != d:
                audit["stale_mark_position_days"] += 1
            remaining_marks.append(lot.units * lot.mark)
        cash += fsum(collected)
        buy_costs.extend(spent)
        sell_proceeds.extend(collected)
        max_error = max(max_error, abs(cash - fsum((before, -fsum(spent), fsum(collected)))))
        equity = fsum((cash, *remaining_marks))
        require(np.isfinite(equity) and equity > 0, "daily close equity invalid")
        nav.append(equity)
        audit["flat_close_days"] += not held
    cash_check = fsum((INITIAL_CASH, -fsum(buy_costs), fsum(sell_proceeds)))
    max_error = max(max_error, abs(cash_check - cash))
    require(max_error < 1e-6, "cash ledger conservation failed")
    require(audit["opening_attempts"] == audit["buy_fills"] + sum(audit[f"unfilled_{v}"] for v in NO_FILL.values())
            and audit["buy_fills"] == audit["sell_fills"] + len(held)
            and audit["positions_ever_deferred"] == audit["deferred_then_sold"] + len(overdue),
            "order, inventory or deferral reconciliation failed")
    inventory = {
        "terminal_exact_close_marks": sum(lot.mark_day == len(choices) - 1 for lot in held.values()),
        "terminal_stale_trusted_close_marks": sum(lot.mark_day is not None and lot.mark_day < len(choices) - 1
                                                 for lot in held.values()),
        "terminal_entry_proxy_marks": sum(lot.mark_day is None for lot in held.values()),
        "terminal_max_trusted_close_mark_age_sessions": max(
            (len(choices) - 1 - lot.mark_day for lot in held.values() if lot.mark_day is not None), default=None),
    }
    tail = {"terminal_cash": cash, "terminal_marked_holdings": fsum(lot.units * lot.mark for lot in held.values()),
            "terminal_positions": len(held), "terminal_deferred_positions": len(overdue), "cash_max_error_CNY": max_error,
            **inventory}
    fingerprint.update(np.asarray(nav, dtype=">f8").tobytes())
    required_counters = ("opening_attempts", "buy_fills", "sell_fills", "max_occupied_slots", "flat_close_days",
                         "positions_ever_deferred", "deferred_then_sold", "stale_mark_position_days")
    audit_view = {key: audit[key] for key in required_counters} | dict(audit) | tail | {
        "path_sha256": fingerprint.hexdigest()}
    return Account(np.asarray(nav), np.asarray(trades), audit_view)


def expected_shortfall(returns):
    if not len(returns):
        return None
    worst = ceil(len(returns) * .05)
    return float(np.mean(np.partition(returns, worst - 1)[:worst]))


def daily_returns(nav):
    return nav / np.r_[INITIAL_CASH, nav[:-1]] - 1


def performance(account, dates):
    nav = account.nav
    ret = daily_returns(nav)
    cumulative = nav[-1] / INITIAL_CASH - 1
    cagr = (1 + cumulative) ** .25 - 1
    peak = np.maximum.accumulate(np.r_[INITIAL_CASH, nav])[1:]
    drawdown = float(np.min(nav / peak - 1))
    sigma = float(np.std(ret, ddof=1)) if len(ret) > 1 else 0.0
    year_totals = {}
    previous = INITIAL_CASH
    for year in YEARS:
        members = [i for i, date in enumerate(dates) if date.startswith(year)]
        if members:
            close = nav[members[-1]]
            year_totals[year] = float(close / previous - 1)
            previous = close
    return {"cumulative": float(cumulative), "CAGR": float(cagr), "MaxDD": drawdown,
            "Calmar": float(cagr / -drawdown) if drawdown < 0 else None,
            "Sharpe": float(sqrt(252) * np.mean(ret) / sigma) if sigma else None,
            "win_rate": float(np.mean(account.trades > 0)) if len(account.trades) else None,
            "ES05_daily": expected_shortfall(ret), "ES05_trade": expected_shortfall(account.trades),
            "trade_count": len(account.trades), "buy_fill_count": account.audit["buy_fills"],
            "sell_fill_count": len(account.trades), "flat_close_share": account.audit["flat_close_days"] / len(nav),
            "final_NAV": float(nav[-1]), "annual": year_totals}


def summarize_paths(metrics):
    box = {}
    for key, value in metrics[0].items():
        if isinstance(value, dict):
            box[key] = summarize_paths([row[key] for row in metrics])
            continue
        valid = [row[key] for row in metrics if row[key] is not None]
        box[key] = {"mean": float(np.mean(valid)), "p05": float(np.quantile(valid, .05)),
                    "p95": float(np.quantile(valid, .95)), "valid_paths": len(valid)} if valid else {
                        "mean": None, "p05": None, "p95": None, "valid_paths": 0}
    return box


def serialize_path(account, dates):
    # One shared date index, rounded to cents for compact paths; metrics use unrounded NAV.
    return {"metrics": performance(account, dates), "audit": account.audit,
            "NAV_CNY_cents": np.rint(account.nav * 100).astype(np.int64).tolist()}


def account_comparison(arms, dates, top_ret, anti_ret):
    top = arms[TOP]["trial"]["metrics"]
    anti = arms[ANTI]["trial"]["metrics"]
    rand, veto = (arms[key]["trial_first_distribution"] for key in (RAND, VETO))
    thresholds = [p["metrics"]["CAGR"] for p in arms[RAND]["trials"].values()]
    years_won = {year: top["annual"][year] > rand["annual"][year]["mean"] for year in YEARS}
    paired_veto = {seed: row["metrics"]["CAGR"] - arms[RAND]["trials"][seed]["metrics"]["CAGR"]
                   for seed, row in arms[VETO]["trials"].items()}
    months = np.array([(int(day[:4]) - 2020) * 12 + int(day[5:7]) - 1 for day in dates])
    logdiff = np.log1p(top_ret) - np.log1p(anti_ret)
    limits = time_intervals(np.arange(len(dates)), logdiff[:, None], months, 48)
    ci = limits[0] if limits is not None else None
    return {"TOP_over_RAND25_count": int(sum(top["CAGR"] > v for v in thresholds)),
            "VETO_mean_over_RAND25_count": int(sum(veto["CAGR"]["mean"] > v for v in thresholds)),
            "VETO_paired_seed_CAGR_difference": paired_veto,
            "VETO_winning_paired_seeds": int(sum(v > 0 for v in paired_veto.values())),
            "TOP_beats_RAND_mean_by_year": years_won, "TOP_years_over_RAND_mean": sum(years_won.values()),
            "TOP_minus_ANTI_CAGR": top["CAGR"] - anti["CAGR"],
            "TOP_minus_ANTI_mean_daily_log_return": float(np.mean(logdiff)),
            "TOP_minus_ANTI_daily_log_block_CI95": ci}


def simulate(tape, quotes, dates):
    deterministic = orders(tape)
    seeded = {seed: orders(tape, seed) for seed in SEEDS}
    output = {}
    for label, fees in FEES.items():
        top, anti = (run_account(schedule, quotes, *fees) for schedule in deterministic)
        arms = {TOP: {"trial": serialize_path(top, dates)}, ANTI: {"trial": serialize_path(anti, dates)}}
        for i, key in enumerate((VETO, RAND)):
            paths = {str(seed): serialize_path(run_account(schedules[i], quotes, *fees), dates)
                     for seed, schedules in seeded.items()}
            arms[key] = {"trials": paths,
                         "trial_first_distribution": summarize_paths([path["metrics"] for path in paths.values()])}
        output[label] = {"fees_buy_sell": list(fees), "arms": arms,
                         "comparison": account_comparison(arms, dates, daily_returns(top.nav), daily_returns(anti.nav))}
    return output


def verdict(result):
    decisions = {}
    for event, domain in product(EVENTS, DOMAINS):
        test = result[event][domain]["40"]["comparison"]
        ci = test["TOP_minus_ANTI_daily_log_block_CI95"]
        strong = bool(ci is not None and ci[0] > 0 and test["TOP_minus_ANTI_CAGR"] > 0)
        decisions[f"{event}/{domain}"] = {
            "beats_at_least_23_of_25": test["TOP_over_RAND25_count"] >= 23,
            "beats_mean_in_at_least_3_years": test["TOP_years_over_RAND_mean"] >= 3,
            "TOP_over_ANTI_confirmed": strong,
            "TOP_under_ANTI_confirmed": bool(ci is not None and ci[1] < 0),
        }
    attrs = ("beats_at_least_23_of_25", "beats_mean_in_at_least_3_years", "TOP_over_ANTI_confirmed")
    if any(all(view[k] for k in attrs) for view in decisions.values()):
        label = "READY_FOR_V1_RADAR_TAGGING"
    elif any(view["TOP_over_ANTI_confirmed"] for view in decisions.values()):
        label = "RESEARCH_SIGNAL_ONLY_WEAK_ACCOUNT"
    elif all(view["TOP_under_ANTI_confirmed"] for view in decisions.values()):
        label = "REJECTED"
    else:
        label = "INCONCLUSIVE"
    return {"label": label, "primary_40bp_books": decisions}
