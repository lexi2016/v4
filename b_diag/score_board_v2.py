"""Attach outcomes to one explicitly approved, immutable 09:15 selection."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys

import board_dryrun as selection


BASE_SCORE = selection.PREVIOUS.with_name('score_candidates.py')
BASE_SCORE_SHA = '503c9b75eae3d6926e41d708b8eecdb9a7e0a5afeabee5c73500c22231d02434'
BASE_RECEIPT = selection.PREVIOUS.parent / 'score/outcome_receipt.json'
BASE_FREEZE_SHA = '8bf780ccc669ce4226de8c36783f7abfaa443b6d6bd6c1ce461ad6d4448ab9d2'
CSV_NAME = 'V5_128_1207_B1V2_CANDIDATES.csv'
MARK_FIELDS = ('ts_code', 'trade_date', 'market_type', 'open', 'high', 'low', 'close',
               'is_one_word_limit_up_est', 'is_limit_up_est', 'limit_up_price_est', 'price_limit_source')


def load_approved(freeze, approved_sha):
    raw = freeze.read_bytes()
    selection.require(selection.sha(raw) == approved_sha, 'REVIEWED_SELECTION_HASH_REQUIRED')
    payload = json.loads(raw)
    selection.require(payload['diagnostic'] == selection.DIAGNOSTIC and
                      payload['date'] == '2026-12-07' and payload['cutoff_cst'] == '2026-12-07T09:15:00+08:00' and
                      payload['selection_rule'] == selection.RULES and not any(payload['data_use'].values()) and
                      payload['selection_code_sha256'] == selection.sha(selection.HERE.read_bytes()) and
                      payload['auction'] == {'B2': selection.AUCTION_STATUS, 'B3': selection.AUCTION_STATUS},
                      'REVIEWED_FREEZE_SCOPE_MISMATCH')
    return payload


def load_scoring_contract():
    selection.require(selection.sha(BASE_SCORE.read_bytes()) == BASE_SCORE_SHA, 'V5127_SCORING_CONTRACT_HASH')
    sys.path.insert(0, str(BASE_SCORE.parent))
    loaded = importlib.util.spec_from_file_location('v5127_outcome_contract', BASE_SCORE)
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    return module


def compare_sets(group):
    return {row['ts_code'] for row in group}


def attach_outcomes(payload, native, paired, contract, frozen_rules, truth):
    labels = {item['theme']: item['label'] for item in payload['top6']}
    rows = []
    for row in payload['rows']:
        code = row['ts_code']
        mark = contract.describe_path(frozen_rules, native.get(code, {}), paired.get((code, 20261207), {}))
        rows.append(dict(**row, route='B1-v2', hit_jiuyan_95=code in truth,
                         mapped_theme_labels=[labels[x] for x in row['recognized_mainlines']],
                         risk_gate_after_size_pass=row['size_pass'] and row['risk_pass'],
                         a1_or_a2_uncapped=bool(row['uncapped_pool']), final_selected=bool(row['final_pool']),
                         b2_status=selection.AUCTION_STATUS, b3_status=selection.AUCTION_STATUS,
                         **mark))
    return rows


def pool_report(rows, verified_funnel, contract):
    # Selection order comes only from the approved snapshot, by point-in-time rank.
    tiers = {}
    full_hit_lists = {}
    for tier, pool_key, codes_key in (('UNCAPPED', 'uncapped_pool', 'uncapped_codes'),
                                    ('FINAL', 'final_pool', 'final_codes')):
        score = {}
        hits = {}
        combined = []
        for pool in selection.POOLS:
            group = sorted((row for row in rows if row[pool_key] == pool), key=lambda row: row['selection_rank'])
            selection.require([row['ts_code'] for row in group] == verified_funnel[codes_key][pool],
                              f'REVIEWED_{tier}_{pool}_MEMBERS_CHANGED')
            score[pool] = contract.score_metrics(group)
            hits[pool] = [contract.short_row(row) | {'rank': row['selection_rank'],
                          'd1_caps_yi': row['d1_caps_yi'], 'd1_size_basis': row['size_gate_status']}
                          for row in group if row['hit_jiuyan_95']]
            combined.extend(group)
        selection.require(len(compare_sets(combined)) == len(combined), f'{tier}_A1_A2_OVERLAP')
        score['COMBINED_DIAG_ONLY'] = contract.score_metrics(combined)
        tiers[tier] = score
        full_hit_lists[tier] = hits
    return tiers, full_hit_lists


def retention(rows):
    cuts = [('MAPPED', rows),
            ('D1_SIZE', [row for row in rows if row['size_pass']]),
            ('D1_RISK', [row for row in rows if row['risk_gate_after_size_pass']]),
            ('UNCAPPED_A1_A2', [row for row in rows if row['a1_or_a2_uncapped']]),
            ('FINAL_CAP', [row for row in rows if row['final_selected']])]
    return [dict(level=level, count=len(group), hits=sum(r['hit_jiuyan_95'] for r in group),
                 hit_codes=sorted(r['ts_code'] for r in group if r['hit_jiuyan_95']))
            for level, group in cuts]


def run(freeze, approved_sha, out):
    # This is the only entry boundary that can read the target session and the
    # denominator. All code/rule/hash checks run before either source is opened.
    payload = load_approved(freeze, approved_sha)
    selection.require(not out.exists() and out.parent.is_dir(), 'OUTCOME_OUTPUT_SCOPE')
    _, v = selection.load_base()
    selection.require(payload['governance'] == v.GOVERNANCE, 'REVIEWED_FREEZE_GOVERNANCE')
    metric_contract = load_scoring_contract()
    now = datetime.now(selection.CST)
    baseline_receipt_raw = BASE_RECEIPT.read_bytes()
    baseline = json.loads(baseline_receipt_raw)
    selection.require(baseline['frozen_sha256'] == BASE_FREEZE_SHA and baseline['truth_sha256'] == v.TRUTH_SHA and
                      set(baseline['branch_summary']) == {'B0', 'B1'} and baseline['truth_count'] == 95,
                      'FIXED_BASELINE_EVIDENCE_MISMATCH')
    truth, truth_sha = metric_contract.outcome_truth_codes(v)
    codes = compare_sets(payload['rows'])
    selection.require(len(codes) == len(payload['rows']), 'REVIEWED_SELECTION_DUPLICATE_CODE')
    native, _, receipt = v.official_day(selection.DAY, codes, now)
    try:
        paired, pair_receipt = v.exact_projection(selection.DAY, [selection.DAY], codes, MARK_FIELDS)
    except v.EvidenceGap as error:
        paired, pair_receipt = {}, {'status': 'CANNOT_CONFIRM', 'reason': str(error)}
    rows = attach_outcomes(payload, native, paired, metric_contract, v, truth)
    tiers, hit_lists = pool_report(rows, payload['filter_funnel'], metric_contract)
    pipeline = retention(rows)
    final = tiers['FINAL']
    fields = ['route', 'ts_code', 'name', 'recognized_mainlines', 'mapped_theme_labels',
              'qualifying_theme_article_count', 'article_ids', 'hard_announcement_event_ids', 'hard_announcement_article_ids',
              'authority_prior_date', 'prior_witness_name', 'prior_is_st_snapshot', 'prior_st_basis', 'prior_g4day_bar_found',
              'prior_open', 'prior_close', 'prior_volume', 'd1_amount_yi', 'd1_caps_yi', 'size_pass', 'size_gate_status',
              'size_prior_close_aligned', 'size_finance_source_date', 'size_turnover_rate_status',
              'risk_pass', 'risk_gate_after_size_pass', 'd1_risk_flags', 'prior_limit_up_est', 'prior_limit_source',
              'prior_rel_volume', 'prior_ret20', 'prior_ret4', 'prior_dist_ma20', 'prior_dist_ma60', 'd1_ret',
              'd1_volume_anomaly', 'd1_close_range_position', 'prior_build_sessions', 'prior_volume_settled',
              'a1_shape1', 'a1_shape2', 'a1_build_then_settle', 'a1_mild_volume', 'a1_low_or_middle',
              'a1_healthy_liquidity_support', 'a1_high_consensus_or_hard_issuer', 'uncapped_pool', 'selection_rank',
              'selection_score', 'selection_score_components', 'final_pool', 'v2_stage_status', 'final_selected',
              'hit_jiuyan_95', 'd1207_open', 'd1207_high', 'd1207_low', 'd1207_close', 'd1207_prev_close',
              'd1207_return_vs_pre_close', 'd1207_open_close_path', 'd1207_open_close_path_10bp_each_side',
              'd1207_price_path_status', 'd1207_day_one_word_limit', 'd1207_day_one_word_evidence', 'b2_status', 'b3_status']
    out.mkdir(exist_ok=False)
    # The mutation-free selection stays external. Check it again immediately
    # before publishing any result so the receipt binds the exact same bytes.
    selection.require(selection.sha(freeze.read_bytes()) == approved_sha, 'REVIEWED_SELECTION_MUTATED')
    csv_payload = v.csv_bytes([{key: row[key] for key in fields} for row in rows], fields=fields)
    v.store_bytes(out / CSV_NAME, csv_payload)
    report = dict(diagnostic=selection.DIAGNOSTIC, governance=v.GOVERNANCE,
                  selection_preapproved_sha256=approved_sha, selection_code_sha256=payload['selection_code_sha256'],
                  score_code_sha256=selection.sha(Path(__file__).read_bytes()), scoring_contract_sha256=BASE_SCORE_SHA,
                  scored_at_cst=now.isoformat(), truth_count=len(truth), truth_sha256=truth_sha, attribution_read=False,
                  auction=payload['auction'], baseline_receipt_sha256=selection.sha(baseline_receipt_raw),
                  baseline_freeze_sha256=baseline['frozen_sha256'],
                  baseline={'B0': baseline['branch_summary']['B0'], 'B1-v1': baseline['branch_summary']['B1']},
                  b1_v2=tiers, b1_v2_hit_lists=hit_lists, funnel_with_truth=pipeline,
                  context={'mapping_size': payload['theme_mapping']['distinct_verified_codes'],
                           'total_priced': len(native), 'missing_priced': sorted(codes-set(native)),
                           'shape1_only_uncapped_a1': sum(r['uncapped_pool'] == 'A1' and r['a1_shape1'] and not r['a1_shape2'] for r in rows),
                           'shape2_only_uncapped_a1': sum(r['uncapped_pool'] == 'A1' and r['a1_shape2'] and not r['a1_shape1'] for r in rows),
                           'shape_both_uncapped_a1': sum(r['uncapped_pool'] == 'A1' and r['a1_shape1'] and r['a1_shape2'] for r in rows),
                           'size_status': dict(Counter(r['size_gate_status'] for r in rows))},
                  outcomes_native=receipt, outcomes_one_word_panel=pair_receipt,
                  raw_path_formula='close / open - 1; sensitivity close * (1-.001) / (open * (1+.001)) - 1',
                  gate={'above_b0_10_of_95': final['COMBINED_DIAG_ONLY']['truth_hits'] > 10,
                        'a1_positive_path': (final['A1']['open_close_path_mean'] or 0) > 0},
                  csv={'name': CSV_NAME, 'rows': len(rows), 'bytes': len(csv_payload),
                       'sha256': selection.sha(csv_payload)})
    v.write_json(out / 'outcome_receipt.json', report)
    print(json.dumps({'csv': report['csv'], 'final': final, 'gate': report['gate'],
                      'funnel': [[r['level'], r['count'], r['hits']] for r in pipeline]}, ensure_ascii=False))


def main():
    parse = argparse.ArgumentParser(description=__doc__)
    parse.add_argument('--freeze', type=Path, required=True)
    parse.add_argument('--approved-freeze-sha256', required=True)
    parse.add_argument('--out', type=Path, required=True)
    args = parse.parse_args()
    run(args.freeze, args.approved_freeze_sha256, args.out)


if __name__ == '__main__':
    main()
