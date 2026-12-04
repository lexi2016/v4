"""B1-49 execution-only ablation on B1-48's signed stock-score projection."""

from __future__ import annotations

from base64 import b64decode, b64encode
from collections import Counter
from dataclasses import dataclass
from itertools import product
import math
import multiprocessing as mp
import os
import zlib

import numpy as np
from b1_47_eval import _price_factor, dsr_audit, paired_audit
import b1_48_eval as frozen


ARMS = ("A4", "S0_STATIC_50_50", "A5", "A6", "A7_NO_SA", "A7_WITH_SA")
HORIZONS = (5, 3)
FEES = (40, 60)
DYNAMIC = ARMS[2:]
FIRST = 20261103
LAST_HISTORY = 20261201
FULL = frozen.WINDOWS[0]
_CONTEXT = None


@dataclass(frozen=True)
class MarketPolicy:
    breadth3: np.ndarray
    state: np.ndarray
    sigma: np.ndarray
    p85: np.ndarray
    crash: np.ndarray
    raw_cap: np.ndarray
    cap: np.ndarray


def _downside_cutoffs(returns):
    sigma = np.full(len(returns), np.nan)
    cutoff = np.full(len(returns), np.nan)
    if len(returns) >= 21:
        downsides = np.minimum(returns, 0.) ** 2
        trailing = np.lib.stride_tricks.sliding_window_view(downsides, 20)
        # T uses volatility through T-1. The sample for its percentile also ends T-1.
        sigma[20:] = np.sqrt(trailing[:-1].mean(axis=1))
    if len(returns) >= 250:
        trailing_sigma = np.lib.stride_tricks.sliding_window_view(sigma, 250)
        cutoff[249:] = np.quantile(trailing_sigma, .85, axis=1)
    return sigma, cutoff


def _step_caps(raw, valid):
    result = np.zeros(len(raw), dtype=np.int16)
    cap = 0
    higher = {60: 0, 100: 0}
    for day, request in enumerate(raw):
        for tier in higher:
            higher[tier] = higher[tier] + 1 if valid[day] and request >= tier else 0
        if not valid[day]:
            result[day] = cap
            continue
        if cap == 0 or request < cap:
            cap = int(request)
            higher = {tier: 0 for tier in higher}
        elif request > cap:
            cap = max(tier for tier in (cap, 60, 100) if tier == cap or higher[tier] >= 3)
        result[day] = cap
    return result


def market_policy(data, extra):
    breadth = np.asarray(data["market"][:, 2], dtype=float)
    market_return = np.asarray(data["market_ew_ret1"], dtype=float)
    limit_down = np.asarray(extra["limit_down_share"], dtype=float)
    if breadth.shape != market_return.shape or breadth.shape != limit_down.shape:
        raise ValueError("B149_MARKET_FORMAT")
    smooth = np.full(len(breadth), np.nan)
    if len(breadth) >= 3:
        smooth[2:] = np.lib.stride_tricks.sliding_window_view(breadth, 3).mean(axis=1)
    state = np.full(len(breadth), -1, dtype=np.int8)
    current = -1
    for day, mean in enumerate(smooth):
        if current == -1 and np.isfinite(breadth[day]):
            current = int(breadth[day] >= .35)
        if mean < np.nextafter(.30, -np.inf):
            current = 0
        elif mean > np.nextafter(.40, np.inf):
            current = 1
        state[day] = current
    sigma, p85 = _downside_cutoffs(market_return)
    crash = (market_return <= -.03) | (limit_down >= .03)
    volatile = sigma > p85
    cap30 = crash | ((breadth < .20) & volatile)
    cap60 = (breadth < .35) | volatile
    raw = np.where(cap30, 30, np.where(cap60, 60, 100))
    valid = np.isfinite(breadth)
    return MarketPolicy(smooth, state, sigma, p85, crash, np.where(valid, raw, 0), _step_caps(raw, valid))


def _pct(x):
    return frozen._percentile(x)


def _priority(rows, stock_code, score, fip, whitebox, engine):
    ticker = stock_code[rows]
    if engine == 0:
        return np.lexsort((ticker, -score))
    member = whitebox[rows] != 0
    # Whitebox priority and FIP fallback match the inherited non-bear engine.
    members = np.flatnonzero(member)
    fallback = np.flatnonzero(~member)
    return np.r_[members[np.lexsort((ticker[members], -score[members]))],
                 fallback[np.lexsort((ticker[fallback], -score[fallback], -fip[rows[fallback]]))]]


def _negcont_high(rows, extra, stock_code):
    mood = extra["neg_cont_15"][rows]
    greatest = np.flatnonzero(np.isfinite(mood))
    sorted_mood = greatest[np.lexsort((stock_code[rows[greatest]], -mood[greatest]))]
    return rows[sorted_mood[:math.ceil(.30 * len(greatest))]]


