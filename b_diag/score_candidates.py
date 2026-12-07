"""Score only an independently approved immutable V5-127 selection snapshot."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

import freeze_candidates as config


PATH_FIELDS = ('open', 'high', 'low', 'close')
MARK_FIELDS = ('ts_code', 'trade_date', 'market_type', 'open', 'high', 'low', 'close',
               'is_one_word_limit_up_est', 'is_limit_up_est', 'limit_up_price_est', 'price_limit_source')


def outcome_truth_codes(v):
    import pyarrow as pa
    import pyarrow.csv as csv

    raw = v.TRUTH.read_bytes()
    digest = config.sha(raw)
    config.check(digest == v.TRUTH_SHA, '95_DENOMINATOR_EXPECTED_SHA_CHANGED')
    frame = csv.read_csv(pa.BufferReader(raw), convert_options=csv.ConvertOptions(
        include_columns=['ts_code'], column_types={'ts_code': pa.string()},
    ))
    codes = set(frame.column('ts_code').to_pylist())
    config.check(len(frame) == len(codes) == 95 and all(v.CODE.fullmatch(code) for code in codes),
                 '95_DENOMINATOR_TRUTH_CODE_COUNT_OR_FORMAT_CHANGED')
    return codes, digest


def describe_path(v, bar, pair):
    op, high, low, close = [bar.get(k) for k in PATH_FIELDS]
    previous = bar.get('pre_close')
    aligned = bool(bar) and all(
        v.num(pair.get(k), positive=True) is not None and abs(pair[k]-bar[k]) < .005
        for k in PATH_FIELDS
    )
    locked = None
    lock_source = 'NO_DATED_OHLC' if not bar else 'FLAT_DAILY_PATH_LIMIT_UNVERIFIED'
    if bar and abs(high - low) > .000001:
        locked = False
        lock_source = 'NATIVE_DAILY_HIGH_NE_LOW'
    elif aligned and pair.get('is_one_word_limit_up_est') in (0, 1):
        locked = bool(pair['is_one_word_limit_up_est'])
        lock_source = 'EXACT_PAIRED_LIMIT_FLAG_WITH_NATIVE_OHLC_PARITY'
    elif aligned and pair.get('is_limit_up_est') in (0, 1):
        locked = bool(pair['is_limit_up_est'])
        lock_source = 'EXACT_PAIRED_LIMIT_FLAG_AND_NATIVE_FLAT_PATH'
    move = v.ratio(close, op, difference=True)
    day_change = v.ratio(close, previous, difference=True)
    side = v.RULES['hypothetical_slippage_each_side_bps'] / 10_000
    return dict(d1207_open=op, d1207_high=high, d1207_low=low, d1207_close=close, d1207_prev_close=previous,
                d1207_return_vs_pre_close=day_change, d1207_open_close_path=move,
                d1207_open_close_path_10bp_each_side=(close * (1-side) / (op * (1+side)) - 1) if move is not None else None,
                d1207_price_path_status='OFFICIAL_NATIVE_OHLC' if bar else 'DATED_NATIVE_OHLC_MISSING',
                d1207_day_one_word_limit=locked, d1207_day_one_word_evidence=lock_source)


def score_metrics(rows):
    covered = [r for r in rows if r['hit_jiuyan_95']]
    with_path = [r for r in rows if r['d1207_open_close_path'] is not None]
    priced_excluding_locks = [r for r in with_path if r['d1207_day_one_word_limit'] is False]
    positives = [r for r in with_path if r['d1207_open_close_path'] > 0]
    checked_locks = [r for r in with_path if r['d1207_day_one_word_limit'] is True]

    def avg(group, key):
        return mean(row[key] for row in group) if group else None

    return dict(final_selected=len(rows), truth_hits=len(covered),
                precision=len(covered)/len(rows) if rows else None, recall=len(covered)/95,
                quote_path_n=len(with_path), quote_path_missing=len(rows)-len(with_path),
                open_close_path_mean=avg(with_path, 'd1207_open_close_path'),
                open_close_path_mean_10bp_each_side=avg(with_path, 'd1207_open_close_path_10bp_each_side'),
                positive_prices_paths=len(positives), path_win_rate=len(positives)/len(with_path) if with_path else None,
                one_word_known_n=len(checked_locks), one_word_unknown_n=len(with_path)-len(priced_excluding_locks)-len(checked_locks),
                diagnostic_confirmed_not_one_word_n=len(priced_excluding_locks),
                path_mean_confirmed_not_one_word=avg(priced_excluding_locks, 'd1207_open_close_path'),
                path_mean_10bp_confirmed_not_one_word=avg(priced_excluding_locks, 'd1207_open_close_path_10bp_each_side'))


def short_row(r):
    return {k: r[k] for k in ('ts_code', 'name', 'final_pool', 'recognized_mainlines',
                               'd1207_open_close_path', 'hit_jiuyan_95', 'd1207_day_one_word_limit')}


def unique_rows_by_code(rows):
    return {r['ts_code']: r for r in rows}


def run(freeze_path, expected_sha, output):
    v = config.load_frozen_rules()
    raw = freeze_path.read_bytes()
    actual_sha = config.sha(raw)
    config.check(actual_sha == expected_sha, 'INDEPENDENTLY_APPROVED_SELECTION_SHA_REQUIRED')
    before = json.loads(raw)
    config.check(before['diagnostic'] == config.DIAGNOSTIC and before['cutoff_cst'] == config.CUTOFF.isoformat() and
                 not any(before['data_use'].values()) and before['frozen_rule_sha256'] == config.V126_SHA256,
                 'FREEZE_CONTRACT_MISMATCH')
    config.check(before['governance'] == v.GOVERNANCE and set(before['rows']) == {'B0', 'B1'}, 'FREEZE_GOVERNANCE_SCOPE_MISMATCH')
    config.check(not output.exists(), 'OUTPUT_ALREADY_EXISTS')
    # Enforce a score-time boundary after validation, even for multi-day reruns.
    outcome_at = datetime.now(config.CST)
    truth, truth_sha = outcome_truth_codes(v)
    codes = {r['ts_code'] for rows in before['rows'].values() for r in rows}
    daily, _, native_receipt = v.official_day(config.DAY, codes, outcome_at)
    try:
        paired, pair_receipt = v.exact_projection(config.DAY, [config.DAY], codes, MARK_FIELDS)
    except v.EvidenceGap as error:
        paired, pair_receipt = {}, {'status': 'CANNOT_CONFIRM', 'reason': str(error)}
    day_key = int(config.DAY.strftime('%Y%m%d'))
    marks = {code: describe_path(v, daily.get(code, {}), paired.get((code, day_key), {})) for code in sorted(codes)}
    rows_out = []
    final_rows, branch_summary = {}, {}
    theme_labels = {theme['theme']: theme['label'] for theme in before['consensus']}
    for route, rows in before['rows'].items():
        picks = []
        for row in rows:
            code = row['ts_code']
            outcome = dict(route=route, **row, final_selected=bool(row['final_pool']),
                           mapped_theme_labels=[theme_labels.get(theme, theme) for theme in row['recognized_mainlines']],
                           b2_status='AUCTION_UNAVAILABLE / NOT_EVALUABLE', b3_status='AUCTION_UNAVAILABLE / NOT_EVALUABLE',
                           hit_jiuyan_95=code in truth, **marks[code])
            rows_out.append(outcome)
            if outcome['final_selected']:
                picks.append(outcome)
        final_rows[route] = picks
        by_pool = {pool: [r for r in picks if r['final_pool'] == pool] for pool in config.CAPS}
        summary = {}
        for pool, group in by_pool.items():
            final_codes = before['filter_funnels'][route]['final_codes'][pool]
            config.check(set(final_codes) == {r['ts_code'] for r in group} and len(group) <= config.CAPS[pool],
                         f'FINAL_MEMBER_OR_CAP_CHANGED_{route}_{pool}')
            summary[pool] = score_metrics(group)
        summary['COMBINED_DIAG_ONLY'] = score_metrics(picks)
        branch_summary[route] = summary
    b0 = unique_rows_by_code(final_rows['B0'])
    b1 = unique_rows_by_code(final_rows['B1'])
    net = [short_row(r) for code, r in b1.items() if code not in b0 and r['hit_jiuyan_95']]
    lost = [short_row(r) for code, r in b0.items() if code not in b1 and r['hit_jiuyan_95']]
    nonhits = [r for r in b1.values() if not r['hit_jiuyan_95'] and r['d1207_open_close_path'] is not None]
    nonhits.sort(key=lambda r: (r['d1207_open_close_path'], r['ts_code']))
    fields = ['route', 'ts_code', 'name', 'final_pool', 'final_selected', 'stage_a_pool', 'stage_a_selected',
              'mapped_theme_labels', 'recognized_mainlines', 'article_count', 'news_supported', 'why_not_final', 'stage_a_drop_reasons',
              'authority_prior_date', 'prior_witness_name', 'prior_is_st_snapshot', 'prior_st_basis', 'prior_g4day_bar_found',
              'prior_open', 'prior_close', 'prior_volume', 'prior_rel_volume', 'prior_ret20', 'prior_ret4', 'prior_dist_ma20',
              'prior_dist_ma60', 'prior_limit_up_est', 'prior_limit_source', 'prior_build_sessions', 'prior_volume_settled',
              'hit_jiuyan_95', 'd1207_open', 'd1207_high', 'd1207_low', 'd1207_close', 'd1207_prev_close',
              'd1207_return_vs_pre_close', 'd1207_open_close_path', 'd1207_open_close_path_10bp_each_side',
              'd1207_price_path_status', 'd1207_day_one_word_limit', 'd1207_day_one_word_evidence', 'b2_status', 'b3_status']
    output.mkdir(exist_ok=False)
    outfile = output / 'V5_127_1207_B1_VS_B0_CANDIDATES.csv'
    csv_bytes = v.csv_bytes([{k: r[k] for k in fields} for r in rows_out], fields=fields)
    v.store_bytes(outfile, csv_bytes)
    summary = dict(
        diagnostic=config.DIAGNOSTIC, auction=before['auction'], filter_funnels=before['filter_funnels'],
        outcomes_scored_at_cst=outcome_at.isoformat(), frozen_sha256=actual_sha,
        truth_count=len(truth), truth_sha256=truth_sha, attribution_read=False, outcomes_native=native_receipt,
        outcomes_pair_limit_fields=pair_receipt, projected_union_rows=len(codes), projected_union_prices=len(daily),
        pnl_formula='close/open-1; sensitivity close*(1-.001)/(open*(1+.001))-1; raw path only, T+1 not executable PnL',
        branch_summary=branch_summary, b1_only_truth_hits=net, b0_only_truth_hits=lost, net_b1_hits=len(net)-len(lost),
        b1_main_false_signals=[short_row(r) for r in nonhits[:8]],
        csv={'name': outfile.name, 'rows': len(rows_out), 'bytes': len(csv_bytes), 'sha256': config.sha(csv_bytes)},
    )
    v.write_json(output / 'outcome_receipt.json', summary)
    print('path clip', summary['csv'], 'net', summary['net_b1_hits'])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--freeze-path', required=True, type=Path)
    ap.add_argument('--approved-freeze-sha256', required=True)
    ap.add_argument('--output-name', default='score')
    args = ap.parse_args()
    root = Path(__file__).resolve().parent
    freeze = args.freeze_path.resolve()
    config.check(freeze.is_relative_to(root) and args.output_name.isidentifier(), 'INPUT_OR_OUTPUT_OUTSIDE_BATCH')
    run(freeze, args.approved_freeze_sha256, root / args.output_name)


if __name__ == '__main__':
    main()
