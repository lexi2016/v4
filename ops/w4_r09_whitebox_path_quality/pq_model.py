"""Fit the three registered linear H10 models and produce causal ranks."""

import numpy as np
from scipy.special import expit

from path_features import MODEL_FEATURES, PATH_FEATURES
from signals import clean_labels, cross_section, fit_logistic
from whitebox_model import GRAD_LIMIT, coefficient_rows, make_labels, numerical_huber, purged_days

HORIZON = 10
RETURN = 'WB_RET_PQ_H10'
CLEAN = 'WB_TOP200_PQ_H10'
TAIL = 'WB_LEFT_TAIL_PQ_H10'
FAMILIES = (RETURN, CLEAN, TAIL)
GRID = {f'PQ_{tag}__{filter_name}': (weight, filtered)
        for tag, weight in (('100_0', 1.), ('70_30', .7), ('50_50', .5))
        for filter_name, filtered in (('TAIL_OFF', False), ('TAIL_FILTER20', True))}


def left_tail_labels(stage, design):
    """Measure a D+1 entry through the session before the scheduled H10 opening exit."""
    target = np.full(len(design.day), np.nan, dtype=np.float32)
    offsets = np.searchsorted(design.day, np.arange(stage.start, stage.stop + 1))
    tape = stage.tape
    for local, d in enumerate(range(stage.start, stage.stop - HORIZON - 1)):
        entry, exit_ = d + 1, d + HORIZON + 1
        left, right = offsets[local:local + 2]
        codes = design.symbol[left:right]
        opening = tape.open[entry, codes]
        valid = ~(stage.missing[entry, codes] | stage.entry_blocked[entry, codes]
                  | stage.entry_unknown[entry, codes]) & np.isfinite(opening) & (opening > 0.)
        rows = np.flatnonzero(valid)
        codes, opening = codes[rows], opening[rows]
        lows = tape.low[entry:exit_, codes]
        observed = np.isfinite(lows) & (lows > 0.) & ~stage.missing[entry:exit_, codes]
        breached = (observed & (lows <= .90 * opening)).any(axis=0)
        target[left + rows] = np.where(breached, 1., np.where(observed.all(axis=0), 0., np.nan))
    return target


def huber_fit(design, target, rows, on_start):
    x = np.array(design.matrix[rows, :], dtype=np.float64, order='F')
    y = target[rows]
    center, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale == 0.] = 1.
    x -= center
    x /= scale
    on_start(len(rows), None)
    result, gradient = numerical_huber(x, y)
    if not result.success or not np.isfinite(gradient) or gradient > GRAD_LIMIT:
        raise ArithmeticError(f'HUBER_CONVERGENCE_FAILED {result.message} gradient={gradient}')
    return dict(track='PATH_QUALITY', features=list(MODEL_FEATURES), center=center.tolist(),
                scale=scale.tolist(), coefficient=result.x[:-2].tolist(), intercept=float(result.x[-2]),
                huber_scale=float(result.x[-1]), iterations=int(result.nit),
                max_abs_gradient=gradient, observations=len(rows))


def learn(stage, design, bounds, record):
    returns, _ = make_labels(stage, design, HORIZON)
    targets = {RETURN: returns, CLEAN: clean_labels(stage, design, HORIZON),
               TAIL: left_tail_labels(stage, design)}
    bundles = {}
    complete = design.complete['PATH_QUALITY']
    for family, target in targets.items():
        eligible = complete & np.isfinite(target)
        weights = []
        for fold, block in enumerate([*bounds, None], 1):
            tag = f'{family}/' + ('REFIT' if block is None else f'FOLD_{fold}')
            rows = np.flatnonzero(eligible if block is None else
                                 eligible & purged_days(design.day, HORIZON, block))
            def on_start(n, positive):
                record(tag, 'FIT_STARTED', observations=n, positive=positive, family=family)

            if family == RETURN:
                weight = huber_fit(design, target, rows, on_start)
            else:
                weight = fit_logistic(design, target, rows, on_start, features=MODEL_FEATURES)
                weight['track'] = 'PATH_QUALITY'
            record(tag, 'FIT_FINISHED', iterations=weight['iterations'],
                   gradient=weight['max_abs_gradient'], family=family)
            weights.append(weight)
        bundles[family] = {'fold_models': weights[:-1], 'refit': weights[-1]}
    return bundles


def coefficients(bundles):
    for family, models in bundles.items():
        final = {'huber_scale': None, **models['refit']}
        for row in coefficient_rows(family, HORIZON, final, models['fold_models']):
            yield dict(row, fold_sign_agreement_rate=row['fold_sign_agreement_n'] / 5.,
                       feature_group='PATH_QUALITY' if row['feature'] in PATH_FEATURES else 'R06_PRICE_ONLY',
                       family='HUBER_L2' if family == RETURN else 'LOGISTIC_L2')


def model_values(x, models):
    center = np.array([p['center'] for p in models])
    adjusted = np.array([np.asarray(p['coefficient']) / p['scale'] for p in models])
    intercept = np.array([p['intercept'] for p in models])
    return x @ adjusted.T - np.einsum('ij,ij->i', center, adjusted) + intercept, center, adjusted


def daily_orders(stage, design, start, stop, models, arm, *, capture_latest=False):
    weight, filtered = GRID[arm]
    offsets = np.searchsorted(design.day, np.arange(start, stop + 1))
    complete = design.complete['PATH_QUALITY']
    ranks, latest = [], []
    for d, left, right in zip(range(start, stop), offsets[:-1], offsets[1:], strict=True):
        rows = left + np.flatnonzero(complete[left:right])
        codes = design.symbol[rows]
        x = design.matrix[rows].astype(np.float64)
        preds, center, adjusted = model_values(x, models)
        z_ret = cross_section(preds[:, 0])
        p_top = expit(preds[:, 1])
        z_top = cross_section(p_top)
        p_tail = expit(preds[:, 2])
        score = weight * z_ret + (1. - weight) * z_top
        keep = np.ones(len(rows), dtype=bool)
        if filtered:
            keep[np.lexsort((codes, -p_tail))[:len(rows) // 5]] = False
        candidate = np.flatnonzero(keep)
        ordered = candidate[np.lexsort((codes[candidate], -score[candidate]))]
        ranked = codes[ordered]
        ranks.append((tuple(map(int, ranked[:5])), frozenset(map(int, ranked[:len(ranked) // 5]))))
        if capture_latest and d == stop - 1:
            first = len(MODEL_FEATURES) - len(PATH_FEATURES)
            for rank, i in enumerate(ordered[:10], 1):
                raw = x[i, first:]
                values = dict(trade_date=str(stage.tape.days[d]), arm=arm, rank=rank,
                              code=str(stage.tape.codes[codes[i]]), score=float(score[i]),
                              predicted_h10_excess_net_return=float(preds[i, 0]), z_ret_pq=float(z_ret[i]),
                              p_clean_top200=float(p_top[i]), z_top200_pq=float(z_top[i]),
                              p_tail=float(p_tail[i]), tail_filter_applied=filtered,
                              scored_pool=len(rows), excluded_by_tail=int((~keep).sum()))
                for j, name in enumerate(PATH_FEATURES):
                    values[name] = float(raw[j])
                    contributions = (raw[j] - center[:, first+j]) * adjusted[:, first+j]
                    for model, term in zip(('ret', 'clean_logit', 'tail_logit'), contributions, strict=True):
                        values[f'{name}__{model}_term'] = float(term)
                latest.append(values)
    return ranks, latest
