"""Causal ranking and the two registered L2 linear label fits."""

import numpy as np
from scipy.linalg.blas import dgemv
from scipy.optimize import minimize
from scipy.special import expit

from whitebox_model import PRICE_FEATURES, coefficient_rows, purged_days

HORIZONS = (5, 10)
WEIGHTS = (('W_100_0', 1.), ('W_70_30', .7), ('W_50_50', .5))
FUSES = ('F0_BASE', 'F1_LIQ20_FUSE')
GRID = {f'{name}__{fuse}__H{h}_BUF20': (weight, fuse, h)
        for name, weight in WEIGHTS for fuse in FUSES for h in HORIZONS}
L2_C = 1.
FEATURE_COUNT = len(PRICE_FEATURES)
CLEAN_TARGET = 'SH_SZ_FULL_QUOTED_MARKET_RANK_THEN_STRICT_COMMON_POOL'


def clean_labels(stage, design, horizon):
    """Rank the entire signed quote universe, then label strict common-pool candidates."""
    target = np.full(len(design.day), np.nan, dtype=np.float32)
    tape = stage.tape
    bounds = np.searchsorted(design.day, np.arange(stage.start, stage.stop + 1))
    for local, d in enumerate(range(stage.start, stage.stop - horizon - 1)):
        entry = d + 1
        exit_ = entry + horizon
        left, right = bounds[local:local + 2]
        opening, closing = tape.open[entry], tape.open[exit_]
        observable = (~stage.missing[entry] & ~stage.missing[exit_]
                      & np.isfinite(opening) & (opening > 0)
                      & np.isfinite(closing) & (closing > 0))
        market = np.flatnonzero(observable)
        if not len(market):
            continue
        market_return = closing[market] / opening[market] - 1.
        winners = market[np.lexsort((market, -market_return))[:200]]

        symbols = design.symbol[left:right]
        valid = observable[symbols] & ~stage.entry_blocked[entry, symbols] & ~stage.entry_unknown[entry, symbols]
        indices = np.flatnonzero(valid)
        target[left + indices] = 0.
        top_rows = indices[np.isin(symbols[indices], winners)]
        top_symbols = symbols[top_rows]
        # Exposure starts at the entry open and ends at the exit open.
        lows = tape.low[entry:exit_, top_symbols]
        known = (np.isfinite(lows) & (lows > 0.) & ~stage.missing[entry:exit_, top_symbols]).all(axis=0)
        clean = lows.min(axis=0) >= .90 * opening[top_symbols]
        target[left + top_rows] = np.where(known, clean, np.nan)
    return target


def fit_logistic(design, target, rows, on_solver_start, *, features=PRICE_FEATURES):
    """Minimize mean logistic loss plus 1/(2*C*N) times squared slopes."""
    y = target[rows].astype(np.float64)
    positives = int(y.sum(dtype=np.float64))
    n = len(y)
    if not 0 < positives < n:
        raise ValueError('CLEAN_TOP200_ONE_CLASS')
    feature_count = len(features)
    x = np.array(design.matrix[rows, :feature_count], order='F', dtype=np.float64)
    center = x.mean(axis=0, dtype=np.float64)
    scale = x.std(axis=0, dtype=np.float64)
    scale[scale == 0.] = 1.
    np.subtract(x, center, out=x, casting='unsafe')
    np.divide(x, scale, out=x, casting='unsafe')

    def objective(params):
        beta, intercept = params[:-1], params[-1]
        z = dgemv(1., x, beta) + intercept
        loss = np.logaddexp(0., z) - z * y
        penalty = np.dot(beta, beta) / (2 * L2_C)
        residual = expit(z) - y
        jac = dgemv(1., x, residual, trans=1) / n
        jac += beta / (L2_C * n)
        return loss.mean(dtype=np.float64) + penalty / n, np.r_[jac, residual.mean(dtype=np.float64)]

    initial = np.r_[np.zeros(feature_count), np.log(positives / (n - positives))]
    on_solver_start(n, positives)
    solution = minimize(objective, initial, jac=True, method='L-BFGS-B',
                        options={'maxiter': 180, 'gtol': 2e-7, 'ftol': 1e-13})
    error = float(np.max(np.abs(solution.jac)))
    if not solution.success or not np.isfinite(error) or error > 1e-6:
        raise ArithmeticError(f'LOGISTIC_CONVERGENCE_FAILED {solution.message} gradient={error}')
    return dict(features=list(features), track='WB_PRICE_ONLY', center=center.tolist(),
                scale=scale.tolist(), coefficient=solution.x[:-1].tolist(),
                intercept=float(solution.x[-1]), observations=n, positive=positives,
                iterations=int(solution.nit), max_abs_gradient=error, l2_c=L2_C)


