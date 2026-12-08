"""Replay and report the frozen rank stream without fitting or changing scores."""
from collections import Counter
from csv import DictReader, DictWriter
from dataclasses import replace
from hashlib import sha256
import json
from math import isclose
from types import SimpleNamespace

import numpy as np

from account import replay_budget
from budget import ARMS, CAPITAL_RMB, PQ, risk_tape
from evaluation import score
from path_features import MODEL_FEATURES, extend_design
from pq_model import FAMILIES, daily_orders
from r07_account import BASELINE, replay_control
from r07_pipeline import compare_baseline, yearly
import whitebox_data as reader
from whitebox_features import make_features
from whitebox_model import cv_blocks, make_design
from whitebox_rounds import rosters
from whitebox_train import combine_books

ACCOUNT = 'G1_BALANCED__H10_BUF20'
FROZEN = 'PQ_70_30__TAIL_OFF'
IS = 'IS_CV_OOF'
DIAG = 'REVEALED_DIAGNOSTIC'
SCORE_FIELDS = ('split', 'arm', 'cost_bp', 'cagr', 'sharpe', 'maxdd', 'calmar',
                'top200_observed', 'top200_hit_rate', 'top200_lift', 'avg_invested',
                'ann_vol', 'corr_vs_dualcore', 'same_capital_daily_spread')
CAPACITY_FIELDS = ('split', 'arm', 'cost_bp', 'signal_date', 'scheduled_entry', 'code', 'status',
                   'capacity_state', 'reference_nav_rmb', 'adv20_rmb', 'capacity_limit_rmb',
                   'requested_notional_rmb', 'open_buy_notional_rmb', 'request_exceeds_capacity',
                   'proxy_buy_exceeds_capacity', 'capacity_coverage')


