"""W4 bounded runner with IS-first input custody and immutable-stage guard."""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date
import hashlib
import importlib
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from w4_core import (decile_scorecard, deciles, group_masks, net_open_returns,
                     paired_selection_rows, residual_momentum, scorecard)

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
TOP200 = ARCHIVE / "V4_DIAG_TOP200_PORTRAIT_01"
B3_SOURCE = ARCHIVE / "V4_SUB_B2B3_DNA_EVENT_01"
IS_MANIFEST = ROOT / "input_is/inputs.json"
IS_SMOKE = ROOT / "evidence/W4_IS_SMOKE_RECEIPT.json"
LOCK = ROOT / "evidence/W4_TOP200_STAGE1_LOCK.json"
STAGE1_RESULTS = ROOT / "evidence/W4_STAGE1_RESULTS.json"
STAGE2 = ROOT / "input_oos/inputs.json"
FROZEN_MODULES = {
    TOP200 / "top200_stage0.py",
    TOP200 / "top200_tape.py",
    TOP200 / "top200_labels.py",
    TOP200 / "top200_compute.py",
}


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_manifest(path: Path, *, expected_end: str) -> dict:
    item = json.loads(path.read_bytes())
    required = {"quotes", "pool", "calendar", "baselines", "files"}
    if not required <= item.keys() or set(item["files"]) != required - {"files"}:
        raise ValueError("W4_INPUT_MANIFEST_SHAPE_INVALID")
    for key, identity in item["files"].items():
        source = Path(identity["path"])
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"W4_INPUT_NOT_DIRECT_FILE {key}")
        if source.stat().st_size != identity["bytes"] or sha(source) != identity["sha256"]:
            raise ValueError(f"W4_INPUT_IDENTITY_MISMATCH {key}")
    qmeta = pq.ParquetFile(item["quotes"])
    pmeta = pq.ParquetFile(item["pool"])
    for key, meta in (("quotes", qmeta), ("pool", pmeta)):
        identity = item["files"][key]
        if identity["max_date"] > expected_end or identity["rows"] != meta.metadata.num_rows:
            raise ValueError(f"W4_PHYSICAL_DATE_OR_ROW_BOUND_FAIL {key}")
    return item


def frozen_top200_modules():
    if not all(path.is_file() for path in FROZEN_MODULES):
        raise ValueError("W4_FROZEN_TOP200_SOURCE_MISSING")
    sys.path.insert(0, str(TOP200))
    try:
        stage0 = importlib.import_module("top200_stage0")
        tape = importlib.import_module("top200_tape")
        labels = importlib.import_module("top200_labels")
        compute = importlib.import_module("top200_compute")
    finally:
        sys.path.remove(str(TOP200))
    return stage0, tape, labels, compute


def frozen_data_modules(tape_module):
    lock = json.loads(tape_module.validate(tape_module.B3_POLICY, tape_module.B3_SHA).read_bytes())
    dictionary = json.loads(tape_module.validate(
        tape_module.B3_STAGE0, tape_module.B3_STAGE0_SHA
    ).read_bytes())
    sources = dictionary["source_code_sha256"]
    for filename in ("sub_inputs.py", "sub_factors.py"):
        tape_module.validate(B3_SOURCE / filename, sources[filename])
    sys.path.insert(0, str(B3_SOURCE))
    try:
        loader = importlib.import_module("sub_inputs")
        factor = importlib.import_module("sub_factors")
    finally:
        sys.path.remove(str(B3_SOURCE))
    return loader, None, factor


