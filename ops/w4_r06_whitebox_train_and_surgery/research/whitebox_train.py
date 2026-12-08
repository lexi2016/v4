"""Contiguous purged CV, durable fit accounting, and four frozen all-IS models."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from time import monotonic

import numpy as np
import scipy

import whitebox_data as inputs
from whitebox_account import Book, replay
from whitebox_model import (
    EPSILON, FOLD_COUNT, GRAD_LIMIT, HORIZONS, MAX_ITER, RIDGE, TRACKS, array_digest,
    coefficient_rows, cv_blocks, fit_model, make_labels, purged_days, selection_plan,
)

ARMS = {f'{track}_H{horizon}': (track, horizon) for track in TRACKS for horizon in HORIZONS}
FIT_BUDGET = len(ARMS) * (FOLD_COUNT + 1)
LEDGER = 'TRIAL_LEDGER.json'
JOURNAL = 'FIT_PROGRESS.jsonl'


def utc():
    return datetime.now(timezone.utc).isoformat()


def journal_event(stream, row):
    stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + '\n')
    stream.flush()
    os.fsync(stream.fileno())


def combine_books(books):
    """Chain independent, initially flat fold NAVs, preserving each fold's daily returns."""
    base = 1.
    daily, trades = [], []
    for book in books:
        for row in book.daily:
            daily.append(dict(row, nav=row['nav'] * base))
        trades.extend(book.trades)
        base *= book.daily[-1]['nav']
    return Book(daily, trades)


