"""Exact ACT-134 names, coverage and SHA-256 receipts."""
from datetime import datetime, timezone
import hashlib

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from inputs import DISPATCH_SHA, OUTPUT, PURGE, WORK, canonical, digest, save_json
from metrics import correlation, measures, summary_rows
from settlement import COSTS

FREEZE = OUTPUT / "ACT134_STAGE1_FROZEN_SPEC_AND_ABLATION_20261207.json"
SCORES = OUTPUT / "ACT134_TC_V2_0_R3R4_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"
SUMMARY = OUTPUT / "ACT134_THREE_TRACK_AND_V4_SUMMARY_2006_2026.csv"
CURVES = OUTPUT / "ACT134_V4_10SLOT_EQUITY_CURVES_2006_2026.csv"
REPORT = OUTPUT / "ACT134_FINAL_GO_KILL_REPORT_20261207.md"
RECEIPT = OUTPUT / "ACT134_LOCAL_DELIVERABLE_HASH_RECEIPT.json"
PREFLIGHT = WORK / "STAGE1_FEATURE_PREFLIGHT.json"
STAGE2_STARTED = WORK / "STAGE2_STARTED.json"
OUTCOMES = (FREEZE, SCORES, SUMMARY, CURVES, REPORT)

SAFETY = {"RESEARCH_ONLY": True, "FIT": 0, "fit_count": 0, "production_allowed": False,
          "buy_gate_updated": False, "orders_sent": False, "port_8873_access": 0,
          "port_18874_access": 0, "untouched_holdout_attestation": False}
ROUTING = {
    "R1": {"B1": 4, "PFT": 6, "TC": 0, "exposure_cap": 1.0},
    "R2": {"B1": 6, "PFT": "2_IF_2A_SURVIVES", "TC": "2_RESERVED_CASH_NO_R2_FORMULA",
           "exposure_cap": .8},
    "R3": {"B1": 5, "PFT": 0, "TC": 5, "exposure_cap": .8},
    "R4": {"B1": 3, "PFT": 0, "TC": 7, "exposure_cap": 1.0},
    "R5": {"B1": 0, "PFT": 0, "TC": 0, "exposure_cap": 0.0},
    **{f"R{i}": {"status": "NO_SOURCE_IN_FROZEN_5_REGIME_TABLE"} for i in (6, 7)},
}
CONVENTIONS = {
    "timing": "Exchange sessions. T-close signals to T+1 open. H days entry open to open T+H+1.",
    "purge": "Exclude last ten pre-cutoff exchange sessions from all new signals, ranking, and renewals."
             " Quotes through cutoff can settle positions. No exit extends beyond the stage boundary.",
    "ranks": "Average-rank percentile, population Z within full finite signed same-day common cohort;"
             " zero for degenerate Z. Exact alphabetic code breaks ranking ties.",
    "missing": "Exclude mathematically unavailable features for the applicable gate. Record missing returns,"
               " prices, late exits, and unavailable external scores. Keep a separately labelled observed path.",
    "price": "Proportional-QFQ OHLC for performance. Compatible unadjusted integer-cent quote versus prior"
             " raw close at nominal board limit classifies proxy blocks. A price-only flat ambiguous"
             " limit is not a verified ticket. Missing bar not a certified halt.",
    "fees": "Charge half of total cost on entry and the remainder on exit, both on entry notional."
            " Fees waived for confirmed cross and renew. Float64 NAV, log1p compounding for risk.",
    "industry": "Named projected panel has no historical SW L1 field. The mandated cap is explicitly degraded.",
    "edge": "Absolute value of the existing exact Ardia et al. vectorized signed estimator from"
            " V4 commit 36ad8aaf0. Twenty OHLC rows with nineteen return terms, complete windows only.",
    "stat_vol": "Population standard deviation in 20-session markets and stock returns; broad-index"
                " scaler uses 252 trailing sigma values including T.",
    "r3_trigger": "Run 3B only when 3A completed R3 trade expectancy is known and <= 0.0025."
                  " 3B tests H5 and H10 on R3 only; qualifying higher expectancy wins, H10 for exact tie."
                  " B1 correlation UNKNOWN prevents promotion. Past-20 no-new-low test uses prior nine"
                  " closes and a strict lower close.",
    "standalone_sleeves": "H rotating fixed cash sleeves of up to 5 seats, one sleeve eligible for"
                          " new allocations per trading session. Both 60bp and baseline comparison"
                          " use the same isolated sleeves. H10 is the shared tactical funding cadence"
                          " if a separately tested H5 R3 branch is selected; H5 positions then"
                          " naturally settle earlier with residual cash retained in their sleeve.",
    "v4": "Two-day confirmation. Retain old cohorts to maturity, no cross-line borrowing. Merge rankings"
          " by best ordinal with code as tie-break; all stock IDs unique. B1, then PFT, then TC resolves"
          " simultaneous new-slot competition. Per-symbol <=15% at allocation and carry renewal/cross."
          " Mark-to-market drift alone triggers no forced sale.",
    "comparison": "Reuse ACT133 reporting windows and a causal ACT132 cost basis. Four reporting periods"
                  " and two reference periods have explicit actual coverage. NW uses Bartlett lags"
                  " floor(4*(n/100)^(2/9)); DSR uses empirical trial Sharpe variance and daily returns.",
    "holdout": "Fresh cash at 2022-01-04; causal signals may use pre-2022 history."
               " Stage2 reads full inputs only after exclusive immutable start and release verification.",
}


