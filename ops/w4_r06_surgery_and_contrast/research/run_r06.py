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
from whitebox_rounds import hit_parts, rosters, write_rows
from r06_account import replay_surgery
from r06_contrast import summarize

TASK = 'V4-W4-R06-R3-SURGERY-AND-TOP200-CONTRAST-01'
IS_SPLIT = 'IS_2008_2021'
OOS_SPLIT = 'REVEALED_DEV_OOT_2022_2026'
IS_LOCK = 'W4_R06_STAGE1_LOCK.json'
SMOKE = 'UNIT_TESTS_AND_SMOKE_RECEIPT.json'
CUSTODY = 'OOS_CUSTODY_AUTHORIZATION.json'
ATTEMPT = 'OOS_ANALYSIS_ATTEMPT_USED.json'
CODE = ('run_r06.py', 'r06_account.py', 'r06_contrast.py', 'test_r06.py')
COSTS = (60, 40)
BASELINE = 'V4_DUALCORE'
S1_ARMS = {'S1_R3_HALF': .5, 'S1_R3_OFF': 0.}
S2_ARM = 'S2_R1_TILT'
S3_ARM = 'S3_COMBINED'
BASELINE_60 = {'cagr': 0.06913085798251872, 'sharpe': 0.5754302447981069,
               'maxdd': -0.16071060342591115, 'top200_lift': 0.7735120555062245}
SAFETY = dict(inputs.SAFETY, A_runs=0, B_runs=0, C_runs=0)
IS_ZERO_FIELDS = ('IS_2022_plus_quote_bytes', 'IS_2022_plus_parquet_footer_bytes', 'IS_2022_plus_read_bytes')
REGISTERED = {
    'scope': SAFETY,
    'S1': {'arms': S1_ARMS, 'when': 'RAW_R3_B1_POSITIVE_CONFIRMED_TIER_ONLY',
           'action': 'Multiply the existing cash- and tier-limited budget for each new ticket. Retain unspent '
                     'cash; existing positions and routing follow the frozen ledger.'},
    'S2': {'when': 'RAW_R1_IN_B1_AND_OLD28_R1', 'boost': 'AMT20_PCT<=1/3 OR VR20>=1.5',
           'penalty': 'WHITE_BIAS>0.12 AND POS250>0.60 overrides boost',
           'scale': [1.5, .5], 'max_normalized_scale': 2.,
           'allocation': 'Committed incumbent pending roster (at most five per leg/slot); preserve equal-ticket '
                         'intended total and apply weights before open validity rejection, with no reallocation.'},
    'S3': 'Apply the IS 60bp S1 winner to raw R3 B1 and the fixed S2 intervention to raw R1.',
    'selection': 'IS S1 winner lexicographic max Calmar, Sharpe, MaxDD; finite leads missing, HALF wins exact tie.',
    'oos_headline_selection': 'Descriptive 60bp surgery ranking by Calmar, Sharpe, MaxDD; fixed arm order for ties.',
    'account_baseline': 'Prior frozen W2 strict ledger, not separately published native netting.',
    'account_costs_bp': {'IS': [60], 'OOS': list(COSTS)}, 'baseline_60_bridge': BASELINE_60, 'baseline_60_tolerance': 1e-10,
    'annual_p5': 'Trades with observed exit in the row calendar year; marks and P&L remain phase-continuous.',
    'top200': {'board': 'STRICT_BUYABLE_CLOSE_H2_TOP200; frozen W4 outcome ranking; no production/online use.',
               'horizon_labels': 'Independent H5/H10 outcomes, D+1 open to scheduled horizon close, '
                                 'reject unresolved exits, net 30 plus 30bp. Win >= +10%, fail <= -5%, neutral otherwise.',
               'missing': 'Unknown maturity/feature separately counted; discrimination on finite win/fail only.',
               'cutoff': 'IS max signed Youden J across both orientations; ties prefer raw AUC direction then high '
                         'at neutral AUC, then leftmost sorted separating interval. Use the observed edge on '
                         'the positive side and an inclusive comparison; OOS fixed application only.',
               'ranking': 'Per horizon, abs(AUC_high-0.5) desc, empirical KS desc, feature key asc. Static '
                          'industry peer counts and categories are excluded from headline ranking; use only ABOVE as the '
                          'representative for complementary WHITE_YELLOW indicators.',
               'stability': 'AUC sign uses the IS and OOS AUC_high sides of 0.5; locked-cutoff stability uses J sign, '
                            'neutral/unidentifiable reported missing.',
               'AMT20': 'AMT20 percentile on frozen common pool at signal close with tie-average ranks; quintile '
                        'boundaries inclusive on smaller group.',
               'industry': 'STATIC_INDUSTRY_EXPLORATORY_ONLY; same-day H2 outcome membership includes self; '
                           'post-outcome descriptive; unknown mapping excluded from category statistics. Matched-day contrast '
                           'equally averages the difference of valid-observation group means over days with both '
                           'industry cohorts represented, separately by horizon.'},
}
OUTPUTS = {
    'scorecard': 'SURGERY_SCORECARD_IS_OOS.csv',
    'annual': 'SURGERY_ANNUAL_RETURNS_IS_OOS.csv',
    'contrast': 'TOP200_WIN_VS_FAIL_CONTRAST_IS_OOS.csv',
    'resonance': 'TOP200_INDUSTRY_RESONANCE_CONTRAST_IS_OOS.csv',
    'top10': 'TOP200_CONTRAST_TOP10.csv',
}


