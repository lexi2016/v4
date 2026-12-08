"""Signed range custody and isolated execution for the offline atlas."""
from argparse import ArgumentParser
from datetime import datetime,timezone
import errno
import json
from pathlib import Path
import subprocess
import sys
from time import monotonic

HERE=Path(__file__).resolve().parent
sys.path.append(str(HERE.parent/'w5_r02_pq_risk_budget_v2'))
import run as custody

BINDINGS='SOURCE_BINDINGS.json'
CONTRACT='ATLAS_RESEARCH_CONTRACT.json'
WITNESS='IS_ISOLATION_WITNESS.json'
WARM_SHA='c251483e0fb6c42ffea5fdff44e75c3f8564de3708ed656d66b2d13dad5e807e'
BASE_MANIFEST_SHA='b3900c17d07b52c9e71868a907d424c485792ef026dd8ae2be46771e9639512b'
DIAG_MANIFEST_SHA='82f85aaaddf45ee9b1b936516676ef026f13a18b8e924b58271a8958e2baf32a'
REGISTRY_SHA='5f987b7f8fa9b2bf427d2125120187998f0a83100883a681de0692dc6eb75b5e'
CODE=('run_atlas.py','rules.py','database.py','atlas_stats.py','test_atlas.py')
SAFETY=dict(task='V4-W5-R03-TOP200-KLINE-ATLAS-ZGE', owner_scope='OWNER_AUTHORIZED_PROXY_RESEARCH',
            pit_certified=False,FIT=0,HISTORICAL_2022_2026_STATUS='REVEALED_DIAGNOSTIC',
            universe='SH_SZ_FULL_A_SIGNED_20Y',bj_excluded_from_20y_history=True,RESEARCH_ONLY=True,
            orders_sent=False,production_allowed=False,buy_gate_updated=False,port_touches=0)


def clock():
    return datetime.now(timezone.utc).isoformat()


def event(name,value=None):
    print(json.dumps(dict(event=name,value=value,time=clock()),ensure_ascii=False),flush=True)


def source_paths(root):
    return {k:Path(v) for k,v in custody.json_read(root/BINDINGS).items()}


def source_code():
    return {name:custody.digest(HERE/name) for name in CODE}


def bind_pins(paths,phase):
    pure=custody.pin(paths['r07']/'is/IS_INPUTS_FINAL.json',custody.IS_MANIFEST_SHA)
    original_lanes={role:pure['files'][role] for role in ('quotes','pool','calendar')}
    if phase=='diag':
        raw=custody.pin(paths['signed']/'PK20Y_PROP_QFQ_POOL_MANIFEST.json',BASE_MANIFEST_SHA)
        reveal=custody.pin(paths['r09']/'oos/OOS_INPUTS.json',DIAG_MANIFEST_SHA)
        original_lanes={role:reveal['files'][role] for role in original_lanes}
        for role,name in (('quotes','PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet'),
                          ('pool','PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet')):
            if raw['files'][name]['sha256']!=original_lanes[role]['sha256']:
                raise ValueError(f'DIAGNOSTIC_AND_SIGNED_BASE_MISMATCH {role}')
    original_lanes['warm']=dict(path=str(paths['signed']/'CHECKPOINT_PRE2006_WARMUP.parquet'),sha256=WARM_SHA)
    return original_lanes


def allowed_readers(paths):
    lock=paths['r09']/'is/W4_R09_STAGE1_LOCK.json'
    frozen=custody.pin(lock,custody.FROZEN_SHA)
    registry=paths['r07']/'control/SOURCE_REGISTRY.json'
    refs=custody.pin(registry,REGISTRY_SHA)['dependency_sha256']
    if any(custody.digest(path)!=sha for path,sha in refs.items()):
        raise ValueError('R09_READER_DEPENDENCY_CHANGED')
    return frozen,[lock,registry,*refs,*custody.bind_sources(frozen)]


def write_policy(root,phase,files):
    policy=custody.profile(root,phase,files)
    policy+=custody.rule('allow','file-read-data','subpath',HERE)
    box=root/f'{phase}.sb'
    with box.open('x',encoding='utf-8') as f:
        f.write(policy)
    return custody.digest(box)


