"""ACT-134B observed-path metrics, exact aligned TC score export, and release artifacts."""
from itertools import product

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from inputs import CUTOFF, DISPATCH_SHA, OUTPUT, WORK
from metrics import daily_sharpe, measures, nw_t, return_metrics
from policy import ARMS, CONVENTIONS, DUAL, TC, TRI
from settlement import COSTS

FREEZE = OUTPUT / "ACT134B_STAGE1_FROZEN_SPEC_20261207.json"
SCORES = OUTPUT / "ACT134B_TC_V2_0_R4_ONLY_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"
SUMMARY = OUTPUT / "ACT134B_TRICORE_VS_DUALCORE_SUMMARY_2006_2026.csv"
CURVES = OUTPUT / "ACT134B_V4_10SLOT_EQUITY_CURVES_2006_2026.csv"
CORRELATION = OUTPUT / "ACT134B_RETURN_CORRELATION_MATRIX_2006_2026.csv"
REPORT = OUTPUT / "ACT134B_FINAL_BLIND_VERDICT_REPORT_20261207.md"
RECEIPT = OUTPUT / "ACT134B_LOCAL_DELIVERABLE_HASH_RECEIPT.json"
ARTIFACTS = (FREEZE, SCORES, SUMMARY, CURVES, CORRELATION)
SAFETY = {"RESEARCH_ONLY": True, "FIT": 0, "fit_count": 0, "orders_sent": False,
          "production_allowed": False, "buy_gate_updated": False,
          "port_8873_access": 0, "port_18874_access": 0,
          "untouched_holdout_attestation": False,
          "quoted_open_is_proxy": True, "real_fill_suspension_pit": "CANNOT_CONFIRM"}


def benchmark(ctx, result, mask=None):
    daily = result.curve
    raw_r4 = daily.regime.eq(4).to_numpy()
    if mask is not None:
        raw_r4 &= mask
    net = daily.loc[raw_r4, "observed_daily_return"].to_numpy()
    pool = ctx.index.loc[daily.loc[raw_r4, "trade_date"], "pool_ew_return"].to_numpy()
    if len(net) == 0:
        return {"r4_sessions": 0}
    if not np.isfinite(pool).all():
        raise RuntimeError("R4 paired same-pool benchmark is missing dates")
    net_value = float(np.expm1(np.log1p(net).sum()))
    pool_value = float(np.expm1(np.log1p(pool).sum()))
    t_value, lag = nw_t(net - pool)
    return {"r4_sessions": len(net), "r4_strategy_cumulative_net": net_value,
            "r4_pool_ew_cumulative_net_0bp": pool_value,
            "r4_excess_total_return": net_value - pool_value,
            "r4_pair_nw_t": t_value, "r4_pair_nw_lag": lag}


def with_calmar(stats):
    if stats.get("annualized") is not None:
        mdd = stats["max_dd"]
        stats["calmar"] = stats["annualized"] / -mdd if mdd < 0 else None
    return stats


def stats(ctx, result, tried):
    result_stats = with_calmar(measures(result, tried=tried))
    result_stats["dsr_trial_count"] = len(tried or [])
    result_stats.update(result.states)
    result_stats["offset_legs_ratio_mean_daily"] = float(result.curve.offset_ratio.mean())
    result_stats["average_cash_share"] = float(result.curve.cash_share.mean())
    result_stats["fees_sum_daily_pct_nav"] = float(result.curve.fees.sum())
    if result.name in (TRI, DUAL):
        route_r5 = result.curve.execution_confirmed_regime.eq(5)
        residual = result.curve.loc[route_r5, "cash_share"].rsub(1)
        result_stats["r5_executed_route_days"] = len(residual)
        result_stats["r5_peak_legacy_notional_share"] = float(residual.max()) if len(residual) else None
    if result.name == TC:
        result_stats.update(benchmark(ctx, result))
    return result_stats


def try_sharpes(runs, cost):
    values = [daily_sharpe(runs[arm, cost].curve.observed_daily_return.to_numpy()) for arm in ARMS]
    return [value for value in values if value is not None]


def annotate_curve(ctx, result, label):
    frame = result.curve.copy()
    nav = frame.observed_nav.to_numpy()
    peak = np.maximum.accumulate(np.r_[1.0, nav])[1:]
    frame["drawdown"] = nav / peak - 1
    frame["signal_confirmed_regime"] = ctx.confirmed[frame.index.to_numpy()]
    frame = frame.join(ctx.index, on="trade_date")
    frame.insert(0, "stage_window", label)
    frame.insert(1, "arm", result.name)
    frame.insert(2, "cost_bps", result.cost_bps)
    return frame