def log(event, **values):
    print({'task': TASK, 'event': event, **values}, flush=True)


def code_hashes():
    pinned_prior()
    return {'local': {name: inputs.digest(SOURCE / name) for name in CODE}, 'prior': PRIOR_PINS,
            'upstream': inputs.reference_hashes()}


def required_sources(manifest):
    if not {'incumbent', 'industry'} <= set(manifest['files']):
        raise ValueError('REQUIRED_FROZEN_INCUMBENT_OR_INDUSTRY_MISSING')
    return manifest


def smoke(manifest_path, out):
    if out != ROOT / 'is' / SMOKE or out.exists():
        raise ValueError('SMOKE_OUTPUT_PATH_OR_STATE_INVALID')
    before = code_hashes()
    suite = unittest.defaultTestLoader.loadTestsFromName('test_r06')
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
                 for key in ('calmar', 'sharpe', 'maxdd'))


def best_s1(cards):
    return max(S1_ARMS, key=lambda arm: performance_rank(cards[arm]))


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
    bridge_deltas = None
    baseline_60 = replay(stage, BASELINE, 60, plan, ('B1', 'PFT'), (10, 5), reference='W2', weights=weights)
    if not is_phase:
        bridge_deltas = bridge(card(stage, outcome, baseline_60, baseline_60, split, BASELINE, 60))
        log('baseline_60_bridge_pass', deltas=bridge_deltas)
    features = make_features(stage)
    log('condition_time_features_ready', split=split)
    contrast, resonance, top10, rule_lock = summarize(stage, features, outcome, split,
                                                      frozen=None if is_phase else frozen['contrast'])
    log('fixed_top200_labels_and_contrasts_ready', split=split, top10_rows=len(top10))
    scores, years = [], []
    for cost in (60,) if is_phase else COSTS:
        baseline = baseline_60 if cost == 60 else replay(stage, BASELINE, cost, plan, ('B1', 'PFT'), (10, 5),
                                                         reference='W2', weights=weights)
        books = {BASELINE: baseline}
        for name, scale in S1_ARMS.items():
            books[name] = replay_surgery(stage, name, cost, plan, ('B1', 'PFT'), (10, 5), weights=weights,
                                         r3_scale=scale)
        books[S2_ARM] = replay_surgery(stage, S2_ARM, cost, plan, ('B1', 'PFT'), (10, 5), weights=weights,
                                      tilt=features)
        cards = {name: card(stage, outcome, book, baseline, split, name, cost) for name, book in books.items()}
        if cost == 60:
            s1_winner = best_s1(cards) if is_phase else frozen['s1_winner']
        combo = replay_surgery(stage, S3_ARM, cost, plan, ('B1', 'PFT'), (10, 5), weights=weights,
                               r3_scale=S1_ARMS[s1_winner], tilt=features)
        books[S3_ARM] = combo
        cards[S3_ARM] = card(stage, outcome, combo, baseline, split, S3_ARM, cost)
        for name, value in cards.items():
            scores.append(dict(value, combined_s1=s1_winner, **{
                f'delta_{key}': value[key] - cards[BASELINE][key] if None not in (value[key], cards[BASELINE][key])
                else None for key in ('cagr', 'sharpe', 'maxdd', 'calmar', 'p5', 'annualized_two_way_turnover')
            }))
            years.extend(reconcile_rows(books[name], split, name, cost))
    top_counts = (outcome.strict == 1).sum(axis=1)
    raw = stage.raw_regimes[stage.start:stage.stop]
    confirmation = stage.confirmed[stage.start:stage.stop]
    eligible = np.asarray(TIERS)[confirmation - 1] > 0
    receipt = {'task': TASK, 'split': split, **SAFETY, 'status': 'STAGE_OUTPUTS_WRITTEN',
               'first_signal_date': str(stage.tape.days[stage.start]), 'last_signal_date': str(stage.tape.days[stage.stop - 1]),
               'scored_sessions': len(raw), 'top200_sessions': int((top_counts > 0).sum()),
               'top200_full_200_sessions': int((top_counts == 200).sum()),
               'top200_rows': int(top_counts.sum()), 'selected_is_s1': s1_winner, 'oos_baseline_bridge_deltas': bridge_deltas,
               'regime_counts': {f'R{r}': {'raw_sessions': int((raw == f'R{r}').sum()),
                                         'confirmed_positive_B1_tier_sessions': int(((raw == f'R{r}') & eligible).sum())}
                                 for r in range(1, 6)},
               'retrospective_market_cap_rows_written': 0, 'industry_scope': 'STATIC_INDUSTRY_EXPLORATORY_ONLY'}
    results = dict(scorecard=scores, annual=years, contrast=contrast, resonance=resonance, top10=top10)
    for key, filename in OUTPUTS.items():
        write_rows(out / filename, results[key])
    receipt['outputs'] = {filename: {'sha256': inputs.digest(out / filename), 'rows': len(results[key])}
                          for key, filename in OUTPUTS.items()}
    inputs.write_json(out / 'STAGE_RECEIPT.json', receipt)
    return receipt, {'s1_winner': s1_winner, 'contrast': rule_lock}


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
            **{key: witness[key] for key in IS_ZERO_FIELDS},
            'proxy_disclosure': inputs.PROXY_DISCLOSURE + ' Frozen SH/SZ coverage excludes Beijing exchange. '
                                'The 37-class static industry mapping is diagnostic only.',
            'IS_source_manifest': {'path': str(manifest_path), 'sha256': inputs.digest(manifest_path)},
            'IS_inputs': manifest['files'], 'code_sha256': before, 'predeclared_rules': REGISTERED,
            'lock_type': 'POST_PREVIOUS_RESULTS_EXPLORATORY_IS_RULE_FREEZE',
            'smoke': {'path': str(smoke_path), 'sha256': inputs.digest(smoke_path)},
            'sandbox': {'path': str(sandbox_path), 'sha256': inputs.digest(sandbox_path),
                        'profile_sha256': witness['profile_sha256']},
            'IS_outputs': receipt['outputs'], 'IS_stage_receipt_sha256': inputs.digest(out / 'STAGE_RECEIPT.json'),
            'IS_rules': rules}
    lock['lock_sha256'] = inputs.canonical_hash(lock)
    inputs.write_json(out / IS_LOCK, lock)
    log('stage1_lock_written', path=str(out / IS_LOCK), sha256=inputs.digest(out / IS_LOCK),
        selected_is_s1=rules['s1_winner'])


def verify_lock(lock_path, expected):
    if (lock_path != ROOT / 'is' / IS_LOCK or lock_path.is_symlink()
            or not re.fullmatch('[a-f0-9]{64}', expected) or inputs.digest(lock_path) != expected):
        raise ValueError('OOS_FROZEN_LOCK_IDENTITY_MISMATCH')
    lock = inputs.read_json(lock_path)
    if (lock.get('task') != TASK or lock.get('phase') != 'IS_LOCKED'
            or any(lock.get(key) != value for key, value in SAFETY.items())
            or any(lock.get(key) != 0 for key in IS_ZERO_FIELDS)
            or lock.get('code_sha256') != code_hashes() or lock.get('predeclared_rules') != REGISTERED
            or lock.get('IS_rules', {}).get('s1_winner') not in S1_ARMS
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