def smoke() -> dict:
    manifest = read_manifest(IS_MANIFEST, expected_end="2021-12-31")
    route = pd.read_csv(manifest["calendar"], dtype={"trade_date": str})
    days = route.trade_date.to_numpy(dtype="datetime64[D]")
    first = int(np.searchsorted(days, np.datetime64("2008-01-02")))
    stop = first + 10
    if [str(x) for x in days[first:stop]] != [
        "2008-01-02", "2008-01-03", "2008-01-04", "2008-01-07", "2008-01-08",
        "2008-01-09", "2008-01-10", "2008-01-11", "2008-01-14", "2008-01-15",
    ]:
        raise ValueError("W4_SMOKE_CALENDAR_NOT_FROZEN")
    stage0, tape_module, labels_module, compute = frozen_top200_modules()
    modules = frozen_data_modules(tape_module)
    end_quote = np.datetime64("2008-01-18")
    quote = pq.read_table(manifest["quotes"], columns=list(stage0.PRICE_COLUMNS),
                          filters=[("trade_date", "<=", date(2008, 1, 18))],
                          use_threads=False).to_pandas()
    pool = pq.read_table(manifest["pool"], columns=["trade_date", "ts_code"],
                         filters=[("trade_date", "<=", date(2008, 1, 18))],
                         use_threads=False).to_pandas()
    within = days <= end_quote
    tape, flags = tape_module.align_frames(quote, pool, days[within],
                                            route.loc[within, "market_regime"].to_numpy(),
                                            modules, TOP200 / "pure_is")
    # Labels share the exact signed source routine used by the previous W4 Top200 audit.
    first = int(np.searchsorted(tape.days, np.datetime64("2008-01-02")))
    stop = first + 10
    evidence = compute.smoke_support(tape, flags, first, stop)
    modules = frozen_data_modules(tape_module)
    _, signal_module, factor_module = modules
    good = tape.ohlc_valid & tape.volume_positive
    close = np.where(good, tape.close, np.nan)
    opening = np.where(good, tape.open, np.nan)
    amount = np.where(good, tape.amount, np.nan)
    factor_values = factor_module.compute_daily_features(
        close, opening, amount, tape.common_pool_ew_return
    ).values
    from w4_core import residual_momentum
    prior = np.full_like(close, np.nan)
    prior[1:] = close[:-1]
    daily_returns = np.divide(close, prior, out=np.full_like(close, np.nan),
                              where=np.isfinite(close) & np.isfinite(prior) & (prior > 0)) - 1
    resid_a = residual_momentum(daily_returns, tape.common_pool_ew_return, window=60, min_pairs=45)
    resid_b = residual_momentum(daily_returns, tape.common_pool_ew_return, window=60,
                                min_pairs=40, exclude_latest=5)
    all_valid = tape.ohlc_valid & tape.volume_positive
    pool_views = {"FULL_PANEL": all_valid, "COMMON_POOL": tape.common_pool}
    support = {}
    for view, pool_mask in pool_views.items():
        possible = observed = 0
        every = []
        for day in range(first, stop):
            boards = labels_module.boards_for_signal(
                day, len(tape.days), tape.codes, pool_mask, tape.open, tape.high,
                tape.close, flags
            )
            day_possible = len(labels_module.BOARDS) * int(pool_mask[day].sum())
            day_observed = sum(int((board.observed & pool_mask[day]).sum())
                               for board in boards.values())
            possible += day_possible
            observed += day_observed
            every.append(all(board.status == "MATURE" and board.ranked_seats > 0
                             for board in boards.values()))
        eligible = pool_mask[first:stop]
        factor_support = {
            "RESID_MOM_60_A": int((eligible & np.isfinite(resid_a[first:stop])).sum()),
            "RESID_MOM_60_EX5_B": int((eligible & np.isfinite(resid_b[first:stop])).sum()),
            "ASYM_ILLIQ": int((eligible & np.isfinite(factor_values["ASYM_ILLIQ"][first:stop])).sum()),
            "eligible_common_pool_stock_days": int(eligible.sum()),
        }
        support[view] = {"denominator_rate": observed / possible if possible else 0.0,
                         "possible_stock_board_keys": possible,
                         "observed_stock_board_keys": observed,
                         "every_day_every_board_present": all(every),
                         "factor_support": factor_support}
    evidence["W4_factor_label_support_by_pool"] = support
    evidence.update({
        "task": "V4-W4-PICK-TOP200-DATA-01",
        "scope": "IS only; quote reads through 2008-01-18 solely to mature first ten H3 labels",
        "economic_signal_days": [str(x) for x in tape.days[first:stop]],
        "label_read_end": str(end_quote),
        "2022_plus_quote_reads_bytes": 0,
        "oos_manifest_opened": False,
        "physical_is_max_date": manifest["files"]["quotes"]["max_date"],
        "all_required_inputs_sha256": {k: v["sha256"] for k, v in manifest["files"].items()},
    })
    if (evidence["effective_denominator_rate"] < .80 or evidence["status"] != "PASS"
            or any(row["denominator_rate"] < .80 or not row["every_day_every_board_present"]
                   for row in support.values())):
        raise ValueError("W4_TEN_DAY_SMOKE_FAIL_CLOSED")
    IS_SMOKE.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    return evidence


