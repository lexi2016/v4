"""One shared price tape, R06 Top200 measurement, and R07 strict-open books."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np

import whitebox_data as reader
from r07_account import BASELINE, replay_control
from r07_pipeline import IS_BRIDGE, OOS_BRIDGE, bridge, compare_baseline, invested, yearly
from whitebox_account import stats
from whitebox_features import make_features
from whitebox_model import cv_blocks, make_design
from whitebox_rounds import hit_parts, rosters, write_rows
from whitebox_train import combine_books

from signals import GRID, HORIZONS, cap_multipliers, clean_labels, daily_ranks, learn, model_coefficients

SCORECARD = 'WB_DUAL_SCORE_SCORECARD_IS_OOS.csv'
ATTRIBUTION = 'TOP200_HIT_VS_MISS_ATTRIBUTION.csv'
ANNUAL = 'ANNUAL_RETURNS_IS_OOS.csv'
COEFFICIENTS = 'WB_TOP200_DUAL_SCORE_COEFFICIENTS.csv'
IS_SPLIT = 'IS_CV_OOF'
OOS_SPLIT = 'REVEALED_DEV_OOT_2022_2026'
CONTROL = 'W_100_0__F0_BASE__H10_BUF20'
SHARPE_MIN = .294
DRAWDOWN_MIN = -.5587
LIFT_MIN = 1.25


def passes(card):
    return (card['sharpe'] is not None and card['sharpe'] > SHARPE_MIN
            and card['maxdd'] >= DRAWDOWN_MIN
            and card['top200_lift'] is not None and card['top200_lift'] >= LIFT_MIN)


def selection(cards):
    candidates = {row['arm']: row for row in cards if row['arm'] in GRID}
    if set(candidates) != set(GRID) or len(cards) != len(GRID) + 1:
        raise ValueError('INCOMPLETE_IS_GRID')
    passing = sorted(arm for arm, row in candidates.items() if passes(row))

    def key(arm):
        row = candidates[arm]
        return tuple(row[name] if row[name] is not None else -np.inf
                     for name in ('sharpe', 'calmar', 'top200_lift'))

    winner = max(passing, key=key) if passing else None
    return dict(verdict='SELECT_WHITEBOX_DUAL_SCORE' if winner else 'RETAIN_V4_DUALCORE',
                arm=winner, passing=passing, headline_arm=winner or BASELINE,
                oos_grid=[winner] if winner else list(GRID), selection_sample=IS_SPLIT,
                gates={'sharpe_gt': SHARPE_MIN, 'maxdd_ge': DRAWDOWN_MIN, 'top200_lift_ge': LIFT_MIN},
                tie_break='arm_id_ascending_after_sharpe_calmar_lift')


def attribution(stage, board, events):
    amounts = {'HIT': [], 'MISS': [], 'UNKNOWN': []}
    for event in events:
        if event['net_return'] is None:
            continue
        hit = board.strict[event['signal_index'] - stage.start, event['code_index']]
        cohort = 'UNKNOWN' if not np.isfinite(hit) else 'HIT' if hit == 1. else 'MISS'
        amounts[cohort].append(event['net_return'])
    for cohort, values in amounts.items():
        net = np.asarray(values)
        yield dict(cohort=cohort, closed_lots=len(net), net_return_mean=float(net.mean()) if len(net) else None,
                   net_win_rate=float((net > 0.).mean()) if len(net) else None,
                   net_p5=float(np.quantile(net, .05)) if len(net) else None)


def clean_board(stage, design, targets):
    boards = {}
    for horizon, target in targets.items():
        board = np.full((stage.stop - stage.start, len(stage.tape.codes)), np.nan, dtype=np.float32)
        board[design.day - stage.start, design.symbol] = target
        observed = np.isfinite(board).sum(axis=1)
        expected = np.divide(np.nansum(board, axis=1), observed,
                             out=np.full(len(board), np.nan), where=observed > 0)
        boards[horizon] = (board, expected)
    return boards


def clean_measure(stage, boards, events):
    observed, hits, filled = 0, 0, 0
    expected, filled_hits, filled_expected = 0., 0, 0.
    for event in events:
        if event['status'] == 'UNRESOLVED_ENTRY_BOUNDARY':
            continue
        local = event['signal_index'] - stage.start
        board, prevalence = boards[event['horizon']]
        outcome = board[local, event['code_index']]
        if not np.isfinite(outcome):
            continue
        observed += 1
        hits += int(outcome)
        expected += prevalence[local]
        if event['entry_date'] is not None:
            filled += 1
            filled_hits += int(outcome)
            filled_expected += prevalence[local]
    return dict(clean_top200_hits=hits, clean_top200_observed=observed,
                clean_top200_hit_rate=hits / observed if observed else None,
                clean_top200_expected_rate=expected / observed if observed else None,
                clean_top200_lift=hits / expected if expected else None, clean_top200_filled=filled,
                clean_top200_filled_hits=filled_hits, clean_top200_filled_expected_hits=filled_expected,
                clean_top200_filled_lift=filled_hits / filled_expected if filled_expected else None)


def score(stage, board, book, baseline, split, arm, cost):
    if [row['trade_date'] for row in book.daily] != [row['trade_date'] for row in baseline.daily]:
        raise ValueError('ACCOUNT_COMPARISON_DATE_MISMATCH')
    base = stats(book, baseline=baseline)
    base['closed_p5'] = base.pop('p5')
    base['corr_dualcore'] = base.pop('correlation_vs_dualcore')
    return dict(split=split, arm=arm, cost_bp=cost, **base, avg_invested_fraction=invested(book),
                **hit_parts(stage, board, book.trades))


def evaluate(manifest, out, phase, ret, emit, *, frozen=None):
    oos = phase == 'oos'
    split = OOS_SPLIT if oos else IS_SPLIT
    stage = reader.read_stage(manifest, phase=phase)
    _, incumbent, weights = rosters(stage)
    bounds = [(stage.start, stage.stop)] if oos else cv_blocks(stage.start, stage.stop)
    folds = []
    for left, right in bounds:
        span = slice(left - stage.start, right - stage.start)
        folds.append((replace(stage, start=left, stop=right), incumbent[span], weights[span]))
    costs = [60, 40] if oos else [60]
    benchmarks = {}
    for cost in costs:
        benchmarks[cost] = combine_books([compare_baseline(fold, plan, weight, cost)
                                         for fold, plan, weight in folds])
    baseline_bridge = bridge(benchmarks[60], OOS_BRIDGE if oos else IS_BRIDGE)
    emit('BASELINE_BRIDGE_PASS', deltas=baseline_bridge)
    features = make_features(stage)
    amount = features['AMT20']
    design = make_design(stage, features)
    del features
    emit('PRICE_DESIGN_READY', rows=len(design.day))
    targets = {h: clean_labels(stage, design, h) for h in HORIZONS}
    if oos:
        clean = frozen['clean_models']
    else:
        clean = learn(design, bounds, targets, emit)
    if not oos:
        write_rows(out / COEFFICIENTS, list(model_coefficients(ret, clean)))
    board = SimpleNamespace(strict=np.stack([reader.board(stage, d, strict=True)
                                             for d in range(stage.start, stage.stop)]))
    clean_boards = clean_board(stage, design, targets)
    del targets
    scales = cap_multipliers(stage.tape.common_pool_ew_return)
    scores, attributed, annuals = [], [], []

    def accept(book, arm, cost):
        baseline = benchmarks[cost]
        current = score(stage, board, book, baseline, split, arm, cost)
        current.update(clean_measure(stage, clean_boards, book.trades))
        scores.append(current)
        annuals.extend(yearly(book, baseline, split, arm, cost))
        attributed.extend(dict(split=split, arm=arm, cost_bp=cost, **row)
                          for row in attribution(stage, board, book.trades))
        emit('ACCOUNT_DONE', arm=arm, cost_bp=cost, sharpe=current['sharpe'],
             top200_lift=current['top200_lift'])

    for cost, book in benchmarks.items():
        accept(book, BASELINE, cost)
    arms = frozen['selection']['oos_grid'] if oos else GRID
    for arm in arms:
        weight, fuse, horizon = GRID[arm]
        models = [bundle[str(horizon)] for bundle in (ret, clean)]
        coefficients = [[bundle['refit']] if oos else bundle['fold_models'] for bundle in models]
        ranks = [daily_ranks(design, left, right, r, c, amount, weight, fuse)
                 for (left, right), r, c in zip(bounds, *coefficients, strict=True)]
        for cost in costs:
            book = combine_books([
                replay_control(fold, 'G1_BALANCED__H10_BUF20', cost, rank, hold_sessions=horizon,
                               daily_cap_scale=scales[fold.start:fold.stop] if fuse != 'F0_BASE' else None)
                for (fold, _, _), rank in zip(folds, ranks, strict=True)])
            accept(book, arm, cost)
    verdict = frozen['selection'] if oos else selection(scores)
    for row in scores:
        row['IS_gate_pass'] = row['arm'] in verdict['passing']
        row['IS_selected'] = row['arm'] == verdict['arm']
    write_rows(out / SCORECARD, scores)
    write_rows(out / ATTRIBUTION, attributed)
    write_rows(out / ANNUAL, annuals)
    return dict(selection=verdict, clean_models=clean, baseline_bridge=baseline_bridge,
                session_count=stage.stop - stage.start,
                fold_bounds=[dict(first=str(stage.tape.days[left]), last=str(stage.tape.days[right - 1]))
                             for left, right in bounds],
                fuse_half_cap_signal_days=int((scales[stage.start:stage.stop] == .5).sum()),
                score_rows=len(scores), attribution_rows=len(attributed), annual_rows=len(annuals))
