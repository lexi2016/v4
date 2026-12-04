"""B1-48 fixed five-arm evaluation on independently funded staggered sleeves."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import product
import math
import multiprocessing as mp
import os

import numpy as np
from scipy.stats import rankdata

from b1_47_eval import _drawdown, _price_factor, _trade_metrics, dsr_audit, paired_audit


INITIAL = 1_000_000.
WORKERS = 18
POOLS = ("light", "wide")
HORIZONS = (3, 5, 10)
FEES = (40, 60)
DESIGN_LAST = 20251231
OOS_FIRST = 20230103
HISTORY_LAST = 20261201
LIVE_FIRST = 20261104
LIVE_LAST = 20261203
BEAR = .35
ICE = .20
NTB_KEEP = .70
HOLD_CAP = 10
PRIMARY = ("light", 5, 40)
WINDOWS = ("OOS_2023_2026", "BEAR_B60_LT35", "ICE_B60_LT20", "NON_BEAR_B60_GE35", "NOV_2026")
YEARS = (2023, 2024, 2025, 2026)
ARMS = ("A0_BEAR_ENGINE_ONLY", "A1_NTB_TURNOVER_GUARD", "A2_THREE_LINE_ROUTER",
        "A3_THREE_LINE_PLUS_EARLY_STOP", "A4_THREE_LINE_STRESS_LIGHT")
_REPLAY_CONTEXT = None


@dataclass
class DayRank:
    """Today-only selection and same-pool ranks used by the next session."""
    scores: np.ndarray
    ordered_codes: np.ndarray
    retained_rank: np.ndarray
    picks: np.ndarray
    engine: str

    def rank_of(self, code):
        i = int(np.searchsorted(self.ordered_codes, code))
        if i < len(self.ordered_codes) and self.ordered_codes[i] == code:
            return float(self.retained_rank[i])
        return float("nan")


def _percentile(x):
    n = len(x)
    if n < 2:
        return np.full(n, .5)
    return (rankdata(x, method="average") - 1.) / (n - 1.)


def rank_days(data, predictions, days, route, *, retrospective_sector=False):
    """Compute D signals before the trading loop sees any D+1 quote or label."""
    all_signal = np.asarray(data["signal"])
    code = np.asarray(data["code"])
    tree = np.asarray(predictions["rank"])
    all_fip = np.asarray(data["fip_rank"])
    key = "static_non_pit_whitebox_bits" if retrospective_sector else "whitebox_bits"
    whitebox = np.asarray(data[key])
    full = np.asarray(data["market"])
    if any(len(x) != len(all_signal) for x in (code, tree, all_fip, whitebox)):
        raise RuntimeError("B148_RANK_PROJECTION_SHAPE")
    cuts = np.searchsorted(all_signal, np.r_[days, int(days[-1]) + 1])
    result = []
    for i, day in enumerate(days):
        rows = np.arange(cuts[i], cuts[i + 1], dtype=np.int32)
        breadth = full[day, 2]
        bearer = breadth < BEAR
        engine = "BEAR_TREE" if bearer else ("NON_BEAR_WHITEBOX_FIP" if route else "NON_BEAR_TREE")
        if not np.isfinite(breadth):
            rows = rows[:0]
            engine = "UNKNOWN_B60"
        rows = rows[np.isfinite(tree[rows])]
        combine = route and not bearer
        if combine:
            rows = rows[np.isfinite(all_fip[rows])]
        ticker = code[rows]
        score = ((tree[rows] + all_fip[rows]) * .5) if combine else tree[rows]
        descending = np.lexsort((ticker, -score))
        if combine:
            selected = descending[whitebox[rows[descending]] != 0][:5]
            if len(selected) < 5:
                remainder = np.flatnonzero(whitebox[rows] == 0)
                fill_order = np.lexsort((ticker[remainder], -score[remainder], -all_fip[rows[remainder]]))
                selected = np.r_[selected, remainder[fill_order[:5 - len(selected)]]]
            retained = _percentile(score)
        else:
            selected = descending[:5]
            retained = score
        ordered = np.argsort(ticker)
        picked = rows[selected]
        result.append(DayRank(score[selected], ticker[ordered], retained[ordered], picked, engine))
    return result


def stress_mask(data, days):
    market = np.asarray(data["market"])
    breadth, change = market[days, 2], np.asarray(data["b60_change_1d"])[days]
    market_net = np.asarray(data["market_ew_ret1"])[days]
    return (breadth < ICE) & (change < 0) & (market_net < 0)


@dataclass
class Lot:
    row: int
    code: int
    signal_idx: int
    entry_idx: int
    entry: float
    budget: float
    principal: float
    target_day: int
    close_reason: str = "FIXED"
    wait_open: bool = False
    early: bool = False
    retained_sessions: int = 0
    current_mark: float = 0.


def _positive_price(x):
    return math.isfinite(x) and x > 0.


def _open_exit(data, lot, day):
    if lot.wait_open and data["sell_open"][lot.code, day]:
        price = float(data["market_open"][lot.code, day])
        if _positive_price(price):
            return price
    return None


def _close_exit(data, lot, day, prior_rank, arm):
    if lot.wait_open:
        return None
    if day == lot.entry_idx and arm >= 3 and data["early_trigger"][lot.row]:
        lot.early = True
        lot.close_reason = "BREAK_SIGNAL_LOW"
        lot.wait_open = True
        return None
    if day != lot.target_day:
        return None
    if arm >= 1 and day < lot.signal_idx + HOLD_CAP and prior_rank.rank_of(lot.code) >= NTB_KEEP:
        lot.retained_sessions += 1
        lot.target_day += 1
        return None
    price = float(data["market_close"][lot.code, day])
    if data["sell_close"][lot.code, day] and _positive_price(price):
        return price
    lot.wait_open = True
    lot.close_reason = "FIXED_CLOSE_DEFERRED"
    return None


def _benchmark(data, lot, cutoff, side):
    d = lot.signal_idx
    if lot.early:
        raw = data["benchmark_early"][d]
        day = data["benchmark_early_exit"][d]
    else:
        horizon = lot.target_day - d
        raw = data["benchmark"][horizon][d]
        day = data["benchmark_exit"][horizon][d]
    if not math.isfinite(raw) or raw <= -1 or not 0 <= day <= cutoff:
        return None
    return float((raw + 1.) * ((1. - side) / (1. + side)) * (1.002 / .998) - 1.)


def _settlement(data, lot, price, day, cutoff, side):
    mult = _price_factor(data, lot.code, day, lot.entry, price)
    if mult is None:
        raise RuntimeError("B148_INVALID_RECEIPTED_SETTLEMENT")
    sale = lot.principal * mult
    sale_fee = sale * side
    received = sale - sale_fee
    reference = _benchmark(data, lot, cutoff, side)
    record = (lot.row, lot.signal_idx, lot.entry_idx, day, lot.budget, received / lot.budget - 1.,
              reference, sale_fee, lot.close_reason, lot.retained_sessions)
    return received, sale, sale_fee, record


def replay(data, day_ranks, stress, days, arm, horizon, fee):
    """Cash is owned by H staggered sleeves throughout all extensions and deferrals."""
    if fee not in FEES or horizon not in HORIZONS or arm not in range(5) or np.any(np.diff(days) != 1):
        raise ValueError("B148_REPLAY_REQUEST")
    n = len(days)
    if n < 1 or len(day_ranks) != n or days[0] < 1:
        raise ValueError("B148_REPLAY_AXIS")
    side = fee / 20_000.
    cutoff = int(days[-1])
    cash = np.full(horizon, INITIAL / horizon)
    lots = [[] for _ in range(horizon)]
    nav = np.zeros((n, horizon))
    buy = np.zeros(n)
    sell = np.zeros(n)
    fees = np.zeros(n)
    rejected = Counter()
    attempted = np.zeros(n, dtype=bool)
    filled = np.zeros(n, dtype=np.int16)
    coverage = np.asarray([len(r.picks) for r in day_ranks])
    budget_target = np.where(stress & (arm == 4), 2, 5)
    records, attempts = [], []
    retained_sessions = np.zeros(n, dtype=np.int32)
    min_cash = float(np.min(cash))

    def settle_one(lot, execution, day, local, sleeve):
        received, sale, exit_fee, record = _settlement(data, lot, execution, day, cutoff, side)
        cash[sleeve] += received
        sell[local] += sale
        fees[local] += exit_fee
        records.append(record)

    for local, day in enumerate(days):
        for sleeve, holdings in enumerate(lots):
            remaining = []
            for lot in holdings:
                price = _open_exit(data, lot, day)
                if price is not None:
                    settle_one(lot, price, day, local, sleeve)
                else:
                    remaining.append(lot)
            lots[sleeve] = remaining

        if local:
            previous = local - 1
            desired = int(budget_target[previous])
            sleeve = previous % horizon
            exposure = .5 if desired == 2 else 1.
            capacity = min(5 - len(lots[sleeve]), desired)
            held = {lot.code for lot in lots[sleeve]}
            ordered = []
            for row in day_ranks[previous].picks[:desired]:
                if int(data["code"][row]) in held:
                    rejected["retained_same_symbol"] += 1
                else:
                    ordered.append(row)
            rejected["sleeve_slot_unavailable"] += max(0, len(ordered) - capacity)
            quota = cash[sleeve] * exposure / capacity if capacity else 0.
            attempted[previous] = True
            for row in ordered[:capacity]:
                code = int(data["code"][row])
                price = float(data["market_open"][code, day])
                if not data["buy_open"][code, day] or not _positive_price(price):
                    rejected["unfillable_d1"] += 1
                    continue
                if not _positive_price(quota):
                    rejected["no_available_cash"] += 1
                    continue
                principal = quota / (1. + side)
                cash[sleeve] -= quota
                if cash[sleeve] < -1e-7:
                    raise RuntimeError("B148_SLEEVE_CASH_NEGATIVE")
                if abs(cash[sleeve]) < 1e-7:
                    cash[sleeve] = 0.
                min_cash = min(min_cash, float(cash[sleeve]))
                buy[local] += principal
                fees[local] += quota - principal
                filled[previous] += 1
                attempts.append((int(row), int(day - 1)))
                lots[sleeve].append(Lot(int(row), code, int(day - 1), int(day), price, quota,
                                        principal, int(day - 1 + horizon), current_mark=principal))

        for sleeve, holdings in enumerate(lots):
            remaining = []
            for lot in holdings:
                previous_holds = lot.retained_sessions
                price = _close_exit(data, lot, day, day_ranks[local - 1] if local else None, arm)
                retained_sessions[local] += lot.retained_sessions - previous_holds
                if price is not None:
                    settle_one(lot, price, day, local, sleeve)
                    continue
                marked = _price_factor(data, lot.code, day, lot.entry, float(data["market_close"][lot.code, day]))
                if marked is not None:
                    lot.current_mark = lot.principal * marked
                remaining.append(lot)
            lots[sleeve] = remaining
            nav[local, sleeve] = cash[sleeve] + sum(lot.current_mark for lot in remaining)

    total = nav.sum(axis=1)
    if not np.isfinite(total).all() or np.any(total <= 0.):
        raise RuntimeError("B148_INVALID_NET_ASSET_PATH")
    ledger = {"pid": os.getpid(), "initial_total": INITIAL, "initial_each": INITIAL / horizon,
              "final_total_nav": float(total[-1]), "final_sleeve_nav": nav[-1].tolist(),
              "final_sleeve_cash": cash.tolist(), "final_sleeve_open_lots": [len(q) for q in lots],
              "min_sleeve_cash": min_cash, "inter_sleeve_transfers": 0, "buy_notional": float(buy.sum()),
              "sell_notional": float(sell.sum()), "fees_paid": float(fees.sum()),
              "rejection_reasons": dict(rejected), "ntb_renewals": int(retained_sessions.sum())}
    return {"daily": total / np.r_[INITIAL, total[:-1]] - 1., "nav": total, "buy": buy, "sell": sell,
            "paid": fees, "recorded": records, "attempted": attempted, "successful": attempts,
            "filled": filled, "radar_counts": coverage, "order_targets": budget_target,
            "ntb": retained_sessions, "ledger": ledger, "first": int(days[0])}


def metrics(book, mask, amount20):
    start = book["first"]
    n = int(mask.sum())
    wealth = np.cumprod(1. + book["daily"][mask])
    cagr = float(wealth[-1] ** (252. / n) - 1.) if n else None
    drawdown = _drawdown(wealth) if n else None
    subset = [row for row in book["recorded"] if mask[row[1] - start]]
    purchases = [row for row, day in book["successful"] if mask[day - start]]
    daily_fees = book["paid"][mask]
    daily_total = book["nav"][mask]
    bought, sold = book["buy"][mask], book["sell"][mask]
    observed = mask & book["attempted"]
    return {"days": n, "return": float(wealth[-1] - 1.) if n else None, "cagr": cagr,
            "maxdd": drawdown, "calmar": cagr / -drawdown if drawdown is not None and drawdown < 0. else None,
            "full_radar_days": int(np.sum(book["radar_counts"][mask] == 5)),
            "pick_coverage": float(np.mean(book["radar_counts"][mask] == 5)) if n else None,
            "actual_entry_coverage": float(np.mean(book["filled"][observed] > 0)) if observed.any() else None,
            "half_target_days": int(np.sum(book["order_targets"][mask] == 2)),
            "annual_two_way_turnover": float(252. * np.mean((bought + sold) / daily_total)) if n else None,
            "annual_fee_nav_burden": float(252. * np.mean(daily_fees / daily_total)) if n else None,
            "buy_notional": float(bought.sum()), "sell_notional": float(sold.sum()),
            "paid_fees": float(daily_fees.sum()), "filled_trades": len(purchases),
            "pending_trades": len(purchases) - len(subset),
            "ntb_renewals": int(book["ntb"][mask].sum()),
            "early_trades_matured": sum(row[8] == "BREAK_SIGNAL_LOW" for row in subset),
            **_trade_metrics(subset, amount20[np.asarray([r[0] for r in subset], dtype=np.int64)])}


def slice_masks(data, days):
    dates = np.asarray(data["calendar"])[days]
    b = data["market"][days, 2]
    masks = dict(zip(WINDOWS, (np.ones(len(days), bool), np.isfinite(b) & (b < BEAR),
                               np.isfinite(b) & (b < ICE), np.isfinite(b) & (b >= BEAR),
                               (dates >= 20261101) & (dates <= 20261130)), strict=True))
    masks.update({str(y): dates // 10000 == y for y in YEARS})
    return masks


def _fee_run(job):
    pool, horizon, arm, fee, stage = job
    data, days, masks, ranking, routed, stress, static_routed = _REPLAY_CONTEXT[pool]
    selected = routed if arm >= 2 else ranking
    if stage == "static_non_pit":
        selected = static_routed
    if stage is True:
        cut = int(np.searchsorted(data["calendar"][days], DESIGN_LAST, side="right"))
        days, selected, stress = days[:cut], selected[:cut], stress[:cut]
        masks = {"DESIGN": np.ones(len(days), bool)}
    result = replay(data, selected, stress, days, arm, horizon, fee)
    slices = {name: metrics(result, mask, data["amount20"]) for name, mask in masks.items()}
    out = {"slices": slices, "ledger": result["ledger"]}
    if stage is False:
        out["daily"] = result["daily"]
        out["daily_two_way_turnover"] = (result["buy"] + result["sell"]) / result["nav"]
        out["daily_fee_nav_burden"] = result["paid"] / result["nav"]
    return job, out


def _design_winner(results):
    rows = []
    for arm in range(len(ARMS)):
        score = results[("light", 5, arm, 40, True)]["slices"]["DESIGN"]
        rows.append({"arm": ARMS[arm], "calmar": score["calmar"], "cagr": score["cagr"],
                     "maxdd": score["maxdd"], "days": score["days"]})
    numeric = [i for i, x in enumerate(rows) if x["calmar"] is not None and math.isfinite(x["calmar"])]
    if not numeric:
        raise RuntimeError("B148_NO_FINITE_DESIGN_COMPARISON")
    chosen = max(numeric, key=lambda i: (rows[i]["calmar"], rows[i]["cagr"], -i))
    return {"arm": ARMS[chosen], "arm_index": chosen, "pool": "light", "horizon": 5, "fee_bp": 40,
            "last": DESIGN_LAST, "rule": "Highest design Calmar, then CAGR, then lower arm id", "candidates": rows}


def _gain_rows(fits, pool, window):
    total = Counter()
    count = 0
    macro = 0.
    allowed_macro = {"b60", "db60", "b20", "db20", "ret_1d_eq", "ew_ret1", "eq_ret1", "stress"}
    regime = "BEAR" if window in WINDOWS[1:3] else ("NON_BEAR" if window == WINDOWS[3] else None)
    year = int(window) if window in set(map(str, YEARS)) else (2026 if window == WINDOWS[4] else None)
    for fit in fits:
        intent = fit["intent"]
        if (intent["pool"] != pool or (year and intent["year"] != year)
                or (regime and intent["regime"] != regime)):
            continue
        gains = fit["gain_by_feature"]
        gains_sum = sum(gains.values())
        if gains_sum > 0.:
            count += 1
            for feature, gain in gains.items():
                s = gain / gains_sum
                total[feature] += s
                if feature.lower() in allowed_macro:
                    macro += s
    top = [[key, float(value / count)] for key, value in sorted(total.items(), key=lambda x: (-x[1], x[0]))[:5]]
    return top, float(macro / count) if count else 0.


def summarize(pools, predictions, fits, workers=WORKERS, progress=None):
    global _REPLAY_CONTEXT
    ctx = {}
    for pool in POOLS:
        data = pools[pool]
        dates = np.asarray(data["calendar"])
        days = np.flatnonzero((dates >= OOS_FIRST) & (dates <= HISTORY_LAST))
        if len(days) != 947:
            raise RuntimeError("B148_SIGNED_OOS_SESSIONS_CHANGED")
        static_routed = (rank_days(data, predictions[pool], days, True, retrospective_sector=True)
                         if pool == "light" else None)
        ctx[pool] = (data, days, slice_masks(data, days), rank_days(data, predictions[pool], days, False),
                     rank_days(data, predictions[pool], days, True), stress_mask(data, days), static_routed)
    jobs = [(*job, False) for job in product(POOLS, HORIZONS, range(len(ARMS)), FEES)]
    jobs.extend(("light", 5, i, 40, True) for i in range(len(ARMS)))
    jobs.extend(("light", 5, i, 40, "static_non_pit") for i in range(2, len(ARMS)))
    all_results = {}
    _REPLAY_CONTEXT = ctx
    try:
        # Like B1-47, under macOS use fork after building the immutable numeric projection.
        with mp.get_context("fork").Pool(workers) as pool:
            for n, (key, out) in enumerate(pool.imap_unordered(_fee_run, jobs, chunksize=1), start=1):
                all_results[key] = out
                if progress and (n % workers == 0 or n == len(jobs)):
                    progress("B148_REPLAY_PROGRESS", done=n, jobs=len(jobs))
    finally:
        _REPLAY_CONTEXT = None
    if len(all_results) != len(jobs):
        raise RuntimeError("B148_INCOMPLETE_REPLAY_GRID")
    families, stream = {}, {}
    for pool, horizon in product(POOLS, HORIZONS):
        masks = ctx[pool][2]
        entry = {}
        for fee in FEES:
            rows = [all_results[pool, horizon, arm, fee, False] for arm in range(len(ARMS))]
            returns = np.column_stack([row["daily"] for row in rows])
            key = f"{pool}_H{horizon}_{fee}bp"
            stream[key] = {
                "returns": returns,
                "two_way_turnover": np.column_stack([row["daily_two_way_turnover"] for row in rows]),
                "fee_nav_burden": np.column_stack([row["daily_fee_nav_burden"] for row in rows]),
            }
            audits = {name: {"bh": paired_audit(returns[mask], 0), "dsr": dsr_audit(returns[mask])}
                      for name, mask in masks.items()}
            accounts = {}
            for i, arm in enumerate(ARMS):
                slices = rows[i]["slices"]
                for name, score in slices.items():
                    audit = audits[name]
                    a0_turnover = rows[0]["slices"][name]["annual_two_way_turnover"]
                    score["annual_turnover_reduction_vs_A0"] = (
                        1. - score["annual_two_way_turnover"] / a0_turnover if a0_turnover else None)
                    score["annual_turnover_reduction_pp_vs_A0"] = (
                        (a0_turnover - score["annual_two_way_turnover"]) * 100. if a0_turnover else None)
                    score["bh_q"] = audit["bh"]["adjusted_q"][i]
                    score["raw_p"] = audit["bh"]["raw_p"][i]
                    score["dsr"] = audit["dsr"]["deflated_sharpe"][i]
                    score["top_five_gain_share"], score["macro_gain_share"] = _gain_rows(fits, pool, name)
                accounts[arm] = {"slices": slices, "ledger": rows[i]["ledger"]}
            entry[str(fee)] = {"accounts": accounts, "testing": audits}
        families[f"{pool}_H{horizon}"] = entry
    _, days, masks, _, _, _, _ = ctx["light"]
    static_sensitivity = {ARMS[arm]: all_results["light", 5, arm, 40, "static_non_pit"]
                          for arm in range(2, len(ARMS))}
    return {"families": families, "daily_streams": stream, "design_selection": _design_winner(all_results),
            "static_non_pit_sector_sensitivity": {
                "status": "RETROSPECTIVE_STATIC_NON_PIT_OUTSIDE_DESIGN",
                "pool": "light", "horizon": 5, "fee_bp": 40, "extra_fit_calls": 0,
                "accounts": static_sensitivity},
            "return_axis": {"date": pools["light"]["calendar"][days].tolist(), "arm": list(ARMS),
                            "masked_day_indices": {name: np.flatnonzero(mask).tolist() for name, mask in masks.items()}},
            "replay_workers_actual": len({res["ledger"]["pid"] for res in all_results.values()}),
            "selected_run_families": {"primary": "light_H5", "expanded": "wide_H5", "sensitivity": ["H3", "H10"]}}


def sample_rows(data, prediction, arm, first=LIVE_FIRST, last=LIVE_LAST):
    calendar = np.asarray(data["calendar"])
    chosen_days = np.flatnonzero((calendar >= first) & (calendar <= last))
    if len(chosen_days) == 0:
        raise RuntimeError("B148_EMPTY_SAMPLE_CLOCK")
    rank_days_all = rank_days(data, prediction, chosen_days, arm >= 2)
    last_idx = int(chosen_days[-1])
    stress = stress_mask(data, chosen_days)
    rows = []
    for j, D in enumerate(chosen_days):
        day_rank = rank_days_all[j]
        for rank, (row, score) in enumerate(zip(day_rank.picks, day_rank.scores, strict=True), 1):
            code = int(data["code"][row])
            names_source = data.get("names_source")
            origin = str(names_source[code]) if names_source is not None else ""
            name = data["names"][code]
            if origin[:8].isdigit() and int(origin[:8]) > int(calendar[D]):
                name, origin = "", ""
            # The source must exclude known ST before scoring. This final guard applies only to
            # a visible as-of name, without looking ahead to a dated selector update.
            norm_name = str(name or "").strip().upper().replace(" ", "").replace("＊", "*")
            if norm_name.startswith(("ST", "*ST", "S*ST", "SST")):
                raise RuntimeError(f"B148_KNOWN_STATIC_ST_CANDIDATE:{int(calendar[D])}:{data['codes'][code]}")
            d1 = int(D + 1)
            maturity, net, early, actual_exit, hold = "PENDING_MATURITY", None, None, None, None
            available = d1 <= last_idx
            if available:
                opening = float(data["market_open"][code, d1])
                if _positive_price(opening) and data["buy_open"][code, d1]:
                    side = .002
                    lot = Lot(int(row), code, int(D), d1, opening, 1., 1. / (1. + side), int(D + 5))
                    for day in range(d1, last_idx + 1):
                        price = _open_exit(data, lot, day)
                        if price is None:
                            price = _close_exit(data, lot, day, rank_days_all[day - 1 - int(chosen_days[0])], arm)
                        if price is not None:
                            mult = _price_factor(data, lot.code, day, lot.entry, price)
                            if mult is None:
                                raise RuntimeError("B148_SAMPLE_INVALID_SETTLEMENT")
                            net = mult * ((1. - side) / (1. + side)) - 1.
                            maturity, actual_exit = "MATURED", int(calendar[day])
                            break
                    early, hold = lot.early, lot.retained_sessions
                elif _positive_price(opening):
                    maturity = "UNFILLABLE_D1"
                else:
                    maturity = "NO_VERIFIED_D1_OPEN" if int(calendar[d1]) <= HISTORY_LAST else "PENDING_MATURITY"
            flags = int(data["whitebox_bits"][row])
            rows.append({"date": int(calendar[D]), "rank": rank, "symbol": str(data["codes"][code]),
                         "name": str(name or ""), "name_source": origin,
                         "regime_engine": day_rank.engine, "amount20_yi": float(data["amount20"][row] / 1e8),
                         "fip_60": float(data["fip_60"][row]) if np.isfinite(data["fip_60"][row]) else None,
                         "score": float(score), "b60_pct": float(data["market"][D, 2] * 100.),
                         "whitebox_bits": flags, "stress_half_new": bool(arm == 4 and stress[j]),
                         "order_rank_in_scope": rank <= (2 if arm == 4 and stress[j] else 5),
                         "d1_open_to_exit_net_ret_40bp": net, "early_stop_triggered": early,
                         "actual_exit_date": actual_exit, "ntb_renewals_asof": hold,
                         "maturity_status": maturity, "outcome_basis": "INDEPENDENT_RADAR_SINGLE_LOT_SHADOW",
                         "status": "PARTIAL" if int(calendar[D]) > HISTORY_LAST else "HISTORICAL"})
    return rows