def verify_lock_before_oos() -> dict:
    if not LOCK.is_file():
        raise ValueError("W4_STAGE1_LOCK_REQUIRED_BEFORE_OOS")
    lock = json.loads(LOCK.read_bytes())
    body = dict(lock)
    declared = body.pop("lock_sha256", None)
    actual = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode()).hexdigest()
    if declared != actual or lock.get("status") != "FROZEN_IS_ONLY":
        raise ValueError("W4_STAGE1_LOCK_HASH_OR_STATUS_INVALID")
    return lock


def load_bound_tape(manifest_path: Path, *, expected_end: str, cutoff_end: str):
    manifest = read_manifest(manifest_path, expected_end=expected_end)
    route = pd.read_csv(manifest["calendar"], dtype={"trade_date": str})
    if route.trade_date.max() > cutoff_end:
        raise ValueError("W4_CALENDAR_EXCEEDS_STAGE_CUTOFF")
    dates = route.trade_date.to_numpy(dtype="datetime64[D]")
    stage0, tape_module, labels_module, compute = frozen_top200_modules()
    strategy_modules = frozen_data_modules(tape_module)
    quote = pq.read_table(manifest["quotes"], columns=list(stage0.PRICE_COLUMNS),
                          use_threads=False).to_pandas()
    pool = pq.read_table(manifest["pool"], columns=["trade_date", "ts_code"],
                         use_threads=False).to_pandas()
    assert quote.trade_date.min() == dates.min() and quote.trade_date.max() <= dates.max()
    tape, flags = tape_module.align_frames(
        quote, pool, dates, route["market_regime"].to_numpy(), strategy_modules,
        Path(manifest_path).parent
    )
    del quote, pool
    baseline = pd.read_csv(manifest["baselines"], dtype={"trade_date": str, "ts_code": str})
    return manifest, route, tape, flags, labels_module, compute, strategy_modules, baseline


