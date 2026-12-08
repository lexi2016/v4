"""The two registered linear feature tracks and deterministic Huber/L2 fitting."""
from dataclasses import dataclass
from hashlib import sha256
from math import sqrt

import numpy as np
import pandas as pd
from scipy.linalg.blas import dgemv
from scipy.optimize import minimize

REGIMES = ('R1', 'R2', 'R3', 'R4', 'R5')
PRICE = (
    'WHITE_GT_YELLOW', 'WHITE_BIAS', 'YELLOW_BIAS', 'WHITE_BIAS_OVEREXTENSION',
    'POS250', 'low60_gain', 'RESID_MOM_60', 'RET_1D', 'RET_3D', 'RET_5D',
    'VR20', 'VR60', 'AMP_1D', 'CLV', 'UP_SHADOW_RATIO', 'NR_20', 'VCV_20',
    'AMT20_PCT', 'ASYM_ILLIQ',
)
INTERACTIONS = (
    ('R1', 'WHITE_GT_YELLOW'), ('R2', 'RESID_MOM_60'), ('R3', 'POS250'),
    ('R4', 'VR20'), ('R5', 'ASYM_ILLIQ'),
)
INDUSTRY = ('IND_RET5_PCT_D', 'IND_RET20_PCT_D', 'IND_SHARE_UP_GT3_D')
PRICE_FEATURES = (*REGIMES, *PRICE, *(f'{r}_X_{f}' for r, f in INTERACTIONS))
TRACKS = {'WB_PRICE_ONLY': PRICE_FEATURES, 'WB_WITH_D_IND': (*PRICE_FEATURES, *INDUSTRY)}
HORIZONS = (5, 10)
FOLD_COUNT = 5
EPSILON = 1.35
RIDGE = 1000.
GRAD_LIMIT = 2e-6
MAX_ITER = 180


@dataclass(slots=True)
class Design:
    day: np.ndarray
    symbol: np.ndarray
    matrix: np.ndarray
    complete: dict


def array_digest(values):
    return sha256(memoryview(np.ascontiguousarray(values)).cast('B')).hexdigest()


def industry_features(stage):
    """Use only as-of-D common-pool returns, grouped with the disclosed static map."""
    tape = stage.tape
    mapped = [stage.industry.get(str(code), (None, None))[0] for code in tape.codes]
    names = sorted(set(mapped) - {None})
    index = {name: i for i, name in enumerate(names)}
    groups = np.array([index.get(name, len(names)) for name in mapped], dtype=np.int32)
    shape = len(tape.days), len(names) + 1
    daily = np.full(shape, np.nan)
    up = np.full(shape, np.nan)
    for d in range(1, len(tape.days)):
        good = (tape.common_pool[d] & tape.ohlc_valid[d] & tape.ohlc_valid[d - 1]
                & tape.volume_positive[d] & tape.volume_positive[d - 1]
                & (tape.close[d - 1] > 0) & (groups < len(names)))
        idx = groups[good]
        returns = tape.close[d, good] / tape.close[d - 1, good] - 1.
        count = np.bincount(idx, minlength=shape[1])
        for values, dest in ((returns, daily), (returns > .03, up)):
            total = np.bincount(idx, weights=values, minlength=shape[1])
            np.divide(total, count, out=dest[d], where=count > 0)
    results = {}
    for lookback, name in zip((5, 20), INDUSTRY[:2], strict=True):
        compound = np.expm1(pd.DataFrame(np.log1p(daily)).rolling(lookback).sum())
        results[name] = compound.rank(axis=1, method='average', pct=True).to_numpy(dtype=np.float32)
    results[INDUSTRY[2]] = up.astype(np.float32)
    return groups, results