def prepare(root):
    from database import SCHEMA
    from rules import RULES,BITS
    inputs=source_paths(root)
    pins=bind_pins(inputs,'is')
    if custody.digest(inputs['r01'])!=custody.R01_SHA:
        raise ValueError('W5_R01_SHADOW_CONTRACT_HASH_CHANGED')
    frozen,readers=allowed_readers(inputs)
    del frozen
    for phase in ('is','diag','control','smoke'):
        (root/phase).mkdir(exist_ok=True)
    denied=list(dict.fromkeys([
        *custody.json_read(inputs['r07']/'control/IS_CONTAINMENT_ROUTE.json')['forbidden_paths'],
        str(inputs['r09']/'oos/OOS_INPUTS.json'),str(inputs['r09']/'oos/WB_PQ_SCORECARD_IS_OOS.csv'),
        str(inputs['signed']/'PK20Y_PROP_QFQ_POOL_MANIFEST.json')]))
    base=[root/BINDINGS,root/'control'/CONTRACT,*(r['path'] for r in pins.values()),*readers]
    policy=write_policy(root,'is',base)
    smoke_policy=write_policy(root,'smoke',base)
    payload=dict(**SAFETY,status='FROZEN_SPEC',created_at=clock(),source_sha256=source_code(),
                 source_bindings_sha256=custody.digest(root/BINDINGS),parquet_schema_sha256=__import__('hashlib').sha256(SCHEMA.serialize().to_pybytes()).hexdigest(),
                 computation=dict(ranking='all finite SH_SZ raw quote identity; adjusted close over prior valid stock close; descending ret, ascending code',tags=RULES,tag_bits=BITS,
                                  window='41 market-session slots; unobservable bars null; visual bridge in its own DIAG namespace',
                                  outcomes='strict R09 proxy buys at T+1 open and fixed H5/H10 exit at T+6/T+11 open, 30bp each side; unresolved exits unavailable; MFE/MAE net excursions from entry through scheduled exit open; complete path required for category',
                                  label_thresholds={'true_big_meat_net_h10_ge':.10,'true_big_meat_mae_gt':-.08,
                                                    'left_tail_net_h10_le':-.10,'left_tail_mae_le':-.15},
                                  sample_seed=20261208,sample_quota={'TRUE_BIG_MEAT':18,'ONE_DAY_LEFT_TAIL':18},
                                  pressure_years=[2024,2026]),
                 phase_quote_stop={'IS':'2021-12-31','DIAGNOSTIC':'2026-12-04'},
                 IS_original_manifest_sha256=custody.IS_MANIFEST_SHA,R09_reader_lock_sha256=custody.FROZEN_SHA,
                 W5_R01_contract_sha256=custody.R01_SHA,signed_diagnostic_manifest_sha256=DIAG_MANIFEST_SHA,
                 sealed_source_lanes=pins,physical_is_prohibited=denied,policies=dict(isolation_sha256=policy,smoke_sha256=smoke_policy))
    custody.write(root/'control'/CONTRACT,payload)
    event('SPEC_LOCKED',custody.digest(root/'control'/CONTRACT))


def deny_probes(frozen):
    checks=[]
    for path in frozen['physical_is_prohibited']:
        try:
            with Path(path).open('rb'):
                raise ValueError(f'IS_UNAUTHORIZED_READ_PERMITTED {path}')
        except OSError as error:
            if error.errno != errno.EPERM:
                raise
            checks.append(dict(path=path,errno=error.errno,payload_bytes=0,footer_bytes=0))
    return checks


def check_lanes(pins):
    for role,pin in pins.items():
        path=Path(pin['path'])
        if path.is_symlink() or custody.digest(path)!=pin['sha256']:
            raise ValueError(f'SIGNED_PROJECTION_DRIFT {role}')
    return {r:Path(item['path']) for r,item in pins.items()}


