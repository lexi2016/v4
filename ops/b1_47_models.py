"""B1-47 fixed 48-head walk-forward HGB, receipts, and no-fit month inference."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from hashlib import file_digest, sha256
import json
import multiprocessing as mp
from multiprocessing import shared_memory
import os
from pathlib import Path
import pickle
import time

import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from b1_47_source import FEATURES, HORIZONS, WORKERS, rank_block


YEARS = (2023, 2024, 2025, 2026)
REGIMES = ("BEAR", "NON_BEAR")
HEADS = ("REG_RANK", "CLF_WIN")
FIT_TOTAL = 48
PARAMS = {
    "max_depth": 3, "max_leaf_nodes": 7, "min_samples_leaf": 200,
    "learning_rate": .05, "max_iter": 150, "l2_regularization": 10.,
    "random_state": 20261204, "early_stopping": False,
}
B60_COLUMN = 2
BEAR_THRESHOLD = .35
_OUTPUT = ("reg", "p_win", "reg_rank", "win_rank", "hybrid", "stress_probability_cut")
_MODEL_X = None


def embargo_cutoff(calendar, year):
    """First test index t. Exit t−11 leaves ten strictly intervening sessions."""
    first = int(np.searchsorted(calendar, year * 10000 + 101))
    if first < 11 or first >= len(calendar) or calendar[first] // 10000 != year:
        raise RuntimeError(f"B147_INVALID_FOLD_BOUNDARY:{year}")
    return first, first - 11


def _sha_array(buf):
    return sha256(np.ascontiguousarray(buf).view(np.uint8)).hexdigest()


def _fit_matrix(data, h, year, regime):
    sig = data["signal"]
    cal = data["calendar"]
    first, cutoff = embargo_cutoff(cal, year)
    b = data["market"][:, B60_COLUMN]
    target = data["returns"][h]
    event_exit = data["exit"][h]
    benchmark = data["benchmark"][h][sig]
    b_exit = data["benchmark_exit"][h][sig]
    regime_days = np.isfinite(b) & ((b < BEAR_THRESHOLD) if regime == "BEAR" else (b >= BEAR_THRESHOLD))
    train = ((sig < first) & (event_exit >= 0) & (event_exit <= cutoff) & (b_exit >= 0) & (b_exit <= cutoff)
             & np.isfinite(target) & np.isfinite(benchmark) & regime_days[sig])
    fit_rows = np.flatnonzero(train).astype(np.int32)
    test_rows = np.flatnonzero((cal[sig] // 10000 == year) & regime_days[sig]).astype(np.int32)
    if len(fit_rows) < 400 or len(test_rows) == 0:
        raise RuntimeError(f"B147_UNDERPOPULATED_FOLD:{h}:{year}:{regime}:{len(fit_rows)}:{len(test_rows)}")
    values = target[fit_rows]
    train_days = sig[fit_rows]
    target_ranks = np.empty(len(fit_rows), dtype=np.float64)
    cuts = np.searchsorted(train_days, np.arange(first + 1))
    for day in np.flatnonzero(np.diff(cuts)):
        tail = slice(cuts[day], cuts[day + 1])
        target_ranks[tail] = rank_block(values[tail])
    clf = ((values > 0) & (values > benchmark[fit_rows])).astype(np.int8)
    if len(np.unique(clf)) != 2:
        raise RuntimeError(f"B147_FOLD_TARGET_ONE_CLASS:{h}:{year}:{regime}")
    audit = {
        "test_first": int(cal[first]), "test_first_idx": first, "latest_allowed_exit": int(cal[cutoff]),
        "latest_allowed_exit_idx": cutoff, "actual_latest_passed_candidate_exit": int(cal[event_exit[fit_rows].max()]),
        "actual_latest_passed_benchmark_exit": int(cal[b_exit[fit_rows].max()]),
        "candidate_actual_latest_exit_idx": int(event_exit[fit_rows].max()),
        "benchmark_actual_latest_exit_idx": int(b_exit[fit_rows].max()),
        "strict_intervening_sessions": 10, "training_rows": len(fit_rows), "test_rows": len(test_rows),
        "training_days": int(len(np.unique(train_days))), "positive_truth": int(clf.sum()),
        "target_rank_reference": "complete eligible training rows on same signal date after both exit embargoes",
    }
    return fit_rows, test_rows, target_ranks, clf, audit


def _worker_init(name, shape):
    global _MODEL_X
    block = shared_memory.SharedMemory(name=name, track=False)
    array = np.ndarray(shape, dtype=np.float32, buffer=block.buf)
    array.flags.writeable = False
    _MODEL_X = block, array


def _keys(directory, h, y, regime, head):
    base = directory / f"T{h}-{y}-{regime}-{head}"
    return base.with_suffix(".pkl"), base.with_suffix(".intent.json"), base.with_suffix(".receipt.json")


def _file_sha(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def _write(path, obj):
    with path.open("x", encoding="utf-8") as f:
        json.dump(obj, f, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def _actual_predictions(model, frame, *, head):
    if len(frame) == 0:
        return np.empty(0, dtype=float)
    with threadpool_limits(limits=1):
        if head == "CLF_WIN":
            if not np.array_equal(model.classes_, [0, 1]):
                raise RuntimeError("B147_UNEXPECTED_CLASSIFIER_CLASS_ORDER")
            result = model.predict_proba(frame)[:, 1]
        else:
            result = model.predict(frame)
    if not np.isfinite(result).all():
        raise RuntimeError("B147_NONFINITE_MODEL_PREDICTION")
    return result


def _gains(model):
    accum = np.zeros(len(FEATURES))
    for predictors in model._predictors:
        for tree in predictors:
            nodes = tree.nodes
            splits = nodes[nodes["is_leaf"] == 0]
            np.add.at(accum, splits["feature_idx"], np.maximum(splits["gain"], 0))
    return dict(zip(FEATURES, accum.tolist(), strict=True))


def _verified_model(path, intent_path, receipt_path, *, identity=None):
    if not all(p.is_file() and not p.is_symlink() for p in (path, intent_path, receipt_path)):
        raise RuntimeError(f"B147_FIT_JOURNAL_INCOMPLETE_DO_NOT_REFIT:{path.name}")
    identity_on_disk = json.loads(intent_path.read_text())
    receipt = json.loads(receipt_path.read_text())
    if identity is not None and identity_on_disk != identity:
        raise RuntimeError(f"B147_FIT_INTENT_CHANGED_DO_NOT_REFIT:{path.name}")
    if (receipt["intent"] != identity_on_disk or receipt["weights_bytes"] != path.stat().st_size
            or receipt["weights_sha256"] != _file_sha(path) or identity_on_disk["sklearn"] != sklearn.__version__):
        raise RuntimeError(f"B147_FIT_WEIGHT_SIGNATURE_CHANGED:{path.name}")
    with path.open("rb") as stream:
        model = pickle.load(stream)
    settings = model.get_params()
    if model.n_iter_ != 150 or any(settings[name] != value for name, value in PARAMS.items()):
        raise RuntimeError(f"B147_FIT_WEIGHT_ABI_CHANGED:{path.name}")
    return model, receipt


def _fit_job(job):
    path, intent_path, receipt_path, spec, fit_rows, test_rows, y, recover = job
    key = spec["head"]
    frame = _MODEL_X[1]
    started = time.monotonic()
    process = time.process_time()
    if any(p.exists() for p in (path, intent_path, receipt_path)):
        if not recover:
            raise RuntimeError(f"B147_FIT_ALREADY_DISPATCHED:{path.name}")
        model, receipt = _verified_model(path, intent_path, receipt_path, identity=spec)
        scores = _actual_predictions(model, frame[test_rows], head=key)
        if _sha_array(scores) != receipt["test_prediction_sha256"]:
            raise RuntimeError(f"B147_RECOVERED_PREDICTION_MISMATCH:{path.name}")
        return spec["horizon"], spec["year"], spec["regime"], key, test_rows, scores, {
            **receipt, "fit_in_current_invocation": False, "recovery_pid": os.getpid(),
        }

    if recover:
        raise RuntimeError(f"B147_RECOVERY_WEIGHT_ABSENT_DO_NOT_REFIT:{path.name}")
    # The exclusive, durable intent precedes the one sanctioned .fit.
    # A missing completion after intent is ambiguous and fails closed.
    _write(intent_path, spec)
    cls = HistGradientBoostingClassifier if key == "CLF_WIN" else HistGradientBoostingRegressor
    model = cls(**PARAMS)
    with threadpool_limits(limits=1):
        model.fit(frame[fit_rows], y)
    if model.n_iter_ != PARAMS["max_iter"]:
        raise RuntimeError(f"B147_ITERATION_COUNT_MISMATCH:{path.name}")
    scores = _actual_predictions(model, frame[test_rows], head=key)
    threshold = (float(np.median(_actual_predictions(model, frame[fit_rows], head=key)))
                 if key == "CLF_WIN" and spec["regime"] == "BEAR" else None)
    with path.open("xb") as stream:
        pickle.dump(model, stream, protocol=pickle.HIGHEST_PROTOCOL)
        stream.flush()
        os.fsync(stream.fileno())
    receipt = {
        "intent": spec, "fit_calls": 1, "fit_pid": os.getpid(), "fit_in_current_invocation": True,
        "n_iter": model.n_iter_, "weights_file": path.name, "weights_bytes": path.stat().st_size,
        "weights_sha256": _file_sha(path), "test_prediction_sha256": _sha_array(scores),
        "bear_training_probability_median": threshold, "gain_by_feature": _gains(model),
        "wall_seconds": time.monotonic() - started, "cpu_seconds": time.process_time() - process,
    }
    _write(receipt_path, receipt)
    return spec["horizon"], spec["year"], spec["regime"], key, test_rows, scores, receipt


def _designs(data, directory, recover):
    for h in HORIZONS:
        for y in YEARS:
            for regime in REGIMES:
                train_rows, test_rows, yt, yc, audit = _fit_matrix(data, h, y, regime)
                for head, target in zip(HEADS, (yt, yc), strict=True):
                    spec = {
                        "horizon": h, "year": y, "regime": regime, "head": head,
                        "params": PARAMS, "sklearn": sklearn.__version__, "features": list(FEATURES),
                        "X_sha256": data["fit_design_sha256"], "fit_rows_sha256": _sha_array(train_rows),
                        "target_sha256": _sha_array(target), "test_rows_sha256": _sha_array(test_rows), **audit,
                    }
                    yield (*_keys(directory, h, y, regime, head),
                           spec, train_rows, test_rows, target, recover)


def _daily_predictions(signal, result):
    if len(signal):
        bounds = np.searchsorted(signal, np.arange(int(signal[-1]) + 2))
        for day in np.flatnonzero(np.diff(bounds)):
            sec = slice(bounds[day], bounds[day + 1])
            result["reg_rank"][sec] = rank_block(result["reg"][sec])
            result["win_rank"][sec] = rank_block(result["p_win"][sec])
        result["hybrid"][:] = .5 * (result["reg_rank"] + result["win_rank"])


def train(data, weights_dir, recover=False, *, workers=WORKERS):
    """Run the sealed design with 18 bounded, single-threaded fit workers."""
    x = data["x"]
    if (x.dtype != np.float32 or tuple(data["feature_names"]) != FEATURES or x.shape[1] != len(FEATURES)
            or int(data["calendar"][-1]) != 20261201 or os.cpu_count() != WORKERS):
        raise RuntimeError("B147_FIT_DESIGN_ABI_MISMATCH")
    directory = Path(weights_dir)
    if recover:
        missing = [path.name for h in HORIZONS for y in YEARS for regime in REGIMES for head in HEADS
                   for path in _keys(directory, h, y, regime, head) if not path.is_file() or path.is_symlink()]
        if missing:
            raise RuntimeError(f"B147_RECOVERY_INVENTORY_INCOMPLETE_DO_NOT_REFIT:{missing}")
    else:
        directory.mkdir(parents=False, exist_ok=True)
    if not recover and any(directory.iterdir()):
        raise RuntimeError("B147_WEIGHTS_DIRECTORY_NONEMPTY_DO_NOT_REFIT")
    data["fit_design_sha256"] = _sha_array(x)
    shared = shared_memory.SharedMemory(create=True, size=x.nbytes)
    view = np.ndarray(x.shape, dtype=x.dtype, buffer=shared.buf)
    view[:] = x
    results = {h: {field: np.full(len(x), np.nan) for field in _OUTPUT} for h in HORIZONS}
    fit_receipts, threshold = [], {}
    tasks = _designs(data, directory, recover)
    try:
        with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_worker_init,
                                 initargs=(shared.name, x.shape)) as pool:
            pending = {pool.submit(_fit_job, job) for _, job in zip(range(workers), tasks)}
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    h, y, regime, head, rows, score, receipt = future.result()
                    field = "reg" if head == "REG_RANK" else "p_win"
                    if np.isfinite(results[h][field][rows]).any():
                        raise RuntimeError("B147_DUPLICATE_OOS_SCORE")
                    results[h][field][rows] = score
                    if head == "CLF_WIN" and regime == "BEAR":
                        threshold[h, y] = receipt["bear_training_probability_median"]
                    fit_receipts.append(receipt)
                    print(json.dumps({"phase": "B147_FIT_VERIFIED", "h": h, "year": y, "regime": regime,
                                      "head": head, "done": len(fit_receipts),
                                      "current_fits": sum(r["fit_in_current_invocation"] for r in fit_receipts),
                                      "pid": receipt["fit_pid"]}), flush=True)
                    next_job = next(tasks, None)
                    if next_job is not None:
                        pending.add(pool.submit(_fit_job, next_job))
    finally:
        del view
        shared.close()
        shared.unlink()
    if len(fit_receipts) != FIT_TOTAL:
        raise RuntimeError("B147_EXACT_48_FITS_MISMATCH")
    dated_year = data["calendar"][data["signal"]] // 10000
    finite_regime = np.isfinite(data["market"][data["signal"], B60_COLUMN])
    must = np.isin(dated_year, YEARS) & finite_regime
    for h in HORIZONS:
        p = results[h]
        if not np.array_equal(np.isfinite(p["reg"]) & np.isfinite(p["p_win"]), must):
            raise RuntimeError("B147_OOS_SCORE_COVERAGE_MISMATCH")
        for year in YEARS:
            p["stress_probability_cut"][dated_year == year] = threshold[h, year]
        _daily_predictions(data["signal"], p)
    fit_receipts.sort(key=lambda r: (r["intent"]["horizon"], r["intent"]["year"],
                                     r["intent"]["regime"], r["intent"]["head"]))
    data["fit_shared_bytes"] = x.nbytes
    return results, fit_receipts


def score_live(live, horizon, weights_dir, *, expected_receipts=None, min_signal_date=20200102):
    """Pure inference with the two 2026 regime heads of the locked horizon."""
    x = live["x"]
    days = live["calendar"][live["signal"]]
    year = days // 10000
    breadth = live["market"][live["signal"], B60_COLUMN]
    result = {field: np.full(len(x), np.nan) for field in _OUTPUT}
    result["models"] = {}
    expected = {}
    if expected_receipts is not None:
        expected = {(r["intent"]["regime"], r["intent"]["head"]): r for r in expected_receipts
                    if r["intent"]["horizon"] == horizon and r["intent"]["year"] == 2026}
        if len(expected) != 4:
            raise RuntimeError("B147_LIVE_HISTORICAL_CHECKPOINT_RECEIPTS_INCOMPLETE")
    for regime in REGIMES:
        route = breadth < BEAR_THRESHOLD if regime == "BEAR" else breadth >= BEAR_THRESHOLD
        rows = np.flatnonzero((year == 2026) & (days >= min_signal_date) & np.isfinite(breadth) & route)
        for head in HEADS:
            paths = _keys(Path(weights_dir), horizon, 2026, regime, head)
            model, receipt = _verified_model(*paths)
            intent = receipt["intent"]
            if expected:
                sealed = expected[regime, head]
                protected = ("intent", "weights_file", "weights_bytes", "weights_sha256", "test_prediction_sha256")
                if any(sealed[key] != receipt[key] for key in protected):
                    raise RuntimeError("B147_LIVE_SIGNATURE_DIFFERS_FROM_HISTORY_CHECKPOINT")
            if (intent["horizon"], intent["year"], intent["regime"], intent["head"]) != (horizon, 2026, regime, head):
                raise RuntimeError("B147_LIVE_WEIGHT_IDENTITY_MISMATCH")
            key = "reg" if head == "REG_RANK" else "p_win"
            result[key][rows] = _actual_predictions(model, x[rows], head=head)
            result["models"][regime, head] = model
            if regime == "BEAR" and head == "CLF_WIN":
                result["stress_probability_cut"][:] = receipt["bear_training_probability_median"]
    _daily_predictions(live["signal"], result)
    return result


def path_drivers(live, prediction, row, top=4):
    """Split gain from actual traversal of the frozen two heads for one row."""
    signal, x = live["signal"][row], live["x"][row]
    breadth = live["market"][signal, B60_COLUMN]
    if not np.isfinite(breadth):
        return []
    regime = "BEAR" if breadth < BEAR_THRESHOLD else "NON_BEAR"
    gains = np.zeros(len(FEATURES))
    for head in HEADS:
        model = prediction["models"][regime, head]
        root_gains = np.zeros_like(gains)
        for step in model._predictors:
            for tree in step:
                nodes = tree.nodes
                at = 0
                while not nodes[at]["is_leaf"]:
                    node = nodes[at]
                    index = int(node["feature_idx"])
                    root_gains[index] += max(float(node["gain"]), 0.)
                    value = x[index]
                    left = bool(node["missing_go_to_left"]) if np.isnan(value) else value <= node["num_threshold"]
                    at = int(node["left"] if left else node["right"])
        total = root_gains.sum()
        if total > 0:
            gains += .5 * root_gains / total
    order = np.argsort(-gains, kind="stable")[:top]
    return [{"feature": FEATURES[i], "value": float(x[i]) if np.isfinite(x[i]) else None,
             "normalized_path_split_gain": float(gains[i])} for i in order if gains[i] > 0]


def score_static_history(original, corrected, predictions, weights_dir, fits):
    """Copy the exact historic prefix and replay only affected rows with frozen 2026 models."""
    receipt = corrected["provenance"]["static_name_veto"]
    prefix = receipt["exact_unaffected_prefix_rows"]
    if (not np.array_equal(original["calendar"], corrected["calendar"])
            or not np.array_equal(original["market"], corrected["market"], equal_nan=True)
            or original["benchmark"] is not corrected["benchmark"]
            or original["benchmark_exit"] is not corrected["benchmark_exit"]
            or not np.array_equal(original["signal"][:prefix], corrected["signal"][:prefix])
            or not np.array_equal(original["code"][:prefix], corrected["code"][:prefix])
            or not np.array_equal(original["x"][:prefix], corrected["x"][:prefix], equal_nan=True)):
        raise RuntimeError("B147_UNAFFECTED_HISTORY_PREFIX_MISMATCH")
    if (not fits or len(fits) != FIT_TOTAL
            or any(r["fit_in_current_invocation"] for r in fits)):
        raise RuntimeError("B147_STATIC_CORRECTION_REQUIRES_48_VERIFIED_RECOVERIES_AND_ZERO_NEW_FITS")
    result = {}
    for h in HORIZONS:
        aligned = score_live(corrected, h, weights_dir, expected_receipts=fits,
                             min_signal_date=receipt["oldest_affected_signal_date"])
        for key in _OUTPUT:
            aligned[key][:prefix] = predictions[h][key][:prefix]
        result[h] = {key: aligned[key] for key in _OUTPUT}
    return result
