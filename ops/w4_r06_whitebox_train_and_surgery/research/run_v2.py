"""R06 isolated smoke, IS freeze, and single reviewed OOS invocation."""
from argparse import ArgumentParser
from contextlib import redirect_stderr
from hashlib import file_digest
from io import StringIO
from math import isfinite
from pathlib import Path
import re
import sys
import unittest

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
PRIOR = Path.home() / 'Desktop/待删除文件夹/V4_W4_TOP200_WHITEBOX_RSI_LOOP_01_20261208/research'
PRIOR_PINS = {
    'whitebox_data.py': '2e8e54cba31c8d2e5da78889a9989eaed87ec0302b57b0eb7706c36fbc37625b',
    'whitebox_account.py': '7e35e6fcb0deb66557638b4d83230c93ade8f06c02b12b0fb297f37bea112c7e',
    'whitebox_features.py': 'dcd84004e8c522d29735c2cc848c1333ada5d1febfab087779bfaa41261bfe58',
    'whitebox_rounds.py': 'b4de49e09280e27d36b2d3da4e0ecd7da734994575177ba22297b55589ab28a8',
    'whitebox_rules.py': '2c91e776d1e82586b2abec154020c7d9bb4d39bc770d3704f95f06469b1ad90f',
}


def pinned_prior():
    for name, expected in PRIOR_PINS.items():
        with (PRIOR / name).open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'PRIOR_FROZEN_MODULE_HASH_MISMATCH {name}')


pinned_prior()
sys.path.insert(0, str(PRIOR))
import numpy as np
import whitebox_data as inputs
from whitebox_account import Book, TIERS, annual, replay, stats
from whitebox_features import make_features, outcomes
from whitebox_rounds import comparator_books, hit_parts, rosters, write_rows
from r06_account import replay_surgery
from r06_contrast import CONTINUOUS, MIN_PER_CLASS, TIME_BLOCKS, summarize
from whitebox_model import EPSILON, HORIZONS, RIDGE, TRACKS, make_design, selection_plan
from whitebox_train import ARMS, FIT_BUDGET, JOURNAL, LEDGER, run_training

TASK = 'V4-W4-R06-WHITEBOX-TRAIN-AND-SURGERY-01'
IS_SPLIT = 'IS_2008_2021'
OOS_SPLIT = 'REVEALED_DEV_OOT_2022_2026'
IS_LOCK = 'W4_R06_STAGE1_LOCK.json'
SMOKE = 'UNIT_TESTS_AND_SMOKE_RECEIPT.json'
CUSTODY = 'OOS_CUSTODY_AUTHORIZATION.json'
ATTEMPT = 'OOS_ANALYSIS_ATTEMPT_USED.json'
CODE = ('run_v2.py', 'r06_account.py', 'r06_contrast.py', 'whitebox_model.py', 'whitebox_train.py', 'test_v2.py')
COSTS = (60, 40)
BASELINE = 'V4_DUALCORE'
S1_ARMS = {'S1_R3_HALF': .5, 'S1_R3_OFF': 0.}
S2_ARM = 'S2_R1_TILT'
S3_ARM = 'S3_COMBINED'
BASELINE_60 = {'cagr': 0.06913085798251872, 'sharpe': 0.5754302447981069,
               'maxdd': -0.16071060342591115, 'top200_lift': 0.7735120555062245}
