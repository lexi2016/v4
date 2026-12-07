"""Stage B economic metrics, hard gates, and exact-calendar synergy."""

from math import fsum, isfinite
from statistics import mean, stdev

SESSIONS_PER_YEAR = 252


def nav_metrics(nav):
    if not nav or any(not isfinite(value) or value <= 0 for value in nav):
        raise ValueError("MISSING_OR_NONPOSITIVE_NAV")
    returns = [value / prior - 1 for prior, value in zip([1.0] + list(nav[:-1]), nav, strict=True)]
    peak = 1.0
    drawdowns = []
    for value in nav:
        peak = max(peak, value)
        drawdowns.append(value / peak - 1)
    cagr = nav[-1] ** (SESSIONS_PER_YEAR / len(nav)) - 1
    volatility = stdev(returns) if len(returns) > 1 else None
    sharpe = mean(returns) / volatility * SESSIONS_PER_YEAR ** .5 if volatility else None
    maxdd = min(drawdowns)
    return (dict(cagr=cagr, sharpe=sharpe, maxdd=maxdd, calmar=cagr / -maxdd if maxdd < 0 else None),
            returns, drawdowns)


def account_metrics(account):
    days = account.daily
    metrics, _, _ = nav_metrics([row["nav"] for row in days])
    count = account.counts
    requests, rejects = count["CASH_REQUESTS"], count["REJECT_INSUFFICIENT_CASH"]
    metrics.update(
        sessions=len(days), final_nav=days[-1]["nav"],
        annualized_two_way_turnover=mean(row["turnover"] for row in days) * SESSIONS_PER_YEAR,
        total_fee=fsum(row["fee"] for row in days), total_buy_notional=fsum(row["buy_notional"] for row in days),
        total_sell_notional=fsum(row["sell_notional"] for row in days),
        max_accounting_error=max(row["accounting_error"] for row in days),
        signal_count=count["SIGNALS"], cash_requests=requests, insufficient_cash_rejects=rejects,
        insufficient_cash_rate=rejects / requests if requests else None,
        insufficient_cash_per_signal=rejects / count["SIGNALS"] if count["SIGNALS"] else None,
        held_days=sum(bool(row["held_codes"]) for row in days),
        avg_held_names=mean(len(row["held_codes"]) for row in days),
        entries_filled=count["ENTRY_FILLED"] + count["ENTRY_FILLED_AFTER_DELAY"],
        entries_filled_after_proxy_delay=count["ENTRY_FILLED_AFTER_DELAY"],
        entry_deferral_sessions_stage_a=count["ENTRY_DEFERRED_STAGE_A_PROXY"],
        skipped_open=count["SKIP_OPEN_AT_LIMIT_UP"] + count["SKIP_STAGE_A_OPEN"],
        skipped_already_held=count["SKIP_ALREADY_HELD"], no_slot_rejects=count["REJECT_NO_SLOT"],
        right_censored_entry_window=count["RIGHT_CENSORED_ENTRY_WINDOW"],
        right_censored_delayed_entry=count["RIGHT_CENSORED_STAGE_A_DELAY"],
        right_censored_positions=count["RIGHT_CENSORED_POSITION"],
        exits_filled=count["EXIT_FILLED"] + count["EXIT_FILLED_AFTER_DELAY"],
        exits_filled_after_delay=count["EXIT_FILLED_AFTER_DELAY"],
        exit_deferral_sessions=count["EXIT_DEFERRED"],
        sell_unknown_prev_close_sessions=count["SELL_UNKNOWN_PREV_CLOSE_SESSIONS"],
        missing_close_marks=count["MISSING_CLOSE_MARKS"],
    )
    return metrics


def gate_results(metrics):
    sharpe = metrics["sharpe"]
    rejected = metrics["insufficient_cash_rate"]
    return {
        "gate_cagr_gt_0": metrics["cagr"] > 0,
        "gate_sharpe_ge_040": sharpe is not None and sharpe >= .40,
        "gate_maxdd_gt_neg025": metrics["maxdd"] > -.25,
        "gate_turnover_le_25": metrics["annualized_two_way_turnover"] <= 25,
        "gate_cash_rejections_lt_030": rejected is not None and rejected < .30,
    }