def _ice_order(rows, order, extra, stock_code, excluded, use_sa):
    finite = np.isfinite(extra["neg_cont_15"][rows])
    a = finite & ~np.isin(rows, excluded) & (extra["max_ret_3"][rows] <= .07)
    b = (extra["volume_ratio_3_7"][rows] < .75) & (extra["prior_panic_7"][rows] == 1)
    c = (extra["low_supported"][rows] == 1) & (extra["log_range"][rows] > 0.)
    admissible = a & b & c & np.isfinite(extra["vcr"][rows])
    selected = order[admissible[order]]
    funnel = [int(finite.sum()), int(a.sum()), int((a & b).sum()), len(selected)]
    if not len(selected):
        return selected, np.empty(0), funnel
    route_rank = _pct(-np.arange(len(selected)))
    blended = .5 * (route_rank + _pct(-extra["vcr"][rows[selected]]))
    if use_sa:
        sa = extra["sa"][rows[selected]]
        known = np.isfinite(sa)
        sa_rank = np.full(len(sa), .5)
        sa_rank[known] = _pct(sa[known])
        blended = .5 * (_pct(blended) + sa_rank)
    ordering = np.lexsort((stock_code[rows[selected]], -blended))
    return selected[ordering], blended[ordering], funnel


def ranking_grid(data, prediction, extra, days):
    """Shared score projection: all arm differences occur after one frozen tree score."""
    ranked = {key: [] for key in ("base", "no_sa", "with_sa")}
    funnel = {key: [] for key in ("no_sa", "with_sa")}
    row_days, codes = data["signal"], data["code"]
    bounds = np.searchsorted(row_days, np.r_[days, days[-1] + 1])
    fip, whitebox, tree = data["fip_rank"], data["whitebox_bits"], prediction["rank"]
    for n, day in enumerate(days):
        source_rows = np.arange(bounds[n], bounds[n + 1], dtype=np.int32)
        breadth = data["market"][day, 2]
        if not np.isfinite(breadth):
            source_rows = source_rows[:0]
        source_rows = source_rows[np.isfinite(tree[source_rows])]
        excluded = _negcont_high(source_rows, extra, codes) if breadth < .20 else None
        by_rule = {key: [] for key in ranked}
        count = {key: [] for key in funnel}
        for engine in (0, 1):
            rows = source_rows if engine == 0 else source_rows[np.isfinite(fip[source_rows])]
            score = tree[rows] if engine == 0 else .5 * (tree[rows] + fip[rows])
            retained = score if engine == 0 else _pct(score)
            ticker_order = np.argsort(codes[rows])
            ordered_codes, ordered_rank = codes[rows][ticker_order], retained[ticker_order]
            order = _priority(rows, codes, score, fip, whitebox, engine)
            name = "BEAR_TREE" if engine == 0 else "NON_BEAR_WHITEBOX_FIP"
            base = frozen.DayRank(score[order[:5]], ordered_codes, ordered_rank, rows[order[:5]], name)
            by_rule["base"].append(base)
            for flavor in ("no_sa", "with_sa"):
                if breadth < .20:
                    selected, scores, stages = _ice_order(rows, order, extra, codes, excluded,
                                                          flavor == "with_sa")
                    radar = frozen.DayRank(scores[:5], ordered_codes, ordered_rank, rows[selected[:5]], name)
                else:
                    radar, stages = base, None
                by_rule[flavor].append(radar)
                count[flavor].append(stages)
        for key, pair in by_rule.items():
            ranked[key].append(tuple(pair))
        for key, stages in count.items():
            funnel[key].append(tuple(stages))
    return ranked, funnel


def _variant(arm):
    return {"A7_NO_SA": "no_sa", "A7_WITH_SA": "with_sa"}.get(arm, "base")


def _active_pair(arm, ranks, policy, data, days):
    if arm == "A4":
        active = (data["market"][days, 2] >= .35).astype(np.int8)
    else:
        active = policy.state[days]
    return [ranks[i][max(0, at)] for i, at in enumerate(active)]


def _sell_at_open(data, lot, day, previous_rank):
    if day <= lot.entry_idx:
        return None
    if not lot.wait_open:
        if day != lot.target_day:
            return None
        if (day < lot.signal_idx + frozen.HOLD_CAP and previous_rank is not None
                and previous_rank.rank_of(lot.code) >= frozen.NTB_KEEP):
            lot.retained_sessions += 1
            lot.target_day += 1
            return None
        lot.wait_open = True
        lot.close_reason = "FIXED_OPEN"
    price = float(data["market_open"][lot.code, day])
    if data["sell_open"][lot.code, day] and frozen._positive_price(price):
        return price
    if not lot.early:
        lot.close_reason = "FIXED_OPEN_DEFERRED"
    return None


def _settle_open(data, lot, price, day, side):
    factor = _price_factor(data, lot.code, day, lot.entry, price)
    if factor is None:
        raise RuntimeError("B149_INVALID_OPEN_SETTLEMENT")
    notional = lot.principal * factor
    fee = side * notional
    proceeds = notional - fee
    # The signed A4 cohort uses closes. An open-exit cohort is not interchangeable.
    row = (lot.row, lot.signal_idx, lot.entry_idx, day, lot.budget, proceeds / lot.budget - 1.,
           None, fee, lot.close_reason, lot.retained_sessions)
    return proceeds, notional, fee, row


def _mark(data, lot, day, field):
    factor = _price_factor(data, lot.code, day, lot.entry, float(data[field][lot.code, day]))
    if factor is not None:
        lot.current_mark = lot.principal * factor
    return lot.current_mark


def _wake_closed_cash(cash, held_cash, sleeve, engines):
    for engine in engines:
        cash[engine, sleeve] += held_cash[engine, sleeve]
        held_cash[engine, sleeve] = 0.


def _transfer_sleeves(cash, target):
    inactive = 1 - target
    moved = float(cash[inactive].sum())
    cash[target] += cash[inactive]
    cash[inactive].fill(0.)
    return moved