def write_csv(path, rows, fields=None):
    fields = fields or tuple(dict.fromkeys(k for row in rows for k in row))
    with path.open('x', newline='', encoding='utf-8') as stream:
        writer = DictWriter(stream, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def returns(book):
    return np.asarray([day['daily_return'] for day in book.daily])


def card(stage, board, book, benchmark, split, arm, cost):
    m = score(stage, board, book, benchmark, split, arm, cost)
    m.update(avg_invested=m['avg_invested_fraction'], ann_vol=float(returns(book).std(ddof=1) * np.sqrt(252)),
             corr_vs_dualcore=(1. if arm == BASELINE else m['corr_dualcore']),
             same_capital_daily_spread=float((returns(book) - returns(benchmark)).mean()))
    return {key: m[key] for key in SCORE_FIELDS}


def bridge(cards, path):
    with path.open(newline='', encoding='utf-8') as stream:
        reference = {(row['arm'], int(row['cost_bp'])): row for row in DictReader(stream)}
    checked = []
    for row in cards:
        if row['arm'] not in (BASELINE, PQ):
            continue
        expected = reference[(FROZEN if row['arm'] == PQ else BASELINE, row['cost_bp'])]
        for key in ('cagr', 'sharpe', 'maxdd', 'calmar', 'top200_observed',
                    'top200_hit_rate', 'top200_lift', 'avg_invested'):
            if not isclose(row[key], float(expected[key]), rel_tol=0., abs_tol=1e-10):
                raise ValueError(f'FROZEN_BASELINE_PARITY_FAILED {row["arm"]} {key} '
                                 f'{row[key]} {expected[key]}')
        checked.append(dict(arm=row['arm'], cost_bp=row['cost_bp'], matched_metrics=8))
    return checked


def capacity(split, arm, cost, book, *, amount_multiplier):
    for trade in book.trades:
        if 'capacity_state' not in trade:
            continue
        adv = trade['adv20_native']
        observed = adv is not None and amount_multiplier is not None
        adv_rmb = adv * amount_multiplier if observed else None
        limit = adv_rmb * .001 if observed else None
        requested = trade['pre_micro_budget'] / trade['signal_nav'] * CAPITAL_RMB
        buy = trade['entry_notional'] / trade['signal_nav'] * CAPITAL_RMB
        yield dict(split=split, arm=arm, cost_bp=cost, signal_date=trade['signal_date'],
                   scheduled_entry=trade['scheduled_entry'], code=trade['code'], status=trade['status'],
                   capacity_state=trade['capacity_state'], reference_nav_rmb=CAPITAL_RMB,
                   adv20_rmb=adv_rmb, capacity_limit_rmb=limit, requested_notional_rmb=requested,
                   open_buy_notional_rmb=buy, request_exceeds_capacity=requested > limit if observed else None,
                   proxy_buy_exceeds_capacity=buy > limit if observed else None,
                   capacity_coverage='OBSERVED' if observed else 'UNVERIFIED_ADV_OR_AMOUNT_UNIT')


def lagged_risk(market, d):
    if d < 0:
        return dict(amount_ratio=None, micro_width5=None, micro_relative5=None,
                    ma60_width=None, width5_change=None, index_ma20_change=None)
    return dict(amount_ratio=market.amount_ratio[d], micro_width5=market.micro_width5[d],
                micro_relative5=market.micro_relative5[d], ma60_width=market.ma60_width[d],
                width5_change=market.width5_change[d], index_ma20_change=market.index_slope[d])


def daily_spread(stage, all_books, market, costs):
    index = {str(stage.tape.days[d]): d for d in range(stage.start, stage.stop)}
    for cost in costs:
        dual, frozen = (all_books[(arm, cost)] for arm in (BASELINE, PQ))
        for (arm, book_cost), book in all_books.items():
            if book_cost != cost:
                continue
            rejects = Counter(t['scheduled_entry'] for t in book.trades if t['status'].startswith('REJECT_'))
            for day, control, pq in zip(book.daily, dual.daily, frozen.daily, strict=True):
                date = day['trade_date']
                if date != control['trade_date'] or date != pq['trade_date']:
                    raise ValueError('SAME_CAPITAL_AXIS_MISMATCH')
                market_values = lagged_risk(market, index[date]-1 if index[date] > stage.start else -1)
                state = day.get('budget_state', 'FROZEN')
                yield dict(trade_date=date, split=DIAG, arm=arm, cost_bp=cost, nav_v2=day['nav'],
                           nav_dualcore=control['nav'], nav_frozen_pq=pq['nav'],
                           nav_spread_vs_dualcore=day['nav']-control['nav'],
                           nav_spread_vs_frozen_pq=day['nav']-pq['nav'],
                           daily_return_v2=day['daily_return'], daily_return_dualcore=control['daily_return'],
                           daily_return_frozen_pq=pq['daily_return'],
                           same_capital_daily_spread=day['daily_return']-control['daily_return'],
                           spread_vs_frozen_pq=day['daily_return']-pq['daily_return'],
                           budget_multiplier=day.get('budget_multiplier', 1.), budget_state=state,
                           signal_date=day.get('signal_date'), sigma20=day.get('sigma20'),
                           effective_new_ticket_fraction=day.get('effective_new_ticket_fraction'),
                           rejected_open=rejects[date],
                           blocked_exit=sum(day.get(key, 0) for key in
                                            ('blocked_expiry_lots', 'blocked_cap_lots', 'micro_blocked_lots')),
                           micro_open_fraction=day.get('micro_open_fraction'),
                           micro_trim_fraction=day.get('micro_trim_fraction'),
                           micro_residual_fraction=day.get('micro_residual_fraction'),
                           invested=day['holdings_value'] / (day['holdings_value'] + day['cash']),
                           coverage_status='MISSING' if 'MISSING' in state else 'AVAILABLE',
                           **{key: float(value) if value is not None and np.isfinite(value) else None
                              for key, value in market_values.items()})


def stress(slices):
    for (arm, cost), rows in slices.items():
        for year in (2024, 2026):
            one_year = [r for r in rows if r['trade_date'].startswith(str(year))]
            if not one_year:
                continue
            year_initial = one_year[0]['nav_v2'] / (1. + one_year[0]['daily_return_v2'])
            nav = np.r_[year_initial, [r['nav_v2'] for r in one_year]]
            close_dd = nav / np.maximum.accumulate(nav) - 1.
            trough_pos = int(close_dd.argmin())
            peak_pos = int(nav[:trough_pos + 1].argmax())
            for bucket, part in [('ALL_YEAR', one_year), ('PEAK_TO_TROUGH', one_year[peak_pos:trough_pos])]:
                if not part:
                    continue
                by_state = {state: [r for r in part if r['budget_state'] == state]
                            for state in sorted({r['budget_state'] for r in part})}
                for state, group in [('ALL', part), *by_state.items()]:
                    yield dict(split=DIAG, arm=arm, cost_bp=cost, year=year, row_type='STRESS_ATTRIBUTION',
                               bucket=bucket, budget_state=state, sessions=len(group),
                               peak_date=one_year[peak_pos-1]['trade_date'] if peak_pos else 'PRE_YEAR_CLOSE',
                               trough_date=one_year[trough_pos-1]['trade_date'] if trough_pos else 'PRE_YEAR_CLOSE',
                               maxdd=float(close_dd[trough_pos]),
                               annual_return=float(nav[-1] / year_initial - 1.) if bucket == 'ALL_YEAR' else None,
                               mean_daily_spread_vs_dualcore=float(np.mean([r['same_capital_daily_spread'] for r in group])),
                               mean_daily_spread_vs_pq=float(np.mean([r['spread_vs_frozen_pq'] for r in group])),
                               avg_invested_fraction=float(np.mean([r['invested'] for r in group])),
                               avg_budget_multiplier=float(np.mean([r['budget_multiplier'] for r in group])),
                               blocked_exit_events=sum(r['blocked_exit'] for r in group),
                               rejected_open=sum(r['rejected_open'] for r in group),
                               max_micro_residual=max(r['micro_residual_fraction'] or 0. for r in group))


def execute(manifest, out, phase, frozen, reference, selected, emit, *, amount_multiplier):
    diag = phase == 'oos'
    stage = reader.read_stage(manifest, phase=phase)
    split = DIAG if diag else IS
    costs = (60, 40) if diag else (60,)
    arms = (PQ, selected) if diag else tuple(ARMS)
    bounds = [(stage.start, stage.stop)] if diag or phase == 'smoke' else cv_blocks(stage.start, stage.stop)
    features = make_features(stage)
    # Also materialize the same market-state columns for the locked stress attribution.
    market = risk_tape(stage, features['AMT20_PCT'], liquidity=True)
    base = make_design(stage, features)
    del features
    design = extend_design(stage, base)
    del base
    if tuple(frozen['features']) != tuple(MODEL_FEATURES) or design.matrix.shape[1] != 39:
        raise ValueError('R09_FEATURE_SCHEMA_CHANGED')
    weights = [[frozen['models'][family]['refit' if diag else 'fold_models'] for family in FAMILIES]]
    if not diag:
        weights = list(zip(*weights[0], strict=True))[:len(bounds)]
    ranks = [daily_orders(stage, design, a, b, w, FROZEN)[0]
             for (a, b), w in zip(bounds, weights, strict=True)]
    del design
    ranks_hash = sha256()
    for fold in ranks:
        for picks, buffer in fold:
            ranks_hash.update(json.dumps([picks, sorted(buffer)], separators=(',', ':')).encode() + b'\n')
    emit('FROZEN_RANKS_READY', sessions=stage.stop-stage.start, rank_stream_sha256=ranks_hash.hexdigest())
    if phase == 'smoke':
        fold = stage
        orig = replay_control(fold, ACCOUNT, 60, ranks[0])
        neutral = replay_budget(fold, PQ, 60, ranks[0], market)
        validate_neutral(orig, neutral)
        return dict(status='PASS', sessions=len(orig.daily), rank_sha256=ranks_hash.hexdigest())
    _, incumbent, roster_weights = rosters(stage)
    folds = [(replace(stage, start=a, stop=b), incumbent[a-stage.start:b-stage.start],
              roster_weights[a-stage.start:b-stage.start]) for a, b in bounds]
    board = SimpleNamespace(strict=np.stack([reader.board(stage, day, strict=True)
                                             for day in range(stage.start, stage.stop)]))
    cards, years, capacity_rows = [], [], []
    books = {}
    for cost in costs:
        dual = combine_books([compare_baseline(fold, plan, weight, cost) for fold, plan, weight in folds])
        books[(BASELINE, cost)] = dual
        bridge_cards = [card(stage, board, dual, dual, split, BASELINE, cost)]
        if diag:
            cards.extend(bridge_cards)
            years.extend(dict(row_type='ANNUAL', **row) for row in yearly(dual, dual, split, BASELINE, cost))
        for arm in arms:
            runs = []
            for (fold, _, _), order in zip(folds, ranks, strict=True):
                if arm == PQ:
                    baseline = replay_control(fold, ACCOUNT, cost, order)
                    validate_neutral(baseline, replay_budget(fold, PQ, cost, order, market))
                    runs.append(baseline)
                else:
                    runs.append(replay_budget(fold, arm, cost, order, market))
            book = combine_books(runs)
            books[(arm, cost)] = book
            row = card(stage, board, book, dual, split, arm, cost)
            cards.append(row)
            if arm == PQ:
                bridge_cards.append(row)
            if diag:
                years.extend(dict(row_type='ANNUAL', **item) for item in yearly(book, dual, split, arm, cost))
            if arm.startswith('V2_LIQ'):
                capacity_rows.extend(capacity(split, arm, cost, book, amount_multiplier=amount_multiplier))
            emit('ACCOUNT_DONE', arm=arm, cost_bp=cost, sharpe=row['sharpe'], maxdd=row['maxdd'])
        emit('R09_ACCOUNT_BRIDGE_PASS', comparisons=bridge(bridge_cards, reference))
    write_csv(out / 'score.csv', cards, SCORE_FIELDS)
    write_csv(out / 'capacity.csv', capacity_rows, CAPACITY_FIELDS)
    if diag:
        spreads = list(daily_spread(stage, books, market, costs))
        grouped = {(arm, cost): [r for r in spreads if r['arm'] == arm and r['cost_bp'] == cost]
                   for arm, cost in books}
        years.extend(stress(grouped))
        write_csv(out / 'daily.csv', spreads)
        write_csv(out / 'annual.csv', years)
    return dict(cards=cards, rank_sha256=ranks_hash.hexdigest(), capacity_rows=len(capacity_rows),
                sessions=stage.stop-stage.start, folds=[(str(stage.tape.days[a]), str(stage.tape.days[b-1]))
                                                      for a, b in bounds])


def validate_neutral(original, neutral):
    for old, new in zip(original.daily, neutral.daily, strict=True):
        if any(value != new[key] for key, value in old.items() if key != 'arm'):
            raise ValueError(f'BUDGET_NEUTRAL_DAILY_MISMATCH {old["trade_date"]}')
    for old, new in zip(original.trades, neutral.trades, strict=True):
        if any(value != new[key] for key, value in old.items() if key != 'arm'):
            raise ValueError('BUDGET_NEUTRAL_LOT_MISMATCH')
