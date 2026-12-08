"""Freeze the IS research result before granting a single OOS payload read."""

from argparse import ArgumentParser
import errno
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

TASK = 'V4-W4-R08-WHITEBOX-TOP200-DUAL-SCORE'
SAFETY = dict(owner_scope='OWNER_AUTHORIZED_PROXY_RESEARCH', pit_certified=False,
              POST_REVEAL_EXPLORATION=True, universe='SH_SZ_FULL_A_SIGNED_20Y',
              bj_excluded_from_20y_history=True, unseen_test_claim=False, RESEARCH_ONLY=True, production_allowed=False,
              buy_gate_updated=False, orders_sent=False, B2_runs=0, blackbox_fits=0,
              ports_8873_18874_touches=0)
ZERO_READ = dict(IS_2022_plus_row_bytes=0, IS_2022_plus_footer_bytes=0, IS_2022_plus_read_bytes=0)
SOURCE = Path(__file__).resolve().parent
OPS = SOURCE.parent
R07_CODE = OPS / 'w4_r07_whitebox_risk_control/research'
IS_LOCK = 'W4_R08_STAGE1_LOCK.json'
SMOKE = 'UNIT_TESTS_AND_SMOKE_RECEIPT.json'
SIGNED_IS = 'de85279b91d85e7d1373181bee8b79a239c4538d5e9ea8f77f22e62f653a1180'
SIGNED_REGISTRY = '5f987b7f8fa9b2bf427d2125120187998f0a83100883a681de0692dc6eb75b5e'
SIGNED_OOS = {
    'quotes': '31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868',
    'pool': '0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72',
    'calendar': 'cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12',
}


def digest(path):
    with Path(path).open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def read(path):
    return json.loads(Path(path).read_bytes())


def write(path, value):
    with Path(path).open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())


def pinned(path, sha):
    if digest(path) != sha:
        raise ValueError(f'SOURCE_DIGEST_MISMATCH {Path(path).name}')
    return read(path)


def sources():
    return {str(p.relative_to(OPS)): digest(p) for p in
            [*sorted(SOURCE.glob('*.py')), *(R07_CODE / name for name in
                ('run_r07.py', 'r07_pipeline.py', 'r07_account.py', 'test_r07.py'))]}


def rule(action, operation, kind, path):
    return f'({action} {operation} ({kind} {json.dumps(str(path), ensure_ascii=False)}))\n'


def profile(root, phase, files, dependencies):
    output = root / phase
    scoped = [Path(sys.prefix), Path(sys.base_prefix), SOURCE, R07_CODE, output]
    literals = {Path(path) for path in [*files, *dependencies, root / f'{phase}.sb']}
    for path in [*scoped, *literals, root]:
        for parent in path.parents:
            if parent == Path.home():
                break
            literals.add(parent)
    text = '(version 1)\n(allow default)\n'
    text += rule('deny', 'file-read-data', 'subpath', Path.home())
    text += '(deny network*)\n'
    for protected in [Path.home(), '/private/tmp', '/private/var/folders']:
        text += rule('deny', 'file-write*', 'subpath', protected)
    for path in sorted(literals):
        text += rule('allow', 'file-read-data', 'literal', path)
    for path in scoped:
        text += rule('allow', 'file-read-data', 'subpath', path)
    text += rule('allow', 'file-write*', 'subpath', output)
    return text


def prepare_is(root, prior):
    registry = prior / 'control/SOURCE_REGISTRY.json'
    refs = pinned(registry, SIGNED_REGISTRY)
    prior_is = prior / 'is/IS_INPUTS_FINAL.json'
    manifest = pinned(prior_is, SIGNED_IS)
    lock_path = Path(refs['r06_lock']['path'])
    lock = pinned(lock_path, refs['r06_lock']['sha256'])
    r06_dir = lock_path.parent
    h5 = r06_dir / 'WB_PRICE_ONLY_H5_FIT_CHECKPOINT.json'
    h5_sha = lock['IS_outputs'][h5.name]['sha256']
    pinned(h5, h5_sha)
    for phase in ('is', 'oos', 'delivery'):
        (root / phase).mkdir(parents=True, exist_ok=True)
    config = root / 'is/IS_RUN_CONFIG.json'
    deny = read(prior / 'control/IS_CONTAINMENT_ROUTE.json')['forbidden_paths']
    write(config, dict(task=TASK, refs=str(registry), is_manifest=str(prior_is),
                       h5=str(h5), h5_sha=h5_sha, denied_paths=deny, sources=sources()))
    dependencies = [registry, lock_path, h5, refs['r06_h10_checkpoint']['path'], *refs['dependency_sha256']]
    sandbox = profile(root, 'is', [prior_is, *(item['path'] for item in manifest['files'].values())],
                      dependencies)
    (root / 'is.sb').write_text(sandbox, encoding='utf-8')


