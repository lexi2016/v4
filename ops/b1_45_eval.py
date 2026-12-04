"""Fixed B1-45 rank ablation, exact signed-anchor replay, and OOS audits."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import pickle
import resource
import time

import numpy as np
from scipy.special import ndtr, ndtri
from scipy.stats import kurtosis, rankdata, skew
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

import b1_44_eval as prior

D0, D1, D2, D3, D4 = ACCOUNTS = (
    "D0_S5_CHAMPION_ANCHOR", "D1_S5_CS_RANK_SINGLE", "D2_S5_DUAL_REGIME_15F",
    "D3_S5_DUAL_PLUS_PEER_PATH", "D4_BLEND_50_50_D0_D3",
)
OOS = "OOS_2023_2026"
YEARS = (2023, 2024, 2025, 2026)
FEES = (20, 40, 60)
EXTRAS = ("peer_ret5_spread", "ret_60d", "ret_252d", "dist_low_20d", "overnight_5d", "intraday_5d")
UNCHANGED = {"breadth_ma60", "breadth_ma60_chg5"}
B60 = .35
WORKERS = 18
LEGACY = "LEGACY_S5"
REGIMES = ("BEAR", "NON_BEAR")
FIT_COUNTS = dict(zip(ACCOUNTS, (0, 4, 8, 8, 0), strict=True))
VERDICT = "B1_45_RESEARCH_ACCEPTED"
_FIT_CONTEXT = None
_REPLAY_CONTEXT = None


def _groups(days):
    order = np.argsort(days, kind="stable")
    return np.split(order, np.flatnonzero(np.diff(days[order])) + 1) if len(order) else ()


def percentile(values, days):
    """Average rank over finite daily observations, divided by their count."""
    values = np.asarray(values, dtype=float)
    if values.ndim not in (1, 2) or values.shape[0] != len(days):
        raise ValueError("B145_PERCENTILE_AXIS")
    out = np.full_like(values, np.nan)
    for rows in _groups(days):
        sample = values[rows]
        sample = np.where(np.isfinite(sample), sample, np.nan)
        n = np.count_nonzero(np.isfinite(sample), axis=0)
        out[rows] = rankdata(sample, axis=0, method="average", nan_policy="omit") / np.maximum(n, 1)
    return out


def ranked_design(raw, names, day):
    if raw.shape != (len(day), len(names)) or np.any(np.isinf(raw)):
        raise RuntimeError("B145_RANK_DESIGN_INVALID")
    numerical = [i for i, n in enumerate(names) if n not in UNCHANGED and not n.startswith("tactic_")]
    design = np.array(raw, dtype="<f8", copy=True, order="C")
    design[:, numerical] = percentile(design[:, numerical], day)
    if not np.array_equal(np.isnan(raw), np.isnan(design)):
        raise RuntimeError("B145_NATIVE_NANS_CHANGED")
    return design


def fold_target(fold, calendar, day, net, exits):
    embargo = np.arange(fold["max_signal"] + 1, fold["start"])
    if len(embargo) != 30 or calendar[embargo[-1]] >= calendar[fold["start"]]:
        raise RuntimeError("B145_EXACT_30_SESSION_EMBARGO")
    latest_allowed = fold["max_signal"]
    mature = np.isfinite(net) & (exits >= 0) & (exits <= latest_allowed) & (day <= latest_allowed)
    rows = np.flatnonzero(mature)
    counts = np.bincount(day[rows], minlength=len(calendar))
    admitted = rows[counts[day[rows]] >= 3]
    if not len(admitted) or np.any(exits[admitted] <= day[admitted]):
        raise RuntimeError("B145_TRAIN_EXIT_CAUSALITY")
    ranks = percentile(net[admitted], day[admitted])
    test = np.flatnonzero((day >= fold["start"]) & (day < fold["stop"]))
    if not len(test) or np.intersect1d(admitted, test).size or not np.isfinite(ranks).all():
        raise RuntimeError("B145_TRAIN_TEST_IDENTITY")
    proof = {
        "year": fold["year"], "oos_start": int(calendar[fold["start"]]),
        "oos_last": int(calendar[fold["stop"] - 1]), "test_candidate_rows": len(test),
        "original_d0_latest_allowed_signal": int(calendar[fold["max_signal"]]),
        "original_d0_latest_allowed_exit": int(calendar[fold["cutoff"]]),
        "new_latest_allowed_train_signal": int(calendar[latest_allowed]),
        "new_latest_allowed_train_exit": int(calendar[latest_allowed]),
        "latest_actual_train_exit": int(calendar[exits[admitted].max()]),
        "latest_actual_train_signal": int(calendar[day[admitted].max()]),
        "purge_sessions": calendar[embargo].astype(int).tolist(), "purge_session_count": len(embargo),
        "candidate_labels_mature_by_cutoff": len(rows), "rank_target_training_rows": len(admitted),
        "rank_target_training_days": int(np.count_nonzero(counts >= 3)),
        "insufficient_daily_label_rows": int(len(rows) - len(admitted)),
        "insufficient_daily_label_days": int(np.count_nonzero((counts > 0) & (counts < 3))),
        "zero_overlap_maturity_check": True,
    }
    return admitted, ranks, test, proof


def _usage(started, cpu):
    return {"pid": os.getpid(), "wall_seconds": time.monotonic() - started,
            "cpu_seconds": time.process_time() - cpu,
            "peak_rss_bytes_macos": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


def _json(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _array_sha(value, dtype="<f8"):
    return sha256(np.ascontiguousarray(value, dtype=dtype).tobytes()).hexdigest()


def _imm_write(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _atomic_archive(path, raw):
    # The canonical name appears only for a complete, flushed archive.
    tmp = path.with_suffix(".writing")
    try:
        _imm_write(tmp, raw)
        os.link(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _fit_paths(directory, account, year, regime):
    stem = directory / f"{account[:2]}_{year}_{regime}"
    return (stem.with_suffix(".intent.json"), stem.with_suffix(".pkl"), stem.with_suffix(".fit.json"))


def split_gain(model, names):
    gains = {"tactic_id" if name.startswith("tactic_") else name: 0.0 for name in names}
    for iteration in model._predictors:
        if len(iteration) != 1:
            raise RuntimeError("B145_HGB_GAIN_NOT_SINGLE_OUTPUT")
        nodes = iteration[0].nodes
        for node in nodes[(nodes["is_leaf"] == 0) & (nodes["gain"] > 0)]:
            name = names[int(node["feature_idx"])]
            semantic = "tactic_id" if name.startswith("tactic_") else name
            gains[semantic] += float(node["gain"])
    total = sum(gains.values())
    return [{"feature": name, "gain": gain, "gain_share": gain / total if total else 0.0}
            for name, gain in sorted(gains.items(), key=lambda row: (-row[1], row[0]))]


def _fit_one(key):
    account, year, regime = key
    contexts, variants, settings, directory, recovery = _FIT_CONTEXT
    train, y, test, latest = contexts[key]
    x, names = variants[account]
    start, cpu = time.monotonic(), time.process_time()
    xt, xv = x[train], x[test]
    if (len(train) < 2 or not np.isfinite(y).all() or len(y) != len(train)
            or (len(xv) == 0 and account == D1)):
        raise RuntimeError(f"B145_EMPTY_REQUIRED_REGIME_TRAINING:{key}")
    intent, path, receipt_path = _fit_paths(directory, *key)
    spec = {"account": account, "year": year, "regime": regime, "train_rows": len(train),
            "test_rows": len(test), "latest_actual_train_exit": latest, "feature_names": list(names),
            "params": settings, "sklearn": sklearn.__version__, "train_design_sha256": _array_sha(xt),
            "test_design_sha256": _array_sha(xv), "target_sha256": _array_sha(y),
            "train_index_sha256": _array_sha(train, "<i8"), "test_index_sha256": _array_sha(test, "<i8")}
    spec_raw = _json(spec)
    with threadpool_limits(1):
        if reception := recovery.get(key):
            if (intent.read_bytes() != spec_raw or not path.is_file()
                    or receipt_path.read_bytes() != reception):
                raise RuntimeError(f"B145_RECOVERY_FIT_SPEC_CHANGED:{key}")
            receipt = json.loads(reception)
            blob = path.read_bytes()
            if len(blob) != receipt["weight_bytes"] or sha256(blob).hexdigest() != receipt["weight_sha256"]:
                raise RuntimeError(f"B145_RECOVERY_FIT_WEIGHT_CHANGED:{key}")
            bundle = pickle.loads(blob)
            if bundle["spec"] != spec:
                raise RuntimeError(f"B145_RECOVERY_ARTIFACT_SPEC_CHANGED:{key}")
            model = bundle["model"]
            if (model.get_params() != HistGradientBoostingRegressor(**settings).get_params()
                    or not np.array_equal(model.predict(xt[:32]), bundle["smoke"])):
                raise RuntimeError(f"B145_RECOVERY_MODEL_OR_SMOKE_MISMATCH:{key}")
            score = model.predict(xv) if len(xv) else np.empty(0)
            if _array_sha(score) != receipt["prediction_sha256"]:
                raise RuntimeError(f"B145_RECOVERY_PREDICTION_SHA_MISMATCH:{key}")
        else:
            _imm_write(intent, spec_raw)
            model = HistGradientBoostingRegressor(**settings)
            model.fit(xt, y)
            score = model.predict(xv) if len(xv) else np.empty(0)
            smoke = model.predict(xt[:32])
            blob = pickle.dumps({"spec": spec, "model": model, "smoke": smoke}, protocol=5)
            _atomic_archive(path, blob)
            restored = pickle.loads(path.read_bytes())["model"]
            if not np.array_equal(smoke, restored.predict(xt[:32])):
                raise RuntimeError(f"B145_FIT_RELOAD_SMOKE_MISMATCH:{key}")
            receipt = dict(spec, weight_file=path.name, weight_bytes=len(blob), fit_calls=1,
                           smoke_rows=len(smoke), smoke_sha256=_array_sha(smoke),
                           weight_sha256=sha256(blob).hexdigest(), prediction_sha256=_array_sha(score),
                           actual_tree_iterations=int(model.n_iter_), **_usage(start, cpu))
            if account == D3:
                receipt["split_gain"] = split_gain(model, names)
            _atomic_archive(receipt_path, _json(receipt))
    if not np.isfinite(score).all():
        raise RuntimeError(f"B145_NONFINITE_WF_SCORE:{key}")
    return key, test, score, receipt


def train_fixed(raw, names, day, breadth, calendar, net, exits, frozen, weights, *, recover=False):
    global _FIT_CONTEXT
    start, cpu = time.monotonic(), time.process_time()
    x = ranked_design(raw, names, day)
    p = len(names) - len(EXTRAS)
    variants = {D1: (x[:, :p], names[:p]), D2: (x[:, :p], names[:p]), D3: (x, names)}
    if np.any(~np.isfinite(breadth[day])):
        raise RuntimeError("B145_UNKNOWN_B60_ON_CANDIDATE_DAY")
    is_bear = breadth[day] < B60
    jobs, folds = {}, []
    for fold in frozen._folds(calendar):
        rows, y, test, proof = fold_target(fold, calendar, day, net, exits)
        proof["regime_train_rows"] = {name: int(np.count_nonzero(is_bear[rows] == (i == 0)))
                                      for i, name in enumerate(REGIMES)}
        proof["regime_test_rows"] = {name: int(np.count_nonzero(is_bear[test] == (i == 0)))
                                     for i, name in enumerate(REGIMES)}
        folds.append(proof)
        jobs[D1, fold["year"], "ALL"] = (rows, y, test, proof["latest_actual_train_exit"])
        for i, regime in enumerate(REGIMES):
            tr = is_bear[rows] == (i == 0)
            rs, ts = rows[tr], test[is_bear[test] == (i == 0)]
            if not len(rs):
                raise RuntimeError(f"B145_EMPTY_REQUIRED_TRAIN_REGIME:{fold['year']}:{regime}")
            latest = int(calendar[exits[rs].max()])
            jobs[D2, fold["year"], regime] = (rs, y[tr], ts, latest)
            jobs[D3, fold["year"], regime] = (rs, y[tr], ts, latest)
    if sum(FIT_COUNTS.values()) != len(jobs) or Counter(key[0] for key in jobs) != {
            D1: 4, D2: 8, D3: 8}:
        raise RuntimeError("B145_FIXED_FIT_MATRIX_CHANGED")
    weights = Path(weights)
    weights.mkdir(exist_ok=True)
    allow = {path for key in jobs for path in _fit_paths(weights, *key)}
    if any(path not in allow or not path.is_file() or path.is_symlink() for path in weights.iterdir()):
        raise RuntimeError("B145_UNEXPECTED_OR_AMBIGUOUS_WEIGHT_FILE")
    recovery = {}
    for key in jobs:
        paths = _fit_paths(weights, *key)
        present = [path.exists() for path in paths]
        if any(present):
            if not recover or not all(present):
                raise RuntimeError(f"B145_INTENT_WITHOUT_VERIFIED_COMPLETION_NO_REFIT:{key}")
            recovery[key] = paths[-1].read_bytes()
    _FIT_CONTEXT = (jobs, variants, frozen.HGB_SETTINGS, weights, recovery)
    results = {account: np.full(len(day), np.nan) for account in variants}
    records = []
    try:
        with ProcessPoolExecutor(max_workers=WORKERS, mp_context=mp.get_context("fork")) as pool:
            for key, test, score, record in pool.map(_fit_one, jobs, chunksize=1):
                account, year, regime = key
                if np.any(np.isfinite(results[account][test])):
                    raise RuntimeError(f"B145_DUPLICATE_OOS_SCORE_ROUTE:{key}")
                results[account][test] = score
                records.append(record)
                print(json.dumps({"phase": "FOLD_RELOADED_NO_FIT" if key in recovery else "FOLD_TRAINED",
                                  "account": account[:2], "year": year, "regime": regime,
                                  "train_rows": record["train_rows"], "test_rows": record["test_rows"],
                                  "worker": record["pid"]}), flush=True)
    finally:
        _FIT_CONTEXT = None
    oos = calendar[day] >= 20230101
    for account, scores in results.items():
        if not np.array_equal(np.isfinite(scores), oos):
            raise RuntimeError(f"B145_OOS_SCORE_ROUTE_COVERAGE:{account}")
    return results, {
        "fit_calls": len(records), "fit_calls_current_process": len(records) - len(recovery),
        "fit_calls_recovered": len(recovery), "fit_by_account": FIT_COUNTS,
        "configured_workers": WORKERS, "fit_worker_pids": sorted({r["pid"] for r in records}),
        "fits": records, "folds": folds, "parameters": frozen.HGB_SETTINGS, "threads_per_worker": 1,
        **_usage(start, cpu),
    }


def _replay_one(job):
    account, fee = job
    world, old_world, stage, books, features, replay39, replay40, replay42, barrier = _REPLAY_CONTEXT
    start, cpu = time.monotonic(), time.process_time()
    with threadpool_limits(1):
        barrier.wait(timeout=120)
        if account == LEGACY:
            book = books[D0]
            world = old_world
            arm, raw_pairs, raw_hits = replay40._dynamic(world, stage, replay40.S5, book, fee, features)
            pairs = [(t.reason, fill, signal, pnl, diff) for t, fill, signal, pnl, diff in raw_pairs]
            hits = Counter(t.reason for t in raw_hits)
        else:
            arm, pairs, hits, *_ = replay42._dynamic(world, stage.labels, replay42.B0, books[account], fee, features)
        metrics = replay39._metrics(arm, world.calendar, replay40.WINDOWS)
    execution = replay39._execution(arm, world, pairs, hits)
    execution.update({field: int(arm[field].sum()) for field in (
        "locked_limit_down_count", "unknown_limit_proxy_blocks", "scheduled_limit_open_sells", "buy_blocked")
                      if field in arm})
    oos = metrics[OOS]
    if ((oos["first_session"], oos["last_session"], oos["sessions"]) != (20230103, 20261201, 947)
            or any(execution[e] != oos[m] for e, m in (
                ("actual_buy_amount20_n", "buys"), ("actual_buy_amount20_median_rmb", "amount20_median_rmb")))):
        raise RuntimeError(f"B145_REPLAY_CLOCK_LIQUIDITY_MISMATCH:{account}:{fee}")
    at = int(np.searchsorted(world.calendar, 20230101))
    return job, {"metrics": metrics, "execution": execution, "returns": arm["returns"][at:],
                 "nav": arm["nav"][at:], "worker": {"account": account, "fee_bp": fee, **_usage(start, cpu)}}


def replay_all(world, old_world, stage, books, features, replay39, replay40, replay42):
    global _REPLAY_CONTEXT
    jobs = [(account, fee) for account in (*ACCOUNTS, LEGACY) for fee in FEES]
    if os.cpu_count() != WORKERS or len(jobs) != WORKERS:
        raise RuntimeError("B145_REQUIRES_18_REPLAY_JOBS")
    start, cpu = time.monotonic(), time.process_time()
    ctx = mp.get_context("fork")
    _REPLAY_CONTEXT = (world, old_world, stage, books, features, replay39, replay40, replay42, ctx.Barrier(WORKERS))
    results = {}
    try:
        with ProcessPoolExecutor(max_workers=WORKERS, mp_context=ctx) as pool:
            for key, value in pool.map(_replay_one, jobs, chunksize=1):
                results[key] = value
                print(json.dumps({"phase": "ACCOUNT_REPLAY_COMPLETE", "account": key[0][:2],
                                  "fee_bp": key[1], "worker": value["worker"]["pid"]}), flush=True)
    finally:
        _REPLAY_CONTEXT = None
    workers = [r["worker"] for r in results.values()]
    pids = sorted({r["pid"] for r in workers})
    if len(pids) != WORKERS:
        raise RuntimeError("B145_REPLAY_WORKER_COUNT_MISMATCH")
    return results, {"workers_requested": WORKERS, "actual_worker_pids": pids,
                     "accounts_fee_jobs": 15, "legacy_parity_jobs": 3, "workers": workers,
                     "child_job_cpu_seconds": sum(w["cpu_seconds"] for w in workers), **_usage(start, cpu)}


def _candidate_books(replay39, world, base, scores):
    day = base.events["signal_idx"]
    expected = base.admission & (world.calendar[day] >= 20230101)
    books, receipts = {}, {}
    base_day = world.calendar >= 20230101
    for account in ACCOUNTS:
        score = scores[account]
        book = replay39._model_book(world, base, score)
        if (not np.array_equal(book.admission, expected)
                or not np.array_equal(book.daily_route_mask, np.where(base_day, base.daily_route_mask, 0))):
            raise RuntimeError(f"B145_CHANGED_SIGNED_OOS_CANDIDATES:{account}")
        if D0 in books and (book.orders.keys() != books[D0].orders.keys()
                            or any(not np.array_equal(np.sort(order), np.sort(book.orders[entry]))
                                   for entry, order in books[D0].orders.items())):
            raise RuntimeError(f"B145_CHANGED_SIGNED_OOS_CANDIDATES:{account}")
        units = sha256()
        for date, order in sorted(book.orders.items()):
            units.update(np.asarray([date, len(order)], dtype="<i8").tobytes())
            units.update(np.asarray(order, dtype="<i8").tobytes())
        receipts[account] = {"candidate_rows": int(expected.sum()),
                             "executable_ranked_rows": sum(map(len, book.orders.values())),
                             "score_sha256": _array_sha(score[expected]), "order_sha256": units.hexdigest()}
        books[account] = book
    return books, receipts


def _parity(values, ref40, ref42, replay40):
    # Reuse the previous review oracle under the new account key without rerunning a fit.
    alias = {(prior.C0, fee): values[D0, fee] for fee in FEES}
    alias.update({(LEGACY, fee): values[LEGACY, fee] for fee in FEES})
    proof = prior.verify_c0(alias, ref40, ref42, replay40)
    return {D0: proof[prior.C0], LEGACY: proof[LEGACY]}


def _corr_to_core(values, core, days):
    observations = []
    for rows in _groups(days):
        pair = rows[np.isfinite(values[rows]) & np.isfinite(core[rows])]
        if len(pair) >= 2:
            a, b = rankdata(values[pair]), rankdata(core[pair])
            if np.ptp(a) > 0 and np.ptp(b) > 0:
                observations.append(float(np.corrcoef(a, b)[0, 1]))
    return {"daily_mean": float(np.mean(observations)) if observations else None, "days": len(observations)}


def _ranking_diagnostics(scores, target, day, code, calendar, breadth, frozen):
    windows = {OOS: (20230101, 20261201),
               **{str(y): (y * 10000 + 101, min(20261201, y * 10000 + 1231)) for y in YEARS},
               "RECENT_2Y": (20250101, 20261201), "COLD_NOV_2026": (20261101, 20261130)}
    dates = calendar[day]
    output = {}
    for account in ACCOUNTS:
        rows = {}
        for name, (begin, end) in windows.items():
            window = (dates >= begin) & (dates <= end)
            regimes = (("ALL", window),)
            if name == OOS or name.isdecimal():
                regimes += ((REGIMES[0], window & (breadth[day] < B60)),
                            (REGIMES[1], window & (breadth[day] >= B60)))
            for regime, use in regimes:
                val = scores[account][use]
                core = scores[D0][use]
                rows[f"{name}:{regime}"] = {
                    "window": name, "regime": regime,
                    "candidate_rows": int(use.sum()),
                    "mature_candidate_rows": int(np.isfinite(target[use]).sum()),
                    "corr_vs_core": _corr_to_core(val, core, day[use]),
                    **frozen._diagnostics(val, target[use], day[use], code[use]),
                }
        output[account] = rows
    return output


def _importance_train_coverage(fit, extras, calendar, day, breadth):
    folds = [r for r in fit["fits"] if r["account"] == D3]
    comparison = {}
    coverage = []
    for regime in REGIMES:
        subset = [r for r in folds if r["regime"] == regime]
        if len(subset) != 4:
            raise RuntimeError("B145_D3_FOUR_WEIGHTS_PER_REGIME")
        by_feature = {row["feature"]: [] for row in subset[0]["split_gain"]}
        for r in subset:
            for row in r["split_gain"]:
                by_feature[row["feature"]].append(row)
        rows = [{"feature": feature, "mean_fold_gain_share": float(np.mean([r["gain_share"] for r in values])),
                 "raw_gain_sum": sum(r["gain"] for r in values), "folds": len(values)}
                for feature, values in by_feature.items()]
        rows.sort(key=lambda r: (-r["mean_fold_gain_share"], r["feature"]))
        comparison[regime] = {"all_features": rows, "top10": rows[:10], "top5": rows[:5]}
    for year in (None, *YEARS):
        for regime in ("ALL", *REGIMES):
            use = np.ones(len(day), dtype=bool) if year is None else calendar[day] // 10000 == year
            if regime == REGIMES[0]:
                use &= breadth[day] < B60
            if regime == REGIMES[1]:
                use &= breadth[day] >= B60
            count = int(use.sum())
            for i, feature in enumerate(EXTRAS):
                finite = int(np.isfinite(extras[use, i]).sum())
                coverage.append({"year": year, "regime": regime, "feature": feature,
                                 "rows": count, "finite": finite, "missing": count - finite,
                                 "coverage": finite / count if count else None})
    return {"basis": "Sum positive HGB internal split gain by semantic feature, including grouped tactic dummies; "
                     "normalize within each fold and equally average four fold shares for regime-level importance.",
            "regimes": comparison,
            "per_fold": [{"year": r["year"], "regime": r["regime"], "train_rows": r["train_rows"],
                          "test_rows": r["test_rows"], "features": r["split_gain"]} for r in folds]}, coverage


def _daily_paths(values):
    returns = np.column_stack([values[n, 40]["returns"] for n in ACCOUNTS])
    nav = np.column_stack([values[n, 40]["nav"] for n in ACCOUNTS])
    lag = np.concatenate((np.full((1, len(ACCOUNTS)), 1_000_000.0), nav[:-1]), axis=0)
    if (returns.shape != (947, len(ACCOUNTS)) or not np.all(np.isfinite(returns) & (returns > -1))
            or not np.all(np.isfinite(nav) & (nav > 0))
            or not np.allclose(returns, nav / lag - 1.0, atol=2e-12, rtol=0)):
        raise RuntimeError("B145_DAILY_NET_NAV_RETURNS_MISMATCH")
    return returns


def deflated_sharpe(returns, source):
    n_days, arms = returns.shape
    if arms != len(ACCOUNTS) or n_days < 4 or not np.isfinite(returns).all():
        raise ValueError("B145_DSR_RETURN_AXIS")
    historical = np.array([r["sharpe_annualized_252"] for r in source["history"]]) / math.sqrt(252)
    sd = returns.std(axis=0, ddof=1)
    daily_sharpe = np.divide(returns.mean(axis=0), sd, out=np.full(arms, np.nan), where=sd > 0)
    all_trials = np.concatenate((historical, daily_sharpe[1:]))
    n = len(all_trials)
    if (len(historical) != source["historical_trial_count"] or len(historical) != 29
            or n != source["n_trials_cum"] or n != 33 or not np.isfinite(all_trials).all()
            or not np.isfinite(daily_sharpe).all()):
        raise RuntimeError("B145_DSR_TRIAL_CENSUS_MISMATCH")
    sigma = float(all_trials.std(ddof=1))
    gamma = 0.5772156649015329
    expected_max = float(sigma * ((1 - gamma) * ndtri(1 - 1 / n) + gamma * ndtri(1 - 1 / (n * math.e))))
    # Bailey–López de Prado use daily Sharpe, sample normalisation, and raw (non-excess) kurtosis.
    skewness = skew(returns, axis=0, bias=False)
    raw_kurtosis = kurtosis(returns, axis=0, fisher=False, bias=False)
    denom = 1 - skewness * daily_sharpe + (raw_kurtosis - 1) * daily_sharpe ** 2 / 4
    if not np.all(np.isfinite(denom) & (denom > 0)):
        raise RuntimeError("B145_DSR_NONPOSITIVE_ASYMPTOTIC_VARIANCE")
    z = (daily_sharpe - expected_max) * np.sqrt(n_days - 1) / np.sqrt(denom)
    return {
        "n_trials_cum": n, "historical_trial_count": len(historical), "current_new_trials": list(ACCOUNTS[1:]),
        "historical_trial_rule": source["trial_unit"], "historical_trial_sources": source["sources"],
        "historical_trial_rows": source["history"],
        "trial_sharpe_sample_sd_daily": sigma, "benchmark_max_null_sharpe_daily": expected_max,
        "benchmark_max_null_sharpe_annualized_252": expected_max * math.sqrt(252),
        "formula_reference": source["formula_reference"],
        "method": "Daily net mean/sample SD, zero risk-free return, unbiased sample skew and raw kurtosis; "
                  "sample dispersion across 29 historical comparable strategies plus four current challengers, "
                  "Gaussian expected maximum under null mean zero, standard normal CDF.",
        "inference_boundary": "Correlated sibling strategies and serially dependent portfolio daily returns "
                              "leave independence/effective-trial assumptions unverified; diagnostic only.",
        "rows": [{"account": a, "sessions": n_days, "daily_sharpe": float(daily_sharpe[i]),
                  "sharpe_annualized_252": float(daily_sharpe[i] * math.sqrt(252)), "skewness": float(skewness[i]),
                  "pearson_kurtosis": float(raw_kurtosis[i]), "z": float(z[i]), "dsr": float(ndtr(z[i]))}
                 for i, a in enumerate(ACCOUNTS)],
    }


def promotion(values):
    by_account = {}
    for account in ACCOUNTS[1:]:
        m40 = values[account, 40]["metrics"]
        oos, recent = m40[OOS], m40["RECENT_2Y"]["return"]
        cagr, dd, c40 = oos["calendar_cagr"], abs(oos["maxdd"]), oos["calmar"]
        c60 = values[account, 60]["metrics"][OOS]["calmar"]
        amount = oos["amount20_median_rmb"]
        annual = {str(y): m40[str(y)]["return"] for y in YEARS}
        path_a = cagr > .2779 and dd <= .2115
        path_b = dd < .18 and cagr >= .22
        tests = {"realized_amount20_median_ge_80m": amount is not None and amount >= 80_000_000,
                 "calmar40_gt_1_314": c40 is not None and c40 > 1.314, "cagr_drawdown_path_a_or_b": path_a or path_b,
                 "calmar60_gt_1_334": c60 is not None and c60 > 1.334,
                 "min_3_of_4_positive_years": sum(v > 0 for v in annual.values()) >= 3,
                 "combined_2025_2026_positive": recent > 0}
        by_account[account] = {"passed": all(tests.values()), "gates": tests, "path_a": path_a, "path_b": path_b,
                               "year_returns": annual, "combined_2025_2026_return": recent,
                               "both_2025_2026_positive": annual["2025"] > 0 and annual["2026"] > 0}

    def score(account):
        v = values[account, 40]["metrics"][OOS]
        return (-(v["calmar"] if v["calmar"] is not None else -math.inf), -v["calendar_cagr"], ACCOUNTS.index(account))

    ranked = sorted(ACCOUNTS, key=score)
    eligible = [account for account in ranked if account != D0 and by_account[account]["passed"]]
    return {"decisions": by_account, "leader_by_40bp_calmar": ranked[0], "order": ranked,
            "best_challenger": next(account for account in ranked if account != D0),
            "winner": eligible[0] if eligible else D0, "promoted": bool(eligible),
            "bh_fdr_or_dsr_is_gate": False}


def _drawdown(values):
    nav = np.r_[1., np.cumprod(1. + values)]
    return float(np.min(nav / np.maximum.accumulate(nav) - 1.0))


def loss_slices(returns, days, breadth, leader):
    slices = []
    for year in YEARS:
        for regime in REGIMES:
            idx = (days // 10000 == year) & ((breadth < B60) if regime == REGIMES[0] else (breadth >= B60))
            active = returns[idx]
            for i, account in enumerate(ACCOUNTS):
                net, base = active[:, i], active[:, 0]
                spread = net - base
                slices.append({"account": account, "year": year, "regime": regime, "sessions": len(net),
                               "compounded_return": float(np.expm1(np.log1p(net).sum())) if len(net) else None,
                               "anchor_compounded_return": float(np.expm1(np.log1p(base).sum())) if len(net) else None,
                               "arithmetic_excess_vs_d0": float(spread.sum()) if len(net) else None,
                               "daily_excess_vs_d0": float(spread.mean()) if len(net) else None,
                               "maxdd_on_slice_sessions": _drawdown(net) if len(net) else None})
    ranked = sorted((r for r in slices if r["account"] == leader and r["sessions"]),
                    key=lambda r: (r["arithmetic_excess_vs_d0"], r["year"], r["regime"]))
    return {"method": "Rank year × B60 close regime by additive daily net NAV-return difference versus D0. "
                      "This decomposes arithmetic excess over all OOS days; slice drawdowns compound only slice days.",
            "best_challenger": leader, "top3_bleeding": ranked[:3], "all": slices}


def mature_label_paths(world, execution, pool, next_true):
    # B44 screening ignores D-day locked-up observations. B45 targets every
    # signed candidate whose next-session strict open and T+30 exit are real.
    # The original D+1 mask lives on world.buyable and remains untouched.
    features = execution | {
        "one_word_up": np.broadcast_to(False, execution["one_word_up"].shape),
    }
    return prior.build_paths(world, features, pool, len(world.calendar) - 1, next_true, (30,))[30]


def verify_dependency_abi():
    """Resolve the actual signed scoring and execution owners before native I/O."""
    rank39, replay39, train40, replay40, replay42 = modules = prior.legacy()
    callables = (
        rank39._folds, rank39._rank_design, rank39._diagnostics, replay39.prepare,
        replay39._model_book, replay39._metrics, replay39._execution, replay40._dynamic,
        replay42._dynamic, replay42.frozen._next_true,
    )
    if not all(callable(fn) for fn in callables):
        raise RuntimeError("B145_REQUIRED_ARCHIVED_API_UNAVAILABLE")
    if (tuple(train40.WITH_NAMES) != (*rank39.RANK_NUMERIC, *rank39.RANK_TACTICS)
            or tuple(replay40.FEES) != FEES or replay40.OOS != OOS
            or replay42.B0 != "B0_S5_CHAMPION_ANCHOR"
            or set(replay40.WINDOWS) != {OOS, "2023", "2024", "2025", "2026", "RECENT_2Y", "COLD_NOV_2026"}
            or rank39.HGB_SETTINGS["random_state"] != 20261203):
        raise RuntimeError("B145_SIGNED_TRAINING_OR_PORTFOLIO_ABI_CHANGED")
    references = prior.references()
    ref40, ref42 = references
    contracts = (ref40["replay"]["accounts"][replay40.S5], ref42["replay"]["accounts"][replay42.B0])
    for account in contracts:
        if (set(account["fees"]) != {str(bp) for bp in FEES}
                or any(set(metrics) != set(replay40.WINDOWS) for metrics in account["fees"].values())):
            raise RuntimeError("B145_SIGNED_REFERENCE_WINDOW_ABI_CHANGED")
    return modules, references


def analyze(data, weights_dir, dsr_history, *, recover=False, dependency_bundle=None):
    """Evaluate only the frozen historical session window and fixed five accounts."""
    # Keep archived source policy and source paths as separate, pinned dependencies.
    from b1_44_run import calibrated_execution
    from b1_45_source import align_extras

    start, cpu = time.monotonic(), time.process_time()
    calendar = data["calendar"]
    if (calendar.shape != (1675,) or int(calendar[0]) != 20200102 or int(calendar[-1]) != 20261201
            or not np.all(np.diff(calendar) > 0)):
        raise RuntimeError("B145_UNEXPECTED_HISTORICAL_SESSION_DOMAIN")
    if dependency_bundle is None:
        dependency_bundle = verify_dependency_abi()
    (frozen, replay39, train40, replay40, replay42), (ref40, ref42) = dependency_bundle
    world, stage, base, strict, old_world = prior.strict_context(data, replay39, replay42)
    world, execution, corrections = calibrated_execution(world, strict, data["b145"], replay42)
    d0, controls = prior.signed_scores(data, base, frozen, train40, ref40, ref42)
    print(json.dumps({"phase": "D0_SIGNED_PREDICTIONS_MATCH", "folds": len(controls)}), flush=True)
    rows = np.flatnonzero(base.admission)
    day, code = base.events["signal_idx"][rows], base.events["code_idx"][rows]
    ranks = data["b139"]
    legacy_names = tuple(ranks["rank_feature_names"])
    if legacy_names != train40.WITH_NAMES or tuple(data["b145"]["extra_names"]) != EXTRAS:
        raise RuntimeError("B145_SIGNED_FEATURE_OR_EXTRA_ABI_MISMATCH")
    extra = align_extras(data, day, code)
    breadth = np.asarray(world.breadth)
    orig = ranks["rank_x"][rows]
    if (extra.shape != (len(rows), len(EXTRAS)) or not np.allclose(
            orig[:, legacy_names.index("breadth_ma60")], breadth[day], rtol=0, atol=1e-12, equal_nan=True)):
        raise RuntimeError("B145_BREADTH_OR_EXTRA_AXIS")
    raw = np.column_stack((orig, extra))
    del orig
    mat = mature_label_paths(world, execution, data["stage_a"]["main_pool"], replay42.frozen._next_true)
    exits = mat.exits[code, day]
    net = mat.gross[code, day] * frozen.COST_FACTOR - 1
    del mat
    if not np.array_equal(np.isfinite(net), exits >= 0) or np.any(exits[np.isfinite(net)] <= day[np.isfinite(net)]):
        raise RuntimeError("B145_MATURE_TARGET_ACTUAL_EXIT_REQUIRED")
    scores, fit = train_fixed(raw, (*legacy_names, *EXTRAS), day, breadth, calendar, net, exits, frozen,
                              weights_dir, recover=recover)
    scores[D0] = d0[rows]
    common = np.isfinite(scores[D0]) & np.isfinite(scores[D3])
    if not np.array_equal(common, calendar[day] >= 20230101):
        raise RuntimeError("B145_FUSION_CANDIDATE_AXIS_MISMATCH")
    scores[D4] = .5 * percentile(scores[D0], day) + .5 * percentile(scores[D3], day)
    scores_full = {account: np.full(len(d0), np.nan) for account in ACCOUNTS}
    for account in ACCOUNTS:
        scores_full[account][rows] = scores[account]
    books, candidate_proof = _candidate_books(replay39, old_world, base, scores_full)
    del scores_full
    values, replay = replay_all(world, old_world, stage, books, execution, replay39, replay40, replay42)
    parity = _parity(values, ref40, ref42, replay40)
    daily = _daily_paths(values)
    oos = calendar >= 20230101
    if not np.isfinite(breadth[oos]).all():
        raise RuntimeError("B145_OOS_NO_UNKNOWN_BREADTH")
    diagnostics = _ranking_diagnostics(scores, net, day, code, calendar, breadth, frozen)
    importance, coverage = _importance_train_coverage(fit, extra, calendar, day, breadth)
    decision = promotion(values)
    stats = prior.moving_block_test(daily[:, 1:] - daily[:, [0]], ACCOUNTS[1:]) | {
        "contrast": "Paired 40bp daily portfolio net-return difference against D0."}
    dsr = deflated_sharpe(daily, dsr_history)
    evidence = [
        {"calendar_dates": calendar[oos].astype(int).tolist(), "names": list(ACCOUNTS),
         "returns_40bp_le_f64_sha256": _array_sha(daily),
         "return_paths": {account: daily[:, i].tolist() for i, account in enumerate(ACCOUNTS)}}
    ]
    return {"status": "B1_45_COMPUTED_PENDING_INDEPENDENT_ACCEPTANCE",
            "fit": fit, "replay": replay, "d0_signed_weight_and_prediction_parity": controls,
            "d0_replay_parity": parity, "same_candidate_and_route_proof": candidate_proof,
            "execution_correction": corrections, "oos_daily_paired_input": evidence[0],
            "accounts": {account: {
                "fees": {str(fee): values[account, fee]["metrics"] for fee in FEES},
                "execution": {str(fee): values[account, fee]["execution"] for fee in FEES}}
                         for account in ACCOUNTS},
            "rank_quality": diagnostics, "feature_importance": importance, "six_feature_coverage": coverage,
            "bh_fdr": stats, "dsr": dsr, "promotion": decision,
            "bleeding_slices": loss_slices(daily, calendar[oos], breadth[oos], decision["best_challenger"]),
            "regimes": {"field": "same-close full-A breadth_ma60", "threshold": B60,
                        "bear": "<", "non_bear": ">=", "unknown_is_routable": False},
            "feature_contract": {"base_semantic_columns": 15, "base_physical_columns": list(legacy_names),
                                 "expanded_semantic_columns": 21, "added_columns": list(EXTRAS),
                                 "native_nan_preserved": True, "raw_market_columns": sorted(UNCHANGED),
                                 "raw_tactic_dummies": list(frozen.RANK_TACTICS),
                                 "daily_target": "Average rank / finite candidate count within signal day, at least "
                                                 "3 matured candidate labels through strict actual exit cutoff. "
                                                 "Strict D+1 open feasibility applies even if D was locked up.",
                                 "diagnostic_outcome": "One common realized 40bp net T+30 for all ranked arms on the "
                                                       "same PURIFIED_CORE_T30 candidates. Top3−Bottom3 is invariant "
                                                       "to subtracting the same candidate-day peer mean."},
            "fusion": {"weights": {D0: .5, D3: .5}, "fit_calls": 0, "scope": "same D candidate percentiles",
                       "tie_break": "signed engine score descending then C/Y-1 rising then ticker"},
            "resources_evaluation": _usage(start, cpu)}
