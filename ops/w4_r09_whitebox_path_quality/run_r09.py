"""Bind R09 to pure IS files, eighteen solver calls, and one post-lock OOS attempt."""

from argparse import ArgumentParser
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
R08 = HERE.parent / 'w4_r08_whitebox_top200_dual_score'
sys.path.insert(1, str(R08))
import run_r08 as custody

TASK = 'V4-W4-R09-WHITEBOX-PATH-QUALITY'
R08_LOCK_SHA = 'a189bf5ae411a18e91c059c3397ab9f0c7664e32b01489f9ebb623628347736e'
LOCK = 'W4_R09_STAGE1_LOCK.json'
CONTRACT = 'R09_PRE_FIT_CONTRACT.json'
UNIT = 'UNIT_TESTS_AND_SMOKE_RECEIPT.json'
REVIEW = 'PRE_FIT_REVIEW.json'
FIT_BUDGET = 18
IS_POLICY = dict(sharpe_gt=.294, maxdd_ge=-.5587, top200_lift_ge=1.25)


def now():
    return datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()


def code_hashes():
    return custody.sources() | {str(path.relative_to(HERE.parent)): custody.digest(path)
                                for path in sorted(HERE.glob('*.py'))}


def verify_review(path, binding_key, expected):
    item = custody.read(path)
    if (item.get('status') != 'PASS' or item.get(binding_key) != expected
            or item.get('reviewer') == item.get('writer') or not item.get('independent')):
        raise ValueError(f'INDEPENDENT_REVIEW_INVALID {path.name}')
    return item


def prepare(root, prior_r07, prior_r08):
    r08 = prior_r08 / 'is' / custody.IS_LOCK
    previous = custody.pinned(r08, R08_LOCK_SHA)
    if previous['selection']['arm'] != 'W_70_30__F0_BASE__H10_BUF20':
        raise ValueError('SIGNED_R08_COMPARATOR_CHANGED')
    custody.prepare_is(root, prior_r07)
    config = custody.read(root / 'is/IS_RUN_CONFIG.json')
    r09_contract = root / 'is' / CONTRACT
    refs = custody.read(config['refs'])
    manifest = custody.pinned(config['is_manifest'], custody.SIGNED_IS)
    forbidden = [*config['denied_paths'], str(prior_r08 / 'oos/OOS_INPUTS.json'),
                 str(prior_r08 / 'oos/WB_DUAL_SCORE_SCORECARD_IS_OOS.csv')]
    paths = [*forbidden, str(root / 'oos/OOS_INPUTS.json')]
    custody.write(r09_contract, dict(task=TASK, sources=code_hashes(), r08_is_lock=str(r08),
                  r08_is_lock_sha256=R08_LOCK_SHA, fit_budget=FIT_BUDGET, is_policy=IS_POLICY,
                  prohibited_market_paths=paths, IS_manifest_sha256=custody.SIGNED_IS, **custody.SAFETY,
                  **custody.ZERO_READ, created_at=now()))
    deps = [config['refs'], refs['r06_lock']['path'], config['h5'], refs['r06_h10_checkpoint']['path'],
            *refs['dependency_sha256'], r08, root / REVIEW]
    sandbox = custody.profile(root, 'is', [config['is_manifest'],
                              *(item['path'] for item in manifest['files'].values())], deps)
    sandbox += custody.rule('allow', 'file-read-data', 'subpath', HERE)
    (root / 'is.sb').write_text(sandbox, encoding='utf-8')


def bind(root):
    contract = custody.read(root / 'is' / CONTRACT)
    if contract['sources'] != code_hashes():
        raise ValueError('R09_SOURCE_HASH_DRIFT')
    config, reader, ret, upstream = custody.binding(root)
    frozen_r08 = custody.pinned(contract['r08_is_lock'], R08_LOCK_SHA)
    if frozen_r08['IS_manifest_sha256'] != custody.SIGNED_IS:
        raise ValueError('R08_COMPARATOR_IS_SCOPE_CHANGED')
    return contract, config, reader, ret['10'], frozen_r08['clean_models']['10'], upstream


def is_witness(contract):
    # The prospective per-run OOS manifest doesn't exist yet. All historical paths do.
    known = [path for path in contract['prohibited_market_paths'] if 'R09_' not in path]
    return custody.gate_witness({'denied_paths': known})