def _enter(data, rows, holdings, capacity, budget, day, side, horizon, rejected):
    quota = budget / capacity if capacity > 0 else 0.
    filled = []
    for row in rows[:capacity]:
        code = int(data["code"][row])
        price = float(data["market_open"][code, day])
        if not data["buy_open"][code, day] or not frozen._positive_price(price):
            rejected["unfillable_d1"] += 1
        elif not frozen._positive_price(quota):
            rejected["cap_or_no_cash"] += 1
        else:
            principal = quota / (1. + side)
            lot = frozen.Lot(int(row), code, day - 1, day, price, quota, principal,
                             day - 1 + horizon, current_mark=principal)
            holdings.append(lot)
            filled.append(lot)
    return filled


def replay_open(data, ranking, policy, days, arm, horizon, fee):
    """Two engine books, each partitioned by H. Regime changes never liquidate holdings."""
    if arm not in ARMS[1:] or fee not in FEES or horizon not in HORIZONS or np.any(np.diff(days) != 1):
        raise ValueError("B149_REPLAY_SCOPE")
    n, side = len(days), fee / 20_000.
    static = arm == ARMS[1]
    cap_active = arm in ARMS[3:]
    nbooks = 2
    cash = np.zeros((nbooks, horizon))
    locked_cash = np.zeros_like(cash)
    nav_by_engine = np.zeros((n, nbooks))
    if static:
        cash.fill(frozen.INITIAL / (nbooks * horizon))
    else:
        cash[max(0, policy.state[days[0]])].fill(frozen.INITIAL / horizon)
    holdings = [[[] for _ in range(horizon)] for _ in range(nbooks)]
    buy, sell, fees, exposure = (np.zeros(n) for _ in range(4))
    cap = np.where(cap_active, policy.cap[days] / 100., 1.)
    raw_cap = np.where(cap_active, policy.raw_cap[days] / 100., 1.)
    selected = [tuple(r.picks for r in pair) for pair in ranking]
    coverage = np.asarray([min(map(len, pair)) if static else len(pair[max(0, policy.state[day])])
                           for day, pair in zip(days, selected, strict=True)])
    radar_by_engine = np.asarray([[len(r.picks) for r in pair] for pair in ranking])
    zeros = np.zeros(n, dtype=np.int16)
    attempted = np.zeros(n, dtype=bool)
    filled, ntb = zeros.copy(), zeros.copy()
    rejected, records, attempts = Counter(), [], []
    switches = np.zeros(n, dtype=bool)
    transfers = 0.
    min_cash = float(cash.min())
    previous_active = max(0, policy.state[days[0]])

    for local, date_idx in enumerate(days):
        day = int(date_idx)
        prior = local - 1
        sleeve = prior % horizon
        active = max(0, policy.state[day - 1]) if local else previous_active
        engines = (0, 1) if static else (active,)
        # Mature early exits from previous sessions can return only at the
        # next normal turn of their own sleeve, before processing today's exits.
        if local:
            _wake_closed_cash(cash, locked_cash, sleeve, (0, 1))
        for book in range(nbooks):
            previous_rank = ranking[prior][book] if local else None
            for tranche, lots in enumerate(holdings[book]):
                remaining = []
                for lot in lots:
                    prior_ntb = lot.retained_sessions
                    price = _sell_at_open(data, lot, day, previous_rank)
                    ntb[local] += lot.retained_sessions - prior_ntb
                    if price is None:
                        _mark(data, lot, day, "market_open")
                        remaining.append(lot)
                    else:
                        proceeds, notional, exit_fee, record = _settle_open(data, lot, price, day, side)
                        release = locked_cash if lot.early else cash
                        release[book, tranche] += proceeds
                        sell[local] += notional
                        fees[local] += exit_fee
                        records.append(record)
                holdings[book][tranche] = remaining
        if not static:
            transfers += _transfer_sleeves(cash, active)
            switches[local] = active != previous_active
            previous_active = active
        invested = np.array([[sum(lot.current_mark for lot in lots) for lots in book] for book in holdings])
        if local and np.isfinite(data["market"][day - 1, 2]):
            attempted[prior] = True
            for book in engines:
                combined = holdings[book][sleeve] if static else [
                    lot for engine_holdings in holdings for lot in engine_holdings[sleeve]]
                already_held = {lot.code for lot in combined}
                ordered = [row for row in selected[prior][book] if int(data["code"][row]) not in already_held]
                rejected["retained_same_symbol"] += len(selected[prior][book]) - len(ordered)
                capacity = 5 - len(combined)
                rejected["sleeve_slot_unavailable"] += max(0, len(ordered) - capacity)
                budget = cash[book, sleeve]
                if cap_active:
                    assets = cash + locked_cash + invested
                    sleeve_allowance = assets[:, sleeve].sum() * cap[prior] - invested[:, sleeve].sum()
                    account_allowance = assets.sum() * cap[prior] - invested.sum()
                    # Post-buy NAV loses the buy fee. Solve gross quota under
                    # (equity + principal) <= cap * (NAV - principal * fee).
                    fee_adjusted = (1. + side) / (1. + cap[prior] * side)
                    budget = max(0., min(budget, fee_adjusted * min(sleeve_allowance, account_allowance)))
                bought = _enter(data, ordered, holdings[book][sleeve], capacity, budget, day, side,
                                horizon, rejected)
                for lot in bought:
                    cash[book, sleeve] -= lot.budget
                    buy[local] += lot.principal
                    fees[local] += lot.budget - lot.principal
                    filled[prior] += 1
                    attempts.append((lot.row, day - 1))
                if cash[book, sleeve] < -1e-7:
                    raise RuntimeError("B149_SLEEVE_CASH_NEGATIVE")
                if abs(cash[book, sleeve]) < 1e-7:
                    cash[book, sleeve] = 0.
                min_cash = min(min_cash, float(cash[book, sleeve]))

        invested.fill(0.)
        for book in range(nbooks):
            for tranche, lots in enumerate(holdings[book]):
                for lot in lots:
                    if day == lot.entry_idx and data["early_trigger"][lot.row]:
                        lot.early = True
                        lot.wait_open = True
                        lot.close_reason = "BREAK_SIGNAL_LOW"
                    invested[book, tranche] += _mark(data, lot, day, "market_close")
        nav_by_engine[local] = (cash + locked_cash + invested).sum(axis=1)
        exposure[local] = invested.sum() / nav_by_engine[local].sum()
    nav = nav_by_engine.sum(axis=1)
    if not np.isfinite(nav).all() or np.any(nav <= 0.):
        raise RuntimeError("B149_INVALID_NET_ASSET_PATH")
    execution_cap = np.r_[1., cap[:-1]]
    ledger = {"pid": os.getpid(), "initial_total": frozen.INITIAL,
              "static_initial_halves": static, "inter_sleeve_transfers": 0,
              "same_sleeve_cash_routed": transfers, "buy_notional": float(buy.sum()),
              "sell_notional": float(sell.sum()), "fees_paid": float(fees.sum()),
              "final_total_nav": float(nav[-1]), "final_engine_nav": nav_by_engine[-1].tolist(),
              "final_engine_cash": cash.tolist(), "final_early_cash_pending_turn": locked_cash.tolist(),
              "final_engine_open_lots": [[len(lots) for lots in book] for book in holdings],
              "caps_limit_new_funding": cap_active, "minimum_sleeve_cash": min_cash,
              "retained_exposure_above_target_close_days": int((exposure > execution_cap + 1e-10).sum()),
              "operational_next_open_switches": int(switches.sum()),
              "rejection_reasons": dict(rejected), "ntb_renewals": int(ntb.sum())}
    return {"daily": nav / np.r_[frozen.INITIAL, nav[:-1]] - 1., "nav": nav, "buy": buy,
            "sell": sell, "paid": fees, "recorded": records, "attempted": attempted,
            "successful": attempts, "filled": filled, "radar_counts": coverage,
            "radar_counts_by_engine": radar_by_engine, "order_targets": np.full(n, 5),
            "ntb": ntb, "ledger": ledger, "first": int(days[0]), "switches": switches,
            "close_exposure": exposure, "execution_cap": execution_cap, "raw_signal_cap": raw_cap,
            "signal_cap": cap, "nav_by_engine": nav_by_engine}