SAFETY = dict({k: v for k, v in inputs.SAFETY.items() if k != 'FIT'}, A_runs=0, B_runs=0, C_runs=0)
IS_ZERO_FIELDS = ('IS_2022_plus_quote_bytes', 'IS_2022_plus_parquet_footer_bytes', 'IS_2022_plus_read_bytes')
DISCLOSURE = {
    'hypothesis_origin': 'POST_REVEAL_EXPLORATION', 'selection_data': IS_SPLIT,
    'diagnostic_data': OOS_SPLIT, 'unseen_test_claim': False,
    'long_history_scope': 'SH_SZ_FULL_A_SIGNED_20Y', 'bj_excluded_from_20y_history': True,
}
REGISTERED = {
    'scope': SAFETY,
    'dispatch_sha256': 'DISPATCH_LOCAL_REFERENCE.md',
    'features': {name: list(keys) for name, keys in TRACKS.items()},
    'feature_missing': ('Same complete requested price-feature rows for both tracks. Missing static-industry values '
                        'impute training means and thus get standardized zero; all transforms fit training only.'),
    'D_industry': {'scope': 'STATIC_INDUSTRY_EXPLORATORY_ONLY',
                   'daily_population': 'D-dated common-pool industry members with usable D-1 and D closes',
                   'daily_return': 'equal-weight members; compound trailing 5 or 20 valid sessions including D',
                   'rank': 'cross-industry tie-average percentile; up-share is return strictly > +0.03 on D',
                   'top200_counts_in_model': False},
    'solver': {'method': 'Huber concomitant-scale linear L-BFGS-B + fixed L2',
               'epsilon': EPSILON, 'alpha': RIDGE, 'fit_budget': FIT_BUDGET, 'grid_search': False},
    'cv': {'folds': 5, 'validation': 'contiguous nonoverlapping complete IS blocks by equal session count',
           'training': 'both sides permitted, pre-block label-end < validation start, post-block H+1 session embargo',
           'cv_account': 'identical fresh cash at each fold start, same-date comparator, geometrically chain both sides',
           'cv_label_maturity_filter_on_ranking': False},
    'training_target': {'horizons_sessions': list(HORIZONS), 'signal': 'D close',
                        'entry': 'strict D+1 open',
                        'exit': 'scheduled D+1+H open; unresolved scheduled exits excluded from target',
                        'cost_bp': 60, 'excess': 'same-date same-horizon mature common-pool equal weight net return',
                        'scoring': 'top five per day by D score, no fill lookahead or backfill, separate H sleeves'},
    'S1': {'arms': S1_ARMS, 'when': 'RAW_R3_B1_POSITIVE_CONFIRMED_TIER_ONLY',
           'action': 'Scale new cash-limited B1 orders; reserve released budget exclusively for B1 spending '
                     'and ring-fence the proportional proceeds of positions funded by reserved cash.'},
    'S2': {'when': 'RAW_R1_IN_B1_AND_OLD28_R1', 'boost': 'AMT20_PCT<=1/3 OR VR20>=1.5, once at 1.5x',
           'penalty': 'WHITE_BIAS>0.12 AND POS250>0.60 multiplies by .5',
           'max_normalized_scale': 2.,
           'allocation': 'Normalize valid D-close seats to their own total, clip at 2x and reserve overflow, missing '
                         'and rejected allocations for their original sleeves.'},
    'S3': 'Combine the frozen highest-ranked eligible S1 (or highest exploratory S1 if neither passes) and fixed S2.',
    'selector': {'order': ['sharpe', 'calmar', 'p5'],
                 'gate': '60bp Sharpe strictly greater than matched baseline AND MaxDD >= baseline MaxDD - .03',
                 'whitebox_sample': 'IS_CV_OOF', 'surgery_sample': IS_SPLIT,
                 'fallback': BASELINE, 'OOS_reselection': False},
    'account_baseline': 'V4_DUALCORE same-source strict opening proxy independent-slot replay; W2 native netting separate.',
    'account_costs_bp': {'IS': [60], 'OOS': list(COSTS)}, 'baseline_60_bridge': BASELINE_60, 'baseline_60_tolerance': 1e-10,
    'top200': {'board': 'STRICT_BUYABLE_CLOSE_H2_TOP200',
               'label': 'separate 60bp net H5/H10 D+1 open to scheduled close: WIN >= .10, FAIL <= -.05, '
                        'unknown unresolved, otherwise NEUTRAL',
               'primary_horizon': 'H10', 'parallel_horizon': 'H5',
               'continuous_grid': {key: list(value) for key, value in CONTINUOUS.items()},
               'categorical_grid': ['MARKET_REGIME', 'AMT20_QUINTILE', 'POS250_BUCKET', 'WHITE_YELLOW'],
               'minimum_per_class': MIN_PER_CLASS, 'continuous_blocks': TIME_BLOCKS,
               'uncertainty': 'two-sample AUC placement influences; CR1 cluster by signal date and continuous time block',
               'rank': 'IS same-direction blocks, abs(AUC-.5), KS, then feature key; OOS fixed rules only',
               'cutoff': 'IS maximum signed Youden J, frozen observed edge; no OOS optimization',
               'past_static_industry': 'D-only exploratory feature track',
               'future_top200_industry': 'separate retrospective file, excluded from feature grid and leaderboard'},
}
OUTPUTS = {
    'scorecard': 'WHITEBOX_AND_SURGERY_SCORECARD_IS_OOS.csv',
    'annual': 'ANNUAL_RETURNS_IS_OOS.csv',
    'contrast': 'TOP200_WIN_VS_FAIL_CONTRAST_IS_OOS.csv',
    'resonance': 'TOP200_POSTHOC_INDUSTRY_RESONANCE.csv',
    'top10': 'TOP200_CONTRAST_TOP10.csv',
}
COEFFICIENT = 'WHITEBOX_MODEL_COEFFICIENTS.csv'