def utc():
    return datetime.now(timezone.utc).isoformat()


def source_hashes():
    return {p.name: digest(p) for p in sorted(WORK.iterdir()) if p.is_file()
            and p.suffix in (".py", ".sh", ".sb") and not p.name.startswith("runtime_")}


def freeze_spec(ctx, pins, choices, decisions, runs):
    required = list(("B1", "PFT", "TC", "V4"))
    immutable = {"dispatch_sha256": DISPATCH_SHA, "inputs": pins, "sources": source_hashes(),
                 "cutoff": "2021-12-31", "purge_gap_trading_days": PURGE,
                 "last_signal_date": ctx.market.sessions[ctx.market.signal_stop-1].date().isoformat(),
                 "purge_dates": [x.date().isoformat() for x in ctx.market.sessions[-PURGE:]],
                 "routing_matrix": ROUTING, "conventions": CONVENTIONS, "locked_choices": choices,
                 "admitted_tracks": [name for name in required
                                     if decisions[name]["status"] == "PASS_STAGE1_GATE"]}
    seal = hashlib.sha256(canonical(immutable)).hexdigest()
    return {"task": "ACT-134", "utc": utc(), "status": "STAGE1_GATES_EVALUATED",
            "frozen_dictionary": immutable, "frozen_dict_sha256_before_stage2": seal,
            "stage1_decisions": decisions, "physical_projection": ctx.evidence,
            "feature_counts": ctx.feature_counts,
            "arms": {f"{name}_{cost}bp": {"metrics": measures(run), "settlement": run.states}
                     for (name, cost), run in runs.items()},
            "stage2_blind_run_count": 0, "post_2021_rows_read_in_stage1":
                sum(value["post_2021_rows_read"] for value in ctx.evidence.values()),
            **SAFETY}


