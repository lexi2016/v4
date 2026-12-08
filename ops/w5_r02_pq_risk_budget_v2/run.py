"""Freeze an isolated historical grid and grant exactly one locked diagnostic attempt."""
from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import file_digest
from io import StringIO
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
import unittest

HERE = Path(__file__).resolve().parent
OPS = HERE.parent
IS_MANIFEST_SHA = 'de85279b91d85e7d1373181bee8b79a239c4538d5e9ea8f77f22e62f653a1180'
DIAG_MANIFEST_SHA = '82f85aaaddf45ee9b1b936676ef026f13a18b8e924b58271a8958e2baf32a'
FROZEN_SHA = 'f05c084fd64aa50d35ae46508547db09fbb2a5f591d3fe9399ba3d8979b362a0'
R01_SHA = '174579f2cfb2c9f53d8f6b66845be0516f298938dc6696ade6e63432f6d797f6'
BINDINGS = 'SOURCE_BINDINGS.json'


@dataclass(frozen=True)
class SourcePaths:
    r07: Path
    r08: Path
    r09: Path
    r01: Path

    @property
    def is_manifest(self):
        return self.r07 / 'is/IS_INPUTS_FINAL.json'

    @property
    def diagnostic_manifest(self):
        return self.r09 / 'oos/OOS_INPUTS.json'

    @property
    def frozen_lock(self):
        return self.r09 / 'is/W4_R09_STAGE1_LOCK.json'


DESIGN = OPS / 'w5_r01_patches_shadow_riskplan/V4_PQ_RISK_BUDGET_V2_DESIGN_SPEC.md'
LOCK = 'W5_R02_STAGE1_LOCK.json'
SCORE = 'WB_PQ_SCORECARD_IS_OOS.csv'
IS_REFERENCE_SHA = '6a9fc8a82bcd5649fdfdf28306ac00f534e9bfb4f8f2ed1ed3f1d24d97eeff8f'
DIAG_REFERENCE_SHA = 'c84a4da49a5597bd13e33d6bc750bbc4202f4b6f6260565d537c445606966974'
WITNESS = 'IS_ISOLATION_WITNESS.json'
TESTS = 'UNIT_TESTS_AND_SMOKE_RECEIPT.json'
WRITER = 'CODEX_MAC_ROOT'
SAFETY = dict(task='V4-W5-R02-PQ-RISK-BUDGET-V2', owner_scope='OWNER_AUTHORIZED_PROXY_RESEARCH',
              universe='SH_SZ_FULL_A_SIGNED_20Y', pit_certified=False, RESEARCH_ONLY=True,
              HISTORICAL_2022_2026_STATUS='REVEALED_DIAGNOSTIC', FIT=0, blackbox_fits=0,
              orders_sent=False, production_allowed=False, buy_gate_updated=False, port_touches=0)
CONVENTIONS = dict(
    frozen_r09_arm='PQ_70_30__TAIL_OFF', frozen_factor_count=39, hold='G1_BALANCED__H10_BUF20',
    IS='2008-01-02 to 2021-12-31, 5 ordered R09 purged/embargo fold models, independent books',
    diagnostic='2022-01-04 to 2026-12-04, 1 read, shared two-cost tape, only locked overlay and two controls',
    costs_bp={'IS': [60], 'DIAGNOSTIC': [60, 40]},
    timing='D-close available observations; apply budget at D+1 open only; strict signed open proxy',
    volatility='20 daily net book returns within fold, ddof=1, annualize sqrt(252); 20 pool returns fallback; zero -> 1; double missing -> 0; floor .35',
    liquidity='D frozen AMT20_PCT <= .20; D amount / last 20 valid observed positive amounts median; mean of 5 daily rising breadths; compounded reconstituted micro EW return minus signed pool EW return over 5 days; all strict < .8/.4/0; missing contraction inputs explicitly uncapped for that day',
    liquidity_slot='sum of new micro tickets in the entry-day H10 cohort, D-close NAV; total cap on marked NAV net fees; D cohort labels; reserve admissible non-micro buy fees within the frozen ticket ceiling; trim by frozen exit priority, log blocked residual',
    liquidity_capacity='auxiliary only, 0.1% median20 amount, project each D NAV fraction onto RMB 10,000,000; zero effect on allocation',
    trend='D common-pool breadth close > each asset last 60 valid closes MA; 3 daily breadths strictly below arm threshold, D breadth below D-5, pool EW index MA20 D below D-5; R1 only half new budget, missing R1 inputs stop new entries',
    spread='daily net simple return difference vs same-cost/date Dualcore and frozen PQ; scorecard uses arithmetic mean; daily also reports both NAV differences',
    top200='verbatim R09 H2 strict measurable signal-intent outcomes and same-day expected hit prevalence; no trading PnL inferred from this statistic',
    tie='Sharpe, Calmar, Top200 Lift descending, arm id ascending; overlays only; no-promotion diagnostic pick is highest-ranked overlay',
    no_reverse_sizing=True, data_scope='omit unused static industry role before any payload open; physical IS quote/pool/calendar',
)


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def read(path):
    return Path(path).read_bytes()