def _annual_sharpe(returns):
    if len(returns) < 2:
        return None
    volatility = float(returns.std(ddof=1))
    return float(np.sqrt(252.) * returns.mean() / volatility) if volatility > 0 else None


def _trimmed_cagr(returns, count):
    positive = np.flatnonzero(returns > 0)
    removed = positive[np.argsort(-returns[positive], kind="stable")[:count]]
    keep = np.ones(len(returns), dtype=bool)
    keep[removed] = False
    retained = returns[keep]
    return {"cagr": float(np.prod(1. + retained) ** (252. / len(retained)) - 1.) if len(retained) else None,
            "removed": len(removed)}


def _annual_switches(switches, mask):
    n = int(mask.sum())
    return float(switches[mask].sum() * 252. / n) if n else None


def _scope_metrics(book, mask, ice_mask, amounts):
    o = frozen.metrics(book, mask, amounts)
    returns = book["daily"][mask]
    o.update(net_sharpe=_annual_sharpe(returns),
             top1_removed=_trimmed_cagr(returns, 1), top3_removed=_trimmed_cagr(returns, 3),
             annual_style_switches=_annual_switches(book["switches"], mask))
    qualified = mask & ice_mask
    ice_trades = [r for r in book["recorded"] if qualified[r[1] - book["first"]]]
    tail = sum(r[5] < -.08 for r in ice_trades)
    o.update(ice_matured_trades=len(ice_trades), ice_tail_loss_trades=tail,
             ice_tail_loss_ratio=tail / len(ice_trades) if ice_trades else None,
             any_radar_coverage=float(np.mean(book["radar_counts"][mask] > 0)) if o["days"] else None,
             average_marked_equity_exposure=None, over_cap_close_days=None, signal_target_days=None)
    if "close_exposure" in book and o["days"]:
        exposure = book["close_exposure"][mask]
        o.update(average_marked_equity_exposure=float(exposure.mean()),
                 over_cap_close_days=int((exposure > book["execution_cap"][mask] + 1e-10).sum()),
                 signal_target_days={str(pct): int(np.sum(book["signal_cap"][mask] == pct / 100.))
                                     for pct in (30, 60, 100)})
    return o