def log(event, **values):
    print({'task': TASK, 'event': event, **values}, flush=True)


def code_hashes():
    pinned_prior()
    if {p.name for p in SOURCE.glob('*.py')} != set(CODE):
        raise ValueError('UNREGISTERED_RESEARCH_PYTHON_SOURCE')
    return {'local': {name: inputs.digest(SOURCE / name) for name in CODE}, 'prior': PRIOR_PINS,
            'upstream': inputs.reference_hashes()}


def required_sources(manifest):
    if 'recent_cap' in manifest['files']:
        raise ValueError('UNREGISTERED_MARKET_CAP_SOURCE')
    if not {'incumbent', 'industry'} <= set(manifest['files']):
        raise ValueError('REQUIRED_FROZEN_INCUMBENT_OR_INDUSTRY_MISSING')
    return manifest


def smoke(manifest_path, out):
    if out != ROOT / 'is' / SMOKE or out.exists():
        raise ValueError('SMOKE_OUTPUT_PATH_OR_STATE_INVALID')
    before = code_hashes()
    suite = unittest.defaultTestLoader.loadTestsFromName('test_v2')
    capture = StringIO()
    with redirect_stderr(capture):
        result = unittest.TextTestRunner(stream=capture, verbosity=2).run(suite)
    log('unit_tests', tests=result.testsRun, errors=len(result.errors), failures=len(result.failures))
    if not result.wasSuccessful() or result.testsRun < 10 or result.skipped:
        print(capture.getvalue(), flush=True)
        raise ValueError('R06_FOCUSED_TESTS_FAILED')
    manifest = required_sources(inputs.source_manifest(manifest_path, is_only=True))
    stage = inputs.read_stage(manifest, phase='smoke')
    if tuple(map(str, stage.tape.days[stage.start:stage.stop])) != inputs.SMOKE_DAYS:
        raise ValueError('SMOKE_TEN_DAY_BOUNDARY_MISMATCH')
    days = []
    for d in range(stage.start, stage.stop):
        legacy = inputs.board(stage, d, strict=False)
        strict = inputs.board(stage, d, strict=True)
        days.append({'trade_date': str(stage.tape.days[d]), 'possible': int(stage.tape.common_pool[d].sum()),
                     'strict_observed': int(np.isfinite(strict).sum()), 'strict_winners': int(np.nansum(strict)),
                     'legacy_observed': int(np.isfinite(legacy).sum()), 'legacy_winners': int(np.nansum(legacy))})
    possible = sum(row['possible'] for row in days)
    strict_rate = sum(row['strict_observed'] for row in days) / possible
    legacy_rate = sum(row['legacy_observed'] for row in days) / possible
    if (min(strict_rate, legacy_rate) < .80
            or any(row['strict_winners'] != 200 or row['legacy_winners'] != 200 for row in days)):
        raise ValueError('SMOKE_EFFECTIVE_DENOMINATOR_OR_DAILY_TOP200_INSUFFICIENT')
    if before != code_hashes():
        raise ValueError('SMOKE_SOURCE_CHANGED')
    inputs.write_json(out, {'task': TASK, **SAFETY, 'status': 'PASS', 'days': days,
                            'effective_denominator_rate': strict_rate, 'legacy_effective_denominator_rate': legacy_rate,
                            'unit_tests_pass': result.testsRun, 'unit_tests_total': result.testsRun,
                            'unit_test_names_and_results': capture.getvalue().splitlines(),
                            'manifest_sha256': inputs.digest(manifest_path), 'code_sha256': before,
                            'input_sha256': {k: v['sha256'] for k, v in manifest['files'].items()},
                            'quote_decode_end': inputs.SMOKE_LAST, 'physical_quote_bound_is': inputs.CUTOFF})
    log('smoke_written', path=str(out), strict_rate=strict_rate, legacy_rate=legacy_rate)