def tables(ctx, runs, label, long_tc=None):
    summaries, curves = [], []
    overall = {}
    for arm, cost in product(ARMS, COSTS):
        result = runs[arm, cost]
        stages = [(result, label, try_sharpes(runs, cost))]
        if arm == TC and long_tc is not None:
            stages.append((long_tc[cost], "STAGE1_TC_2006_2021", None))
        for one, window, tried in stages:
            identity = {"stage_window": window, "arm": arm, "cost_bps": cost}
            curve = one.curve
            s = stats(ctx, one, tried)
            summaries.append({**identity, "scope": "WINDOW", "year": "ALL", "regime": "ALL",
                              "first_day": str(curve.trade_date.iloc[0].date()),
                              "last_day": str(curve.trade_date.iloc[-1].date()), **s})
            if window == label:
                overall.setdefault(arm, {})[str(cost)] = s
            curves.append(annotate_curve(ctx, one, window))
            years = curve.trade_date.dt.year.to_numpy()
            raw = curve.regime.to_numpy()
            for year in np.unique(years):
                for regime in ("ALL", 1, 2, 3, 4, 5):
                    raw_slice = years == year
                    if regime != "ALL":
                        raw_slice &= raw == regime
                    annual = with_calmar(measures(one, raw_slice, signal_regime=(
                        {regime} if regime != "ALL" else None)))
                    summaries.append({**identity, "scope": "ANNUAL_BY_RAW_REGIME",
                                      "year": year, "regime": regime, **annual})
    pairs = []
    for cost, left, right in product(COSTS, ARMS, ARMS):
        a, b = runs[left, cost], runs[right, cost]
        if not a.curve.trade_date.equals(b.curve.trade_date):
            raise RuntimeError("Correlation axis differs between arms")
        x = a.curve.observed_daily_return.to_numpy()
        y = b.curve.observed_daily_return.to_numpy()
        r = float(np.corrcoef(x, y)[0, 1]) if len(x) >= 3 and x.std() and y.std() else None
        t_value, lag = nw_t(x-y)
        pairs.append({"stage_window": label, "cost_bps": cost, "left": left, "right": right,
                      "paired_sessions": len(x), "pearson_daily_net_return": r,
                      "paired_left_minus_right_nw_t": t_value, "nw_lag": lag,
                      "path_status": ("INSUFFICIENT_VARIANCE" if r is None else
                                      "COMPLETE" if a.complete and b.complete else "OBSERVED_ONLY")})
    return pd.DataFrame(summaries), pd.concat(curves, ignore_index=True), pd.DataFrame(pairs), overall


def frozen_choice_comparison(value):
    return None if value is None else round(value, CONVENTIONS["comparison_precision_decimal_places"])


def strict_better(a, b):
    av, bv = map(frozen_choice_comparison, (a, b))
    return av is not None and bv is not None and av > bv


def relative_winner(metrics):
    tc40 = metrics[TC]["40"]
    tc60 = metrics[TC]["60"]
    tri, dual = (metrics[arm]["60"] for arm in (TRI, DUAL))

    def superiority(a, b):
        return (strict_better(a.get("sharpe"), b.get("sharpe"))
                or (strict_better(a.get("max_dd"), b.get("max_dd"))
                    and strict_better(a.get("calmar"), b.get("calmar"))))

    tri_better = superiority(tri, dual)
    dual_better = superiority(dual, tri)
    tc_good = all(strict_better(v, 0) for v in (
        tc40.get("expectancy"), tc60.get("expectancy"), tc60.get("r4_excess_total_return")))
    hard_stop = tc60.get("expectancy") is not None and tc60["expectancy"] <= 0
    if hard_stop or (dual_better and not tri_better):
        verdict = "PASS_DUALCORE_TC_STOP_LOSS"
    elif tri_better and not dual_better and tc_good:
        verdict = "PASS_TRICORE_V4"
    else:
        verdict = "INCONCLUSIVE_RELATIVE_EVIDENCE"
    return {"verdict": verdict, "trios_superiority": tri_better, "dual_superiority": dual_better,
            "tc_all_positive": tc_good, "tc_60bp_hard_stop": hard_stop,
            "tc_40bp_expectancy": tc40.get("expectancy"), "tc_60bp_expectancy": tc60.get("expectancy"),
            "tc_60bp_r4_excess": tc60.get("r4_excess_total_return")}