def _book_job(job):
    horizon, fee, arm = job
    data, days, policy, ranking, masks, baseline_ranking, baseline_stress = _CONTEXT
    if arm == "A4":
        book = frozen.replay(data, baseline_ranking, baseline_stress, days, 4, horizon, fee)
        raw_state = data["market"][days, 2] >= .35
        book["switches"] = np.r_[False, raw_state[1:] != raw_state[:-1]]
    else:
        book = replay_open(data, ranking[_variant(arm)], policy, days, arm, horizon, fee)
        signal_state = policy.state[days]
        book["switches"] = (np.zeros(len(days), dtype=bool) if arm == ARMS[1] else
                            np.r_[False, signal_state[1:] != signal_state[:-1]])
    ice = masks["ICE_B60_LT20"]
    metrics = {window: _scope_metrics(book, mask, ice, data["amount20"]) for window, mask in masks.items()}
    streams = {"returns": book["daily"], "two_way_turnover": (book["buy"] + book["sell"]) / book["nav"],
               "fee_nav_burden": book["paid"] / book["nav"], "style_switch": book["switches"].astype(float)}
    for key in ("close_exposure", "signal_cap"):
        if key in book:
            streams[key] = book[key]
    return job, {"slices": metrics, "ledger": book["ledger"], "streams": streams}


def compress(matrix):
    array = np.asarray(matrix, dtype="<f8", order="C")
    return {"dtype": "<f8", "order": "C", "shape": list(array.shape), "encoding": "base64(zlib(raw))",
            "encoded": b64encode(zlib.compress(array.tobytes(), 6)).decode("ascii")}


def decompress(blob):
    if blob["dtype"] != "<f8" or blob["order"] != "C" or blob["encoding"] != "base64(zlib(raw))":
        raise RuntimeError("B149_UNSUPPORTED_B148_DAILY_STREAM")
    return np.frombuffer(zlib.decompress(b64decode(blob["encoded"], validate=True)),
                         dtype="<f8").reshape(blob["shape"])


def _baseline_check(baseline, days, data, results):
    axis = baseline["return_axis"]
    expected_arm = frozen.ARMS[4]
    if axis["date"] != data["calendar"][days].tolist() or axis["arm"][4] != expected_arm:
        raise RuntimeError("B149_B148_BASELINE_AXIS")
    proof = {}
    for h, fee in product(HORIZONS, FEES):
        key = f"light_H{h}_{fee}bp"
        received = results[h, fee, "A4"]
        prior = baseline["daily_streams"][key]
        exact = {}
        for field in ("returns", "two_way_turnover", "fee_nav_burden"):
            actual = received["streams"][field]
            signed = decompress(prior[field])[:, 4]
            if actual.tobytes() != signed.tobytes():
                raise RuntimeError(f"B149_A4_NOT_BIT_EXACT:{key}:{field}:{np.max(np.abs(actual-signed))}")
            exact[field] = {"bit_exact": True, "max_abs_error": 0., "sessions": len(actual)}
        expected = baseline["families"][f"light_H{h}"][str(fee)]["accounts"][expected_arm]["slices"]
        for window, current in received["slices"].items():
            for metric in ("cagr", "maxdd", "calmar", "absolute_win", "annual_two_way_turnover"):
                if current[metric] != expected[window][metric]:
                    raise RuntimeError(f"B149_A4_METRIC_MISMATCH:{key}:{window}:{metric}")
        proof[key] = exact
    return proof


def _difference(record, other, key):
    a, b = record[key], other[key]
    return a - b if a is not None and b is not None else None


def _add_stats(slices, references, audits, arm_index):
    for window, metric in slices.items():
        a4, static = (r[window] for r in references)
        bh, dsr, counter = audits[window]
        if a4["annual_two_way_turnover"]:
            metric["annual_turnover_reduction_vs_A4"] = 1. - metric["annual_two_way_turnover"] / a4["annual_two_way_turnover"]
        else:
            metric["annual_turnover_reduction_vs_A4"] = None
        for label, ref in (("A4", a4), ("S0", static)):
            metric[f"cagr_delta_vs_{label}"] = _difference(metric, ref, "cagr")
            metric[f"maxdd_improvement_vs_{label}"] = _difference(metric, ref, "maxdd")
            metric[f"net_sharpe_delta_vs_{label}"] = _difference(metric, ref, "net_sharpe")
            metric[f"calmar_delta_vs_{label}"] = _difference(metric, ref, "calmar")
        metric.update(bh_q=bh["adjusted_q"][arm_index], raw_p=bh["raw_p"][arm_index],
                      dsr=dsr["deflated_sharpe"][arm_index],
                      bh_q_vs_S0=counter["adjusted_q"][arm_index] if counter else None)


def _selection(families, streams):
    main = families["light_H5"]["40"]["accounts"]
    stressed = families["light_H5"]["60"]["accounts"]
    differential = streams["light_H5_40bp"]["returns"][:, 5] - streams["light_H5_40bp"]["returns"][:, 4]
    sa_ir = _annual_sharpe(differential)
    evidence = {}
    for arm in DYNAMIC:
        score = main[arm]["slices"][FULL]
        cost = stressed[arm]["slices"][FULL]
        drawdown = score["maxdd_improvement_vs_A4"]
        sharpe = score["net_sharpe_delta_vs_S0"]
        calmar = score["calmar_delta_vs_S0"]
        gates = {"maxdd_improves_at_least_5pp": drawdown is not None and drawdown >= .05,
                 "positive_60bp_full": cost["cagr"] is not None and cost["cagr"] > 0.,
                 "sharpe_beats_static": sharpe is not None and sharpe > 0.,
                 "calmar_beats_static": calmar is not None and calmar > 0.,
                 "sa_ir_gate": arm != "A7_WITH_SA" or (sa_ir is not None and sa_ir >= .15)}
        evidence[arm] = {"gates": gates, "eligible": all(gates.values()), "calmar": score["calmar"],
                         "cagr": score["cagr"], "cagr_60bp": cost["cagr"],
                         "maxdd_improvement_vs_A4": drawdown, "net_sharpe_delta_vs_S0": sharpe,
                         "calmar_delta_vs_S0": calmar}
    eligible = [k for k, v in evidence.items() if v["eligible"]]
    winner = min(eligible, key=lambda k: (-evidence[k]["calmar"], -evidence[k]["cagr"], k)) if eligible else None
    return {"winner": winner, "shadow_arm": winner or "A4",
            "status": "DYNAMIC_PASSES_PREDECLARED_GATES" if winner else "NO_DYNAMIC_PROMOTION",
            "sa_full_window_paired_net_annual_ir": sa_ir, "sa_gate_required": .15,
            "sa_is_eligible_module": sa_ir is not None and sa_ir >= .15, "arms": evidence,
            "scope": "OOS compared through 20261201; selection-aware retrospective evidence"}