def verify_is_evidence(manifest_path, manifest, smoke_path, sandbox_path):
    proof = inputs.validate_witness(inputs.read_json(sandbox_path), manifest)
    smoke_data = inputs.read_json(smoke_path)
    profile = ROOT / 'control/is.bound.sandbox.sb'
    allowed = {row['key']: row['path'] for row in proof['allowed_input_opens']}
    sha = inputs.digest(manifest_path)
    if (smoke_data.get('task') != TASK or smoke_data.get('status') != 'PASS'
            or smoke_data.get('unit_tests_total', 0) < 10
            or smoke_data.get('unit_tests_total') != smoke_data.get('unit_tests_pass')
            or smoke_data.get('effective_denominator_rate', 0.) < .80
            or smoke_data.get('legacy_effective_denominator_rate', 0.) < .80
            or tuple(day['trade_date'] for day in smoke_data.get('days', ())) != inputs.SMOKE_DAYS
            or smoke_data.get('manifest_sha256') != sha
            or smoke_data.get('input_sha256') != {k: v['sha256'] for k, v in manifest['files'].items()}
            or smoke_data.get('code_sha256') != code_hashes()
            or proof.get('profile_path') != str(profile) or proof.get('profile_sha256') != inputs.digest(profile)
            or proof.get('IS_inputs_manifest_sha256') != sha
            or any(allowed.get(key) != row['path'] for key, row in manifest['files'].items())):
        raise ValueError('IS_SMOKE_SANDBOX_OR_SOURCE_CUSTODY_MISMATCH')
    return proof


def performance_rank(card):
    return tuple(card[key] if card[key] is not None and isfinite(card[key]) else -np.inf
                 for key in ('sharpe', 'calmar', 'p5'))


def passes_gate(value, baseline):
    return (None not in (value['sharpe'], baseline['sharpe'], value['maxdd'], baseline['maxdd'])
            and all(isfinite(item) for item in (value['sharpe'], baseline['sharpe'], value['maxdd'], baseline['maxdd']))
            and value['sharpe'] > baseline['sharpe']
            and value['maxdd'] >= baseline['maxdd'] - .03)


def choose(cards, names, *, fallback=BASELINE):
    passing = [name for name in names if passes_gate(cards[name], cards[BASELINE])]
    return max(passing, key=lambda arm: performance_rank(cards[arm])) if passing else fallback


def bridge(card):
    deltas = {key: card[key] - expected for key, expected in BASELINE_60.items()}
    if any(not isfinite(delta) or abs(delta) > 1e-10 for delta in deltas.values()):
        raise ValueError(f'OOS_BASELINE_BRIDGE_FAILED {deltas}')
    return deltas


def reconcile_rows(book, split, arm, cost):
    rows = []
    checked = annual(book)
    for year in checked:
        prefix = str(year['year'])
        daily = [dict(day, nav=day['nav'] / year['start_nav']) for day in book.daily
                 if day['trade_date'].startswith(prefix)]
        trades = [trade for trade in book.trades if (trade['exit_date'] or '').startswith(prefix)]
        risk = stats(Book(daily, trades))
        keep = ('cagr', 'sharpe', 'maxdd', 'calmar', 'annualized_two_way_turnover', 'p5', 'closed_trades')
        rows.append({'split': split, 'arm': arm, 'cost_bp': cost, **year,
                     **{key: risk[key] for key in keep}})
    return rows


def card(stage, outcome, book, baseline, split, arm, cost):
    b1_r3_open = [r for r in book.trades if r['leg'] == 'B1' and r['market_regime'] == 'R3'
                  and r['scheduled_entry'] is not None]
    b1_r3_filled = [r for r in b1_r3_open if r['entry_date'] is not None]
    return {'split': split, 'arm': arm, 'cost_bp': cost, **stats(book, baseline=baseline),
            **hit_parts(stage, outcome, book.trades), 'b1_raw_r3_open_intents': len(b1_r3_open),
            'b1_raw_r3_filled': len(b1_r3_filled),
            'b1_raw_r3_entry_notional': sum(r['entry_notional'] for r in b1_r3_filled)}