def make_design(stage, features):
    day, symbol = np.where(stage.tape.common_pool[stage.start:stage.stop])
    day = (day + stage.start).astype(np.int32)
    symbol = symbol.astype(np.int32)
    regime = stage.raw_regimes[day]
    matrix = np.empty((len(day), len(TRACKS['WB_WITH_D_IND'])), dtype=np.float32, order='F')
    for column, name in enumerate(REGIMES):
        matrix[:, column] = regime == name
    for column, name in enumerate(PRICE, len(REGIMES)):
        if name == 'WHITE_BIAS_OVEREXTENSION':
            bias, pos = (features[key][day, symbol] for key in ('WHITE_BIAS', 'POS250'))
            matrix[:, column] = np.where(np.isfinite(bias) & np.isfinite(pos), (bias > .12) & (pos > .6), np.nan)
        else:
            matrix[:, column] = features[name][day, symbol]
    cursor = len(REGIMES) + len(PRICE)
    for r, name in INTERACTIONS:
        matrix[:, cursor] = matrix[:, PRICE_FEATURES.index(name)] * (regime == r)
        cursor += 1
    price_complete = np.isfinite(matrix[:, :cursor]).all(axis=1)
    groups, industry = industry_features(stage)
    for name in INDUSTRY:
        matrix[:, cursor] = industry[name][day, groups[symbol]]
        cursor += 1
    return Design(day, symbol, matrix, {
        'WB_PRICE_ONLY': price_complete,
        'WB_WITH_D_IND': price_complete,
    })


def make_labels(stage, design, horizon):
    """Scheduled open-to-open strict excess label, independent of feature completeness."""
    target = np.full(len(design.day), np.nan)
    mature = np.zeros(stage.stop - stage.start, dtype=np.int32)
    cost = (1. - .003) / (1. + .003)
    bounds = np.searchsorted(design.day, np.arange(stage.start, stage.stop + 1))
    for d in range(stage.start, stage.stop - horizon - 1):
        entry, leave = d + 1, d + 1 + horizon
        local = d - stage.start
        start, stop = bounds[local:local + 2]
        symbols = design.symbol[start:stop]
        op, end = stage.tape.open[entry, symbols], stage.tape.open[leave, symbols]
        valid = (~stage.entry_blocked[entry, symbols] & ~stage.entry_unknown[entry, symbols]
                 & ~stage.missing[entry, symbols] & ~stage.exit_blocked[leave, symbols]
                 & np.isfinite(op) & np.isfinite(end) & (op > 0) & (end > 0))
        pnl = end[valid] / op[valid] * cost - 1.
        mature[local] = len(pnl)
        if len(pnl):
            target[start:stop][valid] = pnl - pnl.mean(dtype=np.float64)
    return target, mature


def cv_blocks(start, stop):
    dates = np.arange(start, stop)
    if len(dates) < FOLD_COUNT * (max(HORIZONS) + 3):
        raise ValueError('INSUFFICIENT_HISTORY_FOR_REGISTERED_CV')
    return [(int(block[0]), int(block[-1] + 1)) for block in np.array_split(dates, FOLD_COUNT)]


def purged_days(days, horizon, block):
    """Exclude validation dates, crossing pre-block labels, and H+1 dates after it."""
    left, right = block
    offset = horizon + 1
    return ((days + offset < left) | (days >= right + offset))


def numerical_huber(x, y):
    """Equivalent to unit-weight sklearn HuberRegressor objective with L2=RIDGE.

    Divide objective and gradient by N for an interpretable convergence test.
    Two dense BLAS products avoid allocating an N×P copy at each solver step.
    """
    n, p = x.shape

    def loss(weights):
        coef, intercept, scale = weights[:p], weights[p], weights[-1]
        residual = y - dgemv(1., x, coef) - intercept
        clipped = np.clip(residual / scale, -EPSILON, EPSILON)
        sq = float(np.dot(clipped, clipped))
        penalty = RIDGE * float(np.dot(coef, coef))
        objective = scale + (2. * float(np.dot(residual, clipped)) - scale * sq + penalty) / n
        grad = np.empty(p + 2)
        grad[:p] = (2. * RIDGE * coef - 2. * dgemv(1., x, clipped, trans=1)) / n
        grad[p] = -2. * clipped.mean()
        grad[-1] = 1. - sq / n
        return objective, grad

    initial = np.zeros(p + 2)
    initial[-1] = max(float(np.std(y)), .001)
    result = minimize(loss, initial, method='L-BFGS-B', jac=True,
                      bounds=[(None, None)] * (p + 1) + [(np.finfo(float).eps * 10., None)],
                      options={'maxiter': MAX_ITER, 'gtol': 1e-8, 'ftol': 1e-14, 'maxls': 50})
    grad = result.jac.copy()
    if result.x[-1] <= 20 * np.finfo(float).eps and grad[-1] > 0:
        grad[-1] = 0.
    return result, float(np.max(np.abs(grad)))


