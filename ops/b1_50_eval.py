"""B1-50 common short-book, scope, overlap and trimmed-return audits."""

from datetime import date
import math

import numpy as np

from b1_47_eval import (
    BOOTSTRAP_BLOCK,
    BOOTSTRAP_SEED,
    BOOTSTRAP_TRIALS,
    _drawdown,
    bh_adjust,
)
from b1_48_eval import rank_days, stress_mask
from b1_50_sim import EXECUTION_MODES, FEES, HORIZONS, INITIAL_CASH, replay


SHORT_ARMS = ("A4_R1_SIM", "V192_RAW", "V192_KB_TIMING",
              "V192_M5_STRICT_PIT_RIDGE", "V193_RAW")
FULL = "OOS_2023_2026"
NOV = "NOV_20261103_20261201"
FIRST = 20230103
LAST = 20261201
NOV_FIRST = 20261103
LATEST_SIGNAL = 20261203
SESSION_COUNT = 947
A4 = SHORT_ARMS[0]
CAP = EXECUTION_MODES[0]


def day_text(value):
    return date(int(value) // 10000, int(value) // 100 % 100, int(value) % 100).isoformat()


def short_code(value):
    symbol = str(value).split(".", 1)[0]
    if len(symbol) != 6 or not symbol.isdigit():
        raise ValueError(f"B150_INVALID_FROZEN_SYMBOL_{value}")
    return symbol


def a4_picks(data, predictions, days):
    ranks = rank_days(data, predictions, days, True)
    pressure = stress_mask(data, days)
    result, metadata = {}, {}
    for idx, (day, rank) in enumerate(zip(days, ranks, strict=True)):
        label = day_text(data["calendar"][day])
        if rank.engine == "UNKNOWN_B60":
            continue
        count = 2 if pressure[idx] else 5
        result[label] = [short_code(data["codes"][data["code"][row]]) for row in rank.picks[:count]]
        metadata[label] = {"engine": rank.engine, "stress_top2": bool(pressure[idx]),
                           "scores": [float(score) for score in rank.scores[:count]]}
    return result, metadata


def _trade_stats(trades):
    if not trades:
        return {"matured_n": 0, "absolute_win": None, "win_loss_ratio": None,
                "mean_trade_net_bp": None, "deferred_exit_n": 0, "action_proxy_exit_n": 0}
    net = np.asarray([x.net_return for x in trades])
    wins, losses = net[net > 0], net[net < 0]
    return {"matured_n": len(net), "absolute_win": float(len(wins) / len(net)),
            "win_loss_ratio": float(wins.mean() / -losses.mean()) if len(wins) and len(losses) else None,
            "mean_trade_net_bp": float(net.mean() * 10000),
            "deferred_exit_n": sum(x.deferred_sessions > 0 for x in trades),
            "action_proxy_exit_n": sum(x.action_proxy for x in trades)}


def _portfolio_stats(returns):
    if not len(returns):
        return {"cagr": None, "max_drawdown": None, "sharpe": None, "calmar": None}
    if np.any(~np.isfinite(returns)) or np.any(returns <= -1):
        raise RuntimeError("B150_INVALID_MARKED_RETURN")
    log = np.log1p(returns)
    cagr = float(np.expm1(log.mean() * 252))
    dd = _drawdown(np.exp(np.cumsum(log)))
    sd = returns.std(ddof=1) if len(returns) > 1 else 0
    return {"cagr": cagr, "max_drawdown": dd,
            "sharpe": float(returns.mean() / sd * math.sqrt(252)) if sd > 0 else None,
            "calmar": cagr / -dd if dd < 0 else None}


def _scope_metrics(book, days, keep):
    n = int(keep.sum())
    if not n:
        return {"sessions": 0, **_portfolio_stats(np.array([])), **_trade_stats([])}
    first = int(days[0])
    selected = [trade for trade in book["trades"] if keep[trade.signal_idx - first]]
    nav = book["nav"]
    prior_nav = np.r_[float(INITIAL_CASH), nav[:-1]]
    orders = int(book["orders"][keep].sum())
    opening_rejects = int(book["opening_rejects"][keep].sum())
    picked = int(book["picks"][keep].sum())
    gap_n = int(book["gap_n"][keep].sum())
    return {"sessions": n, **_portfolio_stats(book["returns"][keep]), **_trade_stats(selected),
            "issued_buy_order_days": int(np.count_nonzero(book["orders_by_session"][keep])),
            "issued_buy_order_coverage": float(np.count_nonzero(book["orders_by_session"][keep]) / n),
            "signal_nonempty_days": int(np.count_nonzero(book["source_picks"][keep])),
            "mean_stock_utilization": float((book["invested"] / nav)[keep].mean()),
            "annual_two_way_turnover": float(((book["buys"] + book["sells"]) / prior_nav)[keep].mean() * 252),
            "signal_picks_considered": picked, "buy_orders_issued": orders,
            "buy_filled": int(book["filled"][keep].sum()), "buy_rejected_at_open": opening_rejects,
            "buy_reject_at_open_rate": opening_rejects / orders if orders else None,
            "buy_all_in_nonfill_rate": (picked - int(book["filled"][keep].sum())) / picked if picked else None,
            "observed_open_gap_n": gap_n,
            "mean_observed_open_gap": float(book["gap_sum"][keep].sum() / gap_n) if gap_n else None,
            "mean_observed_positive_open_gap": float(book["positive_gap_sum"][keep].sum() / gap_n) if gap_n else None,
            "observed_open_gap_above_2pct_n": int(book["gap_over_cap_n"][keep].sum()),
            "simulated_fees": float(book["fees"][keep].sum()),
            "pending_trades_from_signal_slice": sum(bool(keep[idx - first]) for idx in book["open_signal_idx"])}


def _distinct_longest_run(available):
    actual = np.flatnonzero(available)
    if not len(actual):
        return actual
    segments = np.split(actual, np.flatnonzero(np.diff(actual) != 1) + 1)
    return max(segments, key=len)


def _scope_masks(dates, breadth, scope):
    return {scope: np.ones(len(dates), dtype=bool),
            **{str(year): dates // 10000 == year for year in (2023, 2024, 2025, 2026)},
            "BEAR_B60_LT35": np.isfinite(breadth) & (breadth < .35),
            "ICE_B60_LT20": np.isfinite(breadth) & (breadth < .20),
            NOV: (dates >= NOV_FIRST) & (dates <= LAST)}


def _trim(book, days, dates):
    ret = book["returns"]
    sorted_sessions = np.lexsort((np.arange(len(days)), -ret))
    records = {}
    for count in (1, 3):
        removed = tuple(int(x) for x in sorted_sessions[:count] if ret[x] > 0.)
        keep = np.ones(len(days), dtype=bool)
        keep[list(removed)] = False
        removed_dates = {int(days[x]) for x in removed}
        retained_trades = [trade for trade in book["trades"] if trade.exit_idx not in removed_dates]
        records[str(count)] = {"removed_dates": [day_text(dates[x]) for x in removed],
                               "removed_returns": [float(ret[x]) for x in removed],
                               "remaining_sessions": int(keep.sum()),
                               **_portfolio_stats(ret[keep]), **_trade_stats(retained_trades)}
    anomaly = np.flatnonzero(dates == 20241017)
    if len(anomaly):
        idx = int(anomaly[0])
        matches = [trade for trade in book["trades"] if trade.exit_idx == int(days[idx])]
        records["focus_2024_10_17"] = {"portfolio_return": float(ret[idx]),
            "positive_return_rank": int(np.flatnonzero(sorted_sessions == idx)[0] + 1) if ret[idx] > 0. else None,
            "sell_gross": float(book["sells"][idx]), "buy_gross": float(book["buys"][idx]),
            **_trade_stats(matches)}
    return records


def _cash_bootstrap(returns):
    """Circular, null-centered block resampling of daily excess log returns."""
    n = len(returns)
    log = np.log1p(returns)
    observed = log.mean(axis=0)
    centered = log - observed
    extended = np.concatenate((centered, centered[:BOOTSTRAP_BLOCK]))
    prefix = np.vstack((np.zeros(log.shape[1]), np.cumsum(extended, axis=0)))
    full_blocks, tail = divmod(n, BOOTSTRAP_BLOCK)
    bounds = np.arange(n)
    blocks = prefix[bounds + BOOTSTRAP_BLOCK] - prefix[bounds]
    final = prefix[bounds + tail] - prefix[bounds] if tail else None
    centered_means = np.empty((BOOTSTRAP_TRIALS, log.shape[1]))
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    for first in range(0, BOOTSTRAP_TRIALS, 250):
        end = min(first + 250, BOOTSTRAP_TRIALS)
        starts = rng.integers(0, n, size=(end - first, full_blocks + bool(tail)))
        total = blocks[starts[:, :full_blocks]].sum(axis=1)
        if tail:
            total += final[starts[:, -1]]
        centered_means[first:end] = total / n
    p = ((centered_means >= observed).sum(axis=0) + 1) / (BOOTSTRAP_TRIALS + 1.)
    lower = np.expm1(252 * (observed - np.quantile(centered_means, .95, axis=0)))
    return lower, p, bh_adjust(p)


def _gate(rows, books, names):
    lower, pvalues, qvalues = _cash_bootstrap(np.column_stack([
        books[(arm, 5, 40, CAP)]["returns"] for arm in names])) if names else ([], [], [])
    out = {}
    eligible = []
    for idx, name in enumerate(names):
        forty = rows[(name, 5, 40, CAP)]
        sixty = rows[(name, 5, 60, CAP)]
        result = {"40bp_raw_p_vs_cash": float(pvalues[idx]), "40bp_bh_q_vs_cash": float(qvalues[idx]),
                  "40bp_cagr_lower_95_vs_cash": float(lower[idx]),
                  "40bp_positive_significant": bool(lower[idx] > 0 and forty["slices"][FULL]["cagr"] > 0),
                  "60bp_positive": sixty["slices"][FULL]["cagr"] > 0,
                  "40bp_top3_positive": forty["trim"]["3"]["cagr"] > 0,
                  "60bp_top3_positive": sixty["trim"]["3"]["cagr"] > 0,
                  "finite_40bp_calmar": forty["slices"][FULL]["calmar"] is not None}
        result["qualified"] = all(value for key, value in result.items() if key not in (
            "40bp_raw_p_vs_cash", "40bp_bh_q_vs_cash", "40bp_cagr_lower_95_vs_cash"))
        if result["qualified"]:
            eligible.append(name)
        out[name] = result
    def order(name):
        metrics = rows[(name, 5, 40, CAP)]["slices"][FULL]
        return metrics["calmar"], metrics["cagr"], -SHORT_ARMS.index(name)
    winner = max(eligible, key=order) if eligible else "NO_QUALIFIED_SHORT_TERM_WINNER"
    return {"qualifying_winner": winner, "checks": out,
            "method": "Positive basic one-sided 95% lower annualized bound; circular 20-session bootstrap of centered daily log returns vs zero. BH reported as an audit only.",
            "bootstrap_block": BOOTSTRAP_BLOCK, "bootstrap_trials": BOOTSTRAP_TRIALS,
            "bootstrap_seed": BOOTSTRAP_SEED, "alpha_cagr_one_sided": .05,
            "trim_requirement": "positive 40bp and 60bp compounded CAGR after removing three highest positive return dates",
            "qualified_ranking": "40bp H5 capped Calmar; tie-break CAGR then dispatch order"}


def _corr(left, right):
    if len(left) < 3 or left.std() == 0. or right.std() == 0.:
        return None
    return float(np.corrcoef(left, right)[0, 1])


def pick_set_overlap(left, right):
    """Canonicalize exchange-qualified and six-digit spellings on the verified symbol axis."""
    if left is None or right is None:
        return None, None
    a, b = {short_code(code) for code in left}, {short_code(code) for code in right}
    shared, union = len(a & b), a | b
    return shared, shared / len(union) if union else None


def _read_daily_picks(row, arm):
    raw = row[f"{arm}_picks"]
    if raw is None:
        return None
    return raw.split("|") if raw else []


def update_daily_pick_overlap(row):
    """Update only set-derived fields, preserving published pick spellings."""
    reference = _read_daily_picks(row, A4)
    for arm in SHORT_ARMS[1:]:
        if f"{arm}_picks" not in row:
            continue
        common, jaccard = pick_set_overlap(reference, _read_daily_picks(row, arm))
        row[f"{arm}_intersection"] = common
        row[f"{arm}_jaccard"] = jaccard


def rebuild_daily_overlap(daily_rows, availability):
    """Recompute aggregate and row diagnostics using checkpoint primitives only."""
    dates = [row["date"] for row in daily_rows]
    if len(dates) != len(set(dates)) or dates != sorted(dates):
        raise RuntimeError("B150_RECOMPUTE_OVERLAP_DATE_AXIS")
    breadth = {row["date"]: row["b60"] for row in daily_rows}
    picks = {arm: {} for arm in SHORT_ARMS}
    returns = {arm: {} for arm in SHORT_ARMS}
    fixed = []
    for original in daily_rows:
        for arm in SHORT_ARMS:
            tokens = _read_daily_picks(original, arm)
            if (tokens is not None) != original[f"{arm}_source_known"]:
                raise RuntimeError("B150_RECOMPUTE_OVERLAP_SOURCE_COVERAGE")
            if tokens is not None:
                picks[arm][original["date"]] = tokens
            value = original[f"{arm}_h5_40bp_capped_return"]
            if value is not None:
                returns[arm][original["date"]] = value
        row = original.copy()
        update_daily_pick_overlap(row)
        fixed.append(row)
    return fixed, _overlap(picks, dates, breadth, returns, availability)


def _overlap(picks, date_axis, breadth, daily, availability):
    records = []
    a4 = picks[A4]
    main = daily.get(A4, {})
    for arm in SHORT_ARMS[1:]:
        other = picks[arm]
        r = daily.get(arm, {})
        overlap_days = []
        for dt in date_axis:
            if dt not in a4 or dt not in other:
                continue
            _, score = pick_set_overlap(a4[dt], other[dt])
            overlap_days.append((dt, score))
        scores = [v for _, v in overlap_days if v is not None]
        bear_scores = [v for dt, v in overlap_days if v is not None and breadth[dt] < .35]
        matched = [dt for dt in date_axis if dt in main and dt in r]
        bears = [dt for dt in matched if breadth[dt] < .35]
        matched_corr = _corr(np.array([main[d] for d in matched]), np.array([r[d] for d in matched]))
        bear_corr = _corr(np.array([main[d] for d in bears]), np.array([r[d] for d in bears]))
        full = availability[arm]["status"] == "FULL_OOS"
        records.append({"arm": arm, "scope_status": availability[arm]["status"],
                        "covered_overlap_sessions": len(overlap_days), "jaccard_denominator": len(scores),
                        "both_empty_excluded": len(overlap_days) - len(scores),
                        "mean_jaccard_observed": float(np.mean(scores)) if scores else None,
                        "bear_jaccard_denominator": len(bear_scores),
                        "bear_mean_jaccard_observed": float(np.mean(bear_scores)) if bear_scores else None,
                        "matched_return_sessions": len(matched), "matched_bear_return_sessions": len(bears),
                        "full_pearson_h5_40bp": matched_corr if full else None,
                        "bear_pearson_h5_40bp": bear_corr if full else None,
                        "partial_pearson_h5_40bp": matched_corr if not full else None,
                        "partial_bear_pearson_h5_40bp": bear_corr if not full else None})
    return records


def _day_rows(data, days, iso, picks, a4_meta, daily):
    output = []
    for i, d in enumerate(iso):
        row = {"date": d, "table_section": "NOV_NEAR_MONTH" if NOV_FIRST <= data["calendar"][days[i]] <= LAST
               else "HISTORY_DAILY", "b60": float(data["market"][days[i], 2]),
               "A4_engine": a4_meta.get(d, {}).get("engine"),
               "A4_stress_top2": a4_meta.get(d, {}).get("stress_top2")}
        for arm in SHORT_ARMS:
            current = picks[arm].get(d)
            row[f"{arm}_source_known"] = current is not None
            row[f"{arm}_picks"] = "|".join(current) if current is not None else None
            row[f"{arm}_h5_40bp_capped_return"] = daily.get(arm, {}).get(d)
        update_daily_pick_overlap(row)
        output.append(row)
    return output


def _decode(frozen_picks, symbols):
    return tuple(symbols.get(short_code(code)) for code in frozen_picks)


def historical(data, predictions, sources, *, progress=None):
    calendar = np.asarray(data["calendar"])
    days = np.flatnonzero((calendar >= FIRST) & (calendar <= LAST))
    dates = calendar[days]
    if (len(days) != SESSION_COUNT or dates[0] != FIRST or dates[-1] != LAST or calendar[-1] != LAST
            or np.any(np.diff(days) != 1)):
        raise RuntimeError(f"B150_FROZEN_CALENDAR_MISMATCH_n{len(days)}")
    iso = [day_text(dt) for dt in dates]
    breadth = np.asarray(data["market"])[days, 2]
    bmap = dict(zip(iso, breadth, strict=True))
    symbols = {short_code(code): i for i, code in enumerate(data["codes"])}
    if len(symbols) != len(data["codes"]):
        raise RuntimeError("B150_DUPLICATE_EXECUTION_SYMBOL")
    a4, a4_meta = a4_picks(data, predictions, days)
    picks = {A4: a4, **{arm: sources["picks"].get(arm, {}) for arm in SHORT_ARMS[1:]}}
    if len(a4) != SESSION_COUNT:
        raise RuntimeError("B150_A4_FROZEN_FULL_DATE_COVERAGE")
    rows, books, availability, daily = {}, {}, {}, {}
    full_arms = []
    for arm in SHORT_ARMS:
        selected = picks[arm]
        covered = np.isin(iso, list(selected))
        used = _distinct_longest_run(covered)
        if len(used) == len(days):
            status = "FULL_OOS"
            full_arms.append(arm)
        elif len(used) >= 2:
            status = "PARTIAL_OOS"
        else:
            status = "UNAVAILABLE_ON_HOST"
        actual_days = days[used]
        scope = FULL if status == "FULL_OOS" else "OBSERVED_CONTIGUOUS_DIAGNOSTIC"
        unavailable_codes = sorted({code for dt, observed in selected.items() if dt in bmap
                                    for code in observed if short_code(code) not in symbols})
        availability[arm] = {"status": status, "source_covered_sessions": int(covered.sum()),
                             "genuine_no_pick_sessions": sum(dt in selected and not selected[dt] for dt in iso),
                             "source_unknown_sessions": SESSION_COUNT - int(covered.sum()),
                             "sim_scope": scope if len(used) >= 2 else None,
                             "sim_sessions": len(used) if len(used) >= 2 else 0,
                             "sim_first": iso[used[0]] if len(used) >= 2 else None,
                             "sim_last": iso[used[-1]] if len(used) >= 2 else None,
                             "picks_missing_from_signed_mark_universe": unavailable_codes,
                             "source_scope": sources.get("coverage", {}).get(arm)}
        if status == "UNAVAILABLE_ON_HOST":
            continue
        if arm != "V193_RAW" and any(len(selected[iso[i]]) > 5 for i in used):
            raise RuntimeError("B150_TOP5_SOURCE_COUNT_BOUNDARY_" + arm)
        frozen = [_decode(selected[iso[i]], symbols) for i in used]
        masks = _scope_masks(dates[used], breadth[used], scope)
        for h in HORIZONS:
            for fee in FEES:
                for mode in EXECUTION_MODES:
                    book = replay(data, actual_days, frozen, horizon=h, fee_bp=fee, mode=mode)
                    key = arm, h, fee, mode
                    rows[key] = {"arm": arm, "horizon": h, "fee_bp": fee, "execution_mode": mode,
                                 "scope_status": status, "n": len(used), "first": iso[used[0]], "last": iso[used[-1]],
                                 "slices": {name: _scope_metrics(book, actual_days, keep)
                                            for name, keep in masks.items()},
                                 "trim": _trim(book, actual_days, dates[used]),
                                 "buy_reject_reasons": book["reject_reasons"],
                                 "sell_defer_reasons": book["sell_defer_reasons"],
                                 "carry_mark_days": book["carry_mark_days"],
                                 "carry_mark_positions": book["carry_mark_positions"],
                                 "frozen_last_signal_count": book["frozen_last_signal_count"],
                                 "last_marked_nav": float(book["nav"][-1]), "last_cash": book["cash_end"]}
                    if h == 5 and mode == CAP:
                        books[key] = {"returns": book["returns"]}
                        if fee == 40:
                            daily[arm] = {iso[i]: float(r) for i, r in zip(used, book["returns"], strict=True)}
        if progress:
            progress({"phase": "B150_EVALUATED_ARM", "arm": arm, "status": status, "sessions": len(used)})

    raw_leaders = {str(fee): max(
        full_arms, key=lambda arm: rows[(arm, 5, fee, CAP)]["slices"][FULL]["cagr"]
    ) if full_arms else None for fee in FEES}
    selection = _gate(rows, books, full_arms)
    overlap = _overlap(picks, iso, bmap, daily, availability)
    selection["coverage_of_declared_family"] = f"{len(full_arms)}/{len(SHORT_ARMS)}"
    selection["raw_cagr_leader_among_full_arms"] = raw_leaders
    # The work order requests correlation diagnostics, without a frozen
    # economic threshold for classifying a blend as complementary.
    selection["complement_or_substitute"] = "CANNOT_CONFIRM"
    controls = {}
    for (arm, h, fee, mode), row in rows.items():
        if mode != CAP:
            continue
        scope = FULL if row["scope_status"] == "FULL_OOS" else "OBSERVED_CONTIGUOUS_DIAGNOSTIC"
        capped = row["slices"][scope]
        uncapped = rows[(arm, h, fee, "NO_CAP_CAUSAL")]["slices"][scope]
        def diff(metric):
            a, b = capped.get(metric), uncapped.get(metric)
            return a - b if a is not None and b is not None else None
        controls[f"{arm}|H{h}|{fee}bp"] = {
            "cagr_cap_minus_no_cap": diff("cagr"), "drawdown_cap_minus_no_cap": diff("max_drawdown"),
            "open_reject_rate_cap_minus_no_cap": diff("buy_reject_at_open_rate"),
            "proxy_open_gap_gt_2pct_capped": capped.get("observed_open_gap_above_2pct_n"),
            "proxy_open_gap_gt_2pct_no_cap": uncapped.get("observed_open_gap_above_2pct_n"),
        }
    return {"history_sessions": SESSION_COUNT, "history_first": iso[0], "history_last": iso[-1],
            "availability": availability, "strategy_inputs": sources.get("metadata", {}),
            "e4_reference": sources.get("e4"), "selection": selection,
            "results": list(rows.values()), "overlap": overlap, "cap_sensitivity": controls,
            "daily": _day_rows(data, days, iso, picks, a4_meta, daily)}


def latest_signal(data, predictions, sources):
    days = np.flatnonzero(np.asarray(data["calendar"]) == LATEST_SIGNAL)
    if len(days) != 1:
        return {"status": "UNAVAILABLE_ON_HOST", "day": day_text(LATEST_SIGNAL)}
    iso = day_text(LATEST_SIGNAL)
    a4, meta = a4_picks(data, predictions, days)
    converted = {A4: a4, **{arm: sources["picks"].get(arm, {}) for arm in SHORT_ARMS[1:]}}
    row = _day_rows(data, days, [iso], converted, meta, {})[0]
    row["table_section"] = "20261203_SIGNAL_ONLY"
    return {"status": "SIGNAL_ONLY", "day": iso, "row": row, "a4_candidate_details": meta.get(iso)}