def matrices(tape, flags, compute, strategy_modules, baselines, *, start_date: str,
             end_date: str):
    _, _, factor_module = strategy_modules
    good = tape.ohlc_valid & tape.volume_positive
    close = np.where(good, tape.close, np.nan)
    opening = np.where(good, tape.open, np.nan)
    amount = np.where(good, tape.amount, np.nan)
    factors = factor_module.compute_daily_features(close, opening, amount,
                                                   tape.common_pool_ew_return)
    amount20 = np.full(tape.close.shape, np.nan)
    for stock in range(tape.close.shape[1]):
        rows = np.flatnonzero(good[:, stock] & np.isfinite(tape.amount[:, stock]) &
                              (tape.amount[:, stock] > 0))
        if len(rows):
            rolling = pd.Series(tape.amount[rows, stock]).rolling(20, min_periods=20).mean().to_numpy()
            amount20[rows, stock] = rolling
    qpool = pd.DataFrame(np.where(tape.common_pool, amount20, np.nan), copy=False).rank(
        axis=1, method="average", pct=True
    ).to_numpy()
    features = compute.derived_feature_arrays(tape, flags,
                                               SimpleNamespace(q_pool_amt20=qpool),
                                               factors.values)
    previous = np.full_like(close, np.nan)
    previous[1:] = close[:-1]
    daily_return = np.divide(close, previous, out=np.full_like(close, np.nan),
                             where=np.isfinite(close) & np.isfinite(previous) & (previous > 0)) - 1
    resid_a = residual_momentum(daily_return, tape.common_pool_ew_return, window=60, min_pairs=45)
    resid_b = residual_momentum(daily_return, tape.common_pool_ew_return, window=60,
                                min_pairs=40, exclude_latest=5)
    routes = np.asarray(tape.regimes).astype(str)
    start = int(np.searchsorted(tape.days, np.datetime64(start_date)))
    stop = int(np.searchsorted(tape.days, np.datetime64(end_date), side="right"))
    codes = np.asarray(tape.codes)
    day_index = {str(day): i for i, day in enumerate(tape.days)}
    code_index = {code: i for i, code in enumerate(codes)}
    baseline_rank = {}
    for arm in ("B1-60", "OLD28_R1"):
        rank = np.full(tape.close.shape, np.nan)
        mask = baselines[baselines.arm == arm]
        d = mask.trade_date.map(day_index).to_numpy()
        c = mask.ts_code.map(code_index).to_numpy()
        valid = pd.notna(d) & pd.notna(c)
        rank[d[valid].astype(int), c[valid].astype(int)] = mask.loc[valid, "rank"].to_numpy(float)
        baseline_rank[arm] = rank
    return {
        "features": features, "daily_returns": daily_return, "resid": {"A": resid_a, "B": resid_b},
        "routes": routes, "start": start, "stop": stop, "codes": codes, "baseline_rank": baseline_rank,
        "tape": tape, "flags": flags,
    }