def json_read(path):
    return json.loads(read(path))


def write(path, payload):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def pin(path, expected):
    if digest(path) != expected:
        raise ValueError(f'SIGNED_IDENTITY_MISMATCH {path}')
    return json_read(path)


def code():
    names = ('account.py', 'budget.py', 'research.py', 'run.py', 'test_budget.py')
    return {name: digest(HERE / name) for name in names}


def rule(action, operation, kind, path):
    return f'({action} {operation} ({kind} {json.dumps(str(path), ensure_ascii=False)}))\n'


def profile(root, phase, files):
    output = root / phase
    readable = [Path(sys.prefix), Path(sys.base_prefix), HERE, output]
    literals = {Path(p) for p in [*files, root / f'{phase}.sb']}
    for path in [*readable, *literals]:
        for parent in path.parents:
            if parent == Path.home():
                break
            literals.add(parent)
    policy = '(version 1)\n(allow default)\n(deny network*)\n'
    policy += rule('deny', 'file-read-data', 'subpath', Path.home())
    for protected in (Path.home(), '/private/tmp', '/private/var/folders'):
        policy += rule('deny', 'file-write*', 'subpath', protected)
    policy += ''.join(rule('allow', 'file-read-data', 'literal', path) for path in sorted(literals))
    policy += ''.join(rule('allow', 'file-read-data', 'subpath', path) for path in readable)
    return policy + rule('allow', 'file-write*', 'subpath', output)


def projection(source):
    return {key: ({name: obj for name, obj in value.items() if name not in ('industry', 'recent_cap')}
                  if key == 'files' else value)
            for key, value in source.items() if key not in ('industry', 'recent_cap')}


def bind_sources(frozen):
    paths = [OPS / name for name in frozen['code_sha256']]
    for name, value in frozen['code_sha256'].items():
        if digest(OPS / name) != value:
            raise ValueError(f'FROZEN_PROJECT_CODE_DRIFT {name}')
    for name, value in frozen['upstream_sha256'].items():
        if digest(name) != value:
            raise ValueError(f'FROZEN_UPSTREAM_CODE_DRIFT {Path(name).name}')
    return [*paths, *map(Path, frozen['upstream_sha256'])]


def enable_imports(frozen):
    source_paths = bind_sources(frozen)
    sys.path[:0] = list(dict.fromkeys(str(path.parent) for path in source_paths))
    return source_paths