def absolute_go(metrics, arm):
    case40, case60 = (metrics[arm][cost] for cost in ("40", "60"))
    tests = {
        "cagr_60bp": (case60.get("annualized"), .08, True),
        "sharpe_60bp": (case60.get("sharpe"), .75, True),
        "mdd_60bp": (case60.get("max_dd"), -.2, False),
        "win_rate_40bp": (case40.get("win_rate"), .52, False),
        "settled_median_60bp": (case60.get("median_trade"), 0, False),
    }
    details = {name: {"value": val, "threshold": threshold,
                      "rule": ">=" if inclusive else ">",
                      "passes": (None if val is None else
                                 bool(val >= threshold if inclusive else val > threshold))}
               for name, (val, threshold, inclusive) in tests.items()}
    passed = all(item["passes"] is True for item in details.values())
    return {"verdict": "GO" if passed else "NO_GO", "criteria": details}


def write_scores(ctx):
    if ctx.stage != 2:
        raise RuntimeError("Publish full-axis score Parquet only after the single blind start")
    market = ctx.market
    schema = pa.schema([
        ("trade_date", pa.date32()), ("ts_code", pa.string()), ("raw_score", pa.float64()),
        ("rank_in_pool", pa.int32()), ("top5_flag", pa.bool_()), ("model_tag", pa.string()),
    ], metadata={b"coverage": b"ACT134B_FULL_AXIS_5082",
                 b"dispatch_sha256": DISPATCH_SHA.encode(),
                 b"pool_alignment": b"EXACT_SIGNED_COMMON_POOL",
                 b"signal_route": b"ACT134_R4_3A_ONLY_RAW_REGIME"})
    path = SCORES.with_suffix(".parquet.tmp")
    scored = selected = written = 0
    codes = market.codes.to_numpy()
    books = ctx.books[TC]
    with pq.ParquetWriter(path, schema, compression="zstd") as writer:
        blocks = []
        for day, session in enumerate(market.sessions):
            keys = market.pool(day)
            n = len(keys)
            raw = np.full(n, np.nan)
            rank = np.zeros(n, dtype=np.int32)
            tag = "TC_V2_0_R4_ONLY_3A" if ctx.raw[day] == 4 else "TC_V2_0_R4_ONLY_OUT_OF_ROUTE"
            if day in books:
                symbols, values = books[day]
                indexes = pd.Index(keys).get_indexer(symbols)
                if (indexes < 0).any() or len(set(indexes)) != len(indexes):
                    raise RuntimeError("Tactical output is not bounded to exact pool")
                raw[indexes] = values
                rank[indexes] = np.arange(1, len(values)+1, dtype=np.int32)
            top5 = (rank >= 1) & (rank <= 5)
            written += n
            scored += int(np.count_nonzero(rank))
            selected += int(top5.sum())
            date_integer = np.datetime64(session.date(), "D").astype(np.int32)
            blocks.append(pa.Table.from_arrays([
                pa.array(np.full(n, date_integer, dtype=np.int32)).cast(pa.date32()),
                pa.array(codes[keys], type=pa.string()), pa.array(raw, mask=rank == 0),
                pa.array(rank, mask=rank == 0), pa.array(top5), pa.array([tag] * n, type=pa.string()),
            ], schema=schema))
            if len(blocks) >= 32:
                writer.write_table(pa.concat_tables(blocks))
                blocks.clear()
        if blocks:
            writer.write_table(pa.concat_tables(blocks))
    if written != int(market.offsets[-1]):
        raise RuntimeError("Full aligned TC export misses a pool row")
    path.rename(SCORES)
    return {"rows": written, "scored_rows": scored, "top5_flags": selected, "days": len(market.sessions),
            "first": str(market.sessions[0].date()), "last": str(market.sessions[-1].date()),
            "export_semantics": "All 5082 dates retain causal R4 scores where eligible, including "
            "Stage 1 purge and blind tail as diagnostics only. Their scores do not produce "
            "orders contrary to the window's settlement rules."}


def write_frame(path, frame):
    temp = path.with_suffix(".csv.tmp")
    frame.to_csv(temp, index=False, float_format="%.10g")
    temp.rename(path)


def stage1_table_paths():
    return tuple(WORK / f"DEVELOPMENT_{name}.csv" for name in ("SUMMARY", "CURVES", "CORRELATION"))


def write_combined(hold_tables):
    for dev_path, frame, destination in zip(stage1_table_paths(), hold_tables, (SUMMARY, CURVES, CORRELATION), strict=True):
        write_frame(destination, pd.concat([pd.read_csv(dev_path, low_memory=False), frame], ignore_index=True))