def summarize(data, prediction, extra, baseline, *, workers=18, progress=None, serial=False):
    global _CONTEXT
    dates = np.asarray(data["calendar"])
    days = np.flatnonzero((dates >= frozen.OOS_FIRST) & (dates <= LAST_HISTORY))
    if len(days) != 947 or dates[-1] != LAST_HISTORY:
        raise RuntimeError("B149_SIGNED_OOS_AXIS")
    masks = frozen.slice_masks(data, days)
    policy = market_policy(data, extra)
    ranks, _ = ranking_grid(data, prediction, extra, days)
    a4_rank = frozen.rank_days(data, prediction, days, True)
    _CONTEXT = data, days, policy, ranks, masks, a4_rank, frozen.stress_mask(data, days)
    jobs = list(product(HORIZONS, FEES, ARMS))
    results = {}
    try:
        if serial:
            results = dict(map(_book_job, jobs))
        else:
            with mp.get_context("fork").Pool(workers) as pool:
                for n, (job, result) in enumerate(pool.imap_unordered(_book_job, jobs), 1):
                    results[job] = result
                    if progress and (n % workers == 0 or n == len(jobs)):
                        progress("B149_REPLAY_PROGRESS", done=n, jobs=len(jobs))
    finally:
        _CONTEXT = None
    if set(results) != set(jobs):
        raise RuntimeError("B149_INCOMPLETE_SIX_ARM_GRID")
    parity = _baseline_check(baseline, days, data, results)
    families, streams = {}, {}
    for h, fee in product(HORIZONS, FEES):
        rows = [results[h, fee, a] for a in ARMS]
        all_streams = {}
        for key in ("returns", "two_way_turnover", "fee_nav_burden", "style_switch",
                    "close_exposure", "signal_cap"):
            cols = [row["streams"].get(key, np.full(len(days), np.nan)) for row in rows]
            all_streams[key] = np.column_stack(cols)
        streams[f"light_H{h}_{fee}bp"] = all_streams
        returns = all_streams["returns"]
        audits = {name: (paired_audit(returns[mask], 0), dsr_audit(returns[mask]),
                         paired_audit(returns[mask], 1)) for name, mask in masks.items()}
        accounts = {}
        for i, arm in enumerate(ARMS):
            _add_stats(rows[i]["slices"], (rows[0]["slices"], rows[1]["slices"]), audits, i)
            accounts[arm] = {k: rows[i][k] for k in ("slices", "ledger")}
        families.setdefault(f"light_H{h}", {})[str(fee)] = {
            "accounts": accounts,
            "testing": {name: {"bh_vs_A4": outputs[0], "dsr_n6": outputs[1], "bh_vs_S0": outputs[2]}
                        for name, outputs in audits.items()}}
    selection = _selection(families, streams)
    return {"families": families,
            "daily_streams": {k: {name: compress(v) for name, v in x.items()} for k, x in streams.items()},
            "ablation": selection, "baseline_a4_parity": parity,
            "return_axis": {"date": dates[days].tolist(), "arm": list(ARMS),
                            "masked_day_indices": {w: np.flatnonzero(m).tolist() for w, m in masks.items()}},
            "replay_workers_actual": len({r["ledger"]["pid"] for r in results.values()}),
            "replay_jobs": len(jobs)}


def _name_asof(data, code, date):
    name = str(data["names"][code] or "")
    origins = data.get("names_source")
    source = str(origins[code]) if origins is not None else ""
    if source[:8].isdigit() and int(source[:8]) > date:
        return "", ""
    normal = name.strip().upper().replace(" ", "").replace("＊", "*")
    if normal.startswith(("ST", "*ST", "S*ST", "SST")):
        raise RuntimeError(f"B149_STATIC_ST_IN_SHADOW:{data['codes'][code]}:{date}")
    return name, source


def _finite_or_none(value):
    return float(value) if np.isfinite(value) else None