def prepare(root, sources):
    from budget import ARMS, GATES
    frozen = pin(sources.frozen_lock, FROZEN_SHA)
    shadow = pin(sources.r01, R01_SHA)
    if len(frozen['features']) != 39 or frozen['selection']['selected_arm'] != CONVENTIONS['frozen_r09_arm'] or shadow['FIT']:
        raise ValueError('FROZEN_PQ_IDENTITY_MISMATCH')
    source = pin(sources.is_manifest, IS_MANIFEST_SHA)
    registry_path = sources.r07 / 'control/SOURCE_REGISTRY.json'
    registry = pin(registry_path, '5f987b7f8fa9b2bf427d2125120187998f0a83100883a681de0692dc6eb75b5e')
    upstream = registry['dependency_sha256']
    for name, sha in upstream.items():
        if digest(name) != sha:
            raise ValueError(f'SIGNED_DEPENDENCY_DRIFT {Path(name).name}')
    for phase in ('is', 'diag', 'control'):
        (root / phase).mkdir(exist_ok=True)
    original_route = json_read(sources.r07 / 'control/IS_CONTAINMENT_ROUTE.json')
    denied = list(dict.fromkeys([*original_route['forbidden_paths'], source['industry'],
                                 str(sources.diagnostic_manifest), str(sources.r09 / 'oos' / SCORE),
                                 str(sources.r08 / 'oos/OOS_INPUTS.json'), str(sources.r08 / 'oos/WB_DUAL_SCORE_SCORECARD_IS_OOS.csv')]))
    projected = root / 'is/INPUTS.json'
    write(projected, projection(source))
    reference = sources.r09 / 'is' / SCORE
    if digest(reference) != IS_REFERENCE_SHA:
        raise ValueError('R09_IS_CARD_DRIFT')
    files = [*bind_sources(frozen), *upstream, sources.frozen_lock, root / BINDINGS, reference, root / 'control' / LOCK,
             *(obj['path'] for obj in projection(source)['files'].values())]
    sandbox = root / 'is.sb'
    with sandbox.open('x', encoding='utf-8') as stream:
        stream.write(profile(root, 'is', files))
    write(root / 'control' / LOCK,
          dict(**SAFETY, stage='SPEC_FROZEN', created_at=now(), source_sha256=code(),
               runtime_bindings_sha256=digest(root / BINDINGS), R09_lock_sha256=FROZEN_SHA, R01_contract_sha256=R01_SHA, design_sha256=digest(DESIGN),
               R09_IS_reference_sha256=IS_REFERENCE_SHA, original_IS_manifest_sha256=IS_MANIFEST_SHA,
               projected_IS_manifest_sha256=digest(projected), is_sandbox_sha256=digest(sandbox),
               permitted_roles=sorted(projection(source)['files']), prohibited_paths=denied,
               fixed_grid=ARMS, gates=GATES, conventions=CONVENTIONS, diagnostic_attempts_max=1,
               input_sha256={name: item['sha256'] for name, item in projection(source)['files'].items()}))


def isolate(contract):
    denied = []
    for path in contract['prohibited_paths']:
        try:
            with Path(path).open('rb'):
                raise ValueError(f'IS_FORBIDDEN_PAYLOAD_OPEN_ALLOWED {path}')
        except OSError as error:
            if error.errno != errno.EPERM:
                raise
            denied.append(dict(path=path, open_errno=error.errno, read_bytes=0, footer_read_bytes=0))
    return dict(status='PASS', mechanism='macOS Seatbelt literal home read whitelist + deny network',
                probes=denied, IS_2022_plus_row_bytes=0, IS_2022_plus_footer_bytes=0, IS_2022_plus_read_bytes=0,
                signal_max='2021-12-31', exact_roles=contract['permitted_roles'],
                original_manifest_sha256=IS_MANIFEST_SHA, policy_sha256=contract['is_sandbox_sha256'])


def amount_canary(manifest):
    import numpy as np
    import pyarrow.parquet as pq
    table = pq.read_table(manifest['quotes'], columns=['amount', 'volume', 'raw_low', 'raw_high'],
                          filters=[('trade_date', '=', date(2008, 1, 4))], use_threads=False)
    amount, volume, low, high = (table[name].to_numpy() for name in table.column_names)
    good = np.isfinite(amount) & np.isfinite(low) & np.isfinite(high) & (amount > 0) & (volume > 0) & (low > 0)
    vwap = amount[good] / volume[good]
    plausible = ((vwap >= low[good] * .98) & (vwap <= high[good] * 1.02)).mean()
    if good.sum() < 100 or plausible < .90:
        raise ValueError(f'TDX_NATIVE_AMOUNT_RMB_CANARY_FAILED {plausible}')
    return dict(status='PASS', date='2008-01-04', rows=int(good.sum()), native_unit='RMB',
                unit_multiplier=1, raw_daily_vwap_within_bar_fraction=float(plausible))


