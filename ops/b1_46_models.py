"""Signed E0/D3 reuse and the fixed sixteen-fit B1-46 ablation."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
import multiprocessing as mp
import os
from pathlib import Path
import pickle
import time

import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

import b1_45_eval as previous


E0, E1, E2, E3, E4 = ACCOUNTS = ("E0", "E1", "E2", "E3", "E4")
D3_SIGNED = "D3_SIGNED"
FIT_COUNTS = dict(zip(ACCOUNTS, (0, 4, 4, 8, 0), strict=True))
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
B145_ARCHIVE = ARCHIVE / "B1_45_20261204"
B145_VERDICT = B145_ARCHIVE / "output/B1_45_DUAL_REGIME_RANK_PEER_VERDICT.json"
B145_SHA = "a1cf66d2d6af22caff18d1681edf8fd2947ecd2a150b019a35a093b646468ed2"
B145_BYTES = 629996
RAW_RECIPE = "B140_SAME_DAY_POOL_NET_EXCESS_CLIP_1_99_DAILY_Z_AND_TRAIN_ONLY_SCALER"
RANK_RECIPE = "B145_CALIBRATED_NET_T30_POOL_PERCENTILE_WITH_NATIVE_NA"
WORKERS = previous.WORKERS
YEARS = previous.YEARS
REGIMES = previous.REGIMES
_WORK = None


@dataclass(frozen=True)
class Design:
    train: np.ndarray
    test: np.ndarray
    x_train: np.ndarray
    y: np.ndarray
    x_test: np.ndarray
    names: tuple
    latest_exit: int
    recipe: str
    transform: dict | None = None


def _signed_file(path, size, expected_sha):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"B146_SIGNED_FILE_PATH_INVALID:{path.name}")
    raw = path.read_bytes()
    if len(raw) != size or sha256(raw).hexdigest() != expected_sha:
        raise RuntimeError(f"B146_SIGNED_FILE_HASH_INVALID:{path.name}")
    return raw


def _d3_inventory(verdict):
    entries = [row for row in verdict["fit"]["fits"] if row["account"] == previous.D3]
    records = {(row["year"], row["regime"]): row for row in entries}
    expected = {(year, regime) for year in YEARS for regime in REGIMES}
    if len(entries) != len(expected) or set(records) != expected:
        raise RuntimeError("B146_SIGNED_D3_SLEEVES_INCOMPLETE")
    return records


def _d3_archive(directory, year, regime, signed):
    intent, path, journal = previous._fit_paths(directory, previous.D3, year, regime)
    if (signed["weight_file"] != path.name or signed["fit_calls"] != 1
            or intent.is_symlink() or journal.is_symlink()
            or not intent.is_file() or not journal.is_file()):
        raise RuntimeError(f"B146_SIGNED_D3_JOURNAL_ABI_INVALID:{year}:{regime}")
    if journal.read_bytes() != previous._json(signed):
        raise RuntimeError(f"B146_SIGNED_D3_FIT_JOURNAL_MISMATCH:{year}:{regime}")
    spec_raw = intent.read_bytes()
    spec = json.loads(spec_raw)
    fields = ("account", "year", "regime", "train_rows", "test_rows", "latest_actual_train_exit",
              "feature_names", "params", "sklearn", "train_design_sha256", "test_design_sha256",
              "target_sha256", "train_index_sha256", "test_index_sha256")
    if spec_raw != previous._json({key: signed[key] for key in fields}):
        raise RuntimeError(f"B146_SIGNED_D3_INTENT_MISMATCH:{year}:{regime}")
    blob = _signed_file(path, signed["weight_bytes"], signed["weight_sha256"])
    return spec, blob


def verify_dependency_abi():
    """Check actual signed dependencies and weight archives before historical projection."""
    from b1_44_run import calibrated_execution
    from b1_45_source import align_extras

    modules, references = previous.verify_dependency_abi()
    frozen, _, train40, _, _ = modules
    checked = (frozen._label_arrays, train40._fold_target, train40._fold_design,
               calibrated_execution, align_extras, previous.prior.signed_scores,
               previous.mature_label_paths, previous.fold_target, previous.ranked_design)
    if (not all(callable(fn) for fn in checked) or tuple(frozen.YEARS) != YEARS
            or frozen.PURGE != 30 or previous.B60 != .35):
        raise RuntimeError("B146_SIGNED_MODEL_DEPENDENCY_ABI")
    verdict = json.loads(_signed_file(B145_VERDICT, B145_BYTES, B145_SHA))
    if (verdict["fit"]["fit_calls"] != 20 or verdict["fit"]["parameters"] != frozen.HGB_SETTINGS
            or verdict["regimes"]["threshold"] != previous.B60
            or tuple(verdict["feature_contract"]["added_columns"]) != previous.EXTRAS):
        raise RuntimeError("B146_SIGNED_B145_MODEL_CONTRACT_CHANGED")
    expected_params = HistGradientBoostingRegressor(**frozen.HGB_SETTINGS).get_params()
    verified_d3 = {}
    for (year, regime), row in _d3_inventory(verdict).items():
        spec, blob = _d3_archive(B145_ARCHIVE / "evidence/weights", year, regime, row)
        bundle = pickle.loads(blob)
        if (bundle["spec"] != spec or spec["sklearn"] != sklearn.__version__
                or spec["params"] != frozen.HGB_SETTINGS
                or bundle["model"].get_params() != expected_params):
            raise RuntimeError(f"B146_SIGNED_D3_MODEL_ABI_INVALID:{year}:{regime}")
        verified_d3[year, regime] = bundle
    return modules, references, verdict, verified_d3


def _target_rows(pack, ids):
    pre, known, test, _, _, _ = pack
    return ids[pre[known]], ids[test]


def _design_from_raw(train40, raw, names, day, target, ids):
    prepared = train40._fold_design(raw, day, target, sum(not n.startswith("tactic_") for n in names))
    train, test = _target_rows(target, ids)
    return Design(train, test, prepared["x"], prepared["y"], prepared["test_x"], names,
                  prepared["proof"]["maximum_label_exit_date"], RAW_RECIPE, prepared["transform"])


def _design_from_rank(rank, names, train, test, target, latest, recipe=RANK_RECIPE):
    return Design(train, test, rank[train], target, rank[test], names, latest, recipe)


def _transform_digests(transform):
    if transform is None:
        return {}
    arrays = {key: transform[key] for key in ("x_lower", "x_upper", "y_clip")}
    arrays.update({f"standard_{key}": value for key, value in transform["standard"].items()})
    return {key: previous._array_sha(value) for key, value in sorted(arrays.items())}


def _fit_spec(key, design, settings):
    account, year, regime = key
    return {
        "account": account, "year": year, "regime": regime, "train_rows": len(design.train),
        "test_rows": len(design.test), "latest_actual_train_exit": design.latest_exit,
        "feature_names": list(design.names), "params": settings, "sklearn": sklearn.__version__,
        "train_design_sha256": previous._array_sha(design.x_train),
        "test_design_sha256": previous._array_sha(design.x_test),
        "target_sha256": previous._array_sha(design.y),
        "train_index_sha256": previous._array_sha(design.train, "<i8"),
        "test_index_sha256": previous._array_sha(design.test, "<i8"),
    }


def _same_prediction(model, design):
    smoke = model.predict(design.x_train[:32])
    test = model.predict(design.x_test) if len(design.test) else np.empty(0)
    if not np.isfinite(smoke).all() or not np.isfinite(test).all():
        raise RuntimeError("B146_MODEL_NONFINITE_PREDICTION")
    return smoke, test


def _recover_d3(key, design, settings, signed, bundle):
    spec = _fit_spec((previous.D3, *key), design, settings)
    if bundle["spec"] != spec:
        raise RuntimeError(f"B146_SIGNED_D3_EXACT_DESIGN_MISMATCH:{key}")
    with threadpool_limits(1):
        smoke, prediction = _same_prediction(bundle["model"], design)
    if (not np.array_equal(smoke, bundle["smoke"])
            or previous._array_sha(smoke) != signed["smoke_sha256"]
            or previous._array_sha(prediction) != signed["prediction_sha256"]):
        raise RuntimeError(f"B146_SIGNED_D3_PREDICTION_MISMATCH:{key}")
    return prediction, {**spec, "account": D3_SIGNED, "source_account": previous.D3, "fit_calls": 0,
                        "weight_bytes": signed["weight_bytes"], "weight_sha256": signed["weight_sha256"],
                        "prediction_sha256": signed["prediction_sha256"],
                        "smoke_sha256": signed["smoke_sha256"], "signed_receipt_verified": True,
                        "source_verdict_sha256": B145_SHA}


def _aligned_raw_target(train40, fold, calendar, code, day, labels):
    cutoff = fold["max_signal"]
    aligned = dict(fold, cutoff=cutoff)
    embargo = calendar[cutoff + 1:fold["start"]].astype(int).tolist()
    if len(embargo) != 30 or (embargo and embargo[-1] >= calendar[fold["start"]]):
        raise RuntimeError(f"B146_ACTUAL_EXIT_EMBARGO_NOT_30:{fold['year']}")
    pack = train40._fold_target(aligned, calendar, code, day, labels)
    proof = pack[-1]
    limit = int(calendar[cutoff])
    if (proof["maximum_label_exit_date"] > limit or proof["max_peer_exit_date"] > limit
            or proof["maximum_train_signal_date"] > limit):
        raise RuntimeError(f"B146_CANDIDATE_OR_PEER_EXIT_AFTER_EMBARGO:{fold['year']}")
    return pack, {"year": fold["year"], "latest_allowed_actual_exit": limit,
                  "legacy_allowed_actual_exit": int(calendar[fold["cutoff"]]),
                  "purge_session_count": len(embargo), "purge_sessions": embargo,
                  "oos_start": int(calendar[fold["start"]]),
                  "oos_last": int(calendar[fold["stop"] - 1]), **proof}


def _anchor_reconstruction(train40, frozen, fold, calendar, code, day, labels, orig, names, ref40, control):
    pack = train40._fold_target(fold, calendar, code, day, labels)
    proof = pack[-1]
    ref, = [row for row in ref40["model_audit"]["fits"]
            if row["fold_year"] == fold["year"] and row["family"] == train40.WITH_AMT]
    if any(ref[key] != value for key, value in proof.items()):
        raise RuntimeError(f"B146_ORIGINAL_TRAIN_RECEIPT_MISMATCH:{fold['year']}")
    design = _design_from_raw(train40, orig, names, day, pack, np.arange(len(day)))
    weight, = [row for row in ref40["retained_weights"]["records"]
               if row["fold_year"] == fold["year"] and row["family"] == train40.WITH_AMT]
    if weight["sha256"] != control["weight_sha256"]:
        raise RuntimeError(f"B146_ORIGINAL_TRAIN_WEIGHT_REF:{fold['year']}")
    path = ARCHIVE / "B1_40_20261203/models/hgb" / weight["file"]
    signed = pickle.loads(_signed_file(path, weight["bytes"], weight["sha256"]))
    smoke = np.unique(np.linspace(0, len(design.train) - 1, min(len(design.train), 3), dtype=int))
    transform = _transform_digests(design.transform)
    if (transform != _transform_digests(signed["transform"])
            or not np.array_equal(design.x_train[smoke], signed["smoke_design"])):
        raise RuntimeError(f"B146_ORIGINAL_TRAIN_TRANSFORM_MISMATCH:{fold['year']}")
    with threadpool_limits(1):
        prediction = signed["model"].predict(design.x_test)
    spec = _fit_spec((E0, fold["year"], "ALL"), design, frozen.HGB_SETTINGS)
    if previous._array_sha(prediction) != control["prediction_sha256"]:
        raise RuntimeError(f"B146_ORIGINAL_RECONSTRUCTED_SCORE_MISMATCH:{fold['year']}")
    return {**control, "legacy_recipe": RAW_RECIPE, "prep_recipe_parity": True,
            "train_design_sha256": spec["train_design_sha256"],
            "test_design_sha256": spec["test_design_sha256"], "target_sha256": spec["target_sha256"],
            "transforms_sha256": transform, "original_train_proof": proof}


def _fit_one(key):
    jobs, settings, directory, recovery = _WORK
    design = jobs[key]
    spec = _fit_spec(key, design, settings) | {
        "recipe": design.recipe, "transforms_sha256": _transform_digests(design.transform),
    }
    start, cpu = time.monotonic(), time.process_time()
    intent, weight, journal = previous._fit_paths(directory, *key)
    expected = previous._json(spec)
    with threadpool_limits(1):
        if key in recovery:
            record = recovery[key]
            if intent.read_bytes() != expected or journal.read_bytes() != previous._json(record):
                raise RuntimeError(f"B146_RECOVERY_FIT_SPEC_MISMATCH:{key}")
            bundle = pickle.loads(_signed_file(weight, record["weight_bytes"], record["weight_sha256"]))
            model = bundle["model"]
            if (bundle["spec"] != spec or _transform_digests(bundle["transform"]) != spec["transforms_sha256"]
                    or model.get_params() != HistGradientBoostingRegressor(**settings).get_params()):
                raise RuntimeError(f"B146_RECOVERY_MODEL_ABI_MISMATCH:{key}")
            smoke, prediction = _same_prediction(model, design)
            if (not np.array_equal(smoke, bundle["smoke"])
                    or previous._array_sha(smoke) != record["smoke_sha256"]
                    or previous._array_sha(prediction) != record["prediction_sha256"]):
                raise RuntimeError(f"B146_RECOVERY_PREDICTION_HASH_MISMATCH:{key}")
        else:
            previous._imm_write(intent, expected)
            model = HistGradientBoostingRegressor(**settings)
            model.fit(design.x_train, design.y)
            smoke, prediction = _same_prediction(model, design)
            binary = pickle.dumps({"spec": spec, "model": model, "transform": design.transform, "smoke": smoke},
                                  protocol=5)
            previous._atomic_archive(weight, binary)
            restored = pickle.loads(weight.read_bytes())
            reload_smoke = restored["model"].predict(design.x_train[:32])
            if not np.array_equal(smoke, reload_smoke):
                raise RuntimeError(f"B146_FIT_RELOAD_SMOKE_MISMATCH:{key}")
            record = dict(spec, fit_calls=1, weight_bytes=len(binary), weight_file=weight.name,
                          weight_sha256=sha256(binary).hexdigest(), smoke_rows=len(smoke),
                          smoke_sha256=previous._array_sha(smoke), prediction_sha256=previous._array_sha(prediction),
                          actual_tree_iterations=int(model.n_iter_), split_gain=previous.split_gain(model, design.names),
                          **previous._usage(start, cpu))
            previous._atomic_archive(journal, previous._json(record))
    return key, prediction, record


def _train(jobs, settings, size, oos, directory, recover):
    global _WORK
    if len(jobs) != 16 or Counter(key[0] for key in jobs) != {E1: 4, E2: 4, E3: 8}:
        raise RuntimeError("B146_FIXED_FIT_MATRIX_MISMATCH")
    for account in (E1, E2, E3):
        tests = np.concatenate([d.test for key, d in jobs.items() if key[0] == account])
        if not np.array_equal(np.sort(tests), np.flatnonzero(oos)):
            raise RuntimeError(f"B146_FIXED_TEST_IDENTITY_MISMATCH:{account}")
    for key, design in jobs.items():
        if (len(design.train) < 2 or len(design.y) != len(design.train)
                or not np.isfinite(design.y).all() or np.intersect1d(design.train, design.test).size):
            raise RuntimeError(f"B146_FIXED_TRAINING_INVALID:{key}")
    directory = Path(directory)
    directory.mkdir(exist_ok=True)
    allowed = {p for key in jobs for p in previous._fit_paths(directory, *key)}
    if directory.is_symlink() or any(p not in allowed or not p.is_file() or p.is_symlink() for p in directory.iterdir()):
        raise RuntimeError("B146_UNEXPECTED_WEIGHT_DIRECTORY_CONTENT")
    recovery = {}
    for key in jobs:
        paths = previous._fit_paths(directory, *key)
        present = [p.exists() for p in paths]
        if any(present):
            if not recover or not all(present):
                raise RuntimeError(f"B146_PARTIAL_OR_EXISTING_WEIGHT_NO_REFIT:{key}")
            recovery[key] = json.loads(paths[-1].read_bytes())
    scores = {account: np.full(size, np.nan) for account in (E1, E2, E3)}
    records = []
    _WORK = (jobs, settings, directory, recovery)
    started, cpu = time.monotonic(), time.process_time()
    try:
        with ProcessPoolExecutor(max_workers=WORKERS, mp_context=mp.get_context("fork")) as pool:
            for key, prediction, record in pool.map(_fit_one, jobs, chunksize=1):
                scores[key[0]][jobs[key].test] = prediction
                records.append(record)
                print(json.dumps({"phase": "B146_FOLD_RELOADED" if key in recovery else "B146_FOLD_TRAINED",
                                  "account": key[0], "year": key[1], "regime": key[2],
                                  "worker": record["pid"], "train_rows": record["train_rows"]}), flush=True)
    finally:
        _WORK = None
    if len(records) != 16 or any(not np.array_equal(np.isfinite(s), oos) for s in scores.values()):
        raise RuntimeError("B146_FIXED_TRAINING_NOT_COMPLETE")
    return scores, {"fit_calls": len(records), "fit_calls_current_process": len(records) - len(recovery),
                    "fit_calls_recovered": len(recovery), "fit_by_account": FIT_COUNTS,
                    "configured_workers": WORKERS, "fit_worker_pids": sorted({r["pid"] for r in records}),
                    "parameters": settings, "fits": records, "threads_per_worker": 1,
                    **previous._usage(started, cpu)}


def prepare(data, weights_dir, dependencies=None, *, recover=False):
    """Build and verify fixed OOS scores on the immutable B1-45 candidate axis."""
    from b1_44_run import calibrated_execution
    from b1_45_source import align_extras

    if dependencies is None:
        dependencies = verify_dependency_abi()
    (frozen, replay39, train40, _, replay42), (ref40, ref42), signed145, signed_d3_bundles = dependencies
    calendar = data["calendar"]
    if (calendar.shape != (1675,) or int(calendar[0]) != 20200102 or int(calendar[-1]) != 20261201
            or not np.all(np.diff(calendar) > 0)):
        raise RuntimeError("B146_FROZEN_CALENDAR_MISMATCH")
    world, stage, base, strict, old_world = previous.prior.strict_context(data, replay39, replay42)
    world, execution, corrections = calibrated_execution(world, strict, data["b145"], replay42)
    e0, anchors = previous.prior.signed_scores(data, base, frozen, train40, ref40, ref42)
    rows = np.flatnonzero(base.admission)
    day, code = base.events["signal_idx"][rows], base.events["code_idx"][rows]
    ranks = data["b139"]
    names = tuple(ranks["rank_feature_names"])
    if names != train40.WITH_NAMES or tuple(data["b145"]["extra_names"]) != previous.EXTRAS:
        raise RuntimeError("B146_FROZEN_FEATURE_ABI_CHANGED")
    orig = ranks["rank_x"][rows]
    extra = align_extras(data, day, code)
    breadth = np.asarray(world.breadth)
    if (not np.isfinite(breadth[day]).all() or extra.shape != (len(rows), len(previous.EXTRAS))
            or not np.allclose(orig[:, names.index("breadth_ma60")], breadth[day], rtol=0, atol=1e-12)):
        raise RuntimeError("B146_FROZEN_FEATURE_AXES_CHANGED")
    num, rank_names = len(frozen.RANK_NUMERIC), (*names, *previous.EXTRAS)
    raw_names = (*names[:num], *previous.EXTRAS, *names[num:])
    raw = np.column_stack((orig[:, :num], extra, orig[:, num:]))
    rank = previous.ranked_design(np.column_stack((orig, extra)), rank_names, day)
    mature = previous.mature_label_paths(world, execution, data["stage_a"]["main_pool"], replay42.frozen._next_true)
    exits, net = mature.exits[code, day], mature.gross[code, day] * frozen.COST_FACTOR - 1
    del mature
    if not np.array_equal(np.isfinite(net), exits >= 0) or np.any(exits[np.isfinite(net)] <= day[np.isfinite(net)]):
        raise RuntimeError("B146_CALIBRATED_MATURE_TARGET_INVALID")
    labels = frozen._label_arrays(data["stage_a"])
    oos = calendar[day] >= 20230101
    if not np.array_equal(np.isfinite(e0[rows]), oos):
        raise RuntimeError("B146_SIGNED_E0_OOS_AXIS_CHANGED")
    bear = breadth[day] < previous.B60
    ids, nonbear = np.arange(len(day)), np.flatnonzero(~bear)
    d3_scores, jobs, folds, e0_controls, d3_controls = np.full(len(day), np.nan), {}, [], [], []
    d3_records = _d3_inventory(signed145)
    signed_fold_proofs = {row["year"]: row for row in signed145["fit"]["folds"]}
    for fold in frozen._folds(calendar):
        year = fold["year"]
        anchor, = [row for row in anchors if row["year"] == year]
        e0_controls.append(_anchor_reconstruction(train40, frozen, fold, calendar, code, day,
                                                  labels, orig, names, ref40, anchor))
        raw_target, raw_proof = _aligned_raw_target(train40, fold, calendar, code, day, labels)
        nonbear_target, nonbear_proof = _aligned_raw_target(train40, fold, calendar, code[nonbear], day[nonbear], labels)
        jobs[E1, year, "ALL"] = _design_from_raw(train40, orig, names, day, raw_target, ids)
        jobs[E2, year, "ALL"] = _design_from_raw(train40, raw, raw_names, day, raw_target, ids)
        jobs[E3, year, REGIMES[1]] = _design_from_raw(
            train40, raw[nonbear], raw_names, day[nonbear], nonbear_target, nonbear,
        )
        train, target, test, proof = previous.fold_target(fold, calendar, day, net, exits)
        if any(signed_fold_proofs[year][k] != v for k, v in proof.items()):
            raise RuntimeError(f"B146_SIGNED_D3_FOLD_POLICY_MISMATCH:{year}")
        for regime, yes in zip(REGIMES, (True, False), strict=True):
            take = bear[train] == yes
            train_ids, test_ids = train[take], test[bear[test] == yes]
            if len(train_ids) < 2:
                raise RuntimeError(f"B146_SIGNED_D3_REQUIRED_REGIME_EMPTY:{year}:{regime}")
            latest = int(calendar[exits[train_ids].max()])
            design = _design_from_rank(rank, rank_names, train_ids, test_ids, target[take], latest)
            key = (year, regime)
            prediction, receipt = _recover_d3(key, design, frozen.HGB_SETTINGS,
                                              d3_records[key], signed_d3_bundles[key])
            d3_scores[test_ids] = prediction
            d3_controls.append(receipt)
            if yes:
                jobs[E3, year, regime] = design
        folds.append({"year": year, "raw_all_regimes": raw_proof, "raw_non_bear": nonbear_proof,
                      "rank_bear": {"latest_actual_train_exit": jobs[E3, year, REGIMES[0]].latest_exit,
                                    "train_rows": len(jobs[E3, year, REGIMES[0]].train),
                                    "test_rows": len(jobs[E3, year, REGIMES[0]].test)},
                      "no_train_exit_in_embargo": True})
    if not np.array_equal(np.isfinite(d3_scores), oos) or len(d3_controls) != 8 or len(e0_controls) != 4:
        raise RuntimeError("B146_SIGNED_ANCHOR_REPLAY_INCOMPLETE")
    print(json.dumps({"phase": "B146_SIGNED_E0_D3_READY", "e0_folds": len(e0_controls),
                      "d3_branches": len(d3_controls), "fit_calls": 0}), flush=True)
    scores, fit = _train(jobs, frozen.HGB_SETTINGS, len(rows), oos, weights_dir, recover)
    fit["folds"] = folds
    scores.update({E0: e0[rows], D3_SIGNED: d3_scores})
    return {"world": world, "stage": stage, "base": base, "old_world": old_world, "execution": execution,
            "corrections": corrections, "calendar": calendar, "rows": rows, "day": day, "code": code,
            "breadth": breadth, "net": net, "scores": scores, "fit": fit,
            "e0_controls": e0_controls, "d3_controls": d3_controls,
            "target_contract": {E1: RAW_RECIPE, E2: RAW_RECIPE,
                                E3: {REGIMES[0]: RANK_RECIPE, REGIMES[1]: RAW_RECIPE},
                                "common_diagnostic_net": "Calibrated B1-45 D+1/T30 net at signed 40bp",
                                "raw_day_normalization": "B140 same-day z-score after train-only winsor bounds",
                                "raw_feature_order": list(raw_names), "rank_feature_order": list(rank_names)}}