def worker(root,phase):
    start=monotonic()
    out=root/phase
    frozen_path=root/'control'/CONTRACT
    spec=custody.json_read(frozen_path)
    if spec['source_sha256']!=source_code() or spec['source_bindings_sha256']!=custody.digest(root/BINDINGS):
        raise ValueError('FROZEN_CODE_OR_BINDINGS_CHANGED')
    paths=source_paths(root)
    r09_lock=custody.pin(paths['r09']/'is/W4_R09_STAGE1_LOCK.json',custody.FROZEN_SHA)
    custody.enable_imports(r09_lock)
    import whitebox_data as reader
    from atlas_stats import contrasts,frame,pattern_rows,write_rows
    from database import ARCHIVE,DIAG,IS,build,bridge
    if phase in ('smoke','is'):
        policy_name='isolation_sha256' if phase=='is' else 'smoke_sha256'
        if custody.digest(root/f'{phase}.sb')!=spec['policies'][policy_name]:
            raise ValueError('IS_POLICY_DIGEST_MISMATCH')
        probes=deny_probes(spec)
        lanes=check_lanes(spec['sealed_source_lanes'])
        witness=dict(**SAFETY,status='PASS',policy_sha256=spec['policies'][policy_name],known_post_cutoff_probes=probes,
                     IS_2022_plus_payload_bytes=0,IS_2022_plus_footer_bytes=0,IS_2022_plus_read_bytes=0,
                     signed_projection_sha256={r:p['sha256'] for r,p in spec['sealed_source_lanes'].items()})
        custody.write(out/WITNESS,witness)
        event('PURE_PHYSICAL_READ_CHECK_PASS',len(probes))
    else:
        diagnostic=custody.json_read(out/'CLAIM.json')
        if (diagnostic['isolation_receipt_sha256']!=custody.digest(root/'is/PHASE_RECEIPT.json')
                or diagnostic['spec_sha256']!=custody.digest(frozen_path)
                or diagnostic['policy_sha256']!=custody.digest(root/'diag.sb')):
            raise ValueError('DIAGNOSTIC_BINDING_MISMATCH')
        lanes=check_lanes(diagnostic['source_lanes'])
    from database import load_tape
    tape=load_tape(lanes,reader,last_date='2008-03-31' if phase=='smoke' else None,progress=event)
    event('TAPE_READY',dict(sessions=len(tape.days),symbols=len(tape.codes)))
    if phase=='smoke':
        import io,unittest,test_atlas
        log=io.StringIO()
        rr=unittest.TextTestRunner(stream=log,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(test_atlas))
        if not rr.wasSuccessful():
            raise ValueError(log.getvalue())
        smoke=test_atlas.real_smoke(tape,out)
        custody.write(out/'SMOKE_RECEIPT.json',dict(**SAFETY,status='PASS',tests=rr.testsRun,
                      assertions=smoke,elapsed_seconds=monotonic()-start))
        event('SMOKE_PASS',smoke)
        return
    coverage,shards=build(tape,out,phase,event)
    if phase=='diag':
        bridge_shards=bridge(tape,out,root/'is')
    else:
        bridge_shards=[]
    del tape
    folder=out/(IS if phase=='is' else DIAG)
    df=frame(folder)
    target=IS if phase=='is' else DIAG
    write_rows(out/'pattern_stats.csv',pattern_rows(df,target))
    write_rows(out/'contrast.csv',contrasts(df,target))
    write_rows(out/'event_coverage.csv',coverage)
    names=('pattern_stats.csv','contrast.csv','event_coverage.csv')
    counts={scope:sum(s['rows'] for s in shards if s['scope']==scope) for scope in sorted({s['scope'] for s in shards})}
    result=dict(**SAFETY,status='PASS',phase=phase,locked_spec_sha256=custody.digest(frozen_path),
                rows=counts,coverage_sessions=len(coverage),first=coverage[0]['date'],last=coverage[-1]['date'],
                short_daily_top200_count=sum(row['top200']<200 for row in coverage),
                measured_output_total_bytes=sum(s['bytes'] for s in shards+bridge_shards),shards=shards,bridge=bridge_shards,
                stats_sha256={name:custody.digest(out/name) for name in names},
                elapsed_seconds=monotonic()-start)
    if phase=='is':
        result['isolation_witness_sha256']=custody.digest(out/WITNESS)
    custody.write(out/'PHASE_RECEIPT.json',result)
    event('PHASE_PASS',dict(phase=phase,rows=counts,trade_dates=len(coverage),shards=len(shards)))


def launch(root,phase):
    if phase=='diag':
        prior=custody.json_read(root/'is/PHASE_RECEIPT.json')
        if (prior['status']!='PASS' or custody.digest(root/'is'/WITNESS)!=prior['isolation_witness_sha256']
                or prior['locked_spec_sha256']!=custody.digest(root/'control'/CONTRACT)):
            raise ValueError('IS_ISOLATION_RECEIPT_REQUIRED')
        inputs=source_paths(root)
        lanes=bind_pins(inputs,'diag')
        _,readers=allowed_readers(inputs)
        specs=[root/BINDINGS,root/'control'/CONTRACT,root/'is/PHASE_RECEIPT.json',*readers,
               *(row['path'] for row in lanes.values())]
        specs.extend(root/'is'/row['path'] for row in prior['shards'] if row['path'].startswith('IS_2008_2021/2021-'))
        policy=write_policy(root,'diag',specs)
        custody.write(root/'diag/CLAIM.json',dict(**SAFETY,created_at=clock(),policy_sha256=policy,
                     isolation_receipt_sha256=custody.digest(root/'is/PHASE_RECEIPT.json'),
                     spec_sha256=custody.digest(root/'control'/CONTRACT),source_lanes=lanes))
    subprocess.run(['/usr/bin/sandbox-exec','-f',str(root/f'{phase}.sb'),sys.executable,'-B',str(HERE/'run_atlas.py'),
                    '--root',str(root),'--mode',phase+'-worker'],check=True)


def main():
    p=ArgumentParser()
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--mode',choices=('prepare','smoke','is','diag','smoke-worker','is-worker','diag-worker'),required=True)
    args=p.parse_args()
    if args.mode=='prepare':
        prepare(args.root)
    elif args.mode.endswith('-worker'):
        worker(args.root,args.mode.removesuffix('-worker'))
    else:
        launch(args.root,args.mode)


if __name__=='__main__':
    main()