def binding(root):
    config = read(root / 'is/IS_RUN_CONFIG.json')
    if config['sources'] != sources():
        raise ValueError('FROZEN_CODE_CHANGED')
    pinned(config['refs'], SIGNED_REGISTRY)
    sys.path.insert(0, str(R07_CODE))
    from run_r07 import bind_sources
    reader, _, h10, prior, dependencies = bind_sources(config['refs'])
    h5 = pinned(config['h5'], config['h5_sha'])
    if h5['refit'] != prior['IS_rules']['models']['WB_PRICE_ONLY_H5'] or len(h5['fold_models']) != 5:
        raise ValueError('R06_H5_MODEL_CONTRACT_FAILED')
    if reader.canonical_hash(h5['refit']) != h5['fit_model_sha256']:
        raise ValueError('R06_H5_REFIT_DIGEST_FAILED')
    return config, reader, {'5': h5, '10': h10}, dependencies


def gate_witness(config):
    denied = []
    for path in config['denied_paths']:
        try:
            with Path(path).open('rb'):
                raise ValueError('IS_FORBIDDEN_OPEN_PERMITTED')
        except OSError as exc:
            if exc.errno != errno.EPERM:
                raise
            denied.append({'path': path, 'errno': exc.errno, 'bytes_read': 0})
    return dict(status='PASS', denied=denied, **ZERO_READ)


def smoke(root, config, reader, ret):
    from io import StringIO
    import unittest
    from test_r08 import ContractTests
    import test_r07
    from test_r07 import AccountTests, LockedLogicTests
    test_r07.FROZEN_CHECKPOINT = ret['10']

    witness = gate_witness(config)
    manifest = reader.source_manifest(config['is_manifest'], is_only=True)
    stage = reader.read_stage(manifest, phase='smoke')
    actual = tuple(map(str, stage.tape.days[stage.start:stage.stop]))
    if actual != reader.SMOKE_DAYS:
        raise ValueError('SMOKE_AXIS_MISMATCH')
    daily = []
    for d in range(stage.start, stage.stop):
        hits = reader.board(stage, d, strict=True)
        daily.append(dict(date=str(stage.tape.days[d]), eligible=int(stage.tape.common_pool[d].sum()),
                          observed=int(reader.np.isfinite(hits).sum()), hits=int(reader.np.nansum(hits))))
    effective = sum(row['observed'] for row in daily) / sum(row['eligible'] for row in daily)
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(test)
                               for test in (ContractTests, AccountTests, LockedLogicTests))
    stream = StringIO()
    check = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    print(stream.getvalue(), flush=True)
    if not check.wasSuccessful() or effective < .80 or any(row['hits'] != 200 for row in daily):
        raise ValueError('IS_SMOKE_OR_UNIT_FAILURE')
    write(root / 'is' / SMOKE, dict(task=TASK, status='PASS', units_passed=check.testsRun,
                                    units_total=check.testsRun, effective_denominator_rate=effective,
                                    daily=daily, real_market_fits=0, synthetic_solver_fits=1, sources=sources(), witness=witness))
    print(f'SMOKE_PASS n={check.testsRun} effective={effective:.8f}', flush=True)


def run_is(root, config, reader, ret, dependencies):
    from evaluation import evaluate
    out = root / 'is'
    smoke_receipt = read(out / SMOKE)
    if smoke_receipt['status'] != 'PASS' or smoke_receipt['sources'] != sources():
        raise ValueError('EXACT_SOURCE_SMOKE_REQUIRED')
    witness = gate_witness(config)
    manifest = reader.source_manifest(config['is_manifest'], is_only=True)
    start = monotonic()
    with (out / 'FIT_JOURNAL.jsonl').open('x', encoding='utf-8') as journal:
        def emit(tag, event=None, **data):
            record = dict(tag=tag, event=event or tag, elapsed_seconds=monotonic() - start, **data)
            if event:
                journal.write(json.dumps(record, allow_nan=False) + '\n')
                journal.flush()
                os.fsync(journal.fileno())
            print(record, flush=True)

        findings = evaluate(manifest, out, 'is', ret, emit)
    records = [json.loads(line) for line in (out / 'FIT_JOURNAL.jsonl').read_text().splitlines()]
    began = [row['tag'] for row in records if row['event'] == 'FIT_STARTED']
    done = [row['tag'] for row in records if row['event'] == 'FIT_FINISHED']
    if len(began) != 12 or began != done or len(set(done)) != 12:
        raise ValueError('ACTUAL_FIT_BUDGET_NOT_MET')
    from signals import CLEAN_TARGET, GRID
    lock = dict(task=TASK, **SAFETY, **ZERO_READ, **findings, clean_top200_target=CLEAN_TARGET, OOS_required_passes=1,
                FIT=len(began), refitted_huber_count=0, new_logistic_l2_fits=len(began),
                model_trial_ids=done, grid=GRID, code_sha256=sources(), upstream_sha256=dependencies,
                exact_inputs=manifest['files'], IS_manifest_sha256=SIGNED_IS,
                IS_sandbox_sha256=digest(root / 'is.sb'),
                IS_witness=witness,
                result_sha256={path.name: digest(path) for path in out.glob('*')
                               if path.is_file() and path.name != 'IS_RUN_CONFIG.json'},
                elapsed_seconds=monotonic() - start)
    write(out / IS_LOCK, lock)
    (out / IS_LOCK).chmod(0o444)
    print(f'IS_LOCK {digest(out / IS_LOCK)} {findings["selection"]}', flush=True)


