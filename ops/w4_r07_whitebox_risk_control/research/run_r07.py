"""Custody-bound one-shot runner for the R07 price-only risk-control study."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
import re
import sys
import unittest

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
TASK = 'V4-W4-R07-WHITEBOX-RISK-CONTROL'
SOURCE_NAMES = ('run_r07.py', 'r07_account.py', 'r07_pipeline.py', 'test_r07.py')
ROLE_NAMES = ('quotes', 'pool', 'calendar', 'baselines', 'incumbent', 'industry')
IS_ZERO = ('IS_2022_plus_quote_bytes', 'IS_2022_plus_parquet_footer_bytes', 'IS_2022_plus_read_bytes')
IS_LOCK = 'W4_R07_STAGE1_LOCK.json'
SMOKE = 'UNIT_TESTS_AND_SMOKE_RECEIPT.json'
WITNESS = 'IS_SANDBOX_WITNESS_EXECUTION.json'
CUSTODY = 'OOS_CUSTODY_AUTHORIZATION.json'
ATTEMPT = 'OOS_ANALYSIS_ATTEMPT_USED.json'
REVIEW = 'PRE_OOS_REVIEW_RECEIPT.json'
IS_PROFILE = 'is.bound.sandbox.sb'
OOS_PROFILE = 'oos.sandbox.sb'
CUSTODIAN = 'custody_r07.py'
DISPATCH = 'DISPATCH_LOCAL_REFERENCE.md'
R06_LOCK_SHA = '15a2e487020afc4c9dec8ad7a9553d98f81feb7b443f0b244bf02ef2fae95331'
CHECKPOINT_SHA = '6bda964972fbd395911d8cc825da315b8bfa8b6c79a87ca0c1ebfa141fd8a032'
SAFETY = dict(owner_scope='OWNER_AUTHORIZED_PROXY_RESEARCH', pit_certified=False, FIT=0,
              RESEARCH_ONLY=True, orders_sent=False, production_allowed=False, buy_gate_updated=False,
              B2_runs=0, blackbox_fits=0, **{'8873_18874_access': 0})
DISCLOSURE = dict(hypothesis_origin='POST_REVEAL_EXPLORATION', unseen_test_claim=False,
                  long_history_scope='SH_SZ_FULL_A_SIGNED_20Y', bj_excluded_from_20y_history=True)
R05_MODULES = ('whitebox_account', 'whitebox_data', 'whitebox_features', 'whitebox_rules', 'whitebox_rounds')
R06_MODULES = ('whitebox_model', 'whitebox_train')
UPSTREAM = ('top200_stage0', 'top200_labels', 'sub_inputs', 'sub_factors')


def digest(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def load(path):
    with Path(path).open(encoding='utf-8') as stream:
        return json.load(stream)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular(path):
    path = Path(path)
    require(path.is_absolute() and path.resolve() == path and path.is_file(),
            f'REGULAR_CANONICAL_FILE_REQUIRED {path}')
    return path


def pin(ref, expected=None):
    path = regular(ref['path'])
    sha = ref['sha256']
    require((expected is None or expected == sha) and path.stat().st_size == ref['bytes']
            and digest(path) == sha, f'PIN_MISMATCH {path}')
    return path


def source_hashes():
    require({path.name for path in SOURCE.glob('*.py')} == set(SOURCE_NAMES), 'UNREGISTERED_R07_SOURCE')
    return {name: digest(SOURCE / name) for name in SOURCE_NAMES}


def load_pinned_module(name, path, expected):
    content = regular(path).read_bytes()
    require(sha256(content).hexdigest() == expected, f'SOURCE_PIN_MISMATCH {name}')
    require(name not in sys.modules, f'MODULE_ALREADY_LOADED {name}')
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    sys.modules[name] = module
    exec(compile(content, str(path), 'exec'), module.__dict__)
    return module


def bind_sources(references):
    refs = load(regular(references))
    require(refs['task'] == TASK, 'REFERENCE_TASK_MISMATCH')
    lock_path = pin(refs['r06_lock'], R06_LOCK_SHA)
    model_path = pin(refs['r06_h10_checkpoint'], CHECKPOINT_SHA)
    old_lock = load(lock_path)
    require(old_lock['IS_outputs'][model_path.name]['sha256'] == CHECKPOINT_SHA,
            'R06_LOCK_CHECKPOINT_MISMATCH')
    old_sources = old_lock['code_sha256']
    signed_upstream = {Path(path).name: sha for path, sha in old_sources['upstream'].items()}
    signers = ((R05_MODULES, old_sources['prior'], 'r05_research_dir'),
               (R06_MODULES, old_sources['local'], 'r06_research_dir'),
               (UPSTREAM, signed_upstream, None))
    paths = refs['dependency_sha256']
    loaded, verified = {}, {}
    for names, signed, root_key in signers:
        for name in names:
            filename = name + '.py'
            if root_key:
                path = Path(refs[root_key]) / filename
            else:
                matches = [Path(item) for item in paths if Path(item).name == filename]
                require(len(matches) == 1, f'UPSTREAM_SOURCE_ROLE_AMBIGUOUS {name}')
                path = matches[0]
            expected = signed[filename]
            require(paths.get(str(path)) == expected, f'REGISTRY_DISAGREES_WITH_R06 {name}')
            loaded[name] = load_pinned_module(name, path, expected)
            verified[str(path)] = expected
    inputs = loaded['whitebox_data']
    modules = tuple(loaded[key] for key in ('top200_stage0', 'sub_inputs', 'top200_labels', 'sub_factors'))
    # Reuse R05's strict reader with injected modules, bypassing its historical path resolver.
    inputs.source_modules = lambda: modules

    import r07_pipeline as pipeline

    checkpoint = pipeline.validate_checkpoint(load(model_path), old_lock)
    return inputs, pipeline, checkpoint, old_lock, verified


def phase_manifest(path, phase, old_lock):
    data = load(regular(path))
    files = data['files']
    require(set(files) == set(ROLE_NAMES), 'R07_PHASE_INPUT_ROLES_CHANGED')
    if phase in ('smoke', 'is'):
        for key, ref in files.items():
            before = old_lock['IS_inputs'][key]
            require(all(ref.get(field) == before.get(field) for field in
                        ('sha256', 'bytes', 'min_date', 'max_date', 'rows')),
                    f'PHYSICAL_IS_SOURCE_DIFFERS_FROM_SIGNED_INPUT {key}')
    else:
        require(files['industry']['sha256'] == old_lock['IS_inputs']['industry']['sha256'],
                'STATIC_INDUSTRY_IDENTITY_CHANGED')
    return data


def same_location(path, expected):
    require(path == expected and path.resolve() == expected, f'PHASE_PATH_NOT_CANONICAL {path}')
    return path


def verify_witness(inputs, path, manifest_path, data):
    witness = inputs.validate_witness(load(regular(path)), data)
    profile = regular(ROOT / 'control' / IS_PROFILE)
    allowed = {row['key']: row['path'] for row in witness['allowed_input_opens']}
    require(witness.get('task') == TASK and witness['profile_path'] == str(profile)
            and witness['profile_sha256'] == digest(profile)
            and witness['IS_inputs_manifest_sha256'] == digest(manifest_path)
            and allowed == {k: v['path'] for k, v in data['files'].items()},
            'CURRENT_IS_SANDBOX_WITNESS_MISMATCH')
    return witness


def run_smoke(inputs, pipeline, checkpoint, identity, manifest_path, raw, out):
    import numpy as np
    import test_r07

    same_location(out, ROOT / 'is' / SMOKE)
    require(not out.exists(), 'SMOKE_RECEIPT_ALREADY_EXISTS')
    witness_path = ROOT / 'is' / WITNESS
    witness = verify_witness(inputs, witness_path, manifest_path, raw)
    test_r07.FROZEN_CHECKPOINT = checkpoint
    suite = unittest.defaultTestLoader.loadTestsFromModule(test_r07)
    capture = StringIO()
    result = unittest.TextTestRunner(stream=capture, verbosity=2).run(suite)
    require(result.wasSuccessful() and result.testsRun >= 10 and not result.skipped,
            'R07_FOCUSED_TESTS_FAILED\n' + capture.getvalue())
    manifest = inputs.source_manifest(manifest_path, is_only=True)
    stage = inputs.read_stage(manifest, phase='smoke')
    require(tuple(map(str, stage.tape.days[stage.start:stage.stop])) == inputs.SMOKE_DAYS,
            'SMOKE_TEN_DAY_BOUNDARY_MISMATCH')
    days = []
    for i in range(stage.start, stage.stop):
        strict = inputs.board(stage, i, strict=True)
        legacy = inputs.board(stage, i, strict=False)
        days.append(dict(trade_date=str(stage.tape.days[i]), possible=int(stage.tape.common_pool[i].sum()),
                         strict_observed=int(np.isfinite(strict).sum()), strict_winners=int(np.nansum(strict)),
                         legacy_observed=int(np.isfinite(legacy).sum()), legacy_winners=int(np.nansum(legacy))))
    possible = sum(day['possible'] for day in days)
    strict_rate = sum(day['strict_observed'] for day in days) / possible
    legacy_rate = sum(day['legacy_observed'] for day in days) / possible
    require(min(strict_rate, legacy_rate) >= .80
            and all(day['strict_winners'] == day['legacy_winners'] == 200 for day in days),
            'SMOKE_DENOMINATOR_OR_DAILY_WINNER_COUNT_FAILED')
    validate_identity(identity)
    inputs.write_json(out, dict(task=TASK, **SAFETY, **DISCLOSURE, status='PASS', days=days,
                                **{key: witness[key] for key in IS_ZERO},
                                effective_denominator_rate=strict_rate,
                                legacy_effective_denominator_rate=legacy_rate,
                                unit_tests_pass=result.testsRun, unit_tests_total=result.testsRun,
                                unit_test_names_and_results=capture.getvalue().splitlines(),
                                manifest_sha256=digest(manifest_path), identity=identity,
                                sandbox_sha256=digest(witness_path),
                                input_sha256={key: entry['sha256'] for key, entry in manifest['files'].items()},
                                checkpoint_folds=len(checkpoint['fold_models']), quote_decode_end=inputs.SMOKE_LAST,
                                physical_quote_bound_is=inputs.CUTOFF))
    pipeline.log('smoke_pass', tests=result.testsRun, strict_rate=strict_rate, legacy_rate=legacy_rate)


def validate_identity(identity):
    require(identity['research_sources_sha256'] == source_hashes()
            and all(digest(path) == sha for path, sha in identity['executed_dependency_sha256'].items())
            and all(digest(ref['path']) == ref['sha256'] for ref in identity['frozen_files'].values()),
            'FROZEN_EXECUTION_IDENTITY_CHANGED')


def is_lock(inputs, pipeline, checkpoint, identity, options, raw):
    same_location(options.out, ROOT / 'is')
    same_location(options.smoke, options.out / SMOKE)
    same_location(options.sandbox, options.out / WITNESS)
    lock_path = options.out / IS_LOCK
    require(not lock_path.exists(), 'R07_IS_LOCK_ALREADY_EXISTS')
    witness = verify_witness(inputs, options.sandbox, options.manifest, raw)
    smoke = load(regular(options.smoke))
    require(smoke['task'] == TASK and smoke['status'] == 'PASS' and smoke['FIT'] == 0
            and all(smoke.get(key) == 0 for key in IS_ZERO)
            and smoke['manifest_sha256'] == digest(options.manifest)
            and smoke['identity'] == identity and smoke['sandbox_sha256'] == digest(options.sandbox)
            and smoke['input_sha256'] == {key: ref['sha256'] for key, ref in raw['files'].items()}
            and min(smoke['effective_denominator_rate'], smoke['legacy_effective_denominator_rate']) >= .80
            and smoke['unit_tests_pass'] == smoke['unit_tests_total'] >= 10
            and tuple(day['trade_date'] for day in smoke['days']) == inputs.SMOKE_DAYS,
            'CURRENT_SMOKE_RECEIPT_MISMATCH')
    manifest = inputs.source_manifest(options.manifest, is_only=True)
    receipt = pipeline.analyze(manifest, options.out, 'is', checkpoint)
    validate_identity(identity)
    inputs.write_json(options.out / pipeline.RECEIPT, dict(task=TASK, **receipt, status='COMPLETED'))
    lock = dict(task=TASK, phase='IS_LOCKED', **SAFETY, **DISCLOSURE,
                **{key: witness[key] for key in IS_ZERO}, identity=identity, split=receipt['split'],
                IS_source_manifest=dict(path=str(options.manifest), sha256=digest(options.manifest)),
                IS_inputs=manifest['files'], smoke=dict(path=str(options.smoke), sha256=digest(options.smoke)),
                sandbox=dict(path=str(options.sandbox), sha256=digest(options.sandbox),
                             profile_sha256=witness['profile_sha256']),
                IS_outputs=receipt['outputs'],
                IS_stage_receipt_sha256=digest(options.out / pipeline.RECEIPT), **receipt['selection'])
    lock['lock_sha256'] = inputs.canonical_hash(lock)
    inputs.write_json(lock_path, lock)
    pipeline.log('is_lock_written', sha256=digest(lock_path), selection=receipt['selection'])


def verify_oos_lock(inputs, pipeline, identity, path, expected):
    same_location(path, ROOT / 'is' / IS_LOCK)
    require(re.fullmatch('[a-f0-9]{64}', expected) and digest(regular(path)) == expected,
            'OOS_LOCK_FILE_IDENTITY_CHANGED')
    lock = load(path)
    payload = {k: v for k, v in lock.items() if k != 'lock_sha256'}
    require(lock['lock_sha256'] == inputs.canonical_hash(payload) and lock.get('task') == TASK
            and lock.get('phase') == 'IS_LOCKED' and lock.get('split') == pipeline.IS_SPLIT
            and lock.get('identity') == identity
            and all(lock.get(key) == value for key, value in {**SAFETY, **DISCLOSURE}.items())
            and all(lock.get(key) == 0 for key in IS_ZERO)
            and set(lock['IS_outputs']) == {pipeline.SCORECARD, pipeline.ANNUAL, pipeline.RESIDUALS, pipeline.LEDGER},
            'OOS_IS_LOCK_CONTENT_MISMATCH')
    for key in ('IS_source_manifest', 'smoke', 'sandbox'):
        ref = lock[key]
        require(digest(regular(ref['path'])) == ref['sha256'], f'LOCKED_EVIDENCE_CHANGED {key}')
    for name, ref in lock['IS_outputs'].items():
        pin(dict(ref, path=str(path.parent / name)))
    require(digest(path.parent / pipeline.RECEIPT) == lock['IS_stage_receipt_sha256'],
            'LOCKED_STAGE_RECEIPT_CHANGED')
    frozen = load(path.parent / pipeline.LEDGER)['frozen_selection']
    require(all(lock.get(key) == value for key, value in frozen.items()), 'LOCKED_SELECTOR_CHANGED')
    return lock, frozen


def claim_oos(inputs, pipeline, identity, options):
    out = same_location(options.out, ROOT / 'oos')
    same_location(options.custody, out / CUSTODY)
    require(options.manifest.parent == out and not (out / ATTEMPT).exists(),
            'OOS_SCOPE_OR_ATTEMPT_ALREADY_USED')
    custody = load(regular(options.custody))
    review_path = regular(ROOT / 'control' / REVIEW)
    refs_sha = identity['frozen_files']['references']['sha256']
    out_profile = regular(ROOT / 'control' / OOS_PROFILE)
    require(custody.get('task') == TASK and custody.get('status') == 'AUTHORIZED'
            and custody.get('attempt') == 1 and custody.get('lock_sha256') == options.expected_sha
            and custody.get('review_status') == 'PASS' and custody.get('review_receipt_path') == str(review_path)
            and custody.get('review_receipt_sha256') == digest(review_path)
            and custody.get('references_sha256') == refs_sha
            and custody.get('oos_profile_sha256') == digest(out_profile), 'OOS_AUTHORIZATION_INVALID')
    review = load(review_path)
    expected = dict(task=TASK, status='PASS', lock_sha256=options.expected_sha,
                    reviewer_role='sol_high_reviewer', independent=True, FIT=0,
                    research_sources_sha256=identity['research_sources_sha256'],
                    IS_profile_sha256=digest(ROOT / 'control' / IS_PROFILE),
                    references_sha256=refs_sha, orchestrator_sha256=digest(ROOT / 'control' / CUSTODIAN),
                    **dict.fromkeys(IS_ZERO, 0))
    require(review.get('reviewer') and review.get('writer') and review['reviewer'] != review['writer']
            and all(review.get(k) == v for k, v in expected.items()), 'OOS_INDEPENDENT_REVIEW_INVALID')
    manifest_sha = digest(regular(options.manifest))
    require(custody['manifest_sha256'] == manifest_sha, 'OOS_MANIFEST_AUTHORIZATION_MISMATCH')
    inputs.write_json(out / ATTEMPT, dict(task=TASK, status='ATTEMPT_CLAIMED', attempt=1,
                                         lock_sha256=options.expected_sha, manifest_sha256=manifest_sha,
                                         review_receipt_sha256=digest(review_path),
                                         custody_sha256=digest(options.custody)))
    pipeline.log('oos_attempt_claimed_before_payload', marker=str(out / ATTEMPT))


def main():
    parser = ArgumentParser(description=__doc__)
    phases = parser.add_subparsers(dest='phase', required=True)
    for phase in ('smoke', 'is', 'oos'):
        sub = phases.add_parser(phase)
        for flag in ('references', 'manifest', 'out'):
            sub.add_argument('--' + flag, type=Path, required=True)
        if phase == 'is':
            sub.add_argument('--smoke', type=Path, required=True)
            sub.add_argument('--sandbox', type=Path, required=True)
        if phase == 'oos':
            sub.add_argument('--lock', type=Path, required=True)
            sub.add_argument('--expected-sha', required=True)
            sub.add_argument('--custody', type=Path, required=True)
    options = parser.parse_args()
    try:
        inputs, pipeline, checkpoint, prior_lock, executed = bind_sources(options.references)
        refs = load(options.references)
        frozen_files = {name: {'path': refs[name]['path'], 'sha256': refs[name]['sha256']}
                        for name in ('r06_lock', 'r06_h10_checkpoint')}
        for name, path in (('references', options.references), ('dispatch', ROOT / DISPATCH),
                           ('is_profile', ROOT / 'control' / IS_PROFILE),
                           ('custodian', ROOT / 'control' / CUSTODIAN)):
            frozen_files[name] = {'path': str(regular(path)), 'sha256': digest(path)}
        identity = dict(frozen_files=frozen_files, research_sources_sha256=source_hashes(),
                        executed_dependency_sha256=executed)
        if options.phase == 'oos':
            _, frozen = verify_oos_lock(inputs, pipeline, identity, options.lock, options.expected_sha)
            claim_oos(inputs, pipeline, identity, options)
            raw = phase_manifest(options.manifest, 'oos', prior_lock)
            require(raw.get('stage1_lock') == {'path': str(options.lock), 'sha256': options.expected_sha},
                    'OOS_INPUTS_LOCK_BINDING_MISMATCH')
            manifest = inputs.source_manifest(options.manifest, is_only=False)
            receipt = pipeline.analyze(manifest, options.out, 'oos', checkpoint, frozen)
            validate_identity(identity)
            inputs.write_json(options.out / pipeline.RECEIPT, dict(task=TASK, **receipt, status='COMPLETED'))
            pipeline.log('single_oos_completed', scorecard_rows=receipt['scorecard_rows'])
        else:
            same_location(options.manifest, ROOT / 'is' / 'IS_INPUTS_FINAL.json')
            raw = phase_manifest(options.manifest, options.phase, prior_lock)
            if options.phase == 'smoke':
                run_smoke(inputs, pipeline, checkpoint, identity, options.manifest, raw, options.out)
            else:
                is_lock(inputs, pipeline, checkpoint, identity, options, raw)
    except Exception as exc:
        print(json.dumps({'task': TASK, 'phase': options.phase, 'status': 'FAILED',
                          'error': type(exc).__name__, 'detail': str(exc)}, ensure_ascii=False),
              file=sys.stderr, flush=True)
        raise
    return os.EX_OK


if __name__ == '__main__':
    raise SystemExit(main())
