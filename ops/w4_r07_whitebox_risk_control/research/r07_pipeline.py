"""Apply the frozen folds and rank rule, then compare the nine risk controls."""

from dataclasses import replace
from math import isfinite

import numpy as np

import whitebox_data as inputs
from whitebox_account import annual, replay, stats
from whitebox_features import make_features
from whitebox_model import PRICE_FEATURES, make_design
from whitebox_rounds import rosters, write_rows
from whitebox_train import combine_books, cv_blocks

from r07_account import AUDIT_COUNTS, BASELINE, BLEND, GRID, blend, replay_control

MODEL = 'WB_PRICE_ONLY_H10'
IS_SPLIT = 'IS_CV_OOF'
OOS_SPLIT = 'REVEALED_DEV_OOT_2022_2026'
SCORECARD = 'WB_RISK_CONTROL_SCORECARD_IS_OOS.csv'
ANNUAL = 'ANNUAL_RETURNS_IS_OOS.csv'
LEDGER = 'TRIAL_LEDGER.json'
RESIDUALS = 'CAP_OPEN_RESIDUALS.json'
RECEIPT = 'STAGE_RECEIPT.json'
IS_BRIDGE = {'sessions': 3407, 'cagr': 0.036353921038430936, 'sharpe': 0.29441508340517786, 'maxdd': -0.5286589617488354}
OOS_BRIDGE = {'cagr': 0.06913085798251872, 'sharpe': 0.5754302447981069, 'maxdd': -0.16071060342591115}
BRIDGE_TOLERANCE = 1e-10
DRAWDOWN_TOLERANCE = .03


def log(event, **details):
    print({'event': event, **details}, flush=True)


