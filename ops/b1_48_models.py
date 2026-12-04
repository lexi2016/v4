"""Fixed H5 individual-only dual regime rank tree, four expanding reference folds."""

from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import pickle
import time

import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from b1_47_models import embargo_cutoff, _file_sha, _write
from b1_47_source import rank_block
from b1_48_source import FEATURES, POOL_NAMES, WORKERS


YEARS = (2023, 2024, 2025, 2026)
REGIMES = ("BEAR", "NON_BEAR")
FIT_COUNT = 16
TARGET_H = 5
BEAR_B60 = .35
PARAMS = {
    "max_depth": 3, "max_leaf_nodes": 7, "min_samples_leaf": 200,
    "learning_rate": .05, "max_iter": 150, "l2_regularization": 10.,
    "random_state": 20261204, "early_stopping": False,
}
_WORK = None


def _region(b60, regime):
    return np.isfinite(b60) & ((b60 < BEAR_B60) if regime == "BEAR" else (b60 >= BEAR_B60))


def _digest(array):
    return sha256(np.ascontiguousarray(array).view(np.uint8)).hexdigest()


def target_design(data, year, regime):
    calendar, signal = data["calendar"], data["signal"]
    first, exit_cutoff = embargo_cutoff(calendar, year)
    region = _region(data["market"][:, 2], regime)
    realized = data["returns"][TARGET_H]
    actual = data["exit"][TARGET_H]
    # A same-D reference median is formed only from labels independently
    # admissible to this fold. All-A benchmark and market data never enter y.
    admissible = (signal < first) & (actual >= 0) & (actual <= exit_cutoff) & np.isfinite(realized)
    fit_rows = np.flatnonzero(admissible & region[signal]).astype(np.int32)
    test_rows = np.flatnonzero(((calendar[signal] // 10000) == year) & region[signal]).astype(np.int32)
    if len(fit_rows) < 400 or not len(test_rows):
        raise RuntimeError(f"B148_UNDERPOPULATED_FOLD:{data['pool']}:{year}:{regime}")
    train_days, train_returns = signal[fit_rows], realized[fit_rows]
    medians = np.full(first, np.nan)
    excess = np.empty(len(fit_rows), dtype=np.float64)
    ranks = np.empty(len(fit_rows), dtype=np.float64)
    starts = np.searchsorted(train_days, np.arange(first + 1))
    for d in np.flatnonzero(np.diff(starts)):
        sl = slice(starts[d], starts[d + 1])
        medians[d] = np.median(train_returns[sl])
        excess[sl] = train_returns[sl] - medians[d]
        ranks[sl] = rank_block(excess[sl])
    max_exit = int(actual[fit_rows].max())
    audit = {
        "fold_first_trade_date": int(calendar[first]), "fold_first_session_idx": first,
        "latest_allowed_train_exit": int(calendar[exit_cutoff]), "latest_allowed_train_exit_idx": exit_cutoff,
        "latest_actual_train_exit": int(calendar[max_exit]), "latest_actual_train_exit_idx": max_exit,
        "strict_intervening_sessions": 10, "embargo_sessions": 10,
        "train_rows": len(fit_rows), "training_rows": len(fit_rows), "test_rows": len(test_rows),
        "training_days": int(np.count_nonzero(np.isfinite(medians))),
        "target_definition": "Within signal day and exact pool, rank of T5 net 40bp return minus "
                             "median of admissible same-day pool outcomes; embargo before reference.",
        "target_median_sha256": _digest(medians), "target_excess_sha256": _digest(excess),
    }
    return fit_rows, test_rows, ranks, audit


def _keys(folder, pool, year, regime):
    base = Path(folder) / f"B148-H5-{pool}-{year}-{regime}"
    return base.with_suffix(".pkl"), base.with_suffix(".intent.json"), base.with_suffix(".receipt.json")


def _gains(model):
    out = np.zeros(len(FEATURES))
    for iteration in model._predictors:
        for tree in iteration:
            nodes = tree.nodes
            split = nodes[nodes["is_leaf"] == 0]
            np.add.at(out, split["feature_idx"], np.maximum(split["gain"], 0.))
    return dict(zip(FEATURES, out.tolist(), strict=True))


def _read_verified(paths, expected=None, expected_intent=None):
    path, intent_path, receipt_path = paths
    if not all(p.is_file() and not p.is_symlink() for p in paths):
        raise RuntimeError(f"B148_FIT_JOURNAL_INCOMPLETE_DO_NOT_REFIT:{path.name}")
    intent = json.loads(intent_path.read_text())
    receipt = json.loads(receipt_path.read_text())
    if receipt["intent"] != intent or intent["sklearn"] != sklearn.__version__:
        raise RuntimeError(f"B148_RECEIPT_INTENT_ABI_MISMATCH:{path.name}")
    if expected_intent is not None and intent != expected_intent:
        raise RuntimeError(f"B148_RECOVERY_INTENT_CHANGED:{path.name}")
    agreement = ("intent", "weights_bytes", "weights_sha256", "test_prediction_sha256")
    if expected is not None and any(receipt[k] != expected[k] for k in agreement):
        raise RuntimeError(f"B148_LIVE_WEIGHT_NOT_IDENTICAL_TO_LOCKED_HISTORY:{path.name}")
    if (receipt["fit_calls"] != 1 or receipt["weights_bytes"] != path.stat().st_size
            or receipt["weights_sha256"] != _file_sha(path)):
        raise RuntimeError(f"B148_WEIGHT_SIGNATURE_CHANGED:{path.name}")
    with path.open("rb") as stream:
        model = pickle.load(stream)
    settings = model.get_params()
    if (model.n_iter_ != PARAMS["max_iter"] or model.n_features_in_ != len(FEATURES)
            or any(settings[k] != v for k, v in PARAMS.items())
            or tuple(receipt["gain_by_feature"]) != tuple(sorted(FEATURES))
            or set(intent["features"]) != set(FEATURES)):
        raise RuntimeError(f"B148_FITTED_ESTIMATOR_ABI_MISMATCH:{path.name}")
    return model, receipt


def _predict(model, x):
    with threadpool_limits(limits=1):
        scores = model.predict(x) if len(x) else np.empty(0, dtype=np.float64)
    if not np.isfinite(scores).all():
        raise RuntimeError("B148_NONFINITE_PREDICTION")
    return scores


def _init_model_worker(specs):
    global _WORK
    _WORK = {}
    for pool, name, shape in specs:
        memory = shared_memory.SharedMemory(name=name, track=False)
        x = np.ndarray(shape, dtype=np.float32, buffer=memory.buf)
        x.flags.writeable = False
        _WORK[pool] = memory, x


def _fit_worker(job):
    paths, intent, fit_rows, test_rows, target, recover = job
    pool, year, regime = (intent[k] for k in ("pool", "year", "regime"))
    x = _WORK[pool][1]
    start, cpu = time.monotonic(), time.process_time()
    path, intent_path, receipt_path = paths
    if recover:
        model, receipt = _read_verified(paths, expected_intent=intent)
        scores = _predict(model, x[test_rows])
        if receipt["test_prediction_sha256"] != _digest(scores):
            raise RuntimeError(f"B148_RECOVERY_SCORE_CHANGED:{path.name}")
        return pool, test_rows, scores, {**receipt, "fit_in_current_invocation": False}
    if any(p.exists() for p in paths):
        raise RuntimeError(f"B148_DUPLICATE_FIT_FORBIDDEN:{path.name}")
    _write(intent_path, intent)
    model = HistGradientBoostingRegressor(**PARAMS)
    with threadpool_limits(limits=1):
        model.fit(x[fit_rows], target)
    if model.n_iter_ != PARAMS["max_iter"] or model.n_features_in_ != len(FEATURES):
        raise RuntimeError(f"B148_FIXED_ITER_OR_X_CHANGED:{path.name}")
    scores = _predict(model, x[test_rows])
    with path.open("xb") as stream:
        pickle.dump(model, stream, protocol=pickle.HIGHEST_PROTOCOL)
        stream.flush()
        os.fsync(stream.fileno())
    receipt = {"pool": pool, "year": year, "regime": regime, "intent": intent, "fit_calls": 1,
        "fit_in_current_invocation": True, "n_iter": model.n_iter_, "pid": os.getpid(), "fit_pid": os.getpid(),
        "weights_file": path.name, "weights_bytes": path.stat().st_size, "weights_sha256": _file_sha(path),
        "test_prediction_sha256": _digest(scores), "gain_by_feature": _gains(model),
        "wall_seconds": time.monotonic() - start, "cpu_seconds": time.process_time() - cpu}
    _write(receipt_path, receipt)
    return pool, test_rows, scores, receipt


def _validate_matrix(data, pool):
    x = data["x"]
    if (data["pool"] != pool or x.dtype != np.float32 or x.ndim != 2 or x.shape[1] != len(FEATURES)
            or tuple(data["feature_names"]) != FEATURES or len(data["signal"]) != len(x)):
        raise RuntimeError(f"B148_INDIVIDUAL_FEATURE_CONTRACT_MISMATCH:{pool}")


def _rank_scores(signal, raw):
    rank = np.full(len(raw), np.nan)
    positions = np.searchsorted(signal, np.arange(int(signal[-1]) + 2))
    for day in np.flatnonzero(np.diff(positions)):
        sl = slice(positions[day], positions[day + 1])
        rank[sl] = rank_block(raw[sl])
    return {"raw": raw, "rank": rank}


def train(data_by_pool, weights_dir, recover=False, *, workers=WORKERS):
    """Four folds per regime and pool, exactly 16 training calls across both pools."""
    folder = Path(weights_dir)
    paths_required = {p for pool in POOL_NAMES for year in YEARS for regime in REGIMES
                      for p in _keys(folder, pool, year, regime)}
    if recover:
        if not all(p.is_file() and not p.is_symlink() for p in paths_required):
            raise RuntimeError("B148_RECOVERY_INVENTORY_INCOMPLETE_DO_NOT_REFIT")
    else:
        folder.mkdir(exist_ok=True)
        if any(folder.iterdir()):
            raise RuntimeError("B148_INITIAL_WEIGHTS_DIRECTORY_NOT_EMPTY")
    if set(data_by_pool) != set(POOL_NAMES):
        raise RuntimeError("B148_WRONG_POOL_SET")
    pending, arrays, names, raw, receipts = [], [], [], {}, []
    try:
        for pool in POOL_NAMES:
            data = data_by_pool[pool]
            _validate_matrix(data, pool)
            if int(data["calendar"][-1]) != 20261201:
                raise RuntimeError("B148_POST_CUTOFF_TRAINING_INPUT")
            x = data["x"]
            raw[pool] = np.full(len(x), np.nan)
            memory = shared_memory.SharedMemory(create=True, size=x.nbytes)
            arrays.append(memory)
            view = np.ndarray(x.shape, dtype=x.dtype, buffer=memory.buf)
            view[:] = x
            del view
            names.append((pool, memory.name, x.shape))
            x_sha = _digest(x)
            for year in YEARS:
                for regime in REGIMES:
                    fit_rows, test_rows, target, audit = target_design(data, year, regime)
                    intent = {**audit, "pool": pool, "year": year, "regime": regime, "horizon": TARGET_H,
                              "features": list(FEATURES), "macro_columns": 0, "params": PARAMS,
                              "sklearn": sklearn.__version__, "X_sha256": x_sha,
                              "fit_rows_sha256": _digest(fit_rows), "test_rows_sha256": _digest(test_rows),
                              "rank_target_sha256": _digest(target)}
                    pending.append((_keys(folder, pool, year, regime), intent, fit_rows, test_rows, target, recover))
        if len(pending) != FIT_COUNT:
            raise RuntimeError("B148_WRONG_DECLARED_FIT_COUNT")
        with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_init_model_worker,
                                 initargs=(names,)) as executor:
            for task in as_completed(executor.submit(_fit_worker, job) for job in pending):
                pool, rows, scores, receipt = task.result()
                if np.any(np.isfinite(raw[pool][rows])):
                    raise RuntimeError("B148_DUPLICATE_OOS_PREDICTION")
                raw[pool][rows] = scores
                receipts.append(receipt)
                print(json.dumps({"phase": "B148_FIT_VERIFIED", "pool": pool, "year": receipt["year"],
                                  "regime": receipt["regime"], "done": len(receipts),
                                  "actual_current_fits": sum(r["fit_in_current_invocation"] for r in receipts),
                                  "pid": receipt["pid"]}), flush=True)
    finally:
        for memory in arrays:
            memory.close()
            memory.unlink()
    if len(receipts) != FIT_COUNT or sum(a["fit_in_current_invocation"] for a in receipts) != (0 if recover else FIT_COUNT):
        raise RuntimeError("B148_WRONG_ACTUAL_FIT_COUNT")
    predictions = {}
    for pool in POOL_NAMES:
        data = data_by_pool[pool]
        years = data["calendar"][data["signal"]] // 10000
        expected = np.isin(years, YEARS) & np.isfinite(data["market"][data["signal"], 2])
        if not np.array_equal(expected, np.isfinite(raw[pool])):
            raise RuntimeError(f"B148_OOS_SCORE_COVERAGE_MISMATCH:{pool}")
        predictions[pool] = _rank_scores(data["signal"], raw[pool])
    receipts.sort(key=lambda r: (r["pool"], r["year"], r["regime"]))
    return predictions, receipts


def score_live(data_by_pool, weights_dir, fits):
    """Reuse only 2026 frozen H5 estimators. The H3/H10 replay never fits either."""
    preds = {}
    refs = {(r["intent"]["pool"], r["intent"]["regime"]): r for r in fits if r["intent"]["year"] == 2026}
    if set(refs) != {(p, g) for p in POOL_NAMES for g in REGIMES}:
        raise RuntimeError("B148_LIVE_FROZEN_2026_RECEIPTS_INCOMPLETE")
    for pool in POOL_NAMES:
        data = data_by_pool[pool]
        _validate_matrix(data, pool)
        raw = np.full(len(data["signal"]), np.nan)
        dates = data["calendar"][data["signal"]]
        if np.any((dates < 20261104) | (dates > 20261203)):
            raise RuntimeError("B148_LIVE_SIGNAL_AXIS_OUTSIDE_DISPATCH")
        for regime in REGIMES:
            expected = refs[pool, regime]
            model, _ = _read_verified(_keys(weights_dir, pool, 2026, regime), expected=expected)
            indices = np.flatnonzero(_region(data["market"][data["signal"], 2], regime))
            raw[indices] = _predict(model, data["x"][indices])
        preds[pool] = _rank_scores(data["signal"], raw)
    return preds