def run_training(stage, design, plan, weights, out, log, bound_inputs):
    books = {arm: [] for arm in ARMS}
    baseline_folds = []
    trials, coefficient, frozen, folds = [], [], {}, {}
    dates = stage.tape.days
    blocks = cv_blocks(stage.start, stage.stop)
    software = {'numpy': np.__version__, 'scipy': scipy.__version__, 'solver': 'L-BFGS-B/float64/BLAS'}
    base = {'fixed_fit_budget': FIT_BUDGET, 'fits_are_attempted_before_solver': True,
            'predeclared_solver': {'epsilon': EPSILON, 'alpha_l2': RIDGE, 'maxiter': MAX_ITER,
                                   'mean_objective_grad_inf_limit': GRAD_LIMIT},
            'software': software, 'bound_inputs': bound_inputs,
            'validation_blocks': [{'index': k + 1, 'first': str(dates[a]), 'last': str(dates[b - 1])}
                                  for k, (a, b) in enumerate(blocks)]}

    def ledger(status):
        return {**base, 'status': status, 'trials': trials,
                'attempted_fits': len(trials), 'executed_fits': sum(t['executed'] for t in trials),
                'converged_fits': sum(t.get('converged', False) for t in trials),
                'FIT': sum(t['executed'] for t in trials)}

    def save_failed_ledger():
        inputs.write_json(out / LEDGER, ledger('FAILED_RETAINED'))

    def execute(stream, arm, rows, name, validation, horizon, target, track):
        signals = design.day[rows]
        if not len(rows) or signals[-1] + horizon + 1 >= stage.stop:
            raise ValueError(f'INVALID_MATURE_IS_LABEL_BOUNDS {arm}/{name}')
        row = {'trial_id': f'{arm}/{name}', 'arm': arm, 'track': track, 'horizon': horizon,
               'fold': name, 'fit_role': 'CV_TRAIN' if validation else 'ALL_IS_REFIT',
               'validation_first': str(dates[validation[0]]) if validation else None,
               'validation_last': str(dates[validation[1] - 1]) if validation else None,
               'embargo_sessions': horizon + 1 if validation else 0,
               'training_n': len(rows), 'training_unique_signal_dates': len(np.unique(signals)),
               'training_first_signal': str(dates[signals[0]]),
               'training_last_signal': str(dates[signals[-1]]),
               'earliest_label_end': str(dates[signals[0] + horizon + 1]),
               'latest_label_end': str(dates[signals[-1] + horizon + 1]),
               'row_axes_sha256': array_digest(np.stack((signals, design.symbol[rows]), axis=-1)),
               'target_sha256': array_digest(target[rows]), 'attempted': True, 'executed': False,
               'started_utc': utc()}
        if validation:
            row['before_validation_rows'] = int((signals < validation[0]).sum())
            row['after_embargo_rows'] = int((signals >= validation[1] + horizon + 1).sum())
            before = signals[signals < validation[0]]
            after = signals[signals >= validation[1] + horizon + 1]
            row['last_pre_validation_label_end'] = str(dates[before[-1] + horizon + 1]) if len(before) else None
            row['first_post_embargo_signal'] = str(dates[after[0]]) if len(after) else None
        trials.append(row)
        journal_event(stream, {'event': 'FIT_ATTEMPTED', **row})
        log('fit_attempted', trial_id=row['trial_id'], rows=len(rows), validation=validation)
        started = monotonic()
        try:
            def mark_execution():
                row['executed'] = True
                journal_event(stream, {'event': 'FIT_SOLVER_ENTERED', 'trial_id': row['trial_id'], 'utc': utc()})

            model, details = fit_model(design, target, rows, track, on_solver_start=mark_execution)
            row.update(details, model_sha256=inputs.canonical_hash(model) if model is not None else None)
        except BaseException as error:
            row.update(failure=type(error).__name__, failure_message=str(error), converged=False)
            raise
        finally:
            row.update(duration_seconds=round(monotonic() - started, 6), ended_utc=utc())
            journal_event(stream, {'event': 'FIT_FINISHED', **row})
            log('fit_finished', trial_id=row['trial_id'], seconds=row['duration_seconds'],
                converged=row.get('converged', False), objective_calls=row.get('objective_calls'))
        if not row['converged']:
            raise ArithmeticError(f'NUMERICAL_FIT_UNVERIFIED {row["trial_id"]}')
        return model

    with (out / JOURNAL).open('x', encoding='utf-8') as stream:
        try:
            for left, right in blocks:
                offset = slice(left - stage.start, right - stage.start)
                fold_stage = replace(stage, start=left, stop=right)
                baseline_folds.append(replay(fold_stage, 'V4_DUALCORE', 60, plan[offset],
                                             ('B1', 'PFT'), (10, 5), reference='W2', weights=weights[offset]))
            for horizon in HORIZONS:
                target, mature = make_labels(stage, design, horizon)
                base[f'H{horizon}_mature_common_pool_peers'] = {
                    'rows': int(mature.sum()), 'dates': int(np.count_nonzero(mature)),
                    'zero_mature_dates': int(np.count_nonzero(mature == 0)),
                }
                for track in TRACKS:
                    arm = f'{track}_H{horizon}'
                    eligible = design.complete[track] & np.isfinite(target)
                    folds[arm] = []
                    for k, block in enumerate(blocks):
                        left, right = block
                        rows = np.flatnonzero(eligible & purged_days(design.day, horizon, block))
                        model = execute(stream, arm, rows, f'FOLD_{k+1}', block, horizon, target, track)
                        folds[arm].append(model)
                        orders = selection_plan(design, model, left, right)
                        book = replay(replace(stage, start=left, stop=right), arm, 60, orders,
                                      ('WHITEBOX',), (horizon,))
                        books[arm].append(book)
                    refit = execute(stream, arm, np.flatnonzero(eligible), 'REFIT', None, horizon, target, track)
                    frozen[arm] = refit
                    coefficient.extend(coefficient_rows(arm, horizon, refit, folds[arm]))
                    inputs.write_json(out / f'{arm}_FIT_CHECKPOINT.json', {
                        'arm': arm, 'refit': refit, 'fold_models': folds[arm],
                        'trial_ids': [row['trial_id'] for row in trials if row['arm'] == arm],
                        'fit_model_sha256': inputs.canonical_hash(refit),
                    })
        except BaseException:
            save_failed_ledger()
            raise
    if (len(trials) != FIT_BUDGET or any(not item['executed'] or not item['converged'] for item in trials)):
        save_failed_ledger()
        raise ArithmeticError('FIT_BUDGET_OR_CONVERGENCE_MISMATCH')
    score_books = {key: combine_books(value) for key, value in books.items()}
    return frozen, coefficient, score_books, combine_books(baseline_folds), ledger('VERIFIED_FIT_EXECUTION')