def build_targets(data, labels_module, *, first: int, stop: int,
                  universe: str):
    tape, flags = data["tape"], data["flags"]
    pool = tape.common_pool if universe == "COMMON_POOL_SIGNED_20Y" else tape.ohlc_valid & tape.volume_positive
    rows = stop - first
    n = len(tape.codes)
    hits = {label: np.full((rows, n), np.nan)
            for label in ("BUYABLE_CLOSE_H2", "BUYABLE_CLOSE_H3",
                          "NOMINAL_H1", "NOMINAL_H2", "NOMINAL_H3")}
    returns = {(h, c): np.full((rows, n), np.nan)
               for h in (1, 3, 5, 10, 20) for c in (.006, .004)}
    benchmark = {(h, c): np.full(rows, np.nan) for h in (1, 3, 5, 10, 20) for c in (.006, .004)}
    ew_returns = np.full((rows, n), np.nan)
    for local, d in enumerate(range(first, stop)):
        entry_day = d + 1
        if entry_day >= len(tape.days):
            continue
        for horizon in (2, 3):
            exit_day = d + horizon
            if exit_day >= len(tape.days):
                continue
            entry = tape.open[entry_day]
            exit_close = tape.close[exit_day]
            entry_flat = ((tape.open[entry_day] == tape.high[entry_day]) &
                          (tape.open[entry_day] == tape.low[entry_day]) &
                          (tape.open[entry_day] == tape.close[entry_day]))
            entry_valid = (np.isfinite(entry) & (entry > 0) & flags.confirmed_bar[entry_day]
                           & ~flags.open_blocked[entry_day]
                           & ~(flags.open_unknown[entry_day] & entry_flat)
                           & ~flags.known_suspended[entry_day])
            exit_valid = (np.isfinite(exit_close) & (exit_close > 0) & flags.confirmed_bar[exit_day]
                          & ~flags.close_blocked[exit_day] & ~flags.close_unknown[exit_day]
                          & ~flags.known_suspended[exit_day])
            observable = pool[d] & entry_valid & exit_valid
            if observable.any():
                net60 = net_open_returns(entry[None, :], exit_close[None, :],
                                         observable[None, :], .006)[0]
                label = f"BUYABLE_CLOSE_H{horizon}"
                hits[label][local, observable] = labels_module.topk_mask(
                    net60, observable, tape.codes, k=200
                )[observable]
        for horizon in (1, 2, 3):
            exit_day = d + horizon
            if exit_day >= len(tape.days):
                continue
            current, prior_close = tape.close[exit_day], tape.close[exit_day - 1]
            observable = (pool[exit_day] & np.isfinite(current) & (current > 0)
                          & np.isfinite(prior_close) & (prior_close > 0))
            if observable.any():
                daily_return = current / prior_close - 1
                label = f"NOMINAL_H{horizon}"
                hits[label][local, observable] = labels_module.topk_mask(
                    daily_return, observable, tape.codes, k=200
                )[observable]
        for horizon in (1, 3, 5, 10, 20):
            exit_day = d + horizon + 1
            if exit_day >= len(tape.days):
                continue
            opening = tape.open[entry_day]
            close = tape.close[exit_day]
            entry_flat = ((tape.open[entry_day] == tape.high[entry_day]) &
                          (tape.open[entry_day] == tape.low[entry_day]) &
                          (tape.open[entry_day] == tape.close[entry_day]))
            full = np.isfinite(opening) & (opening > 0) & np.isfinite(close) & (close > 0)
            blocked = (flags.open_blocked[entry_day] | flags.close_blocked[exit_day]
                       | flags.known_suspended[entry_day] | flags.known_suspended[exit_day])
            # Daily-bar proxy admits positive-volume, non-flat opens even if the
            # archived classifier marked their open-limit state ambiguous.
            unknown = ((flags.open_unknown[entry_day] & entry_flat) | flags.close_unknown[exit_day]
                       | ~flags.confirmed_bar[entry_day] | ~flags.confirmed_bar[exit_day])
            usable = pool[d] & full & ~blocked & ~unknown
            for cost in (.006, .004):
                net = net_open_returns(opening[None,:], close[None,:], usable[None,:], cost)[0]
                returns[(horizon,cost)][local] = net
                values = net[pool[d] & np.isfinite(net)]
                benchmark[(horizon,cost)][local] = float(values.mean()) if len(values) else np.nan
            ew_returns[local] = np.where(pool[d], close / opening - 1, np.nan)
    return hits, returns, benchmark, ew_returns