def fit_guard():
    import pq_model
    import scipy.optimize
    import signals
    import whitebox_model
    import whitebox_train

    attempts = []

    def deny(*_args, **_kwargs):
        attempts.append('FIT_ATTEMPT')
        raise RuntimeError('FIT_PROHIBITED')

    for module, names in ((pq_model, ('learn', 'huber_fit', 'fit_logistic', 'numerical_huber')),
                          (signals, ('learn', 'fit_logistic')),
                          (whitebox_model, ('fit_model', 'numerical_huber')),
                          (whitebox_train, ('fit_model', 'run_training')),
                          (scipy.optimize, ('minimize', 'least_squares'))):
        for name in names:
            setattr(module, name, deny)
    return attempts


def event(tag, **data):
    print(json.dumps(dict(tag=tag, at=now(), **data), ensure_ascii=False, allow_nan=False), flush=True)


def is_job(root, sources):
    out = root / 'is'
    start = monotonic()
    frozen_spec = json_read(root / 'control' / LOCK)
    if (frozen_spec['runtime_bindings_sha256'] != digest(root / BINDINGS)
            or frozen_spec['source_sha256'] != code() or frozen_spec['is_sandbox_sha256'] != digest(root / 'is.sb')):
        raise ValueError('IS_FROZEN_CODE_OR_POLICY_DRIFT')
    frozen = pin(sources.frozen_lock, FROZEN_SHA)
    enable_imports(frozen)
    import whitebox_data as reader
    from budget import select
    from research import execute
    import test_budget
    guard = fit_guard()
    witness = isolate(frozen_spec)
    manifest_path = out / 'INPUTS.json'
    if digest(manifest_path) != frozen_spec['projected_IS_manifest_sha256']:
        raise ValueError('IS_PROJECTION_DRIFT')
    manifest = reader.source_manifest(manifest_path, is_only=True)
    witness['payload_sha256'] = frozen_spec['input_sha256']
    write(out / WITNESS, witness)
    event('IS_ISOLATION_PASS', blocked_paths=len(witness['probes']), post_cutoff_bytes=0)
    result = unittest.TextTestRunner(stream=StringIO(), verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromModule(test_budget))
    if not result.wasSuccessful():
        raise ValueError([(test.id(), failure) for test, failure in [*result.failures, *result.errors]])
    unit = amount_canary(manifest)
    reference = sources.r09 / 'is' / SCORE
    smoke = execute(manifest, out, 'smoke', frozen, reference, None, event, amount_multiplier=1)
    write(out / TESTS, dict(**SAFETY, status='PASS', tests=result.testsRun, failures=0,
                           fit_attempts=len(guard), signed_smoke=smoke, amount_rmb_canary=unit))
    evidence = execute(manifest, out, 'is', frozen, reference, None, event, amount_multiplier=1)
    decision = select(evidence['cards'])
    write(out / LOCK, dict(**SAFETY, stage='LOCKED_BEFORE_DIAGNOSTIC', spec=frozen_spec,
                           spec_sha256=digest(root / 'control' / LOCK),
                           isolation_witness_sha256=digest(out / WITNESS),
                           test_receipt_sha256=digest(out / TESTS), selection=decision,
                           IS_elapsed_seconds=monotonic()-start, fit_attempts=len(guard),
                           IS_2022_plus_read_bytes=0, score_sha256=digest(out / 'score.csv'),
                           capacity_sha256=digest(out / 'capacity.csv'), IS=evidence, created_at=now()))
    event('STAGE1_LOCKED', **decision, sha256=digest(out / LOCK))


def validate_review(path, binding):
    review = json_read(path)
    if (review.get('status') != 'PASS' or review.get('lock_sha256') != binding
            or review.get('reviewer') == WRITER or not review.get('independent')):
        raise ValueError('INDEPENDENT_PRE_DIAG_REVIEW_MISSING_OR_MISMATCH')
    return review