def smoke(root):
    from io import StringIO
    import unittest

    contract, config, reader, ret, _, _ = bind(root)
    import test_r07
    import test_r09
    test_r07.FROZEN_CHECKPOINT = ret
    stream = StringIO()
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(test)
                               for test in (test_r09.PathTests, test_r07.AccountTests, test_r07.LockedLogicTests))
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    print(stream.getvalue(), flush=True)
    if not result.wasSuccessful():
        raise ValueError('R09_SMOKE_UNIT_FAILURE')
    witness = is_witness(contract)
    manifest = reader.source_manifest(config['is_manifest'], is_only=True)
    stage = reader.read_stage(manifest, phase='smoke')
    from path_features import extend_design
    from whitebox_features import make_features
    from whitebox_model import make_design
    design = extend_design(stage, make_design(stage, make_features(stage)))
    observed = []
    for d in range(stage.start, stage.stop):
        hit = reader.board(stage, d, strict=True)
        alignment = (design.day == d) & design.complete['PATH_QUALITY']
        observed.append(dict(date=str(stage.tape.days[d]), possible=int(stage.tape.common_pool[d].sum()),
                             hits=int(reader.np.nansum(hit)), known=int(reader.np.isfinite(hit).sum()),
                             feature_complete=int(alignment.sum())))
    if tuple(x['date'] for x in observed) != reader.SMOKE_DAYS:
        raise ValueError('R09_SMOKE_DATE_AXIS')
    coverage = sum(x['known'] for x in observed) / sum(x['possible'] for x in observed)
    if coverage < .8 or any(x['hits'] != 200 or x['feature_complete'] < 10 for x in observed):
        raise ValueError('R09_SMOKE_COVERAGE')
    custody.write(root / 'is' / UNIT, dict(task=TASK, status='PASS', units_passed=result.testsRun,
                  units_total=result.testsRun, effective_denominator_rate=coverage, daily=observed,
                  FIT=0, sources=code_hashes(), witness=witness))
    print(f'R09_SMOKE_PASS {coverage:.8f} {result.testsRun}/{result.testsRun} FIT=0', flush=True)


def stage1(root):
    contract, config, reader, ret, clean, dependencies = bind(root)
    pre_fit = verify_review(root / REVIEW, 'contract_sha256', custody.digest(root / 'is' / CONTRACT))
    witness = is_witness(contract)
    out = root / 'is'
    receipt = custody.read(out / UNIT)
    if receipt['status'] != 'PASS' or receipt['FIT'] != 0 or receipt['sources'] != code_hashes():
        raise ValueError('EXACT_R09_SMOKE_REQUIRED')
    from pq_replay import execute
    from pq_model import FAMILIES, GRID, HORIZON
    from path_features import MODEL_FEATURES, PATH_FEATURES
    inputs = reader.source_manifest(config['is_manifest'], is_only=True)
    start = monotonic()
    starts, finishes = [], []
    with (out / 'FIT_JOURNAL.jsonl').open('x', encoding='utf-8') as journal:
        def emit(tag, event=None, **values):
            line = dict(tag=tag, event=event or tag, elapsed_seconds=monotonic()-start, **values)
            if event == 'FIT_STARTED':
                if len(starts) >= FIT_BUDGET or tag in starts:
                    raise ValueError('EXACT_FIT_BUDGET_EXCEEDED')
                starts.append(tag)
            elif event == 'FIT_FINISHED':
                finishes.append(tag)
            if event:
                journal.write(json.dumps(line, allow_nan=False) + '\n')
                journal.flush()
                os.fsync(journal.fileno())
            print(line, flush=True)

        findings = execute(inputs, out, 'is', ret, clean, emit)
    if len(starts) != FIT_BUDGET or starts != finishes or any(
        sum(tag.startswith(family+'/') for tag in starts) != 6 for family in FAMILIES
    ):
        raise ValueError('EXACT_R09_FIT_CONTRACT_FAILED')
    lock = dict(task=TASK, **custody.SAFETY, **custody.ZERO_READ, **findings,
                FIT=len(starts), huber_fits=6, logistic_fits=12, stage='IS_LOCKED',
                grid=GRID, features=list(MODEL_FEATURES), path_features=list(PATH_FEATURES),
                horizon=HORIZON, clean_top200_target='SH_SZ_FULL_QUOTED_MARKET_RANK_THEN_STRICT_COMMON_POOL',
                left_tail_target='D+1_OPEN_TO_EXIT_OPEN_PRIOR_SESSION_LOW_AT_OR_BELOW_MINUS_10PCT',
                IS_policy=IS_POLICY, IS_contract_sha256=custody.digest(out/CONTRACT),
                pre_fit_review_sha256=custody.digest(root/REVIEW), independent_pre_fit=pre_fit['status'],
                r08_is_lock_sha256=R08_LOCK_SHA, IS_witness=witness, code_sha256=code_hashes(),
                IS_sandbox_sha256=custody.digest(root/'is.sb'), exact_inputs=inputs['files'],
                upstream_sha256=dependencies, fit_ids=starts, OOS_required_passes=1,
                result_sha256={path.name:custody.digest(path) for path in out.iterdir()
                               if path.is_file() and path.name != 'IS_RUN_CONFIG.json'})
    custody.write(out / LOCK, lock)
    (out / LOCK).chmod(0o444)
    print(f'R09_IS_LOCK {custody.digest(out / LOCK)} {findings["selection"]}', flush=True)