def analyze(manifest, out, split, *, frozen=None):
    is_phase = frozen is None
    stage = inputs.read_stage(manifest, phase='is' if is_phase else 'oos')
    _, plan, weights = rosters(stage)
    log('frozen_rosters_ready', split=split, dates=len(stage.tape.days), securities=len(stage.tape.codes))
    outcome = outcomes(stage)
    compare_60 = comparator_books(stage, plan, weights, 60)
    baseline_60 = compare_60[BASELINE]
    bridge_deltas = None
    if not is_phase:
        bridge_deltas = bridge(card(stage, outcome, baseline_60, baseline_60, split, BASELINE, 60))
        log('baseline_60_bridge_pass', deltas=bridge_deltas)
    features = make_features(stage)
    design = make_design(stage, features)
    log('condition_time_features_ready', split=split, rows=len(design.day), price_complete=int(design.complete['WB_PRICE_ONLY'].sum()))
    scores, years, audit, assessments = [], [], [], []

    def append_risk(books, baseline, block_split, group, cost, gates=None):
        cards = {}
        for arm, book in books.items():
            cards[arm] = card(stage, outcome, book, baseline, block_split, arm, cost)
            years.extend(reconcile_rows(book, block_split, arm, cost))
        reference = cards[BASELINE]
        for arm, item in cards.items():
            item['sample_type'] = group
            item['IS_gate_pass'] = passes_gate(item, reference) if gates is not None and arm in gates else None
            item['horizon'] = ARMS[arm][1] if arm in ARMS else None
            for key in ('cagr', 'sharpe', 'maxdd', 'calmar', 'p5', 'annualized_two_way_turnover'):
                item[f'delta_{key}'] = item[key] - reference[key] if None not in (item[key], reference[key]) else None
            scores.append(item)
        return cards

    if is_phase:
        models, coefficients, cv_arms, cv_base, ledger = run_training(stage, design, plan, weights, out, log,
                                                                      manifest['files'])
        write_rows(out / COEFFICIENT, coefficients)
        cv_cards = append_risk({BASELINE: cv_base, **cv_arms}, cv_base, 'IS_CV_OOF',
                               'FIVE_INDEPENDENT_CONTIGUOUS_PURGED_CV_BOOKS', 60, ARMS)
        whitebox = choose(cv_cards, ARMS)
        assessments.extend(dict(trial_type='WHITEBOX_IS_CV_ACCOUNT', selected=arm == whitebox, **value)
                           for arm, value in cv_cards.items())
        log('whitebox_selection_frozen_from_is_cv', selected=whitebox)
    else:
        models = frozen['models']
        whitebox = frozen['whitebox_selected']
        ledger = {'FIT': 0}

    surgery_selected = None
    for cost in (60,) if is_phase else COSTS:
        compare = compare_60 if cost == 60 else comparator_books(stage, plan, weights, cost)
        baseline = compare[BASELINE]
        for name, scale in S1_ARMS.items():
            compare[name] = replay_surgery(stage, name, cost, plan, ('B1', 'PFT'), (10, 5), weights=weights, r3_scale=scale)
        compare[S2_ARM] = replay_surgery(stage, S2_ARM, cost, plan, ('B1', 'PFT'), (10, 5), weights=weights, tilt=features)
        if is_phase:
            s1_cards = {arm: stats(compare[arm]) for arm in (BASELINE, *S1_ARMS)}
            exploratory = max(S1_ARMS, key=lambda arm: performance_rank(s1_cards[arm]))
            s1_winner = choose(s1_cards, S1_ARMS, fallback=exploratory)
        else:
            s1_winner = frozen['s1_winner']
        compare[S3_ARM] = replay_surgery(stage, S3_ARM, cost, plan, ('B1', 'PFT'), (10, 5), weights=weights,
                                         r3_scale=S1_ARMS[s1_winner], tilt=features)
        for arm, (_, horizon) in ARMS.items():
            order = selection_plan(design, models[arm], stage.start, stage.stop)
            compare[arm] = replay(stage, arm, cost, order, ('WHITEBOX',), (horizon,))
        surgery_arms = (*S1_ARMS, S2_ARM, S3_ARM)
        cards = append_risk(compare, baseline, split, 'ALL_IS_REFIT_RESUBSTITUTION_AND_FULL_IS' if is_phase
                            else 'REVEALED_STABILITY_SINGLE_PASS', cost, surgery_arms if is_phase else None)
        surgery_selected = choose(cards, surgery_arms) if is_phase else frozen['surgery_selected']
        if is_phase:
            assessments.extend(dict(trial_type='SURGERY_IS_ACCOUNT', selected=arm == surgery_selected,
                                    combined_s1=s1_winner if arm == S3_ARM else None, **cards[arm])
                               for arm in (BASELINE, *surgery_arms))
        for name in surgery_arms:
            book = compare[name]
            row = {'split': split, 'arm': name, 'cost_bp': cost, 'combined_s1': s1_winner,
                   's2_missing_feature_rejections': sum(x['status'] == 'REJECT_S2_MISSING_FEATURE' for x in book.trades)}
            for field in ('S1_new_deferred_notional', 'S2_cap_cash_notional', 'S2_missing_cash_notional',
                          'S2_rejected_cash_notional', 'S2_cap_iterations', 'newly_reclassified_protected_cash'):
                row[field] = sum(day[field] for day in book.daily)
            for field in ('B1_protected_cash_close', 'PFT_protected_cash_close', 'S2_max_final_weight_multiple'):
                row[f'max_{field}'] = max(day[field] for day in book.daily)
            audit.append(row)
            cards[name].update(row)
        for row in cards.values():
            row.update(whitebox_selected_IS=whitebox, surgery_selected_IS=surgery_selected)
        log('account_cost_complete', split=split, cost=cost, whitebox_selection=whitebox,
            surgery_selection=surgery_selected, s1_for_combination=s1_winner)

    if is_phase:
        ledger.update(account_assessments=assessments, account_assessment_count=len(assessments),
                      ledger_entry_count=ledger['attempted_fits'] + len(assessments),
                      whitebox_selected_IS=whitebox, surgery_selected_IS=surgery_selected,
                      combined_S1_selected_IS=s1_winner)
        inputs.write_json(out / LEDGER, ledger)
    contrast, resonance, top10, rule_lock = summarize(stage, features, outcome, split,
                                                      frozen=None if is_phase else frozen['contrast'])
    top_counts = (outcome.strict == 1).sum(axis=1)
    receipt = {'task': TASK, 'split': split, **SAFETY, **DISCLOSURE, 'status': 'STAGE_OUTPUTS_WRITTEN',
               'FIT': ledger['FIT'],
               'first_signal_date': str(stage.tape.days[stage.start]), 'last_signal_date': str(stage.tape.days[stage.stop - 1]),
               'scored_sessions': stage.stop - stage.start, 'top200_sessions': int((top_counts > 0).sum()),
               'top200_full_200_sessions': int((top_counts == 200).sum()), 'top200_rows': int(top_counts.sum()),
               'price_complete_candidates': int(design.complete['WB_PRICE_ONLY'].sum()),
               'selected_is_s1': s1_winner, 'whitebox_selected_IS': whitebox, 'surgery_selected_IS': surgery_selected,
               'oos_baseline_bridge_deltas': bridge_deltas, 'industry_scope': 'STATIC_INDUSTRY_EXPLORATORY_ONLY',
               'surgery_audit': audit}
    results = dict(scorecard=scores, annual=years, contrast=contrast, resonance=resonance, top10=top10)
    for key, filename in OUTPUTS.items():
        write_rows(out / filename, results[key])
    receipt['outputs'] = {filename: {'sha256': inputs.digest(out / filename), 'rows': len(results[key])}
                          for key, filename in OUTPUTS.items()}
    if is_phase:
        extra = {JOURNAL: ledger['FIT'] * 3, LEDGER: ledger['ledger_entry_count'], COEFFICIENT: len(coefficients)}
        extra.update({f'{arm}_FIT_CHECKPOINT.json': 6 for arm in ARMS})
        receipt['outputs'].update({name: {'sha256': inputs.digest(out / name), 'rows': count}
                                   for name, count in extra.items()})
    inputs.write_json(out / 'STAGE_RECEIPT.json', receipt)
    return receipt, {'s1_winner': s1_winner, 'contrast': rule_lock, 'whitebox_selected': whitebox,
                     'surgery_selected': surgery_selected, 'models': models}


