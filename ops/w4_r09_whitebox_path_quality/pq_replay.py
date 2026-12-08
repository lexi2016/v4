"""Frozen R09 selector and one-tape, two-cost, strict next-open account comparison."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np

from evaluation import attribution, passes, score
from path_features import extend_design
from pq_model import FAMILIES, GRID, coefficients, daily_orders, learn
from r07_account import BASELINE, replay_control
from r07_pipeline import IS_BRIDGE, OOS_BRIDGE, bridge, compare_baseline, yearly
from signals import daily_ranks
from whitebox_features import make_features
from whitebox_model import cv_blocks, make_design
from whitebox_rounds import rosters, write_rows
from whitebox_train import combine_books
import whitebox_data as reader

R07 = 'R07_W_100_0'
R08 = 'R08_W_70_30'
CONTROLS = (BASELINE, R07, R08)
ACCOUNT = 'G1_BALANCED__H10_BUF20'
IS_SPLIT = 'IS_CV_OOF'
OOS_SPLIT = 'REVEALED_DEV_OOT_2022_2026'
SCORE = 'WB_PQ_SCORECARD_IS_OOS.csv'
ATTR = 'TOP200_HIT_VS_MISS_ATTRIBUTION.csv'
ANNUAL = 'ANNUAL_RETURNS_IS_OOS.csv'
COEFS = 'WB_PQ_COEFFICIENTS.csv'
LATEST = 'LATEST_DAY_TOP10_BREAKDOWN.csv'


def freeze(cards):
    candidates = {row['arm']: row for row in cards if row['arm'] in GRID}
    if set(candidates) != set(GRID) or len(cards) != len(GRID) + len(CONTROLS):
        raise ValueError('R09_IS_GRID_NOT_EXACT')
    eligible = sorted(arm for arm, card in candidates.items() if passes(card))

    def key(arm):
        card = candidates[arm]
        return tuple(card[field] if card[field] is not None else -np.inf
                     for field in ('sharpe', 'calmar', 'top200_lift'))

    choice = max(eligible, key=key) if eligible else None
    diagnostic = choice or max(sorted(candidates), key=key)
    return dict(decision='SELECT_WHITEBOX_PATH_QUALITY' if choice else 'RETAIN_V4_DUALCORE',
                selected_arm=choice, account_arm=choice or BASELINE, latest_pool_arm=diagnostic,
                latest_pool_role='FROZEN_CANDIDATE' if choice else 'IS_RANKED_DIAGNOSTIC_ONLY',
                passing_arms=eligible, selection_sample=IS_SPLIT, rank_priority=['sharpe','calmar','top200_lift'])


def choose_weights(bundle, oos):
    return [bundle['refit']] if oos else bundle['fold_models']


def account_books(folds, ranks, costs):
    for cost in costs:
        yield cost, combine_books([replay_control(fold, ACCOUNT, cost, order)
                                   for (fold, _, _), order in zip(folds, ranks, strict=True)])


def execute(manifest, out, phase, ret_h10, r08_h10, emit, *, lock=None):
    oos = phase == 'oos'
    stage = reader.read_stage(manifest, phase=phase)
    split = OOS_SPLIT if oos else IS_SPLIT
    _, incumbent, weights = rosters(stage)
    bounds = [(stage.start, stage.stop)] if oos else cv_blocks(stage.start, stage.stop)
    folds = [(replace(stage, start=begin, stop=end), incumbent[begin-stage.start:end-stage.start],
              weights[begin-stage.start:end-stage.start]) for begin, end in bounds]
    costs = [60, 40] if oos else [60]
    bases = {cost: combine_books([compare_baseline(fold, plan, weight, cost)
                                  for fold, plan, weight in folds]) for cost in costs}
    baseline_bridge = bridge(bases[60], OOS_BRIDGE if oos else IS_BRIDGE)
    emit('BASELINE_BRIDGE_PASS', deltas=baseline_bridge)
    price = make_features(stage)
    base = make_design(stage, price)
    del price
    design = extend_design(stage, base)
    emit('PATH_DESIGN_READY', rows=len(design.day), eligible=int(design.complete['PATH_QUALITY'].sum()),
         feature_count=design.matrix.shape[1])
    models = lock['models'] if oos else learn(stage, design, bounds, emit)
    if not oos:
        write_rows(out / COEFS, list(coefficients(models)))

    board = SimpleNamespace(strict=np.stack([reader.board(stage, day, strict=True)
                                             for day in range(stage.start, stage.stop)]))
    cards, attrs, years = [], [], []

    def add(arm, cost, account):
        row = score(stage, board, account, bases[cost], split, arm, cost)
        row.update(turnover=row['annualized_two_way_turnover'], avg_invested=row['avg_invested_fraction'])
        cards.append(row)
        years.extend(yearly(account, bases[cost], split, arm, cost))
        attrs.extend(dict(split=split, arm=arm, cost_bp=cost, **record)
                     for record in attribution(stage, board, account.trades))
        emit('ACCOUNT_DONE', arm=arm, cost_bp=cost, sharpe=row['sharpe'], lift=row['top200_lift'])

    for cost, account in bases.items():
        add(BASELINE, cost, account)
    old_return, old_clean = (choose_weights(bundle, oos) for bundle in (ret_h10, r08_h10))
    for arm, weight in ((R07, 1.), (R08, .7)):
        ranks = [daily_ranks(base, begin, end, rm, cm, None, weight, 'F0_BASE')
                 for (begin, end), rm, cm in zip(bounds, old_return, old_clean, strict=True)]
        for cost, account in account_books(folds, ranks, costs):
            add(arm, cost, account)
    del base
    variants = zip(*(choose_weights(models[family], oos) for family in FAMILIES), strict=True)
    weights_by_fold = tuple(variants)
    arms = GRID if not oos else ([lock['selection']['selected_arm']] if lock['selection']['selected_arm'] else [])
    for arm in arms:
        ranks = [daily_orders(stage, design, begin, end, frozen, arm)[0]
                 for (begin, end), frozen in zip(bounds, weights_by_fold, strict=True)]
        for cost, account in account_books(folds, ranks, costs):
            add(arm, cost, account)

    choice = lock['selection'] if oos else freeze(cards)
    if oos:
        _, latest = daily_orders(stage, design, stage.stop - 1, stage.stop, weights_by_fold[0],
                                 choice['latest_pool_arm'], capture_latest=True)
        if len(latest) != 10:
            raise ValueError('OOS_LAST_DAY_TOP10_INCOMPLETE')
        for row in latest:
            row['pool_role'] = choice['latest_pool_role']
            row['entry_status'] = 'D_CLOSE_RESEARCH_RANK_ONLY'
        write_rows(out / LATEST, latest)
    for row in cards:
        row['IS_gate_pass'] = row['arm'] in choice['passing_arms']
        row['IS_selected'] = row['arm'] == choice['selected_arm']
    write_rows(out / SCORE, cards)
    write_rows(out / ATTR, attrs)
    write_rows(out / ANNUAL, years)
    return dict(selection=choice, models=models, baseline_bridge=baseline_bridge,
                first=str(stage.tape.days[stage.start]), last=str(stage.tape.days[stage.stop - 1]),
                sessions=stage.stop-stage.start, costs_bp=costs,
                date_bounds=[dict(first=str(stage.tape.days[a]), last=str(stage.tape.days[b-1])) for a,b in bounds],
                score_rows=len(cards), attribution_rows=len(attrs), annual_rows=len(years))