def learn(design, bounds, labels_by_horizon, record):
    by_horizon = {}
    for horizon in HORIZONS:
        labels = labels_by_horizon[horizon]
        usable = design.complete['WB_PRICE_ONLY'] & np.isfinite(labels)
        models = []
        for number, block in enumerate([*bounds, None], 1):
            tag = f'H{horizon}/' + ('REFIT' if block is None else f'FOLD_{number}')
            rows = np.flatnonzero(usable if block is None else
                                  usable & purged_days(design.day, horizon, block))
            model = fit_logistic(design, labels, rows,
                                 lambda n, p: record(tag, 'FIT_STARTED', observations=n, positive=p))
            models.append(model)
            record(tag, 'FIT_FINISHED', iterations=model['iterations'], gradient=model['max_abs_gradient'])
        by_horizon[str(horizon)] = {'fold_models': models[:-1], 'refit': models[-1]}
    return by_horizon


def cross_section(values):
    if len(values) == 0:
        return values
    deviation = values.std()
    return (values - values.mean()) / deviation if deviation > 0. else np.zeros_like(values)


def daily_ranks(design, start, stop, ret_model, clean_model, raw_amount, weight, fuse):
    complete = design.complete['WB_PRICE_ONLY']
    offsets = np.searchsorted(design.day, np.arange(start, stop + 1))
    ret_beta = np.asarray(ret_model['coefficient']) / ret_model['scale']
    clf_beta = np.asarray(clean_model['coefficient']) / clean_model['scale']
    ret_center, clf_center = np.asarray(ret_model['center']), np.asarray(clean_model['center'])
    ranks = []
    for d, left, right in zip(range(start, stop), offsets[:-1], offsets[1:], strict=True):
        symbols = design.symbol[left:right]
        eligible = np.flatnonzero(complete[left:right])
        x = design.matrix[left + eligible, :FEATURE_COUNT].astype(np.float64)
        zr = cross_section((x - ret_center) @ ret_beta)
        zp = cross_section(expit((x - clf_center) @ clf_beta + clean_model['intercept']))
        score = weight * zr + (1. - weight) * zp
        if fuse == 'F1_LIQ20_FUSE':
            amount = raw_amount[d, symbols]
            known = np.flatnonzero(np.isfinite(amount))
            bottom = known[np.lexsort((symbols[known], amount[known]))[:len(symbols) // 5]]
            keep = ~np.isin(eligible, bottom)
            eligible, score = eligible[keep], score[keep]
        ranked = symbols[eligible[np.lexsort((symbols[eligible], -score))]]
        ranks.append((tuple(map(int, ranked[:5])), frozenset(map(int, ranked[:len(ranked) // 5]))))
    return ranks


def cap_multipliers(returns):
    """Compound five known pool returns, with a -6% trigger and >-3% release."""
    scales = np.ones(len(returns))
    active = False
    for d in range(4, len(returns)):
        window = returns[d - 4:d + 1]
        if np.isfinite(window).all():
            move = round(float(np.prod(1. + window) - 1.), 12)
            if move <= -.06:
                active = True
            elif move > -.03:
                active = False
        scales[d] = .5 if active else 1.
    return scales


def model_coefficients(ret, clean):
    for horizon in HORIZONS:
        for family, models in (('HUBER_L2_REUSED', ret[str(horizon)]), ('LOGISTIC_L2', clean[str(horizon)])):
            final = {'huber_scale': None, **models['refit']}
            for row in coefficient_rows(family, horizon, final, models['fold_models']):
                yield dict(row, fold_sign_agreement_rate=row['fold_sign_agreement_n'] / 5.)