def run_is(manifest_path, out, smoke_path, sandbox_path):
    if (out != ROOT / 'is' or (out / IS_LOCK).exists()
            or smoke_path != out / SMOKE):
        raise ValueError('IS_OUTPUT_SMOKE_PATH_OR_STATE_INVALID')
    manifest = required_sources(inputs.source_manifest(manifest_path, is_only=True))
    witness = verify_is_evidence(manifest_path, manifest, smoke_path, sandbox_path)
    before = code_hashes()
    receipt, rules = analyze(manifest, out, IS_SPLIT)
    if before != code_hashes():
        raise ValueError('IS_CODE_CHANGED_DURING_ANALYSIS')
    lock = {'task': TASK, 'phase': 'IS_LOCKED', 'split': IS_SPLIT, **SAFETY,
            **{key: witness[key] for key in IS_ZERO_FIELDS}, **DISCLOSURE, 'FIT': receipt['FIT'],
            'proxy_disclosure': inputs.PROXY_DISCLOSURE + ' Frozen SH/SZ coverage excludes Beijing exchange. '
                                'The 37-class static industry mapping is diagnostic only.',
            'IS_source_manifest': {'path': str(manifest_path), 'sha256': inputs.digest(manifest_path)},
            'IS_inputs': manifest['files'], 'code_sha256': before, 'predeclared_rules': REGISTERED,
            'dispatch_sha256': inputs.digest(ROOT / 'DISPATCH_LOCAL_REFERENCE.md'),
            'lock_type': 'POST_PREVIOUS_RESULTS_EXPLORATORY_IS_RULE_FREEZE',
            'smoke': {'path': str(smoke_path), 'sha256': inputs.digest(smoke_path)},
            'sandbox': {'path': str(sandbox_path), 'sha256': inputs.digest(sandbox_path),
                        'profile_sha256': witness['profile_sha256']},
            'IS_outputs': receipt['outputs'], 'IS_stage_receipt_sha256': inputs.digest(out / 'STAGE_RECEIPT.json'),
            'IS_rules': rules}
    lock['lock_sha256'] = inputs.canonical_hash(lock)
    inputs.write_json(out / IS_LOCK, lock)
    log('stage1_lock_written', path=str(out / IS_LOCK), sha256=inputs.digest(out / IS_LOCK),
        selected_is_s1=rules['s1_winner'], whitebox=rules['whitebox_selected'], surgery=rules['surgery_selected'])