def launch_oos(root, prior_r08):
    lock_path = root / 'is' / LOCK
    sha = custody.digest(lock_path)
    review = root / 'PRE_OOS_REVIEW_RECEIPT.json'
    verify_review(review, 'lock_sha256', sha)
    lock = custody.read(lock_path)
    if lock['code_sha256'] != code_hashes() or lock['FIT'] != FIT_BUDGET:
        raise ValueError('R09_LOCK_NOT_LAUNCHABLE')
    config = custody.read(root / 'is/IS_RUN_CONFIG.json')
    contract = custody.read(root / 'is' / CONTRACT)
    refs = custody.pinned(config['refs'], custody.SIGNED_REGISTRY)
    r08_claim = custody.read(prior_r08 / 'oos/OOS_ATTEMPT_USED.json')
    if r08_claim['lock_sha256'] != R08_LOCK_SHA or r08_claim['attempt'] != 1:
        raise ValueError('R08_OOS_CUSTODY_MISMATCH')
    r08_source = prior_r08 / 'oos/OOS_INPUTS.json'
    manifest = custody.pinned(r08_source, r08_claim['manifest_sha256'])
    if set(manifest['files']) != set(lock['exact_inputs']) or any(
        manifest['files'][name]['sha256'] != sha for name, sha in custody.SIGNED_OOS.items()
    ):
        raise ValueError('SIGNED_R09_OOS_ROLE_MISMATCH')
    out = root / 'oos'
    manifest_path = out / 'OOS_INPUTS.json'
    manifest['stage1_lock'] = {'path':str(lock_path), 'sha256':sha}
    custody.write(manifest_path, manifest)
    sandbox = root / 'oos.sb'
    refs = [config['refs'], refs['r06_lock']['path'], config['h5'], refs['r06_h10_checkpoint']['path'],
            *refs['dependency_sha256'], root / 'is/IS_RUN_CONFIG.json', root / 'is' / CONTRACT,
            contract['r08_is_lock'], lock_path]
    profile = custody.profile(root, 'oos', [item['path'] for item in manifest['files'].values()], refs)
    profile += custody.rule('allow', 'file-read-data', 'subpath', HERE)
    sandbox.write_text(profile, encoding='utf-8')
    custody.write(out / 'OOS_ATTEMPT_USED.json', dict(task=TASK, status='CLAIMED', attempt=1, lock_sha256=sha,
                  review_sha256=custody.digest(review), manifest_sha256=custody.digest(manifest_path),
                  profile_sha256=custody.digest(sandbox), prior_R08_OOS_manifest_sha256=r08_claim['manifest_sha256'],
                  created_at=now()))
    subprocess.run(['/usr/bin/sandbox-exec', '-f', str(sandbox), sys.executable, '-B',
                   str(Path(__file__).resolve()), 'oos', '--root', str(root)], check=True)


def run_oos(root):
    _, _, reader, ret, clean, _ = bind(root)
    out = root / 'oos'
    claim = custody.read(out / 'OOS_ATTEMPT_USED.json')
    lock_path = root / 'is' / LOCK
    lock = custody.pinned(lock_path, claim['lock_sha256'])
    if lock['code_sha256'] != code_hashes() or claim['manifest_sha256'] != custody.digest(out/'OOS_INPUTS.json'):
        raise ValueError('R09_OOS_CLAIM_LOCK_MISMATCH')
    custody.write(out / 'OOS_PAYLOAD_STARTED.json', dict(task=TASK, FIT=0, lock_sha256=claim['lock_sha256']))
    from pq_replay import execute
    manifest = reader.source_manifest(out / 'OOS_INPUTS.json', is_only=False)
    start = monotonic()
    def emit(tag, **values):
        print(dict(tag=tag, elapsed_seconds=monotonic()-start, **values), flush=True)

    findings = execute(manifest, out, 'oos', ret, clean, emit, lock=lock)
    findings.pop('models')
    hashes = {path.name:custody.digest(path) for path in out.glob('*.csv')}
    custody.write(out / 'OOS_RECEIPT.json', dict(task=TASK, completed_passes=1, FIT=0,
                  lock_sha256=claim['lock_sha256'], result_sha256=hashes,
                  elapsed_seconds=monotonic()-start, **findings))


def main():
    parser = ArgumentParser()
    parser.add_argument('phase', choices=('prepare-is','smoke','is','launch-oos','oos'))
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--prior-r07', type=Path)
    parser.add_argument('--prior-r08', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.phase == 'prepare-is':
        prepare(root, args.prior_r07.resolve(), args.prior_r08.resolve())
    elif args.phase == 'launch-oos':
        launch_oos(root, args.prior_r08.resolve())
    else:
        {'smoke':smoke, 'is':stage1, 'oos':run_oos}[args.phase](root)


if __name__ == '__main__':
    main()