def _optional_mean(values):
    return mean(values) if values else None


def _correlation(x, y):
    if len(x) < 2:
        return None
    mx, my = mean(x), mean(y)
    lhs, rhs = [a - mx for a in x], [b - my for b in y]
    denom = (fsum(a * a for a in lhs) * fsum(b * b for b in rhs)) ** .5
    return fsum(a * b for a, b in zip(lhs, rhs, strict=True)) / denom if denom else None


def _rank(values):
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        middle = (i + j + 1) / 2
        for loc in order[i:j]:
            ranks[loc] = middle
        i = j
    return ranks


def _loss_summary(idx, br, dr, label):
    observed_losses = [i for i in idx if br[i] < 0 and dr[i] < 0]
    return {
        f"{label}_days": len(idx),
        f"{label}_both_loss_days": len(observed_losses),
        f"{label}_both_loss_rate": len(observed_losses) / len(idx) if idx else None,
        f"{label}_b3_mean_return": _optional_mean([br[i] for i in idx]),
        f"{label}_both_loss_b3_mean": _optional_mean([br[i] for i in observed_losses]),
        f"{label}_both_loss_dualcore_mean": _optional_mean([dr[i] for i in observed_losses]),
        f"{label}_both_loss_common_magnitude_mean": _optional_mean([min(-br[i], -dr[i]) for i in observed_losses]),
    }


def synergy(account, benchmark):
    b3_rows = account.daily
    if not b3_rows or [r["trade_date"] for r in b3_rows] != [r["trade_date"] for r in benchmark]:
        raise ValueError("SYNERGY_REQUIRES_IDENTICAL_SESSION_AXES")
    b3 = [r["nav"] for r in b3_rows]
    dual = [r["nav"] for r in benchmark]
    if b3[0] != 1.0 or dual[0] != 1.0:
        raise ValueError("SYNERGY_REQUIRES_IDENTICAL_INITIAL_CAPITAL")
    _, br, _ = nav_metrics(b3)
    core, dr, dd = nav_metrics(dual)
    blend, _, _ = nav_metrics([.8 * d + .2 * b for d, b in zip(dual, b3, strict=True)])
    jaccard, joint_jaccard, dual_covered_fractions = [], [], []
    both_held_days = empty_days = b3_held_days = dual_held_days = 0
    for b, d in zip(b3_rows, benchmark, strict=True):
        lhs, rhs = set(b["held_codes"]), set(d["held_codes"])
        b3_held_days += bool(lhs)
        dual_held_days += bool(rhs)
        both_held_days += bool(lhs and rhs)
        both_empty = not (lhs or rhs)
        empty_days += both_empty
        if not both_empty:
            jaccard.append(len(lhs & rhs) / len(lhs | rhs))
            if lhs and rhs:
                joint_jaccard.append(jaccard[-1])
        if rhs:
            dual_covered_fractions.append(len(lhs & rhs) / len(rhs))
    result = dict(
        aligned_days=len(dr), first_date=benchmark[0]["trade_date"], last_date=benchmark[-1]["trade_date"],
        pearson_return_correlation=_correlation(br, dr), spearman_return_correlation=_correlation(_rank(br), _rank(dr)),
        holdings_jaccard_mean=_optional_mean(jaccard), holdings_union_nonempty_days=len(jaccard),
        holdings_jaccard_both_held_days_mean=_optional_mean(joint_jaccard),
        b3_held_days=b3_held_days, dualcore_held_days=dual_held_days, both_held_days=both_held_days,
        both_empty_days=empty_days, b3_empty_days=len(dr) - b3_held_days, dualcore_empty_days=len(dr) - dual_held_days,
        dualcore_stock_coverage_on_its_holding_days_mean=_optional_mean(dual_covered_fractions),
        **_loss_summary([i for i, z in enumerate(dd) if z < 0], br, dr, "dualcore_drawdown"),
        **_loss_summary([i for i, z in enumerate(dr) if z < 0], br, dr, "dualcore_losing"),
    )
    for metric, base in core.items():
        result[f"dualcore_{metric}"] = base
        result[f"static_80_20_{metric}"] = blend[metric]
        result[f"delta_static_80_20_{metric}"] = blend[metric] - base if base is not None and blend[metric] is not None else None
    return result