def fit_model(design, target, rows, track, *, on_solver_start):
    names = TRACKS[track]
    y = target[rows]
    x = np.empty((len(rows), len(names)), dtype=np.float64, order='F')
    means, scales, missing_counts = [], [], {}
    for col, name in enumerate(names):
        values = design.matrix[rows, col].astype(np.float64)
        finite = np.isfinite(values)
        missing_counts[name] = int((~finite).sum())
        observed = values if finite.all() else values[finite]
        mean = float(observed.mean()) if len(observed) else 0.
        values[~finite] = mean
        scale = float(values.std())
        means.append(mean)
        scales.append(scale or 1.)
        x[:, col] = (values - mean) / scales[-1]
    on_solver_start()
    solver, grad_norm = numerical_huber(x, y)
    x_sha = array_digest(x.ravel('K'))
    finite = bool(np.isfinite(solver.x).all() and np.isfinite(solver.fun) and np.isfinite(grad_norm))
    model = {'track': track, 'features': list(names), 'center': means, 'scale': scales,
             'coefficient': solver.x[:-2].tolist(), 'intercept': float(solver.x[-2]),
             'huber_scale': float(solver.x[-1])} if finite else None
    return model, {'solver_status': int(solver.status), 'solver_message': str(solver.message),
                   'iterations': int(solver.nit), 'objective_calls': int(solver.nfev),
                   'gradient_inf_norm': grad_norm if np.isfinite(grad_norm) else None,
                   'converged': finite and bool(solver.success) and grad_norm <= GRAD_LIMIT,
                   'objective': float(solver.fun) if finite else None,
                   'normalized_X_sha256': x_sha, 'target_sha256': array_digest(y),
                   'training_feature_missing_rows': missing_counts}


def selection_plan(design, model, start, stop):
    """Rank the complete D snapshot; break exact ties by sorted exchange-qualified code."""
    count = len(model['features'])
    adjusted = np.asarray(model['coefficient']) / model['scale']
    center = np.asarray(model['center'])
    bounds = np.searchsorted(design.day, np.arange(start, stop + 1))
    orders = []
    for left, right in zip(bounds[:-1], bounds[1:], strict=True):
        eligible = np.flatnonzero(design.complete[model['track']][left:right]) + left
        values = design.matrix[eligible, :count]
        scores = (np.where(np.isfinite(values), values, center) - center) @ adjusted
        order = np.lexsort((design.symbol[eligible], -scores))
        orders.append((tuple(map(int, design.symbol[eligible[order[:5]]])),))
    return tuple(orders)


def coefficient_rows(arm, horizon, model, folds):
    raw = np.array([item['coefficient'] for item in folds])
    fold_scales = np.array([item['scale'] for item in folds])
    # Convert each fold to result per one all-IS standard deviation before
    # evaluating magnitude stability. These overlapping fits are dependent.
    comparable = raw / fold_scales * np.asarray(model['scale'])
    values = np.array(model['coefficient'])
    stats = comparable.std(axis=0, ddof=1) / sqrt(FOLD_COUNT)
    out = []
    for j, name in enumerate(model['features']):
        series = comparable[:, j]
        statistic = float(series.mean() / stats[j]) if stats[j] > 0 else None
        out.append({
            'arm': arm, 'track': model['track'], 'horizon': horizon, 'feature': name,
            'standardized_coefficient': float(values[j]),
            'economic_direction': 'POSITIVE' if values[j] > 0 else 'NEGATIVE' if values[j] < 0 else 'ZERO',
            'center': model['center'][j], 'scale': model['scale'][j],
            'intercept': model['intercept'], 'residual_scale': model['huber_scale'],
            'fold_sign_agreement_n': int((np.sign(series) == np.sign(values[j])).sum()),
            'fold_positive_n': int((series > 0).sum()), 'fold_negative_n': int((series < 0).sum()),
            'fold_t_descriptive': statistic,
            'fold_t_reference_df': FOLD_COUNT - 1,
            'fold_t_method': 'MEAN_OF_FIVE_RESCALED_FOLDS_DIVIDED_BY_SD_OVER_SQRT5_DEPENDENT_DESCRIPTIVE',
            **{f'fold_{k+1}_coefficient_rescaled': float(value) for k, value in enumerate(series)},
        })
    return out