def stage1():
    smoke_evidence = json.loads(IS_SMOKE.read_bytes())
    if smoke_evidence.get("status") != "PASS" or smoke_evidence.get("effective_denominator_rate", 0) < .80:
        raise ValueError("W4_IS_SMOKE_NOT_PASS")
    if LOCK.exists() or STAGE1_RESULTS.exists():
        raise ValueError("W4_STAGE1_OUTPUT_ALREADY_EXISTS")
    manifest, route, tape, flags, label_mod, compute, strategy_modules, baselines = load_bound_tape(
        IS_MANIFEST, expected_end="2021-12-31", cutoff_end="2021-12-31")
    data = matrices(tape, flags, compute, strategy_modules, baselines,
                    start_date="2008-01-02", end_date="2021-12-31")
    decile_rows = []
    group_score_rows = []
    incremental_rows = []
    decisions = {}
    official_winner = None
    views = {
        "SH_SZ_FULL_A_SIGNED_20Y": tape.ohlc_valid & tape.volume_positive,
        "COMMON_POOL_SIGNED_20Y": tape.common_pool,
    }
    full_benchmarks = None
    for view_name, view_pool in views.items():
        first, stop = data["start"], data["stop"]
        scoped_pool = view_pool[first:stop]
        features = {key: value[first:stop] for key, value in data["features"].items()}
        regime = data["routes"][first:stop]
        codes = data["codes"]
        target_hits, returns, benchmarks, _ = build_targets(
            data, label_mod, first=first, stop=stop, universe=view_name)
        if view_name == "SH_SZ_FULL_A_SIGNED_20Y":
            full_benchmarks = benchmarks
        else:
            benchmarks = full_benchmarks
        variant_rows = {}
        for variant, score in data["resid"].items():
            scoped_score = score[first:stop]
            decile_ids = deciles(scoped_score, scoped_pool)
            tables = {}
            for target_name, target_hit in target_hits.items():
                table = decile_scorecard(decile_ids, target_hit, returns, regime, split="IS",
                                         paired_benchmarks=benchmarks)
                tables[target_name] = table
                for row in table:
                    row.update(universe=view_name, resid_variant=variant, target=target_name)
                decile_rows.extend(table)
            all_rows = [x for x in tables["BUYABLE_CLOSE_H3"] if x["regime"] == "ALL"]
            d1 = next((x for x in all_rows if x["decile"] == 1), None)
            d10 = next((x for x in all_rows if x["decile"] == 10), None)
            valid = [x for x in all_rows if x["hit_rate"] is not None]
            rho = float(pd.Series([x["decile"] for x in valid]).corr(
                pd.Series([x["hit_rate"] for x in valid]), method="spearman")) if len(valid) > 1 else None
            variant_rows[variant] = {
                "spearman_decile_hit_rate": rho,
                "d10_minus_d1_hit_rate": (d10["hit_rate"] - d1["hit_rate"]
                                          if d10 and d1 and d10["hit_rate"] is not None and d1["hit_rate"] is not None
                                          else None),
                "d10_h5_60bp_mean": (d10 or {}).get("H5_60BP_MEAN"),
            }
        ordering = sorted(("A", "B"), key=lambda key: (
            variant_rows[key]["spearman_decile_hit_rate"] if variant_rows[key]["spearman_decile_hit_rate"] is not None else -math.inf,
            variant_rows[key]["d10_minus_d1_hit_rate"] if variant_rows[key]["d10_minus_d1_hit_rate"] is not None else -math.inf,
            variant_rows[key]["d10_h5_60bp_mean"] if variant_rows[key]["d10_h5_60bp_mean"] is not None else -math.inf,
            key == "A"), reverse=True)
        best_this_view = ordering[0]
        if view_name == "SH_SZ_FULL_A_SIGNED_20Y":
            official_winner = best_this_view
        if official_winner is None:
            raise ValueError("W4_PRIMARY_RESID_WINNER_NOT_LOCKED")
        winner = official_winner
        decisions[view_name] = {
            "official_resid_variant": winner,
            "standalone_best_variant": best_this_view,
            "variant_metrics": variant_rows,
        }
        masks, cells = group_masks(features, scoped_pool, data["resid"][winner][first:stop],
                                   residual_top_cut=.80, asym_high_reject_cut=.20)
        masks.update(cells)
        # G1–G4 group tables are ranked with the selected residual momentum score.
        for target_name, target_hit in target_hits.items():
            group_rows = scorecard(masks, data["resid"][winner][first:stop], codes, regime,
                                   target_hit, returns, random_pool=scoped_pool,
                                   paired_benchmarks=benchmarks)
            for row in group_rows:
                row.update(universe=view_name, resid_variant=winner, target=target_name)
            group_score_rows.extend(group_rows)
        for group_name, group_mask in masks.items():
            for baseline_name, baseline_rank in data["baseline_rank"].items():
                baseline_mask = np.isfinite(baseline_rank[first:stop])
                baseline_score = -baseline_rank[first:stop]
                paired = paired_selection_rows(
                    baseline_mask, group_mask, baseline_score, data["resid"][winner][first:stop],
                    codes, target_hits["BUYABLE_CLOSE_H3"], returns, k=5
                )
                for regime_name, condition in (
                    ("ALL", np.ones(stop-first, dtype=bool)),
                    ("R1", regime == "R1"),
                    ("NORMAL_R2_R5", np.isin(regime, ("R2","R3","R4","R5"))),
                ):
                    selected = [row for row, keep in zip(paired, condition, strict=True) if keep]
                    union_days = [row for row in selected if row["union"] > 0]
                    out = {
                        "split": "IS", "universe": view_name, "group": group_name,
                        "baseline": baseline_name, "regime": regime_name, "top_k": 5,
                        "paired_days": len(union_days),
                        "left_baseline_active_days": sum(row["left_selected"] > 0 for row in selected),
                        "right_group_active_days": sum(row["right_selected"] > 0 for row in selected),
                        "mean_jaccard_on_union_days": (
                            float(np.mean([row["jaccard"] for row in union_days])) if union_days else None),
                        "overlap_count": sum(row["intersection"] for row in union_days),
                        "union_count": sum(row["union"] for row in union_days),
                        "group_only_top200_hits": sum(row["right_only_hits"] for row in selected),
                        "baseline_only_top200_hits": sum(row["left_only_hits"] for row in selected),
                    }
                    for h, c in returns:
                        key = f"delta_h{h}_{int(c*10000)}"
                        diffs = [row[key] for row in selected if row.get(key) is not None]
                        out[f"net_increment_h{h}_{int(c*10000)}bp"] = (
                            float(np.mean(diffs)) if diffs else None)
                        out[f"net_increment_h{h}_{int(c*10000)}bp_n"] = len(diffs)
                    incremental_rows.append(out)
    payload = {
        "status": "IS_STAGE1_COMPLETE_OOS_NOT_OPENED",
        "safety": {"RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False,
                   "production_allowed": False, "buy_gate_updated": False,
                   "8873_18874_access": 0},
        "input_is_manifest_sha256": sha(IS_MANIFEST),
        "input_is_file_sha256": {key: val["sha256"] for key, val in manifest["files"].items()},
        "is_sessions": stop - first, "is_start": "2008-01-02", "is_end": "2021-12-31",
        "2022_plus_read_bytes": 0, "oos_manifest_opened": False,
        "universe": {"SH_SZ_FULL_A_SIGNED_20Y": True,
                     "COMMON_POOL_SIGNED_20Y": True,
                     "bj_excluded_from_20y_history": True,
                     "bj_in_breadth_only": True},
        "resid_decision": decisions,
        "group_pk_scorecard": group_score_rows,
        "method": {"group_rank_score": "selected RESID_MOM descending, tie ts_code ascending",
                   "resid_gate": "finite rank percentile > 0.80 in upper tail; exact 0.80 excluded",
                   "asym_gate": "retain finite common-pool rank percentile <= 0.80, excluding highest 20%",
                   "is_top_tail": "D+2/D+3 buyable Top200 hit labels; horizons independently censored within IS",
                   "costs": {"60bp_round_trip": 30, "40bp_round_trip": 20},
                   "stage2_status": "REVEALED_DEV_OOT_2022_2026_NOT_OPENED"},
    }
    STAGE1_RESULTS.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    pd.DataFrame(decile_rows).to_csv(ROOT/"evidence/RESID_MOM_DECILES_IS_OOS.csv",index=False)
    pd.DataFrame(group_score_rows).to_csv(ROOT/"evidence/GROUP_PK_SCORECARD_IS_OOS.csv",index=False)
    pd.DataFrame(incremental_rows).to_csv(ROOT/"evidence/INCREMENTAL_VS_B1_OLD28.csv",index=False)
    return payload


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("smoke", "stage1", "stage2"))
    args = parser.parse_args()
    if args.stage == "smoke":
        print(json.dumps(smoke(), ensure_ascii=False))
        return
    if args.stage == "stage1":
        if not IS_SMOKE.is_file() or json.loads(IS_SMOKE.read_bytes()).get("status") != "PASS":
            raise ValueError("W4_SMOKE_PASS_REQUIRED")
        print(json.dumps(stage1(), ensure_ascii=False))
        return
    verify_lock_before_oos()
    read_manifest(STAGE2, expected_end="2026-12-04")
    raise NotImplementedError("Stage 2 calculations are being integrated.")


if __name__ == "__main__":
    main()