def start_oos(root, prior):
    lock_path = root / 'is' / IS_LOCK
    lock = read(lock_path)
    lock_sha = digest(lock_path)
    review = read(root / 'PRE_OOS_REVIEW_RECEIPT.json')
    if (review['status'] != 'PASS' or review['lock_sha256'] != lock_sha
            or lock.get('clean_top200_target') != 'SH_SZ_FULL_QUOTED_MARKET_RANK_THEN_STRICT_COMMON_POOL'
            or lock['code_sha256'] != sources()):
        raise ValueError('R08_LOCK_OR_REVIEW_MISMATCH')
    config = read(root / 'is/IS_RUN_CONFIG.json')
    refs = pinned(config['refs'], SIGNED_REGISTRY)
    # Prior R07 already verified these exact, flat role identities in its one-pass continuation.
    role_view = prior / 'oos/OOS_PHASE_ROLE_VIEW.json'
    manifest = read(role_view)
    if set(manifest['files']) != set(lock['exact_inputs']):
        raise ValueError('OOS_ROLE_SET_MISMATCH')
    for role, sha in SIGNED_OOS.items():
        if manifest['files'][role]['sha256'] != sha:
            raise ValueError(f'OOS_SIGNED_ROLE_MISMATCH {role}')
    if manifest['files']['industry']['sha256'] != lock['exact_inputs']['industry']['sha256']:
        raise ValueError('OOS_STATIC_ROLE_MISMATCH')
    oos_manifest = root / 'oos/OOS_INPUTS.json'
    write(oos_manifest, manifest)
    sandbox = root / 'oos.sb'
    deps = [config['refs'], refs['r06_lock']['path'], config['h5'], refs['r06_h10_checkpoint']['path'],
            *refs['dependency_sha256'], root / 'is/IS_RUN_CONFIG.json', lock_path]
    sandbox.write_text(profile(root, 'oos', [item['path'] for item in manifest['files'].values()],
                               deps), encoding='utf-8')
    write(root / 'oos/OOS_ATTEMPT_USED.json', dict(task=TASK, status='CLAIMED', attempt=1,
          lock_sha256=lock_sha, manifest_sha256=digest(oos_manifest), profile_sha256=digest(sandbox),
          review_sha256=digest(root / 'PRE_OOS_REVIEW_RECEIPT.json'), prior_role_view_sha256=digest(role_view)))
    subprocess.run(['/usr/bin/sandbox-exec', '-f', str(sandbox), sys.executable, '-B',
                    str(Path(__file__).resolve()), 'oos', '--root', str(root)], check=True)


def run_oos(root, reader, ret):
    from evaluation import evaluate
    out = root / 'oos'
    lock_path = root / 'is' / IS_LOCK
    lock = read(lock_path)
    claim = read(out / 'OOS_ATTEMPT_USED.json')
    if claim['lock_sha256'] != digest(lock_path) or claim['manifest_sha256'] != digest(out / 'OOS_INPUTS.json'):
        raise ValueError('OOS_CLAIM_BOUNDARY_MISMATCH')
    if lock['code_sha256'] != sources():
        raise ValueError('OOS_CODE_DIFFERS_FROM_LOCK')
    write(out / 'OOS_PAYLOAD_STARTED.json', dict(lock_sha256=claim['lock_sha256'], FIT=0))
    start = monotonic()
    manifest = reader.source_manifest(out / 'OOS_INPUTS.json', is_only=False)

    def emit(tag, **data):
        print(dict(tag=tag, elapsed_seconds=monotonic() - start, **data), flush=True)

    result = evaluate(manifest, out, 'oos', ret, emit, frozen=lock)
    result.pop('clean_models')
    write(out / 'OOS_RECEIPT.json', dict(task=TASK, FIT=0, completed_passes=1,
          costs_bp=[60, 40], lock_sha256=claim['lock_sha256'], elapsed_seconds=monotonic() - start, **result))


def main():
    parser = ArgumentParser()
    parser.add_argument('phase', choices=('prepare-is', 'smoke', 'is', 'start-oos', 'oos'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--prior-r07', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.phase == 'prepare-is':
        prepare_is(root, args.prior_r07.resolve())
    elif args.phase == 'start-oos':
        start_oos(root, args.prior_r07.resolve())
    else:
        config, reader, ret, dependencies = binding(root)
        if args.phase == 'smoke':
            smoke(root, config, reader, ret)
        elif args.phase == 'is':
            run_is(root, config, reader, ret, dependencies)
        else:
            run_oos(root, reader, ret)


if __name__ == '__main__':
    main()