def scorefile(ctx, choices):
    """Publish every common-pool key in source order at the exact stage boundary."""
    if "tc" not in choices or ctx.score.get("tc_core") is None:
        return False
    core, alt = ctx.score["tc_core"], ctx.score.get("tc_alt")
    tc = choices["tc"]
    market = ctx.market
    schema = pa.schema([
        ("trade_date", pa.date32()), ("ts_code", pa.string()), ("raw_score", pa.float64()),
        ("rank_in_pool", pa.int32()), ("top5_flag", pa.bool_()), ("model_tag", pa.string()),
    ], metadata={b"coverage": (b"STAGE1_DEVELOPMENT_ONLY" if ctx.stage == 1 else b"ONE_SHOT_HOLDOUT"),
                 b"dispatch_sha256": DISPATCH_SHA.encode(), b"pool_alignment": b"EXACT_SIGNED_COMMON_POOL",
                 b"stage1_last_signal": (market.sessions[market.signal_stop-1].date().isoformat().encode()
                                         if ctx.stage == 1 else b"see_stage1_frozen_dictionary")})
    path = SCORES if ctx.stage == 1 else WORK / "ACT134_STAGE2_TACTICAL_SCORES.parquet"
    start = 0 if ctx.stage == 1 else int(market.sessions.get_loc(pd.Timestamp("2022-01-04")))
    scored = selected = written = 0
    all_names = market.codes.to_numpy()
    with pq.ParquetWriter(path, schema, compression="zstd") as writer:
        blocks = []
        for day in range(start, len(market.sessions)):
            regime = ctx.regimes[day]
            keys = market.pool(day)
            n = len(keys)
            raw = np.full(n, np.nan)
            rank = np.zeros(n, dtype=np.int32)
            method = tc["r3"] if regime == 3 else tc["r4"]
            if day >= market.signal_stop:
                tag = "TC_V2_0_R3R4_PURGED"
            elif regime not in (3, 4):
                tag = "TC_V2_0_R3R4_OUT_OF_ROUTE"
            elif method == "DISABLED":
                tag = "TC_V2_0_R3R4_R3_DISABLED"
            else:
                tag = f"TC_V2_0_R3R4_{method}"
                chosen = alt if method.startswith("DTOW") else core
                if chosen is not None and day in chosen:
                    symbols, scores = chosen[day]
                    indexes = pd.Index(keys).get_indexer(symbols)
                    if (indexes < 0).any() or len(set(indexes)) != len(indexes):
                        raise RuntimeError("Tactical key is outside or duplicated in common pool")
                    raw[indexes] = scores
                    rank[indexes] = np.arange(1, len(scores)+1, dtype=np.int32)
            final = (rank > 0) & (rank <= 5)
            written += n
            scored += int(np.count_nonzero(rank))
            selected += int(final.sum())
            date_integer = np.datetime64(market.sessions[day].date(), "D").astype(np.int32)
            blocks.append(pa.Table.from_arrays([
                pa.array(np.full(n, date_integer, dtype=np.int32)).cast(pa.date32()),
                pa.array(all_names[keys], type=pa.string()),
                pa.array(raw, mask=rank == 0),
                pa.array(rank, mask=rank == 0),
                pa.array(final),
                pa.array([tag] * n, type=pa.string()),
            ], schema=schema))
            if len(blocks) >= 32:
                writer.write_table(pa.concat_tables(blocks))
                blocks.clear()
        if blocks:
            writer.write_table(pa.concat_tables(blocks))
    expected = int(market.offsets[-1] - market.offsets[start])
    if written != expected:
        raise RuntimeError("Tactical export does not cover its exact pool partition")
    return {"written_common_pool_rows": written, "scored_rows": scored, "top5_flags": selected,
            "path": path.name, "start": market.sessions[start].date().isoformat(),
            "stop": market.sessions[-1].date().isoformat()}