def launch(root, sources):
    lock_path = root / 'is' / LOCK
    lock = json_read(lock_path)
    lock_sha = digest(lock_path)
    review = root / 'control/PRE_DIAGNOSTIC_REVIEW.json'
    validate_review(review, lock_sha)
    if lock['stage'] != 'LOCKED_BEFORE_DIAGNOSTIC' or lock['spec']['source_sha256'] != code():
        raise ValueError('DIAGNOSTIC_LOCK_DRIFT')
    frozen = pin(sources.frozen_lock, FROZEN_SHA)
    if digest(sources.r01) != R01_SHA:
        raise ValueError('R01_CONTRACT_DRIFT')
    out = root / 'diag'
    claim = out / 'ATTEMPT_USED.json'
    if claim.exists():
        raise ValueError('DIAGNOSTIC_ATTEMPT_ALREADY_SPENT')
    raw = pin(sources.diagnostic_manifest, DIAG_MANIFEST_SHA)
    selected_manifest = projection(raw)
    manifest = out / 'INPUTS.json'
    write(manifest, selected_manifest)
    refs = json_read(sources.r07 / 'control/SOURCE_REGISTRY.json')['dependency_sha256']
    reference = sources.r09 / 'oos' / SCORE
    if digest(reference) != DIAG_REFERENCE_SHA:
        raise ValueError('R09_DIAGNOSTIC_CARD_DRIFT')
    files = [*bind_sources(frozen), *refs, sources.frozen_lock, root / BINDINGS, reference, lock_path, review,
             *(item['path'] for item in selected_manifest['files'].values())]
    sandbox = root / 'diag.sb'
    with sandbox.open('x', encoding='utf-8') as stream:
        stream.write(profile(root, 'diag', files))
    write(claim, dict(status='CLAIMED', attempt=1, lock_sha256=lock_sha,
                      manifest_sha256=digest(manifest), signed_manifest_sha256=DIAG_MANIFEST_SHA,
                      review_sha256=digest(review), policy_sha256=digest(sandbox), at=now()))
    run_sandbox(root, 'diag', 'diag-worker')


def diagnostic(root, sources):
    start = monotonic()
    out = root / 'diag'
    claim = json_read(out / 'ATTEMPT_USED.json')
    lock = pin(root / 'is' / LOCK, claim['lock_sha256'])
    validate_review(root / 'control/PRE_DIAGNOSTIC_REVIEW.json', claim['lock_sha256'])
    manifest_path = out / 'INPUTS.json'
    if (claim['attempt'] != 1 or claim['manifest_sha256'] != digest(manifest_path)
            or lock['spec']['runtime_bindings_sha256'] != digest(root / BINDINGS)
            or claim['policy_sha256'] != digest(root / 'diag.sb') or lock['spec']['source_sha256'] != code()):
        raise ValueError('DIAGNOSTIC_ATTEMPT_BINDING_MISMATCH')
    frozen = pin(sources.frozen_lock, FROZEN_SHA)
    enable_imports(frozen)
    import whitebox_data as reader
    from research import execute
    guard = fit_guard()
    write(out / 'PAYLOAD_STARTED.json', dict(**SAFETY, attempt=1, lock_sha256=claim['lock_sha256'], at=now()))
    manifest = reader.source_manifest(manifest_path, is_only=False)
    result = execute(manifest, out, 'oos', frozen, sources.r09 / 'oos' / SCORE, lock['selection']['evaluated'],
                     event, amount_multiplier=1)
    write(out / 'PASS_RECEIPT.json', dict(**SAFETY, status='PASS', completed_passes=1,
                                         lock_sha256=claim['lock_sha256'], fit_attempts=len(guard),
                                         elapsed_seconds=monotonic()-start,
                                         output_sha256={p.name: digest(p) for p in out.glob('*.csv')}, **result))
    event('DIAGNOSTIC_COMPLETE', passes=1)


def run_sandbox(root, phase, mode):
    subprocess.run(['/usr/bin/sandbox-exec', '-f', str(root / f'{phase}.sb'), sys.executable, '-B',
                    str(HERE / 'run.py'), mode, '--root', str(root)], check=True)


def main():
    parser = ArgumentParser()
    parser.add_argument('mode', choices=('prepare', 'is', 'is-worker', 'launch-diagnostic', 'diag-worker'))
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    sources = SourcePaths(**{key: Path(path) for key, path in json_read(args.root / BINDINGS).items()})
    if args.mode == 'prepare':
        prepare(args.root, sources)
    elif args.mode == 'is':
        run_sandbox(args.root, 'is', 'is-worker')
    elif args.mode == 'is-worker':
        is_job(args.root, sources)
    elif args.mode == 'launch-diagnostic':
        launch(args.root, sources)
    else:
        diagnostic(args.root, sources)


if __name__ == '__main__':
    main()