def verify_lock(lock_path, expected):
    if (lock_path != ROOT / 'is' / IS_LOCK or lock_path.is_symlink()
            or not re.fullmatch('[a-f0-9]{64}', expected) or inputs.digest(lock_path) != expected):
        raise ValueError('OOS_FROZEN_LOCK_IDENTITY_MISMATCH')
    lock = inputs.read_json(lock_path)
    if (lock.get('task') != TASK or lock.get('phase') != 'IS_LOCKED'
            or any(lock.get(key) != value for key, value in {**SAFETY, **DISCLOSURE}.items())
            or lock.get('FIT') != FIT_BUDGET
            or lock.get('dispatch_sha256') != inputs.digest(ROOT / 'DISPATCH_LOCAL_REFERENCE.md')
            or any(lock.get(key) != 0 for key in IS_ZERO_FIELDS)
            or lock.get('code_sha256') != code_hashes() or lock.get('predeclared_rules') != REGISTERED
            or set(lock.get('IS_rules', {}).get('models', {})) != set(ARMS)
            or lock.get('IS_rules', {}).get('s1_winner') not in S1_ARMS
            or lock.get('IS_rules', {}).get('whitebox_selected') not in (BASELINE, *ARMS)
            or lock.get('IS_rules', {}).get('surgery_selected') not in (BASELINE, *S1_ARMS, S2_ARM, S3_ARM)
            or lock.get('lock_sha256') != inputs.canonical_hash({k: v for k, v in lock.items() if k != 'lock_sha256'})):
        raise ValueError('OOS_LOCK_CONTENT_MISMATCH')
    for field in ('IS_source_manifest', 'smoke', 'sandbox'):
        evidence = lock[field]
        if inputs.digest(evidence['path']) != evidence['sha256']:
            raise ValueError(f'OOS_IS_EVIDENCE_CHANGED {field}')
    output_dir = lock_path.parent
    if (any(inputs.digest(output_dir / name) != value['sha256'] for name, value in lock['IS_outputs'].items())
            or inputs.digest(output_dir / 'STAGE_RECEIPT.json') != lock['IS_stage_receipt_sha256']):
        raise ValueError('OOS_FROZEN_IS_RESULTS_CHANGED')
    return lock