def output_tables(runs, winners, stage, decisions, *, append=False):
    compact, curves = [], []
    stage_label = "STAGE1_DEVELOPMENT" if stage == 1 else "STAGE2_ONE_SHOT"
    for (name, cost), run in runs.items():
        compact.extend(summary_rows(run, stage_label))
    for name, costs in winners.items():
        for cost, run in costs.items():
            curve = run.curve.reset_index()
            curve.insert(0, "stage", stage_label)
            curve.insert(1, "track", name)
            curve.insert(2, "cost_bps", cost)
            curve["path_status"] = "COMPLETE" if run.complete else "OBSERVED_ONLY"
            curves.append(curve)
    for left in ("B1", "PFT", "TC", "V4"):
        for right in ("B1", "PFT", "TC", "V4"):
            for cost in COSTS:
                a, b = winners.get(left, {}).get(cost), winners.get(right, {}).get(cost)
                compact.append({"track": left, "comparison_track": right, "cost_bps": cost,
                                "stage_window": stage_label, "scope": "CORRELATION_MATRIX",
                                **correlation(a, b)})
        if left not in winners:
            compact.append({"track": left, "stage_window": stage_label, "scope": "TRACK_STATUS",
                            "coverage": decisions.get(left, {}).get("status", "NOT_RUN")})
    summary = pd.DataFrame(compact)
    curve = pd.concat(curves, ignore_index=True) if curves else pd.DataFrame(columns=[
        "stage", "track", "cost_bps", "trade_date", "observed_nav", "turnover", "offset_ratio", "path_status",
    ])
    if append:
        # Dataframes are small (exact derived results only) and reindex the two stage schemas.
        summary = pd.concat((pd.read_csv(SUMMARY), summary), ignore_index=True)
        curve = pd.concat((pd.read_csv(CURVES), curve), ignore_index=True)
    for frame, path in ((summary, SUMMARY), (curve, CURVES)):
        tmp = path.with_suffix(".tmp")
        frame.to_csv(tmp, index=False, float_format="%.10g")
        if tmp.stat().st_size >= 30_000_000:
            raise RuntimeError(f"Deliverable exceeds 30 MB: {path}")
        tmp.replace(path)


def write_report(freeze, stage2=None):
    lines = ["# ACT-134｜三线消融与 V4 风险预算", "",
             f"冻结字典 SHA-256 `{freeze['frozen_dict_sha256_before_stage2']}`。",
             f"调参阶段 2021 年末前，最后一个信号日 "
             f"`{freeze['frozen_dictionary']['last_signal_date']}`，保留 10 个交易日用于结算。",
             f"Stage 1 读取的 2022 年起行情、状态和评分行数 "
             f"`{freeze['post_2021_rows_read_in_stage1']}`。", "",
             "| 研究线 | Stage 1 判定 | Stage 2 判定 |", "|---|---|---|"]
    for name in ("B1", "PFT", "TC", "V4"):
        dev = freeze["stage1_decisions"][name]["status"]
        out = stage2.get(name, {}).get("status", "NOT_RUN") if stage2 else "NOT_RUN"
        lines.append(f"| {name} | {dev} | {out} |")
    lines += ["", "历史成交采用报价代理。缺价路径和完整结算路径在结果中分别计数。",
              "独立复核回执由 Reviewer 提供。",
              "实际拟合次数 0。研究权限、下单状态与生产权限均按冻结合同执行。", ""]
    tmp = REPORT.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(REPORT)


def receipt(freeze, stage2=None, socket_attempts=0):
    files = {path.name: {"bytes": path.stat().st_size, "sha256": digest(path)}
             for path in OUTCOMES if path.exists()}
    missing = {path.name: "NOT_RUN_OR_INSUFFICIENT_EVIDENCE" for path in OUTCOMES if not path.exists()}
    report = {"stage2_blind_run_count": int(STAGE2_STARTED.exists()),
              "frozen_dict_sha256_before_stage2": freeze["frozen_dict_sha256_before_stage2"],
              "frozen_dict_sha256_used_in_stage2": (freeze["frozen_dict_sha256_before_stage2"] if stage2 else None),
              "purge_gap_trading_days": PURGE,
              "post_2021_rows_read_in_stage1": freeze["post_2021_rows_read_in_stage1"],
              "socket_attempts": socket_attempts, "files": files, "missing": missing,
              "stage2_disposition": stage2, **SAFETY}
    save_json(RECEIPT, report)