def _shadow_outcome(data, row, local, ranks, days, engine):
    D = int(days[local])
    last = int(days[-1])
    code = int(data["code"][row])
    opening_idx = D + 1
    pending = {"maturity_status": "PENDING_MATURITY", "d1_open_to_exit_net_ret_40bp": None,
               "actual_exit_date": None, "early_stop_triggered": None, "ntb_renewals_asof": None}
    if opening_idx > last:
        return pending
    opening = float(data["market_open"][code, opening_idx])
    if not frozen._positive_price(opening):
        return {**pending, "maturity_status": "NO_VERIFIED_D1_OPEN"} if int(data["calendar"][opening_idx]) <= LAST_HISTORY else pending
    if not data["buy_open"][code, opening_idx]:
        return {**pending, "maturity_status": "UNFILLABLE_D1"}
    lot = frozen.Lot(int(row), code, D, opening_idx, opening, 1., 1. / 1.002, D + 5)
    if data["early_trigger"][lot.row]:
        lot.wait_open, lot.early, lot.close_reason = True, True, "BREAK_SIGNAL_LOW"
    for day in range(opening_idx + 1, last + 1):
        opening = _sell_at_open(data, lot, day, ranks[day - 1 - int(days[0])][engine])
        if opening is not None:
            factor = _price_factor(data, code, day, lot.entry, opening)
            if factor is None:
                raise RuntimeError("B149_SHADOW_INVALID_SETTLEMENT")
            return {"maturity_status": "MATURED", "d1_open_to_exit_net_ret_40bp": factor * (.998 / 1.002) - 1.,
                    "actual_exit_date": int(data["calendar"][day]), "early_stop_triggered": lot.early,
                    "ntb_renewals_asof": lot.retained_sessions}
    return {**pending, "early_stop_triggered": lot.early, "ntb_renewals_asof": lot.retained_sessions}


def shadow(data, prediction, extra, arm, last):
    calendar = np.asarray(data["calendar"])
    days = np.flatnonzero((calendar >= FIRST) & (calendar <= last))
    if len(days) < 1 or calendar[days[-1]] != last or arm == ARMS[1] or arm not in ARMS:
        raise ValueError("B149_SHADOW_AXIS")
    policy = market_policy(data, extra)
    ranks, counts = ranking_grid(data, prediction, extra, days)
    active_ranks = ranks[_variant(arm)]
    original_rows = {}
    if arm == "A4":
        original_rows = {(r["date"], r["rank"]): r for r in
                         frozen.sample_rows(data, prediction, 4, first=FIRST, last=last)}
        selected = frozen.rank_days(data, prediction, days, True)
    else:
        selected = _active_pair(arm, active_ranks, policy, data, days)
    original_stress = frozen.stress_mask(data, days) if arm == "A4" else None
    rows, daily = [], []
    for local, (D, ranker) in enumerate(zip(days, selected, strict=True)):
        date = int(calendar[D])
        engine = max(0, int(policy.state[D]))
        breadth = data["market"][D, 2]
        if arm == "A4":
            effective_cap = 50 if original_stress[local] else 100
        else:
            effective_cap = 100 if arm == "A5" else int(policy.cap[D])
        stages = counts[_variant(arm)][local][engine] if arm in ARMS[4:] else None
        potential = counts["no_sa"][local][engine]
        session = {"date": date, "arm": arm, "breadth": _finite_or_none(breadth),
                   "B60_3d": _finite_or_none(policy.breadth3[D]),
                   "B60_3d_state": ("BEAR" if engine == 0 else "NON_BEAR") if policy.state[D] >= 0 else "UNKNOWN",
                   "regime_engine": ranker.engine, "crash": bool(policy.crash[D]),
                   "target_cap_pct": effective_cap, "KB08_diagnostic_cap_pct": int(policy.cap[D]),
                   "ice_funnel_active": stages is not None, "ice_funnel_survivors": stages[-1] if stages is not None else None,
                   "ice_funnel_stage_counts": stages, "ice_funnel_diagnostic_survivors": potential[-1] if potential is not None else None,
                   "shadow_status": "PARTIAL" if date > LAST_HISTORY else "SIGNED_HISTORICAL",
                   "radar_count": len(ranker.picks)}
        daily.append(session)
        if not len(ranker.picks):
            rows.append({**session, "rank": None, "symbol": "", "name": "", "name_source": "",
                         "score": None, "fip_60": None, "amount20_yi": None, "order_rank_in_scope": False,
                         "maturity_status": "NO_ELIGIBLE_PICK", "d1_open_to_exit_net_ret_40bp": None,
                         "actual_exit_date": None, "early_stop_triggered": None, "ntb_renewals_asof": None})
        for rank, (row, score) in enumerate(zip(ranker.picks, ranker.scores, strict=True), 1):
            code = int(data["code"][row])
            name, origin = _name_asof(data, code, date)
            old = original_rows.get((date, rank))
            base = {**session, "rank": rank, "symbol": str(data["codes"][code]), "name": name,
                    "name_source": origin, "score": float(score), "fip_60": _finite_or_none(data["fip_60"][row]),
                    "amount20_yi": float(data["amount20"][row] / 1e8),
                    "order_rank_in_scope": effective_cap > 0 and rank <= (2 if arm == "A4" and effective_cap == 50 else 5)}
            outcomes = ("maturity_status", "d1_open_to_exit_net_ret_40bp", "actual_exit_date",
                        "early_stop_triggered", "ntb_renewals_asof")
            if old:
                if old["symbol"] != base["symbol"] or old["score"] != base["score"]:
                    raise RuntimeError(f"B149_REUSED_A4_SAMPLE_INTERNAL_MISMATCH:{date}:{rank}")
                outcome = {k: old[k] for k in outcomes}
            else:
                outcome = _shadow_outcome(data, int(row), local, active_ranks, days, engine)
            rows.append({**base, **outcome})
    return {"arm": arm, "rows": rows, "daily": daily, "first": FIRST, "last": last,
            "trade_days": len(days), "candidates": sum(row["rank"] is not None for row in rows),
            "shadow_only": True, "fit": 0}


