"""Frozen B1-46 portfolio evaluation, including independently capitalized E4 sleeves."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import multiprocessing as mp
import os
import time

import numpy as np
from scipy.special import ndtr, ndtri
from scipy.stats import kurtosis, skew
from threadpoolctl import threadpool_limits

from b1_44_eval import moving_block_test
from b1_45_eval import B60, FEES, OOS, REGIMES, YEARS, _array_sha, _corr_to_core, _drawdown, _usage

E0, E1, E2, E3, E4 = ACCOUNTS = ("E0", "E1", "E2", "E3", "E4")
D3 = "D3_SIGNED"
LONG_NAMES = dict(zip(ACCOUNTS, (
    "E0_S5_CHAMPION_ANCHOR", "E1_S5_15F_ALIGNED_RAW", "E2_S5_21F_RAW_SINGLE",
    "E3_SPLIT_TARGET_DUAL_21F", "E4_BOOK_BLEND_50_50_E0_D3",
), strict=True))
SCORING = (E0, E1, E2, E3, D3)
B145_NAMES = {E0: "D0_S5_CHAMPION_ANCHOR", D3: "D3_S5_DUAL_PLUS_PEER_PATH"}
WORKERS = 18
INITIAL = 1_000_000.
SLEEVE_INITIAL = 500_000.
TRACE_FIELDS = ("event", "code", "signal_idx", "entry_idx", "exit_idx", "weapon_mask",
                "exit_kind", "sell_delay", "amount20")
MONEY_FIELDS = ("principal", "spent", "proceeds", "terminal_mark")
_REPLAY = None


@contextmanager
def _initial_capital(engine, value):
    """The archived replay and execution audit share this child-local constant."""
    before = engine.INITIAL
    if before != INITIAL:
        raise RuntimeError("B146_ENGINE_ORIGINAL_CAPITAL_CHANGED")
    engine.INITIAL = value
    try:
        yield
    finally:
        engine.INITIAL = before


def _fraction_arrays(trades, fields, scale=1.):
    digest = sha256()
    for name in fields:
        values = trades[name].astype("<f8" if trades[name].dtype.kind == "f" else "<i8")
        if scale != 1.:
            values *= scale
        if values.dtype.kind == "f":
            values[np.isnan(values)] = np.nan
        digest.update(values.tobytes())
    return digest.hexdigest()


def combine_sleeves(first, second):
    """Sum currency ledgers at close and derive returns from the combined NAV path."""
    if first.keys() != second.keys():
        raise RuntimeError("B146_E4_LEDGER_FIELDS_DIFFER")
    for arm in (first, second):
        if (arm["initial_nav_rmb"] != SLEEVE_INITIAL or np.any(arm["cash"] < -1e-9)
                or np.any(arm["slots"] > 10) or np.any(arm["max_same_code_slots"] > 1)
                or not np.array_equal(arm["nav"], arm["cash"] + arm["exposure"])):
            raise RuntimeError("B146_E4_SLEEVE_FINANCIAL_RECONCILIATION")
    if not np.array_equal(first["weather"], second["weather"]):
        raise RuntimeError("B146_E4_SLEEVE_CALENDAR_STATE_MISMATCH")

    other = {"nav", "returns", "weather", "trades", "initial_nav_rmb", "trade_trace_sha256", "max_same_code_slots"}
    out = {name: first[name] + second[name] for name in first.keys() - other}
    nav = first["nav"] + second["nav"]
    out.update(nav=nav, returns=nav / np.r_[INITIAL, nav[:-1]] - 1., weather=first["weather"],
               trades=np.concatenate((first["trades"], second["trades"])), initial_nav_rmb=INITIAL,
               max_same_code_slots=np.maximum(first["max_same_code_slots"], second["max_same_code_slots"]),
               trade_trace_sha256=sha256(f"E0:{first['trade_trace_sha256']}\nD3:{second['trade_trace_sha256']}\n"
                                           .encode("ascii")).hexdigest())
    if (not np.all(np.isfinite(nav) & (nav > 0)) or not np.allclose(nav, out["cash"] + out["exposure"],
                                                                  rtol=1e-15, atol=0.)
            or len(out["trades"]) != out["buys"].sum() or out["buys"].sum() - out["sells"].sum() != out["slots"][-1]):
        raise RuntimeError("B146_E4_COMBINED_FINANCIAL_RECONCILIATION")
    return out


def _sleeve_summary(arm, execution, at, scale):
    trade = arm["trades"]
    return {
        "initial_nav_rmb": arm["initial_nav_rmb"],
        "nav_rmb": arm["nav"][at:], "cash_rmb": arm["cash"][at:], "exposure_rmb": arm["exposure"][at:],
        "fees_rmb": arm["fees"][at:], "slots": arm["slots"][at:], "buys": arm["buys"][at:],
        "fill_identity_sha256": _fraction_arrays(trade, TRACE_FIELDS),
        "currency_trade_million_basis_sha256": _fraction_arrays(trade, MONEY_FIELDS, scale),
        "trade_trace_sha256": execution["trade_trace_sha256"],
        "amount20_median_rmb": execution["actual_buy_amount20_median_rmb"],
        "actual_buys": [{"event": int(t["event"]), "code_idx": int(t["code"]),
                         "entry_idx": int(t["entry_idx"]), "exit_idx": int(t["exit_idx"]),
                         "amount20_rmb": float(t["amount20"]), "spent_rmb": float(t["spent"])} for t in trade],
    }


def _execution(replay39, arm, world, pairs, hits):
    record = replay39._execution(arm, world, pairs, hits)
    for field in ("locked_limit_down_count", "unknown_limit_proxy_blocks", "scheduled_limit_open_sells", "buy_blocked"):
        record[field] = int(arm[field].sum())
    return replay39.b136.plain(record)


def _replay_job(job):
    account, fee = job
    world, stage, books, features, replay39, replay40, replay42, barrier = _REPLAY
    start, cpu = time.monotonic(), time.process_time()
    at = int(np.searchsorted(world.calendar, 20230101))

    def run(name):
        arm, pairs, hits, *_ = replay42._dynamic(world, stage.labels, replay42.B0, books[name], fee, features)
        return arm, pairs, hits

    with threadpool_limits(1):
        barrier.wait(timeout=120)
        if account == E4:
            with _initial_capital(replay42.engine, SLEEVE_INITIAL):
                first, first_pairs, first_hits = run(E0)
                second, second_pairs, second_hits = run(D3)
                sleeves = {name: _sleeve_summary(arm, _execution(replay39, arm, world, pairs, hits), at, 2.)
                           for name, arm, pairs, hits in ((E0, first, first_pairs, first_hits),
                                                         (D3, second, second_pairs, second_hits))}
            arm = combine_sleeves(first, second)
            pairs = first_pairs + second_pairs
            hits = first_hits + second_hits
            duplicates = Counter(zip(first["trades"]["code"], first["trades"]["entry_idx"], strict=True))
            duplicates &= Counter(zip(second["trades"]["code"], second["trades"]["entry_idx"], strict=True))
            record = {"sleeves": sleeves, "same_stock_same_entry_day_two_sleeve_fill_count": sum(duplicates.values())}
        else:
            arm, pairs, hits = run(account)
            record = {}
            if account in B145_NAMES:
                record["standalone"] = _sleeve_summary(arm, _execution(replay39, arm, world, pairs, hits), at, 1.)

        metrics = replay39._metrics(arm, world.calendar, replay40.WINDOWS)
        if account == E4:
            for metric in metrics.values():
                metric["mean_occupied_slot_fraction"] = metric["mean_slots"] / 20
        execution = _execution(replay39, arm, world, pairs, hits)
        if account == E4:
            execution["combined_slot_cap"] = 20
            execution["per_sleeve_slot_cap"] = 10
            execution["same_stock_rule"] = "One slot per ticker per sleeve. Both independent sleeve fills are counted."
            execution["two_sleeve_same_stock_same_entry_day"] = record["same_stock_same_entry_day_two_sleeve_fill_count"]
        total = metrics[OOS]
        if ((total["first_session"], total["last_session"], total["sessions"]) != (20230103, 20261201, 947)
                or execution["actual_buy_amount20_n"] != total["buys"]
                or execution["actual_buy_amount20_median_rmb"] != total["amount20_median_rmb"]):
            raise RuntimeError(f"B146_REPLAY_CLOCK_OR_FILLS:{account}:{fee}")
    return job, {**record, "metrics": metrics, "execution": execution, "returns": arm["returns"][at:],
                 "nav": arm["nav"][at:], "worker": {"account": account, "fee_bp": fee, **_usage(start, cpu)}}


def _replay_all(prepared, books, modules):
    global _REPLAY
    _, replay39, _, replay40, replay42 = modules
    jobs = [(account, fee) for account in (*ACCOUNTS, D3) for fee in FEES]
    if os.cpu_count() != WORKERS or len(jobs) != WORKERS:
        raise RuntimeError("B146_REPLAY_REQUIRES_18_CORES_AND_JOBS")
    ctx = mp.get_context("fork")
    _REPLAY = (prepared["world"], prepared["stage"], books, prepared["execution"],
               replay39, replay40, replay42, ctx.Barrier(WORKERS))
    start, cpu = time.monotonic(), time.process_time()
    try:
        with ProcessPoolExecutor(max_workers=WORKERS, mp_context=ctx) as pool:
            results = {}
            for job, result in pool.map(_replay_job, jobs, chunksize=1):
                results[job] = result
                print(json.dumps({"phase": "B146_ACCOUNT_REPLAY_COMPLETE", "account": job[0],
                                  "fee_bp": job[1], "worker": result["worker"]["pid"]}), flush=True)
    finally:
        _REPLAY = None
    reports = [r["worker"] for r in results.values()]
    pids = sorted({r["pid"] for r in reports})
    if len(pids) != WORKERS:
        raise RuntimeError("B146_REPLAY_WORKER_COUNT_MISMATCH")
    return results, {"workers_requested": WORKERS, "worker_pids": pids, "account_fee_jobs": 15,
                     "signed_d3_fee_control_jobs": 3, "e4_runs_two_sleeves_per_fee": True,
                     "workers": reports, "child_job_cpu_seconds": sum(r["cpu_seconds"] for r in reports),
                     **_usage(start, cpu)}


def _candidate_books(prepared, replay39, signed):
    base, world, rows = (prepared[name] for name in ("base", "old_world", "rows"))
    day = base.events["signal_idx"]
    expected = base.admission & (world.calendar[day] >= 20230101)
    mask = np.where(world.calendar >= 20230101, base.daily_route_mask, 0)
    books, proofs = {}, {}
    if not np.array_equal(rows, np.flatnonzero(base.admission)):
        raise RuntimeError("B146_ADMITTED_MODEL_ROW_ORDER")
    for name in SCORING:
        score = np.full(len(day), np.nan)
        score[rows] = prepared["scores"][name]
        if not np.array_equal(np.isfinite(score), expected):
            raise RuntimeError(f"B146_SCORE_AXIS:{name}")
        book = replay39._model_book(world, base, score)
        if not np.array_equal(book.admission, expected) or not np.array_equal(book.daily_route_mask, mask):
            raise RuntimeError(f"B146_CHANGED_CANDIDATE_SCOPE:{name}")
        if E0 in books and (book.orders.keys() != books[E0].orders.keys()
                            or any(not np.array_equal(np.sort(order), np.sort(books[E0].orders[date]))
                                   for date, order in book.orders.items())):
            raise RuntimeError(f"B146_CHANGED_EXECUTABLE_CANDIDATES:{name}")
        digest = sha256()
        for date, order in sorted(book.orders.items()):
            digest.update(np.asarray([date, len(order)], dtype="<i8").tobytes())
            digest.update(np.asarray(order, dtype="<i8").tobytes())
        proof = {"candidate_rows": int(expected.sum()), "executable_ranked_rows": sum(map(len, book.orders.values())),
                 "score_sha256": _array_sha(score[expected]), "order_sha256": digest.hexdigest()}
        if name in B145_NAMES and proof != signed["same_candidate_and_route_proof"][B145_NAMES[name]]:
            raise RuntimeError(f"B146_SIGNED_PORTFOLIO_ORDER_OR_SCORE_MISMATCH:{name}")
        books[name], proofs[name] = book, proof
    return books, proofs


def _verify_signed_replays(results, signed, ref42, replay42, dates):
    signed_input = signed["oos_daily_paired_input"]
    if not np.array_equal(dates, signed_input["calendar_dates"]):
        raise RuntimeError("B146_SIGNED_PRIOR_SESSION_MISMATCH")
    proof = {}
    for name, full_name in B145_NAMES.items():
        prior_account = signed["accounts"][full_name]
        by_fee = {}
        for fee in FEES:
            bp = str(fee)
            actual = results[name, fee]
            if actual["metrics"] != prior_account["fees"][bp] or actual["execution"] != prior_account["execution"][bp]:
                raise RuntimeError(f"B146_B145_SIGNED_REPLAY_MISMATCH:{name}:{fee}")
            if name == E0:
                anchor = ref42["replay"]["accounts"][replay42.B0]
                trace = anchor["execution"][bp]["trade_trace_sha256"]
                if actual["metrics"] != anchor["fees"][bp] or actual["execution"]["trade_trace_sha256"] != trace:
                    raise RuntimeError(f"B146_B142_SIGNED_ANCHOR_MISMATCH:{fee}")
            if fee == 40 and not np.array_equal(actual["returns"], signed_input["return_paths"][full_name]):
                raise RuntimeError(f"B146_SIGNED_DAILY_RETURN_MISMATCH:{name}")
            by_fee[bp] = {"status": "MATCH", "all_metrics_windows": list(actual["metrics"]),
                          "trade_trace_sha256": actual["execution"]["trade_trace_sha256"],
                          "daily_return_sessions_matched_vs_b145": len(dates) if fee == 40 else None,
                          "b142_original_anchor_matched": name == E0}
        proof[name] = by_fee
    return proof


def _book_blend_evidence(results):
    by_fee = {}
    for fee in FEES:
        blend = results[E4, fee]
        sleeves = blend["sleeves"]
        for name, sleeve in sleeves.items():
            full = results[name, fee]["standalone"]
            if (sleeve["fill_identity_sha256"] != full["fill_identity_sha256"]
                    or sleeve["currency_trade_million_basis_sha256"] != full["currency_trade_million_basis_sha256"]
                    or any(not np.array_equal(2. * sleeve[k], full[k]) for k in (
                        "nav_rmb", "cash_rmb", "exposure_rmb", "fees_rmb"))
                    or any(not np.array_equal(sleeve[k], full[k]) for k in ("slots", "buys"))):
                raise RuntimeError(f"B146_HALF_CAPITAL_SCALE_PARITY:{name}:{fee}")
        filled = [r["amount20_rmb"] for sleeve in sleeves.values() for r in sleeve["actual_buys"]]
        if (len(filled) != blend["execution"]["actual_buy_amount20_n"]
                or float(np.median(filled)) != blend["execution"]["actual_buy_amount20_median_rmb"]):
            raise RuntimeError(f"B146_E4_ACTUAL_POOLED_FILL_MEDIAN_MISMATCH:{fee}")
        by_fee[str(fee)] = {"standalone_scale_parity": "EXACT", "half_sleeves": sleeves,
                            "e4_daily_currency_nav_rmb": blend["nav"],
                            "same_stock_same_entry_day_two_sleeve_fill_count":
                                blend["same_stock_same_entry_day_two_sleeve_fill_count"]}
    return {"capital_per_sleeve_rmb": SLEEVE_INITIAL, "sleeves": list(B145_NAMES), "periodic_rebalance_count": 0,
            "cross_sleeve_transfer_count": 0, "signals_mixed": False, "fit_calls": 0,
            "method": "Two separate executions from RMB 500,000 each under the signed EXIT_BOTH engine. "
                      "E4 NAV is the sum of independently marked daily currency NAV. Both sleeve fills count.",
            "by_fee": by_fee}


def deflated_sharpe(returns, history):
    periods, arms = returns.shape
    source = np.asarray([r["sharpe_annualized_252"] for r in history["history"]]) / math.sqrt(252)
    sd = returns.std(axis=0, ddof=1)
    if (periods < 4 or arms != len(ACCOUNTS) or not np.isfinite(returns).all() or not (sd > 0).all()
            or not np.isfinite(source).all() or len(source) != history["historical_trial_count"] or len(source) != 33):
        raise RuntimeError("B146_DSR_AUTHORIZED_AXIS_OR_TRIAL_COUNT")
    sharpe = returns.mean(axis=0) / sd
    census = np.r_[source, sharpe[1:]]
    trials = len(census)
    if trials != history["n_trials_cum"] or trials != 37:
        raise RuntimeError("B146_DSR_CUMULATIVE_TRIAL_COUNT")
    sigma = census.std(ddof=1)
    gamma = 0.5772156649015329
    hurdle = sigma * ((1 - gamma) * ndtri(1 - 1 / trials) + gamma * ndtri(1 - 1 / (trials * math.e)))
    skewness = skew(returns, axis=0, bias=False)
    pearson = kurtosis(returns, axis=0, fisher=False, bias=False)
    variance = 1 - skewness * sharpe + (pearson - 1) * sharpe ** 2 / 4
    if not np.all(np.isfinite(variance) & (variance > 0)):
        raise RuntimeError("B146_DSR_VARIANCE_INVALID")
    z = (sharpe - hurdle) * np.sqrt(periods - 1) / np.sqrt(variance)
    return {
        "n_trials_cum": trials, "historical_trial_count": len(source), "current_new_trials": list(ACCOUNTS[1:]),
        "historical_trial_rule": history["trial_unit"], "historical_trial_sources": history["sources"],
        "historical_trial_rows": history["history"], "trial_sharpe_sample_sd_daily": float(sigma),
        "benchmark_max_null_sharpe_daily": float(hurdle), "formula_reference": history["formula_reference"],
        "method": "Daily net mean divided by sample standard deviation, risk-free return zero. "
                  "Use unbiased skew and Pearson kurtosis, with the Gaussian expected maximum across 37 trials.",
        "inference_boundary": "Shared data and related portfolios leave independence unverified. Diagnostic only.",
        "rows": [{"account": a, "sessions": periods, "daily_sharpe": float(sharpe[i]),
                  "sharpe_annualized_252": float(sharpe[i] * math.sqrt(252)), "skewness": float(skewness[i]),
                  "pearson_kurtosis": float(pearson[i]), "z": float(z[i]), "dsr": float(ndtr(z[i]))}
                 for i, a in enumerate(ACCOUNTS)],
    }


def _rank_quality(prepared, rank39):
    day, code, net, calendar, breadth = (prepared[k] for k in ("day", "code", "net", "calendar", "breadth"))
    dates = calendar[day]
    scores = prepared["scores"]
    windows = {OOS: (20230101, 20261201), "RECENT_2Y": (20250101, 20261201),
               "COLD_NOV_2026": (20261101, 20261130),
               **{str(y): (y * 10000 + 101, min(20261201, y * 10000 + 1231)) for y in YEARS}}
    result = {}
    for name in (*ACCOUNTS, D3):
        rows = {}
        for window, (begin, end) in windows.items():
            active = (dates >= begin) & (dates <= end)
            for regime in ("ALL", *REGIMES):
                if regime == "ALL":
                    use = active
                else:
                    use = active & ((breadth[day] < B60) if regime == "BEAR" else (breadth[day] >= B60))
                k = f"{window}:{regime}"
                if name == E4:
                    rows[k] = {"window": window, "regime": regime, "status": "NA_NO_PORTFOLIO_RANKING",
                               "rank_ic": None, "rank_ic_ir": None, "top3_minus_bottom3_same_pool_net_excess": None,
                               "corr_vs_core": {"daily_mean": None, "days": 0}, "sleeve_ranking_refs": [E0, D3]}
                    continue
                val = scores[name][use]
                rows[k] = {"window": window, "regime": regime, "status": "MEASURED",
                           "candidate_rows": int(use.sum()), "mature_candidate_rows": int(np.isfinite(net[use]).sum()),
                           "corr_vs_core": _corr_to_core(val, scores[E0][use], day[use]),
                           **rank39._diagnostics(val, net[use], day[use], code[use])}
        result[name] = rows
    return result


def _gain(fit):
    all_rows, fold_rows = [], []
    for (account, regime) in ((E1, "ALL"), (E2, "ALL"), (E3, "BEAR"), (E3, "NON_BEAR")):
        group = [r for r in fit["fits"] if r["account"] == account and r["regime"] == regime]
        if len(group) != 4:
            raise RuntimeError(f"B146_GAIN_FOUR_FOLD_SCOPE:{account}:{regime}")
        features = {row["feature"] for row in group[0]["split_gain"]}
        if any({row["feature"] for row in r["split_gain"]} != features for r in group):
            raise RuntimeError(f"B146_GAIN_FEATURE_SET_CHANGED:{account}:{regime}")
        for item in group:
            fold_rows.append({"account": account, "regime": regime, "year": item["year"],
                              "train_rows": item["train_rows"], "test_rows": item["test_rows"],
                              "features": item["split_gain"]})
        summary = []
        for feature in features:
            parts = [row for r in group for row in r["split_gain"] if row["feature"] == feature]
            summary.append({"feature": feature, "mean_fold_gain_share": float(np.mean([r["gain_share"] for r in parts])),
                            "raw_gain_sum": sum(r["gain"] for r in parts), "folds": len(parts)})
        summary.sort(key=lambda row: (-row["mean_fold_gain_share"], row["feature"]))
        all_rows.append({"account": account, "regime": regime, "all_features": summary, "top10": summary[:10]})
    return {"basis": "Sum positive internal split gain with grouped tactic dummies. "
                     "Average the four within-fold normalized gain shares equally. Zero-gain folds contribute zero.",
            "summary": all_rows, "per_fold": fold_rows}


def regime_slices(returns_by_fee, dates, breadth):
    if len(dates) != len(breadth) or not np.all(np.isfinite(breadth)):
        raise RuntimeError("B146_B60_MISSING_OR_AXIS")
    rows = []
    for fee, returns in returns_by_fee.items():
        for year in YEARS:
            for regime in REGIMES:
                mask = (dates // 10000 == year) & ((breadth < B60) if regime == "BEAR" else (breadth >= B60))
                selected = returns[mask]
                for i, account in enumerate(ACCOUNTS):
                    x = selected[:, i]
                    base = selected[:, 0]
                    rows.append({"account": account, "fee_bp": fee, "year": year, "regime": regime,
                                 "sessions": len(x), "compounded_return": float(np.expm1(np.log1p(x).sum())) if len(x) else None,
                                 "maxdd_on_slice_sessions": _drawdown(x) if len(x) else None,
                                 "daily_arithmetic_excess_vs_e0": float(np.mean(x - base)) if len(x) else None,
                                 "arithmetic_excess_vs_e0": float(np.sum(x - base)) if len(x) else None})
    return {"method": "Attribute realized daily NAV returns to that session's close B60. Compound selected "
                      "sessions in original order from one unit and compute slice drawdown. Slice returns use "
                      "potentially noncontiguous days and describe the already running accounts.",
            "threshold": B60, "rows": rows}


def promotion(results, scope):
    decisions = {}
    for name in ACCOUNTS[1:]:
        metrics = results[name, 40]["metrics"]
        oos = metrics[OOS]
        r = {str(year): metrics[str(year)]["return"] for year in YEARS}
        dd, cagr, amount = abs(oos["maxdd"]), oos["calendar_cagr"], oos["amount20_median_rmb"]
        cal40, cal60 = oos["calmar"], results[name, 60]["metrics"][OOS]["calmar"]
        path_a = cagr > .2779 and dd <= .2115
        path_b = dd < .18 and cagr >= .22
        gates = {"realized_amount20_median_ge_80m": amount is not None and amount >= 80_000_000,
                 "calmar40_gt_1_314": cal40 is not None and cal40 > 1.314, "cagr_drawdown_path_a_or_b": path_a or path_b,
                 "calmar60_gt_1_334": cal60 is not None and cal60 > 1.334,
                 "min_3_of_4_positive_years": sum(x > 0 for x in r.values()) >= 3,
                 "combined_2025_2026_positive": metrics["RECENT_2Y"]["return"] > 0}
        decisions[name] = {"passed": all(gates.values()), "gates": gates, "path_a": path_a, "path_b": path_b,
                           "year_returns": r, "combined_2025_2026_return": metrics["RECENT_2Y"]["return"],
                           "both_2025_2026_positive": r["2025"] > 0 and r["2026"] > 0}

    def key(account):
        m = results[account, 40]["metrics"][OOS]
        return (-(m["calmar"] if m["calmar"] is not None else -math.inf),
                -m["calendar_cagr"], ACCOUNTS.index(account))

    ranked = sorted(ACCOUNTS, key=key)
    eligible = [name for name in ranked if name != E0 and decisions[name]["passed"]]
    return {"decisions": decisions, "leader_by_40bp_calmar": ranked[0], "order": ranked,
            "best_challenger": next(name for name in ranked if name != E0),
            "winner": eligible[0] if eligible else E0, "promoted": bool(eligible),
            "bh_fdr_or_dsr_is_gate": False, "frozen_gate": scope["promotion"]}


def verify_dependency_abi():
    from b1_46_models import verify_dependency_abi as models_abi

    dependencies = models_abi()
    modules, signed, b145, _ = dependencies
    _, replay39, _, replay40, replay42 = modules
    if (replay42.engine is not replay39.engine or replay42.engine.INITIAL != INITIAL
            or replay42.frozen.RESERVE != .02 or replay42.frozen.MAX_SLOTS != 10
            or tuple(replay40.FEES) != FEES or replay40.OOS != OOS
            or not set((*TRACE_FIELDS, *MONEY_FIELDS)) <= set(replay42.engine.TRADE_DTYPE.names)
            or set(signed[1]["replay"]["accounts"][replay42.B0]["fees"]) != {str(fee) for fee in FEES}):
        raise RuntimeError("B146_SIGNED_REPLAY_ABI_CHANGED")
    for full_name in B145_NAMES.values():
        a = b145["accounts"][full_name]
        if (set(a["fees"]) != {str(fee) for fee in FEES} or set(a["execution"]) != set(a["fees"])
                or any(set(x) != set(replay40.WINDOWS) for x in a["fees"].values())):
            raise RuntimeError(f"B146_SIGNED_B145_WINDOW_ABI_CHANGED:{full_name}")
    return dependencies


def analyze(data, weights_dir, dsr_history, scope, *, recover, dependencies):
    from b1_46_models import prepare

    start, cpu = time.monotonic(), time.process_time()
    modules, signed_refs, b145, _ = dependencies
    rank39, replay39, _, _, replay42 = modules
    p = prepare(data, weights_dir, dependencies, recover=recover)
    dates = p["calendar"]
    if (len(dates), int(dates[0]), int(dates[-1])) != (1675, 20200102, 20261201):
        raise RuntimeError("B146_OOS_OWNER_CALENDAR_MISMATCH")
    oos_mask = dates >= 20230101
    market = np.asarray(p["breadth"])[oos_mask]
    oos_dates = dates[oos_mask]
    if not np.isfinite(market).all():
        raise RuntimeError("B146_NO_UNKNOWN_B60_IN_OOS")
    books, candidate_proof = _candidate_books(p, replay39, b145)
    result, replay = _replay_all(p, books, modules)
    parity = _verify_signed_replays(result, b145, signed_refs[1], replay42, oos_dates)
    blend_evidence = _book_blend_evidence(result)
    ret = {fee: np.column_stack([result[name, fee]["returns"] for name in ACCOUNTS]) for fee in FEES}
    primary = ret[40]
    if primary.shape != (947, 5) or not all(np.isfinite(x).all() for x in ret.values()):
        raise RuntimeError("B146_PAIRED_DAILY_RETURN_SCOPE")
    fdr = moving_block_test(primary[:, 1:] - primary[:, [0]], ACCOUNTS[1:]) | {
        "contrast": "Account minus signed E0, same-session 40bp net returns.",
        "missing_rule": "All five accounts must have complete paired returns on the frozen OOS clock.",
    }
    return {"status": "B1_46_COMPUTED_PENDING_INDEPENDENT_ACCEPTANCE", "account_labels": LONG_NAMES,
            "fit": p["fit"], "replay": replay, "gate_fit_restored": recover,
            "signed_replay_parity": parity, "e0_signed_model_parity": p["e0_controls"],
            "d3_signed_model_parity": p["d3_controls"], "execution_correction": p["corrections"],
            "target_contract": p["target_contract"],
            "same_candidate_and_route_proof": candidate_proof, "independent_book_blend": blend_evidence,
            "oos_daily_paired_input": {"calendar_dates": oos_dates, "breadth_ma60": market,
                "returns_40bp_le_f64_sha256": _array_sha(primary),
                "return_paths": {name: primary[:, i] for i, name in enumerate(ACCOUNTS)}},
            "accounts": {name: {"fees": {str(fee): result[name, fee]["metrics"] for fee in FEES},
                                "execution": {str(fee): result[name, fee]["execution"] for fee in FEES}}
                         for name in ACCOUNTS},
            "rank_quality": _rank_quality(p, rank39), "feature_importance": _gain(p["fit"]),
            "regime_slices": regime_slices(ret, oos_dates, market), "bh_fdr": fdr,
            "dsr": deflated_sharpe(primary, dsr_history), "promotion": promotion(result, scope),
            "resources_evaluation": _usage(start, cpu)}