def ranked_days(design, model, start, stop):
    """Match R06's ordering; keep only the top five and the full-pool top-20% membership."""
    feature_count = len(model['features'])
    adjusted = np.asarray(model['coefficient']) / model['scale']
    center = np.asarray(model['center'])
    complete = design.complete[model['track']]
    bounds = np.searchsorted(design.day, np.arange(start, stop + 1))
    boards = []
    coverage = []
    for left, right in zip(bounds[:-1], bounds[1:], strict=True):
        eligible = np.flatnonzero(complete[left:right]) + left
        values = design.matrix[eligible, :feature_count]
        scores = (np.where(np.isfinite(values), values, center) - center) @ adjusted
        order = np.lexsort((design.symbol[eligible], -scores))
        ordered = design.symbol[eligible[order]]
        boards.append((tuple(map(int, ordered[:5])), frozenset(map(int, ordered[:len(ordered) // 5]))))
        coverage.append(len(ordered))
    return tuple(boards), coverage


def validate_checkpoint(checkpoint, prior_lock):
    models = checkpoint['fold_models']
    refit = checkpoint['refit']
    if (checkpoint['arm'] != MODEL or len(models) != 5
            or checkpoint['trial_ids'] != [*(f'{MODEL}/FOLD_{i}' for i in range(1, 6)), f'{MODEL}/REFIT']
            or refit != prior_lock['IS_rules']['models'][MODEL]
            or checkpoint['fit_model_sha256'] != inputs.canonical_hash(refit)):
        raise ValueError('FROZEN_PRICE_H10_CHECKPOINT_CONTRACT_FAILED')
    for model in (*models, refit):
        if (tuple(model['features']) != PRICE_FEATURES or model['track'] != 'WB_PRICE_ONLY'
                or not isfinite(model['intercept']) or not isfinite(model['huber_scale'])
                or model['huber_scale'] <= 0.):
            raise ValueError('FROZEN_PRICE_H10_FEATURES_INVALID')
        for key in ('coefficient', 'center', 'scale'):
            values = np.asarray(model[key], dtype=float)
            if (values.shape != (len(PRICE_FEATURES),) or not np.isfinite(values).all()
                    or (key == 'scale' and not (values > 0).all())):
                raise ValueError(f'FROZEN_PRICE_H10_VECTOR_INVALID {key}')
    return checkpoint


def rank_key(card):
    return tuple(card[key] if card[key] is not None and isfinite(card[key]) else -np.inf
                 for key in ('sharpe', 'calmar', 'p5'))


def selection(cards):
    baseline = cards[BASELINE]
    threshold = baseline['maxdd'] - DRAWDOWN_TOLERANCE
    passing_dd = [arm for arm in sorted(GRID) if cards[arm]['maxdd'] >= threshold]
    passing = [arm for arm in passing_dd if rank_key(cards[arm])[0] > baseline['sharpe']]
    pool = passing or passing_dd or sorted(GRID)
    chosen = max(pool, key=lambda arm: rank_key(cards[arm]))
    return {'verdict': 'WB_RC_SELECTED' if passing else 'RETAIN_V4_DUALCORE',
            'selected_arm': chosen if passing else None, 'blend_whitebox_arm': chosen,
            'selection_sample': IS_SPLIT, 'cost_bp': 60, 'passing_arms': passing,
            'drawdown_threshold': threshold, 'baseline_sharpe': baseline['sharpe'],
            'blend_reason': 'IS_PROMOTED' if passing else 'IS_DRAWDOWN_QUALIFIED_FALLBACK'
            if passing_dd else 'IS_SHARPE_DIAGNOSTIC_FALLBACK'}


def compare_baseline(stage, plan, weights, cost):
    return replay(stage, BASELINE, cost, plan, ('B1', 'PFT'), (10, 5), reference='W2', weights=weights)


def bridge(book, oracle):
    cards = stats(book)
    differences = {key: cards[key] - expected for key, expected in oracle.items()}
    if any(not isfinite(delta) or abs(delta) > BRIDGE_TOLERANCE for delta in differences.values()):
        raise ValueError(f'BASELINE_BRIDGE_FAILED {differences}')
    return differences


def invested(book):
    return float(np.mean([day['holdings_value'] / (day['holdings_value'] + day['cash'])
                          for day in book.daily]))


def score(book, baseline, split, arm, cost):
    if any(a['trade_date'] != b['trade_date'] for a, b in zip(book.daily, baseline.daily, strict=True)):
        raise ValueError('COMPARISON_DATE_MISMATCH')
    data = dict(split=split, arm=arm, cost_bp=cost, **stats(book, baseline=baseline),
                avg_invested_fraction=invested(book))
    if arm in GRID:
        data.update({key: sum(row[key] for row in book.daily) for key in AUDIT_COUNTS})
        data['max_open_cap_residual_fraction'] = max(row['open_cap_residual_fraction'] for row in book.daily)
    return data


def yearly(book, baseline, split, arm, cost):
    base_years = {row['year']: row for row in annual(baseline)}
    for row in annual(book):
        year = row['year']
        prefix = str(year)
        days = [item for item in book.daily if item['trade_date'].startswith(prefix)]
        trades = [trade for trade in book.trades if (trade['exit_date'] or '').startswith(prefix)]
        yield dict(split=split, arm=arm, cost_bp=cost, **row,
                   annualized_two_way_turnover=row['turnover'] * 252 / row['sessions'],
                   avg_invested_fraction=float(np.mean([
                       item['holdings_value'] / (item['holdings_value'] + item['cash']) for item in days])),
                   p5=float(np.quantile([trade['net_return'] for trade in trades], .05)) if trades else None,
                   closed_trades=len(trades),
                   annual_return_vs_dualcore=row['annual_return'] - base_years[year]['annual_return'])


def analyze(manifest, out, phase, checkpoint, frozen=None):
    is_phase = phase == 'is'
    split = IS_SPLIT if is_phase else OOS_SPLIT
    stage = inputs.read_stage(manifest, phase=phase)
    _, incumbent, weights = rosters(stage)
    bounds = cv_blocks(stage.start, stage.stop) if is_phase else [(stage.start, stage.stop)]
    models = checkpoint['fold_models'] if is_phase else [checkpoint['refit']]
    folds = []
    for i, (left, right) in enumerate(bounds, 1):
        offset = slice(left - stage.start, right - stage.start)
        folds.append((replace(stage, start=left, stop=right), incumbent[offset], weights[offset]))
        log('account_fold_bound', fold=i, first=str(stage.tape.days[left]), last=str(stage.tape.days[right - 1]))
    baseline_60 = [compare_baseline(fold, plan, weight, 60) for fold, plan, weight in folds]
    deltas = bridge(combine_books(baseline_60), IS_BRIDGE if is_phase else OOS_BRIDGE)
    log('baseline_bridge_pass', split=split, deltas=deltas)
    features = make_features(stage)
    design = make_design(stage, features)
    del features
    rankings, coverage = [], []
    for i, ((left, right), model) in enumerate(zip(bounds, models, strict=True), 1):
        ranks, counts = ranked_days(design, model, left, right)
        rankings.append(ranks)
        coverage.append({'fold': i, 'sessions': len(counts), 'ranked_stock_days': sum(counts),
                         'min_daily_qualified': min(counts), 'empty_rank_days': counts.count(0),
                         'first': str(stage.tape.days[left]), 'last': str(stage.tape.days[right - 1]),
                         'model_sha256': inputs.canonical_hash(model)})
    del design
    log('frozen_scores_ready', split=split, folds=coverage)

    scorecard, annual_returns, residuals = [], [], []
    chosen = frozen
    costs = (60,) if is_phase else (60, 40)
    for cost in costs:
        baseline_folds = (baseline_60 if cost == 60 else
                          [compare_baseline(fold, plan, weight, cost) for fold, plan, weight in folds])
        baseline = combine_books(baseline_folds)
        cards = {BASELINE: score(baseline, baseline, split, BASELINE, cost)}
        annual_returns.extend(yearly(baseline, baseline, split, BASELINE, cost))
        # Keep only daily summaries per arm; release other arms' trade journals after scoring.
        chosen_folds = None
        current_lead = None
        for arm in sorted(GRID):
            arm_folds = [replay_control(fold, arm, cost, ranks)
                         for (fold, _, _), ranks in zip(folds, rankings, strict=True)]
            book = combine_books(arm_folds)
            cards[arm] = score(book, baseline, split, arm, cost)
            annual_returns.extend(yearly(book, baseline, split, arm, cost))
            residuals.extend(dict(split=split, arm=arm, cost_bp=cost, trade_date=row['trade_date'],
                                  cap=row['open_exposure_cap'], fraction=row['open_invested_fraction'],
                                  residual_fraction=row['open_cap_residual_fraction'],
                                  blocked_expiry_lots=row['blocked_expiry_lots'],
                                  blocked_cap_lots=row['blocked_cap_lots'])
                             for row in book.daily if row['cap_breach_opens'])
            # An arm can only be displaced by a better candidate in the IS priority ladder.
            if is_phase:
                value = cards[arm]
                dd_pass = value['maxdd'] >= cards[BASELINE]['maxdd'] - DRAWDOWN_TOLERANCE
                trial_rank = (dd_pass, *rank_key(value))
                if current_lead is None or trial_rank > current_lead:
                    chosen_folds, current_lead = arm_folds, trial_rank
                    current_arm = arm
            elif arm == chosen['blend_whitebox_arm']:
                chosen_folds = arm_folds
                current_arm = arm
            log('risk_control_completed', split=split, arm=arm, cost_bp=cost,
                sharpe=cards[arm]['sharpe'], maxdd=cards[arm]['maxdd'])
        if is_phase:
            chosen = selection(cards)
        if chosen_folds is None or current_arm != chosen['blend_whitebox_arm']:
            raise ValueError('BLEND_FROZEN_CANDIDATE_BOOK_MISMATCH')
        combo = combine_books([blend(left, right) for left, right in zip(chosen_folds, baseline_folds, strict=True)])
        cards[BLEND] = score(combo, baseline, split, BLEND, cost)
        annual_returns.extend(yearly(combo, baseline, split, BLEND, cost))
        for arm, data in cards.items():
            data.update(IS_gate_pass=arm in chosen['passing_arms'] if is_phase and arm in GRID else None,
                        IS_selected=arm == chosen['selected_arm'],
                        blend_whitebox_arm=chosen['blend_whitebox_arm'] if arm == BLEND else None)
            scorecard.append(data)

    write_rows(out / SCORECARD, scorecard)
    write_rows(out / ANNUAL, annual_returns)
    inputs.write_json(out / RESIDUALS, {'events': residuals, 'count': len(residuals)})
    inputs.write_json(out / LEDGER, {'split': split, 'FIT': 0, 'costs_bp': list(costs),
                                      'grid_trials': 9, 'fixed_blend_trials': 1, 'baseline_separate': BASELINE,
                                      'trials': [{'trial_id': arm, 'gating': GRID[arm][0],
                                                  'duration': GRID[arm][1]}
                                                 for arm in GRID] + [
                                                     {'trial_id': BLEND, 'whitebox_arm': chosen['blend_whitebox_arm'],
                                                      'starting_cash_fractions': [.5, .5]}],
                                      'frozen_selection': chosen})
    names = (SCORECARD, ANNUAL, RESIDUALS, LEDGER)
    outputs = {name: {'sha256': inputs.digest(out / name), 'bytes': (out / name).stat().st_size} for name in names}
    return {'split': split, 'FIT': 0, 'selection': chosen, 'folds_and_ranks': coverage, 'outputs': outputs,
            'baseline_60_bridge_deltas': deltas, 'scorecard_rows': len(scorecard),
            'annual_rows': len(annual_returns), 'cap_open_residual_events': len(residuals)}
