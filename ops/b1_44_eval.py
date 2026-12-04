"""B1-44 causal screening, frozen S5 control and expanded walk-forward replay."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from hashlib import sha256
import importlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import pickle
import resource
import sys
import time

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
import sklearn
from threadpoolctl import threadpool_limits


ARCHIVE = Path.home() / "Desktop/待删除文件夹"
NAMES = ("PA_SC_AR_ST", "PA_MDB", "PA_H2", "PA_CHOCH_PB", "PA_SOS_LPS")
C0, C1, C2, C3, C4 = ACCOUNTS = (
    "C0_OLD_S5_CHAMPION", "C1_PURE_NEW_PA_S2", "C2_PURE_NEW_PA_HGB_EXIT",
    "C3_HYBRID_OLD4_PLUS_WEAK", "C4_HYBRID_FULL_UNION",
)
TACTICS = {f"N{i}": 1 << (i - 1) for i in range(1, 6)}
YEARS = (2023, 2024, 2025, 2026)
FEES = (20, 40, 60)
BLOCK, REPLICATES, SEED = 20, 10_000, 20261204
HORIZONS = (10, 30)
WEATHER = {"ALL": None, "LOW": 0, "MID": 1, "HOT": 2, "UNKNOWN": -1}
SIGNED_REFERENCES = (
    ("B1_40_20261203/output/B1_40_HGB_NO_AMT_EXIT_ABLATION_VERDICT.json",
     "969e1ed8f24810ef438d50048d232bd38d34e46445bd84b87d271fd3025675da"),
    ("B1_42_20261204/output/B1_42_KB06_R1R8_PA_VERDICT.json",
     "31306b08874120232386872092cfd1aabf53efe1edde776fe42bfc9c15d831c7"),
)
NUMERIC_GATE = {"amount20_rmb_min": 80_000_000, "calmar40_strict_gt": 1.314,
                "cagr40_strict_gt": .2779, "maxdd_abs40_le": .2115,
                "alternate_maxdd_abs40_strict_lt": .18, "alternate_cagr40_ge": .22,
                "calmar60_strict_gt": 1.334, "positive_years_min": 3,
                "positive_recent_years": [2025, 2026], "uses_bh_q": False}
FIT_CONTEXT = None
REPLAY_CONTEXT = None


def pinned(path, expected):
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise RuntimeError(f"B144_SIGNED_INPUT_SHA_MISMATCH:{Path(path).name}")
    return raw


def legacy():
    for task in ("B1_39_20261203", "B1_40_20261203", "B1_41_20261204", "B1_42_20261204"):
        path = str(ARCHIVE / task / "code")
        if path not in sys.path:
            sys.path.insert(0, path)
    names = ("b139_models", "b139_replay", "b140_models", "b140_replay", "b142_replay")
    return tuple(importlib.import_module(name) for name in names)


def references():
    return tuple(json.loads(pinned(ARCHIVE / file, digest)) for file, digest in SIGNED_REFERENCES)


def strict_context(data, replay39, replay42):
    old_world, stage, base = replay39.prepare(data)
    masks = data["b141"] if "b141" in data else data["b144"]["strict"]
    keep = ("one_word_up", "one_word_down", "limit_band_known", "strict_open_buyable",
            "strict_open_sellable", "strict_close_sellable")
    features = {name: masks[name] for name in keep}
    if any(v.shape != old_world.opened.shape or v.dtype.kind != "b" for v in features.values()):
        raise RuntimeError("B144_STRICT_EXECUTION_MASK_AXES_OR_TYPE")
    if (np.any(features["one_word_up"] & features["strict_open_buyable"])
            or np.any(features["one_word_down"] & features["strict_open_sellable"])
            or np.any(features["one_word_down"] & features["strict_close_sellable"])):
        raise RuntimeError("B144_ONE_WORD_EXECUTION_CONFLICT")
    features["entry_atr14_norm"] = masks.get(
        "entry_atr14_norm", np.broadcast_to(float("nan"), old_world.opened.shape))
    if features["entry_atr14_norm"].shape != old_world.opened.shape:
        raise RuntimeError("B144_ENTRY_ATR_AXIS")
    # EXIT_BOTH and fixed T+30 do not use the B1-42 intervention state.
    features["state"] = np.zeros(len(old_world.calendar), dtype=np.int8)
    breadth = old_world.breadth
    weakness = np.zeros(len(breadth), dtype=bool)
    weakness[2:] = (breadth[2:] < .3491) & (breadth[2:] < breadth[1:-1]) & (breadth[1:-1] < breadth[:-2])
    features["weakness"] = weakness
    world = replace(old_world, buyable=features["strict_open_buyable"],
                    sell_open=features["strict_open_sellable"],
                    next_close=replay42.frozen._next_true(features["strict_close_sellable"]))
    return world, stage, base, features, old_world


@dataclass(frozen=True)
class Paths:
    gross: np.ndarray
    exits: np.ndarray
    pool: np.ndarray

    def label_pack(self):
        return self.gross, self.exits, self.exits >= 0, self.pool


def _factor(world, code, entry, exit_day, price):
    scale = world.scale[code, exit_day] / world.scale[code, entry]
    basis = scale * world.opened[code, entry] + (world.shift[code, exit_day] - scale * world.shift[code, entry])
    with np.errstate(divide="ignore", invalid="ignore"):
        return price / basis


def build_paths(world, features, stage_pool, cutoff, next_true, horizons=HORIZONS):
    """Compute strictly complete fills using only data through cutoff, matching the signed engine."""
    end = cutoff + 1
    pool = np.asarray(stage_pool[:, :end], dtype=bool) & ~features["one_word_up"][:, :end]
    close = next_true(features["strict_close_sellable"][:, :end])
    open_sell = next_true(world.sell_open[:, :end])
    lock = next_true(features["one_word_down"][:, :end])
    all_code, all_d = np.nonzero(pool)
    results = {}
    for horizon in horizons:
        eligible = all_d + horizon <= cutoff
        code, day = all_code[eligible], all_d[eligible]
        can_open = world.buyable[code, day + 1]
        code, day = code[can_open], day[can_open]
        target, entry = day + horizon, day + 1
        due = close[code, target].astype(np.int32)
        due_ok = due >= 0
        safe_due = np.where(due_ok, due, target)
        close_factor = _factor(world, code, entry, safe_due, world.closed[code, safe_due])
        due_ok &= np.isfinite(close_factor) & (close_factor > 0)
        first_lock = lock[code, target]
        defer = (first_lock >= 0) & (~due_ok | (first_lock < due))
        has_open_search = defer & (first_lock < cutoff)
        open_due = np.full(due.shape, -1, dtype=np.int32)
        open_due[has_open_search] = open_sell[code[has_open_search], first_lock[has_open_search] + 1]
        at_open = defer & (open_due >= 0)
        safe_open_due = np.where(at_open, open_due, entry)
        open_factor = _factor(world, code, entry, safe_open_due, world.opened[code, safe_open_due])
        at_open &= np.isfinite(open_factor) & (open_factor > 0)
        keep = (~defer & due_ok) | at_open
        factors, exits = np.full(pool.shape, np.nan), np.full(pool.shape, -1, dtype=np.int16)
        factors[code[keep], day[keep]] = np.where(at_open, open_factor, close_factor)[keep]
        exits[code[keep], day[keep]] = np.where(at_open, open_due, due)[keep]
        results[horizon] = Paths(factors, exits, pool)
    return results


def independent_ids(code, day, exit_day):
    """One stock/rule/horizon at a time; a prior realized exit day is inclusive."""
    ordered = np.lexsort((day, code))
    kept, last_code, last_exit = [], -1, -1
    for idx in ordered:
        if code[idx] != last_code or day[idx] > last_exit:
            kept.append(idx)
            last_code, last_exit = code[idx], exit_day[idx]
    return np.asarray(kept, dtype=int)


def summary_dates(calendar, regime, rows, paths, begin, end, weather):
    """Use the same signal date and liquidity pool, with both sides matured in-window."""
    day, code = rows
    begin_idx = int(np.searchsorted(calendar, begin))
    cutoff = int(np.searchsorted(calendar, end, side="right")) - 1
    candidate_scope = (day >= begin_idx) & (day <= cutoff)
    if weather is not None:
        candidate_scope &= regime[day] == weather
    d, c = day[candidate_scope], code[candidate_scope]
    in_pool = paths.pool[c, d]
    if not in_pool.all():
        raise RuntimeError("B144_NEW_MEMBER_OUTSIDE_SIGNED_SCREEN_LIQUIDITY_POOL")
    outcomes = paths.exits[c, d]
    matured = (outcomes >= 0) & (outcomes <= cutoff)
    selector = independent_ids(c[matured], d[matured], outcomes[matured])
    chosen_c, chosen_d = c[matured][selector], d[matured][selector]
    chosen_exit = paths.exits[chosen_c, chosen_d]
    daily = np.full(cutoff - begin_idx + 1, np.nan, dtype=float)
    event_values = np.empty(0, dtype=float)
    if len(chosen_d):
        dates, inverse = np.unique(chosen_d, return_inverse=True)
        peers = paths.gross[:, dates]
        peer_exits = paths.exits[:, dates]
        known = paths.pool[:, dates] & (peer_exits >= 0) & (peer_exits <= cutoff)
        count = known.sum(axis=0)
        if np.any(count == 0):
            raise RuntimeError("B144_REALIZED_SIGNAL_WITHOUT_SAME_DAY_BENCHMARK")
        peer_avg = np.sum(peers, axis=0, where=known) / count
        event_values = paths.gross[chosen_c, chosen_d] - peer_avg[inverse]
        daily[dates - begin_idx] = np.bincount(inverse, weights=event_values) / np.bincount(inverse)
    metrics = {"signal_candidates": len(c), "mature_candidates": int(matured.sum()),
               "overlapping_removed": int(matured.sum()) - len(chosen_d),
               "independent_trades": len(chosen_d), "signal_days": int(np.isfinite(daily).sum()),
               "max_exit_date": int(calendar[chosen_exit.max()]) if len(chosen_d) else None}
    return metrics, daily, event_values


def fee_factor(fee):
    return (1.0 - fee / 20_000.0) / (1.0 + fee / 20_000.0)


def finite_mean(x):
    good = np.isfinite(x)
    return float(x[good].mean()) if np.any(good) else None


def screen_rows(calendar, regime, new, paths, windows, weather_groups=WEATHER, fees=(40, 60)):
    report, test_series = [], {}
    for tag, (begin, end) in windows.items():
        for tactic_i, (tactic, bit) in enumerate(TACTICS.items()):
            mask = (new["new_mask"] & bit) != 0
            row_keys = new["signal_idx"][mask], new["code_idx"][mask]
            for horizon, horizon_path in paths.items():
                for weather_name, weather in weather_groups.items():
                    metrics, daily, events = summary_dates(
                        calendar, regime, row_keys, horizon_path, begin, end, weather)
                    for fee in fees:
                        factor = fee_factor(fee)
                        report.append({"tactic": tactic, "tactic_name": NAMES[tactic_i], "window": tag,
                                       "weather": weather_name, "horizon": horizon, "fee_bp": fee,
                                       "daily_equal_weight_net_excess": finite_mean(daily * factor),
                                       "event_equal_weight_net_excess": finite_mean(events * factor), **metrics})
                    if tag in ("FULL", "YEARS_2020_2025") and horizon == 30 and weather_name == "ALL":
                        test_series.setdefault(tag, {})[tactic] = daily * fee_factor(40)
    return report, test_series


def qualification(rows):
    decisions = {}
    for tactic in TACTICS:
        relevant = { (r["window"], r["weather"]): r for r in rows
                    if r["tactic"] == tactic and r["horizon"] == 30 and r["fee_bp"] == 40 }
        full = relevant["DIAG_2020_2022", "ALL"]
        weak = relevant["DIAG_2020_2022", "LOW"]
        means = [relevant[str(year), "ALL"]["daily_equal_weight_net_excess"] for year in (2020, 2021, 2022)]
        avg, weak_avg = full["daily_equal_weight_net_excess"], weak["daily_equal_weight_net_excess"]
        gates = {"net_excess_positive": avg is not None and avg > 0,
                 "at_least_two_positive_years": sum(x is not None and x > 0 for x in means) >= 2,
                 "independent_n_at_least_30": full["independent_trades"] >= 30}
        survivor = all(gates.values())
        decisions[tactic] = {"diagnostic_net_excess": avg, "yearly_diagnostic_net_excess": means,
                             "low_diagnostic_net_excess": weak_avg,
                             "diagnostic_independent_n": full["independent_trades"], "gates": gates,
                             "survived_new": survivor,
                             "survived_weak": survivor and weak_avg is not None and weak_avg > 0}
    return {"decision_scope": "2020-01-02 through 2022-12-30, actual exits no later than each window",
            "decisions": decisions,
            "DIAG_SURVIVED_NEW": [t for t, d in decisions.items() if d["survived_new"]],
            "DIAG_SURVIVED_WEAK": [t for t, d in decisions.items() if d["survived_weak"]],
            "status": "DIAG_SURVIVED_NEW" if any(d["survived_new"] for d in decisions.values())
            else "ZERO_NEW_TACTIC_SURVIVED_DIAG"}


def bh(pvalues):
    p = np.array(pvalues, dtype=float)
    if p.ndim != 1 or not len(p) or not np.all((p >= 0) & (p <= 1)):
        raise ValueError("B144_FDR_INVALID_PROBABILITIES")
    ranked = np.argsort(p, kind="stable")
    adjusted = np.empty(len(p))
    scaled = p[ranked] * len(p) / np.arange(1, len(p) + 1)
    adjusted[ranked] = np.minimum(1, np.minimum.accumulate(scaled[::-1])[::-1])
    return adjusted


def moving_block_test(values, names, *, draws=REPLICATES, block=BLOCK, seed=SEED):
    data = np.asarray(values, dtype=float)
    if data.ndim != 2 or data.shape[1] != len(names) or not 1 <= block <= len(data) or draws < 1:
        raise ValueError("B144_BLOCK_BOOTSTRAP_AXIS_OR_SETTING")
    good = np.isfinite(data)
    observed_n = good.sum(axis=0)
    observed = np.divide(np.where(good, data, 0).sum(axis=0), observed_n,
                         out=np.zeros(len(names)), where=observed_n > 0)
    null = np.where(good, data - observed, 0)
    width, tail = divmod(len(data), block)
    starts = np.random.default_rng(seed).integers(0, len(data), (draws, width + bool(tail)))

    def sums(src):
        wrapped = np.concatenate((src, src[:block - 1]))
        prefix = np.concatenate((np.zeros((1, src.shape[1])), wrapped.cumsum(axis=0)))
        out = (prefix[starts[:, :width] + block] - prefix[starts[:, :width]]).sum(axis=1)
        if tail:
            out += prefix[starts[:, -1] + tail] - prefix[starts[:, -1]]
        return out

    totals, counts = sums(null), sums(good)
    n_boot = (counts > 0).sum(axis=0)
    boot_means = np.divide(totals, counts, out=np.full_like(totals, np.nan), where=counts > 0)
    exceed = np.count_nonzero(boot_means >= observed, axis=0)
    raw = (exceed + 1) / (n_boot + 1)
    adjusted = bh(raw)
    return {
        "method": "One-sided null-centered circular session-block bootstrap, shared starts, "
                  "truncated final block, add-one p, monotone Benjamini–Hochberg",
        "family_size": len(names), "calendar_sessions": len(data), "block_sessions": block,
        "replicates": draws, "seed": seed, "promotion_uses_q": False,
        "missing_rule": "Unavailable tactic dates remain masked; an untestable member stays in m with p=1.",
        "dependence_boundary": "Shared windows and benchmarks can correlate members; BH dependence "
                               "assumptions are unverified and blocks are shorter than T+30.",
        "rows": [{"member": name, "mean": float(observed[i]) if observed_n[i] else None,
                  "observed_days": int(observed_n[i]), "valid_replicates": int(n_boot[i]),
                  "exceedances": int(exceed[i]), "p_raw": float(raw[i]), "q_bh_fdr": float(adjusted[i]),
                  "status": "TESTED" if observed_n[i] else "UNTESTABLE"}
                 for i, name in enumerate(names)],
    }


def checked_new(data):
    new = data["b144"]
    n = len(new["signal_idx"])
    arrays = ("signal_idx", "code_idx", "new_mask", "amount20", "rank_numeric")
    if any(len(new[k]) != n for k in arrays):
        raise RuntimeError("B144_NEW_TACTIC_EVENT_AXIS")
    code, day, mask = (np.asarray(new[key]) for key in ("code_idx", "signal_idx", "new_mask"))
    nx = np.asarray(new["rank_numeric"])
    key = day.astype(np.int64) * len(data["codes"]) + code
    if (any(v.ndim != 1 or v.dtype.kind not in "iu" for v in (code, day, mask))
            or np.any((code < 0) | (code >= len(data["codes"])))
            or np.any((day < 0) | (day >= len(data["calendar"])))
            or np.any((mask < 1) | (mask > 31))
            or np.any(np.diff(key) <= 0) or nx.shape != (n, 14)
            or np.any(~np.isfinite(new["amount20"]))
            or np.any((new["amount20"] < 50_000_000) | (new["amount20"] > 200_000_000))):
        raise RuntimeError("B144_NEW_TACTIC_KEY_OR_FEATURE_CONTRACT")
    return new


def signed_scores(data, base, frozen, train40, ref40, ref42):
    ranks = data["b139"]
    if tuple(ranks["rank_feature_names"]) != train40.WITH_NAMES:
        raise RuntimeError("B144_S5_FEATURE_ABI_MISMATCH")
    keep = np.flatnonzero(base.admission)
    if not np.array_equal(ranks["rank_active_tactic_mask"][keep], base.selected_tactic[keep]):
        raise RuntimeError("B144_S5_RANK_TACTIC_MASK_MISMATCH")
    calendar = data["calendar"]
    days = base.events["signal_idx"]
    scores = np.full(days.shape, np.nan, dtype=float)
    signed = ref42["model_audit"]["b0_signed_control"]["per_fold_exact_scores"]
    older = ref40["retained_weights"]["records"]
    latest = [r for r in ref42["retained_weights"]["records"] if r["family"] == "B0"]
    provenance = []
    for fold in frozen._folds(calendar):
        year = fold["year"]
        record, = [r for r in older if r["family"] == "HGB_WITH_AMT" and r["fold_year"] == year]
        v2, = [r for r in latest if r["fold_year"] == year]
        if v2["sha256"] != record["sha256"] or not record["reload_ok"]:
            raise RuntimeError(f"B144_S5_SIGNED_WEIGHT_REFERENCE_MISMATCH:{year}")
        raw = pinned(ARCHIVE / "B1_40_20261203/models/hgb" / record["file"], record["sha256"])
        if len(raw) != record["bytes"]:
            raise RuntimeError(f"B144_S5_SIGNED_WEIGHT_SIZE_MISMATCH:{year}")
        obj = pickle.loads(raw)
        if (obj["family"] != "HGB_WITH_AMT" or obj["year"] != year
                or tuple(obj["feature_names"]) != train40.WITH_NAMES or obj["sklearn"] != sklearn.__version__
                or obj["model"].get_params() != HistGradientBoostingRegressor(**frozen.HGB_SETTINGS).get_params()):
            raise RuntimeError(f"B144_S5_SIGNED_WEIGHT_ABI_MISMATCH:{year}")
        test_ids = keep[(days[keep] >= fold["start"]) & (days[keep] < fold["stop"])]
        X = frozen._rank_design(ranks["rank_x"][test_ids], days[test_ids], obj["transform"])
        with threadpool_limits(1):
            smoke = obj["model"].predict(obj["smoke_design"])
            predictions = obj["model"].predict(X)
        digest = sha256(np.asarray(predictions, dtype="<f8").tobytes()).hexdigest()
        control = signed[str(year)]
        if (not np.array_equal(smoke, obj["smoke_expected"])
                or digest != control["exact_oos_score_sha256"]
                or len(test_ids) != control["exact_prediction_rows"]):
            raise RuntimeError(f"B144_S5_SIGNED_SMOKE_OR_OOS_RANK_MISMATCH:{year}:{digest}")
        scores[test_ids] = predictions
        provenance.append({"year": year, "weight_sha256": record["sha256"],
                           "prediction_sha256": digest, "prediction_rows": len(test_ids),
                           "smoke_rows": len(smoke), "fit_calls": 0})
    return scores, provenance


def group_mask(tactics):
    return sum(TACTICS[t] for t in tactics)


def joined_book(data, base, world, stage, new, new_set, *, with_old, weak_only, engine, frozen):
    new_ids = np.flatnonzero((new["new_mask"] & new_set) != 0)
    if weak_only:
        new_ids = new_ids[stage.regime[new["signal_idx"][new_ids]] == 0]
    old_ids = np.flatnonzero(base.admission) if with_old else np.empty(0, dtype=np.int64)
    n_codes = len(world.codes)
    old_key = base.events["signal_idx"][old_ids].astype(np.int64) * n_codes + base.events["code_idx"][old_ids]
    new_key = new["signal_idx"][new_ids].astype(np.int64) * n_codes + new["code_idx"][new_ids]
    keys = np.union1d(old_key, new_key)
    n, nday = len(keys), len(world.calendar)
    old_at, new_at = np.searchsorted(keys, old_key), np.searchsorted(keys, new_key)
    if len(np.unique(old_at)) != len(old_at) or len(np.unique(new_at)) != len(new_at):
        raise RuntimeError("B144_COMPOSITE_DUPLICATE_SIGNAL_KEY")
    old_mask, new_mask = np.zeros(n, dtype=np.uint8), np.zeros(n, dtype=np.uint8)
    old_mask[old_at] = base.selected_tactic[old_ids]
    new_mask[new_at] = new["new_mask"][new_ids] & new_set
    numeric = np.full((n, 14), np.nan)
    numeric[new_at] = new["rank_numeric"][new_ids]
    original = data["b139"]["rank_x"][old_ids, :14]
    overlap = np.isin(old_at, new_at)
    if np.any(overlap) and not np.allclose(numeric[old_at[overlap]], original[overlap],
                                           rtol=1e-10, atol=1e-12, equal_nan=True):
        raise RuntimeError("B144_NEW_AND_OLD_FEATURE_VALUES_DISAGREE_ON_SHARED_KEY")
    numeric[old_at] = original
    amount = np.empty(n, dtype=float)
    amount[new_at] = new["amount20"][new_ids]
    amount[old_at] = base.events["amount20"][old_ids]
    day, code = (keys // n_codes).astype(np.int32), (keys % n_codes).astype(np.int32)
    cy = numeric[:, 0]
    tradable_flags = np.where(old_mask != 0, old_mask, 1).astype(np.uint8)
    route = base.daily_route_mask.copy() if with_old else np.zeros(nday, dtype=np.uint8)
    route[day[new_mask != 0]] |= 1  # the signed engine's unused bit denotes a novel-only slot
    events = {"signal_idx": day, "code_idx": code, "amount20": amount, "cy": cy}
    member = np.ones(n, dtype=bool)
    book = engine.Book(events, member, member, {}, np.zeros(n, dtype=np.uint8),
                       tradable_flags, tradable_flags, route)
    masks_old = tuple(engine.T[t] for t in ("T1", "T2", "T5", "T6"))
    mask_data = (*(old_mask & b != 0 for b in masks_old), *(new_mask & b != 0 for b in TACTICS.values()))
    x = np.column_stack((numeric, *mask_data))
    names = (*frozen.RANK_NUMERIC, *frozen.RANK_TACTICS, *(f"tactic_{t}" for t in TACTICS))
    return book, x, names, (old_mask, new_mask), len(new_ids)


def fold_receipt(fold, calendar):
    purge = calendar[fold["max_signal"] + 1:fold["cutoff"] + 1]
    if len(purge) != 30:
        raise RuntimeError("B144_FOLD_PURGE_NOT_30")
    return {"year": fold["year"], "oos_start": int(calendar[fold["start"]]),
            "oos_end": int(calendar[fold["stop"] - 1]),
            "label_cutoff": int(calendar[fold["cutoff"]]),
            "max_train_signal": int(calendar[fold["max_signal"]]), "purge_count": len(purge),
            "purge_sessions": purge.tolist()}


def _fit_one(key):
    name, year = key
    design, names, settings = FIT_CONTEXT[key]
    started, cpu = time.monotonic(), time.process_time()
    model = HistGradientBoostingRegressor(**settings)
    with threadpool_limits(1):
        model.fit(design["x"], design["y"])
        predicted = model.predict(design["test_x"])
        smoke = np.unique(np.linspace(0, len(design["x"]) - 1, min(3, len(design["x"])), dtype=int))
        smoke_x = design["x"][smoke]
        smoke_y = model.predict(smoke_x)
    if not np.isfinite(predicted).all():
        raise RuntimeError(f"B144_FOLD_NONFINITE_PREDICTIONS:{name}:{year}")
    bundle = pickle.dumps({"account": name, "fold_year": year, "model": model,
                           "feature_names": names, "transform": design["transform"],
                           "sklearn": sklearn.__version__, "smoke_x": smoke_x, "smoke_y": smoke_y},
                          protocol=pickle.HIGHEST_PROTOCOL)
    loaded = pickle.loads(bundle)
    with threadpool_limits(1):
        if not np.array_equal(loaded["model"].predict(loaded["smoke_x"]), loaded["smoke_y"]):
            raise RuntimeError(f"B144_NEW_WEIGHT_RELOAD_NOT_EXACT:{name}:{year}")
    return (key, design["test_ids"], predicted, bundle,
            {**design["proof"], "account": name, "year": year, "fit_calls": 1,
             "pid": os.getpid(), "cpu_seconds": time.process_time() - cpu,
             "wall_seconds": time.monotonic() - started, "train_rows": len(design["x"]),
             "prediction_rows": len(predicted), "prediction_sha256": sha256(predicted.astype("<f8").tobytes()).hexdigest(),
             "feature_names": list(names), "compiled_columns": len(names), "semantic_features": 15,
             "weight_sha256": sha256(bundle).hexdigest(), "weight_bytes": len(bundle),
             "reload_rows": len(smoke), "peak_rss_bytes_macos": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss})


def _recover_one(key, job, row, directory):
    name, year = key
    design, names, settings = job
    filename = f"{name}_{year}_HGB_WITH_AMT.pkl"
    if (row["file"] != filename or row["train_rows"] != len(design["x"])
            or row["test_rows"] != len(design["test_ids"])):
        raise RuntimeError(f"B144_RECOVERY_ROWS_OR_FILENAME_CHANGED:{name}:{year}")
    path = directory / filename
    if path.is_symlink():
        raise RuntimeError(f"B144_RECOVERY_WEIGHT_SYMLINK:{filename}")
    raw = pinned(path, row["sha256"])
    if len(raw) != row["bytes"]:
        raise RuntimeError(f"B144_RECOVERY_BYTES_CHANGED:{filename}")
    bundle = pickle.loads(raw)
    model = bundle["model"]
    if (bundle["account"] != name or bundle["fold_year"] != year
            or tuple(bundle["feature_names"]) != tuple(names) or bundle["sklearn"] != sklearn.__version__
            or type(model) is not HistGradientBoostingRegressor
            or model.get_params() != HistGradientBoostingRegressor(**settings).get_params()):
        raise RuntimeError(f"B144_RECOVERY_MODEL_IDENTITY_CHANGED:{filename}")
    expected, actual = design["transform"], bundle["transform"]
    exact_bounds = all(np.array_equal(expected[k], actual[k]) for k in ("x_lower", "x_upper", "y_clip"))
    exact_std = all(np.array_equal(expected["standard"][k], actual["standard"][k])
                    for k in ("median", "center", "scale"))
    smoke = np.unique(np.linspace(0, len(design["x"]) - 1, min(3, len(design["x"])), dtype=int))
    if not exact_bounds or not exact_std or not np.array_equal(design["x"][smoke], bundle["smoke_x"]):
        raise RuntimeError(f"B144_RECOVERY_REBUILT_PREPROCESSOR_OR_SMOKE_DESIGN_CHANGED:{filename}")
    start, cpu = time.monotonic(), time.process_time()
    with threadpool_limits(1):
        relaunch_smoke = model.predict(bundle["smoke_x"])
        predicted = model.predict(design["test_x"])
    if not np.array_equal(relaunch_smoke, bundle["smoke_y"]) or not np.isfinite(predicted).all():
        raise RuntimeError(f"B144_RECOVERY_SIGNED_SMOKE_OR_PREDICTIONS_INVALID:{filename}")
    receipt = {
        **design["proof"], "account": name, "year": year, "fit_calls": 0, "prior_fit_calls": 1,
        "mode": "RELOADED_EXACT_PRIOR_WEIGHT", "fit_worker_pid": None, "fit_worker_cpu_seconds": None,
        "fit_worker_wall_seconds": None, "fit_worker_peak_rss_bytes_macos": None,
        "inference_pid": os.getpid(), "inference_cpu_seconds": time.process_time() - cpu,
        "inference_wall_seconds": time.monotonic() - start,
        "train_rows": len(design["x"]), "prediction_rows": len(predicted),
        "prediction_sha256": sha256(predicted.astype("<f8").tobytes()).hexdigest(),
        "prior_prediction_sha256": None, "feature_names": list(names),
        "compiled_columns": len(names), "semantic_features": 15,
        "weight_sha256": row["sha256"], "weight_bytes": len(raw), "weight_file": filename,
        "reload_rows": len(smoke), "reconstructed_transform_exact": True,
    }
    return design["test_ids"], predicted, receipt


def train_arms(accounts, calendar, frozen, train40, labels, output, parent_mask, *, recovery=None):
    global FIT_CONTEXT
    start, cpu = time.monotonic(), time.process_time()
    folds = frozen._folds(calendar)
    jobs, unavailable, scores = {}, [], {}
    for name, (book, x, names) in accounts.items():
        code, day = book.events["code_idx"], book.events["signal_idx"]
        scores[name] = np.full(len(day), np.nan)
        for fold in folds:
            year = fold["year"]
            if not np.any((day >= fold["start"]) & (day < fold["stop"])):
                unavailable.append({"account": name, "year": year, "fit_calls": 0, "status": "NO_OOS_CANDIDATES"})
                continue
            target = train40._fold_target(fold, calendar, code, day, labels)
            design = train40._fold_design(x, day, target, len(frozen.RANK_NUMERIC))
            jobs[name, year] = (design, names, frozen.HGB_SETTINGS)
    ledger = []
    if recovery is not None:
        records = {(r["account"], r["year"]): r for r in recovery}
        if len(records) != len(recovery) or records.keys() != jobs.keys():
            raise RuntimeError("B144_RECOVERY_FOLD_SET_CHANGED")
        for key, job in jobs.items():
            name, year = key
            idx, score, receipt = _recover_one(key, job, records[key], output)
            scores[name][idx] = score
            ledger.append(receipt)
            print(json.dumps({"phase": "FOLD_RELOADED_NO_FIT", "account": name, "year": year,
                              "prediction_sha256": receipt["prediction_sha256"]}), flush=True)
    else:
        ledger = _fit_arms_first_attempt(jobs, scores, output, parent_mask)
    for name, (book, _, _) in accounts.items():
        keep = book.events["signal_idx"] >= folds[0]["start"]
        if not np.array_equal(np.isfinite(scores[name]), keep):
            raise RuntimeError(f"B144_WF_OOS_PREDICTION_SCOPE_MISMATCH:{name}")
    fresh = recovery is None
    return scores, {"fit_calls": len(ledger), "fit_calls_current_process": len(ledger) if fresh else 0,
                    "fit_calls_prior_process": 0 if fresh else len(ledger),
                    "fits": ledger, "unavailable_folds": unavailable,
                    "folds": [fold_receipt(f, calendar) for f in folds],
                    "configured_workers": min(parent_mask, len(jobs)) if fresh else 0,
                    "actual_worker_pids": sorted({r["pid"] for r in ledger}) if fresh else [],
                    "prior_fit_worker_telemetry": "NOT_APPLICABLE" if fresh else "CANNOT_CONFIRM",
                    "parent_cpu_seconds": time.process_time() - cpu,
                    "child_job_cpu_seconds": sum(r["cpu_seconds"] for r in ledger) if fresh else 0.0,
                    "wall_seconds": time.monotonic() - start,
                    "parameters": frozen.HGB_SETTINGS, "fit_device": "CPU", "threads_per_worker": 1}


def _fit_arms_first_attempt(jobs, scores, output, parent_mask):
    global FIT_CONTEXT
    FIT_CONTEXT = jobs
    ledger = []
    try:
        if jobs:
            with ProcessPoolExecutor(max_workers=min(parent_mask, len(jobs)), mp_context=mp.get_context("fork")) as pool:
                for (name, year), idx, score, raw, receipt in pool.map(_fit_one, jobs, chunksize=1):
                    artifact = output / f"{name}_{year}_HGB_WITH_AMT.pkl"
                    with artifact.open("xb") as handle:
                        handle.write(raw)
                    if sha256(artifact.read_bytes()).hexdigest() != receipt["weight_sha256"]:
                        raise RuntimeError(f"B144_WEIGHT_ARCHIVED_SHA_MISMATCH:{name}:{year}")
                    receipt["weight_file"] = artifact.name
                    ledger.append(receipt)
                    scores[name][idx] = score
                    print(json.dumps({"phase": "FOLD_TRAINED", "account": name, "year": year,
                                      "train_rows": receipt["train_rows"], "test_rows": len(idx)}, ensure_ascii=False),
                          flush=True)
    finally:
        FIT_CONTEXT = None
    return ledger


def _static_detector(*_):
    return None


def attribution(arm, old, new, engine):
    trade = arm["trades"]
    idx = trade["event"]
    actual_sale = trade["exit_idx"] >= 0
    realized = np.where(actual_sale, trade["proceeds"] - trade["spent"], 0.0)
    open_mtm = np.where(actual_sale, 0.0, trade["terminal_mark"] - trade["spent"])
    identities = (*(old[idx] & engine.T[t] != 0 for t in ("T1", "T2", "T5", "T6")),
                  *(new[idx] & b != 0 for b in TACTICS.values()))
    names = ("T1", "T2", "T5", "T6", *TACTICS)
    counts = np.sum(identities, axis=0)
    if np.any(counts < 1):
        raise RuntimeError("B144_ORPHAN_TACTIC_FILL")
    rows = []
    for label, member in zip(names, identities, strict=True):
        rows.append({"tactic": label, "buy_fill_memberships": int(member.sum()),
                     "closed_fill_memberships": int((member & actual_sale).sum()),
                     "additive_fill_equivalents": float(np.sum(1 / counts[member])),
                     "realized_net_pnl_rmb": float(np.sum(realized[member] / counts[member])),
                     "open_mark_pnl_rmb": float(np.sum(open_mtm[member] / counts[member]))})
    for field, total in (("realized_net_pnl_rmb", realized.sum()), ("open_mark_pnl_rmb", open_mtm.sum()),
                         ("additive_fill_equivalents", len(trade))):
        if not math.isclose(sum(r[field] for r in rows), total, rel_tol=1e-10, abs_tol=1e-7):
            raise RuntimeError("B144_TACTIC_ATTRIBUTION_NOT_ADDITIVE")
    return rows


def _replay_one(job):
    code, fee = job
    world, old_world, stage, books, masks, features, mods, barrier, contexts = REPLAY_CONTEXT
    replay39, replay40, replay42 = mods
    start, cpu = time.monotonic(), time.process_time()
    barrier.wait(timeout=120)
    if code == "LEGACY_S5":
        arm, pairs, raw_hits = replay40._dynamic(old_world, stage, replay40.S5, books[C0], fee, features)
        pairs = [(t.reason, fill, signal, pnl, diff) for t, fill, signal, pnl, diff in pairs]
        hits = Counter()
        for t, n in raw_hits.items():
            hits[t.reason] += n
    else:
        world, features = contexts["strict_c0" if code == C0 else "new_research_strict"]
        if code == C1:
            detector, replay42._detect = replay42._detect, _static_detector
        try:
            arm, pairs, hits, *_ = replay42._dynamic(world, stage.labels, replay42.B0, books[code], fee, features)
        finally:
            if code == C1:
                replay42._detect = detector
    metrics = replay39._metrics(arm, world.calendar, replay40.WINDOWS)
    execution = replay39._execution(arm, world, pairs, hits)
    execution.update({name: int(np.sum(arm[name])) for name in (
        "locked_limit_down_count", "unknown_limit_proxy_blocks", "scheduled_limit_open_sells", "buy_blocked")
                      if name in arm})
    if code == C1 and execution["dynamic_trigger_lots"] != 0:
        raise RuntimeError("B144_FIXED_T30_ACCOUNT_EARLY_EXIT")
    oos = metrics[replay39.OOS]
    if ((oos["first_session"], oos["last_session"], oos["sessions"]) != (20230103, 20261201, 947)
            or execution["actual_buy_amount20_n"] != oos["buys"]
            or execution["actual_buy_amount20_median_rmb"] != oos["amount20_median_rmb"]):
        raise RuntimeError(f"B144_REPLAY_WINDOW_OR_FILLED_LIQUIDITY:{code}:{fee}")
    first = int(np.searchsorted(world.calendar, 20230101))
    result = {"metrics": metrics, "execution": execution,
              "returns": arm["returns"][first:], "nav": arm["nav"][first:],
              "attribution": attribution(arm, *masks[code], replay39.engine) if code in (C2, C3, C4) else []}
    result["worker"] = {"account": code, "fee_bp": fee, "pid": os.getpid(),
                        "cpu_seconds": time.process_time() - cpu, "wall_seconds": time.monotonic() - start,
                        "peak_rss_bytes_macos": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    return job, result


def replay_all(world, old_world, stage, books, masks, features, replay39, replay40, replay42, workers, *, contexts):
    global REPLAY_CONTEXT
    jobs = [(arm, fee) for arm in (*ACCOUNTS, "LEGACY_S5") for fee in FEES]
    if workers != 18 or os.cpu_count() != 18 or len(jobs) != 18:
        raise RuntimeError("B144_EXPECTED_18_PARALLEL_ANCHOR_AND_PORTFOLIO_JOBS")
    context = mp.get_context("fork")
    REPLAY_CONTEXT = (world, old_world, stage, books, masks, features,
                      (replay39, replay40, replay42), context.Barrier(workers), contexts)
    start, cpu = time.monotonic(), time.process_time()
    values = {}
    try:
        with ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
            for key, result in pool.map(_replay_one, jobs, chunksize=1):
                values[key] = result
                print(json.dumps({"phase": "ACCOUNT_REPLAY_COMPLETE", "account": key[0],
                                  "fee_bp": key[1], "worker": result["worker"]["pid"]}), flush=True)
    finally:
        REPLAY_CONTEXT = None
    receipts = [values[j]["worker"] for j in jobs]
    pids = sorted({r["pid"] for r in receipts})
    if len(pids) != workers:
        raise RuntimeError("B144_REPLAY_ACTUAL_WORKER_COUNT_MISMATCH")
    return values, {"workers_requested": workers, "actual_worker_pids": pids, "accounts_fee_jobs": 15,
                    "additional_legacy_parity_jobs": 3, "workers": receipts,
                    "wall_seconds": time.monotonic() - start, "parent_cpu_seconds": time.process_time() - cpu,
                    "child_job_cpu_seconds": sum(r["cpu_seconds"] for r in receipts)}


def verify_c0(values, ref40, ref42, replay40):
    contracts = {C0: ref42["replay"]["accounts"]["B0_S5_CHAMPION_ANCHOR"],
                 "LEGACY_S5": ref40["replay"]["accounts"][replay40.S5]}
    proof = {}
    for arm, contract in contracts.items():
        proof[arm] = {}
        for fee in FEES:
            actual = values[arm, fee]
            old_fees, old_exec = contract["fees"][str(fee)], contract["execution"][str(fee)]
            keys = ["trade_trace_sha256", "actual_buy_amount20_n", "actual_buy_amount20_median_rmb"]
            if arm == C0:
                keys += ["locked_limit_down_count", "unknown_limit_proxy_blocks"]
            bad = [win for win in old_fees if old_fees[win] != actual["metrics"].get(win)]
            bad += [key for key in keys if old_exec[key] != actual["execution"].get(key)]
            if bad:
                raise RuntimeError(f"B144_C0_SIGNED_PORTFOLIO_PARITY_FAIL:{arm}:{fee}:{','.join(bad)}")
            proof[arm][str(fee)] = {"status": "MATCH", "metric_windows": list(old_fees),
                                    **{k: actual["execution"][k] for k in keys}}
    return proof


def selection(values, examples):
    decisions = {}
    for name in ACCOUNTS[1:]:
        m40 = values[name, 40]["metrics"]["OOS_2023_2026"]
        m60 = values[name, 60]["metrics"]["OOS_2023_2026"]
        yr = {str(y): values[name, 40]["metrics"][str(y)]["return"] for y in YEARS}
        cal40, cal60 = m40["calmar"], m60["calmar"]
        path_a = m40["calendar_cagr"] > .2779 and abs(m40["maxdd"]) <= .2115
        path_b = abs(m40["maxdd"]) < .18 and m40["calendar_cagr"] >= .22
        amount = m40["amount20_median_rmb"]
        gates = {"realized_liquidity": amount is not None and amount >= 80_000_000,
                 "calmar40": cal40 is not None and cal40 > 1.314,
                 "cagr_dd_branch": path_a or path_b,
                 "calmar60": cal60 is not None and cal60 > 1.334,
                 "positive_years": sum(v > 0 for v in yr.values()) >= 3,
                 "positive_2025_2026": yr["2025"] > 0 and yr["2026"] > 0}
        decisions[name] = {"passed": all(gates.values()), "gates": gates,
                           "branch_a": path_a, "branch_b": path_b, "yearly_net_returns": yr,
                           "admission_identity_to_c0": name in (C3, C4) and examples[name] == 0}
    def quality(name):
        m = values[name, 40]["metrics"]["OOS_2023_2026"]
        calmar = m["calmar"] if m["calmar"] is not None else -math.inf
        return (-calmar, -m["calendar_cagr"], ACCOUNTS.index(name))

    ranked = sorted(ACCOUNTS, key=quality)
    eligible = [n for n in ranked if name_passes(n, decisions)]
    return {"leader_by_40bp_calmar": ranked[0], "ranked_by_40bp_calmar": ranked, "gates": decisions,
            "promotion_gate": NUMERIC_GATE, "eligible_challengers": eligible,
            "research_pk_winner": eligible[0] if eligible else C0,
            "challenger_cleared": bool(eligible)}


def name_passes(name, decisions):
    return name in decisions and decisions[name]["passed"]


def account_stat(values):
    returns = np.column_stack([values[account, 40]["returns"] for account in ACCOUNTS])
    nav = np.column_stack([values[account, 40]["nav"] for account in ACCOUNTS])
    lag = np.concatenate((np.full((1, len(ACCOUNTS)), 1_000_000.0), nav[:-1]), axis=0)
    if (returns.shape != (947, len(ACCOUNTS)) or not np.isfinite(returns).all()
            or not np.all(np.isfinite(nav) & (nav > 0))
            or not np.allclose(returns, nav / lag - 1.0, atol=2e-12, rtol=0)):
        raise RuntimeError("B144_DAILY_PORTFOLIO_NAV_RETURN_MISMATCH")
    return moving_block_test(returns[:, 1:] - returns[:, [0]], ACCOUNTS[1:]) | {
        "contrast": "40bp paired same-session mean net return difference versus C0", "anchor": C0}