def shadow_overlap(reference, current):
    rows = {(r["date"], r["rank"]): r for r in reference["rows"]}
    recent = {(r["date"], r["rank"]): r for r in current["rows"] if r["date"] <= reference["last"]}
    fields = ("symbol", "regime_engine", "B60_3d_state", "target_cap_pct", "ice_funnel_survivors",
              "ice_funnel_diagnostic_survivors", "KB08_diagnostic_cap_pct", "order_rank_in_scope")
    mature = 0
    if rows.keys() != recent.keys():
        raise RuntimeError("B149_SELECTED_SHADOW_OVERLAP_KEYS")
    for key, one in rows.items():
        other = recent[key]
        if any(one[k] != other[k] for k in (*fields, "score", "B60_3d")):
            raise RuntimeError(f"B149_SELECTED_SHADOW_OVERLAP:{key}")
        if one["maturity_status"] == "MATURED":
            mature += 1
            if (other["maturity_status"] != "MATURED" or one["actual_exit_date"] != other["actual_exit_date"]
                    or abs(one["d1_open_to_exit_net_ret_40bp"] - other["d1_open_to_exit_net_ret_40bp"]) > 2e-6):
                raise RuntimeError(f"B149_SELECTED_SHADOW_MATURE_DRIFT:{key}")
    prior = {r["date"]: r for r in reference["daily"]}
    post = {r["date"]: r for r in current["daily"] if r["date"] <= reference["last"]}
    if prior != post:
        raise RuntimeError("B149_SELECTED_SHADOW_DAILY_STATE_DRIFT")
    return {"rows": len(rows), "days": len(prior), "matured_outcomes_compared": mature,
            "matched_rate": 1., "exact_scores": True}


def frozen_sample_overlap(data, prediction, baseline_history, baseline_live=None):
    """Compare B148-origin frozen ranks independently of B149 arm selection."""
    historical_ref = baseline_history["history_month_reference"]
    actual = frozen.sample_rows(data, prediction, 4, first=frozen.LIVE_FIRST,
                                last=int(data["calendar"][-1]))
    new = {(r["date"], r["rank"]): r for r in actual}
    latest = LAST_HISTORY if baseline_live is None else 20261203
    old = historical_ref if baseline_live is None else [
        r for r in baseline_live["month_sample"]["rows"] if r["date"] <= latest]
    lookup = {(r["date"], r["rank"]): r for r in old}
    matched = {k: r for k, r in new.items() if k[0] <= latest}
    if lookup.keys() != matched.keys() or not lookup:
        raise RuntimeError("B149_FROZEN_B148_SHADOW_AXIS")
    scores = ("score", "fip_60")
    identity = ("symbol", "regime_engine", "whitebox_bits", "stress_half_new")
    mature = 0
    for key, ref in lookup.items():
        r = matched[key]
        if any(ref[k] != r[k] for k in identity + scores):
            raise RuntimeError(f"B149_FROZEN_B148_SHADOW_DRIFT:{key}:{ref['score']}:{r['score']}")
        if ref["maturity_status"] == "MATURED":
            mature += 1
            if (r["maturity_status"] != "MATURED" or r["actual_exit_date"] != ref["actual_exit_date"]
                    or abs(r["d1_open_to_exit_net_ret_40bp"] - ref["d1_open_to_exit_net_ret_40bp"]) > 2e-6):
                raise RuntimeError(f"B149_FROZEN_B148_MATURE_DRIFT:{key}")
    return {"rows": len(lookup), "latest_compared": latest, "matured_outcomes_compared": mature,
            "matched_rate": 1., "exact_scores": True}

# B1-49 R1 strict bridge additive entry. Original code above is byte-preserved.
def replay_execution_bridge(data, prediction, extra, days, arm, horizon, fee, *, execution_bundle):
    """Run one source-pinned strategy through the common causal order contract.

    A4_ARCHIVE calls the unchanged legacy replay for reference only.
    A4_EXEC_BRIDGE shares execution with the five other arms; it is not a new
    strategy hypothesis. Missing PIT/auction evidence raises an explicit UNKNOWN
    and no performance or NAV output may be published for that incomplete run.
    This function performs no data reads, model training, or broker calls.
    """
    from b1_49_exec_bridge import replay as strict_replay
    days = np.asarray(days, dtype=int)
    if arm == "A4_ARCHIVE":
        ranks = frozen.rank_days(data, prediction, days, True)
        return frozen.replay(data, ranks, frozen.stress_mask(data, days), days, 4, horizon, fee)
    if arm not in ("A4_EXEC_BRIDGE", *ARMS[1:]):
        raise ValueError("B149_R1_ARM_SCOPE")
    policy = market_policy(data, extra)
    if arm == "A4_EXEC_BRIDGE":
        original = frozen.rank_days(data, prediction, days, True)
        ranks = [(one, one) for one in original]
        stress = frozen.stress_mask(data, days)
    else:
        grids, _ = ranking_grid(data, prediction, extra, days)
        ranks = grids[_variant(arm)]
        stress = None
    return strict_replay(data=data, ranks=ranks, policy=policy, days=days, arm=arm,
                         horizon=horizon, fee=fee, bundle=execution_bundle, frozen=frozen,
                         a4_stress=stress)