def claim(custody_path, manifest_path, expected):
    custody = inputs.read_json(custody_path)
    review = Path(custody.get('review_receipt_path', ''))
    if (custody.get('task') != TASK or custody.get('status') != 'AUTHORIZED' or custody.get('attempt') != 1
            or custody.get('lock_sha256') != expected or custody.get('manifest_sha256') != inputs.digest(manifest_path)
            or custody.get('review_status') != 'PASS' or not review.is_absolute() or review.is_symlink()
            or not review.resolve().is_relative_to(ROOT)
            or inputs.digest(review) != custody.get('review_receipt_sha256')):
        raise ValueError('OOS_REVIEW_OR_CUSTODY_AUTHORIZATION_INVALID')
    actual_review = inputs.read_json(review)
    if (actual_review.get('task') != TASK or actual_review.get('status') != 'PASS'
            or not actual_review.get('reviewer') or actual_review.get('lock_sha256') != expected
            or actual_review.get('research_sources_sha256') != code_hashes()['local']
            or actual_review.get('orchestrator_sha256') != inputs.digest(ROOT / 'control/custody_v2.py')
            or actual_review.get('IS_profile_sha256') != inputs.digest(ROOT / 'control/is.bound.sandbox.sb')):
        raise ValueError('OOS_INDEPENDENT_REVIEW_CONTENT_INVALID')
    marker = custody_path.with_name(ATTEMPT)
    inputs.write_json(marker, {'task': TASK, 'status': 'ATTEMPT_CLAIMED', 'attempt': 1, 'lock_sha256': expected,
                               'manifest_sha256': custody['manifest_sha256'], 'custody_sha256': inputs.digest(custody_path),
                               'review_receipt_sha256': custody['review_receipt_sha256']})
    log('oos_attempt_claimed_before_payload', path=str(marker))


def run_oos(manifest_path, out, lock_path, expected, custody_path):
    if (out != ROOT / 'oos' or custody_path != out / CUSTODY or custody_path.is_symlink()
            or not manifest_path.is_relative_to(out) or manifest_path.is_symlink()):
        raise ValueError('OOS_OUTSIDE_AUTHORIZED_PATH')
    lock = verify_lock(lock_path, expected)
    claim(custody_path, manifest_path, expected)
    preview = inputs.read_json(manifest_path)
    if (preview.get('stage1_lock') != {'path': str(lock_path), 'sha256': expected}
            or preview['files']['industry']['sha256'] != lock['IS_inputs']['industry']['sha256']):
        raise ValueError('OOS_MANIFEST_LOCK_OR_STATIC_INDUSTRY_MISMATCH')
    manifest = required_sources(inputs.source_manifest(manifest_path, is_only=False))
    receipt, _ = analyze(manifest, out, OOS_SPLIT, frozen=lock['IS_rules'])
    if lock['code_sha256'] != code_hashes():
        raise ValueError('OOS_CODE_CHANGED_DURING_ANALYSIS')
    log('single_oos_completed', rows=receipt['top200_rows'], stage_receipt=str(out / 'STAGE_RECEIPT.json'))


def main():
    parser = ArgumentParser(description=__doc__)
    stages = parser.add_subparsers(dest='phase', required=True)
    for phase in ('smoke', 'is', 'oos'):
        sub = stages.add_parser(phase)
        sub.add_argument('--manifest', type=Path, required=True)
        sub.add_argument('--out', type=Path, required=True)
        if phase == 'is':
            sub.add_argument('--smoke', type=Path, required=True)
            sub.add_argument('--sandbox', type=Path, required=True)
        if phase == 'oos':
            sub.add_argument('--lock', type=Path, required=True)
            sub.add_argument('--expected-sha', required=True)
            sub.add_argument('--custody', type=Path, required=True)
    args = parser.parse_args()
    if args.phase == 'smoke':
        smoke(args.manifest, args.out)
    elif args.phase == 'is':
        run_is(args.manifest, args.out, args.smoke, args.sandbox)
    else:
        run_oos(args.manifest, args.out, args.lock, args.expected_sha, args.custody)


if __name__ == '__main__':
    main()
