import sys,os,subprocess,json,shutil
from pathlib import Path
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo
from fixture import emit,sha
here=Path(__file__).resolve().parent
work,mode=sys.argv[1:]
base=Path(os.environ['BASE'])
sys.path.insert(0,str(base))
os.chdir(work)
if mode not in ('before','race'):
    for name in ('infrastructure','infrastructure/scheduling'):
        Path(name).mkdir()
        (Path(name)/'__init__.py').write_text('__path__.append('+repr(str(base/name))+')')
    for file in (here/'candidate').glob('*.py'):
        shutil.copy(file,'infrastructure/scheduling')
    sys.path.insert(0,work)
from contracts.runtime_tasks import A_DAILY_PANEL_SLOTS, DispatchMode, DispatchRequest
from infrastructure.scheduling import executor_registry as reg,dispatcher
from infrastructure.scheduling.execution_ledger import ExecutionLedger
from infrastructure.scheduling.catalog import load_workload_catalog
from ops.macos_research_panel_daily_receipts import validate_a_receipt
day='20261211'
Path('ops').mkdir()
Path('ops/__init__.py').touch()
shutil.copy(here/'fixture.py','ops/macos_research_panel_daily.py')
for suffix in ('RECEIPT_ROOT','A_TDX_ROOT','HK_TDX_ROOT','A_SYNC_SCRIPT','A_FORMULA_SCRIPT','A_SEED_PANEL','A_DATA_ROOT','A_SELECTOR_POINTER','A_BACKTEST_POINTER','A_SELECTOR_SEED','A_BACKTEST_SEED','A_CONTRACT_CSV','A_CANONICAL_FORMULA','A_RETURN_ROOT','HK_UPDATER_SCRIPT','HK_ASSET_ROOT'):
    os.environ['V4_RESEARCH_PANEL_'+suffix]=work
for role in ('selector','backtest'):
    os.environ['V4_RESEARCH_PANEL_A_'+role.upper()+'_POINTER']=work+'/'+role+'.ptr'
ledger=ExecutionLedger(Path(work)/'ledger')
os.environ.update(V4_STORAGE_PAIR_ROOT=work+'/pair',V4_STORAGE_PAIR_DATA_ROOT=work,V4_A_DAILY_PHYSICAL_STORAGE='1',V4_DAEMON_MODE='persistent-minute',V4_DISPATCH_LEDGER_ROOT=str(ledger.root))
catalog=load_workload_catalog(base/'contracts/runtime_workloads.json')
task=next(w for w in catalog.workloads if w.workload_id=='research_panel_daily_a')
catalog=replace(catalog,workloads=(replace(task,slots=A_DAILY_PANEL_SLOTS),))
registry=reg.FixedExecutorRegistry(Path(work),repo_root=Path(work))
observed=[]
def runner(command,*,cwd,timeout_seconds,env):
    if mode in ('race','full') and seed_kind:
        seed_receipt(seed_kind)
    p=reg._default_runner(command,cwd=cwd,env=env,timeout_seconds=timeout_seconds)
    observed.append(dict(rc=p.returncode,stdout=p.stdout,stderr=p.stderr[:400]))
    return p
registry._runner=runner
def seam(w,request,decision=None):
    return registry._research_panel_daily(request,lane='A')
execute=seam if mode in ('before','after','matrix') else registry
def seed_receipt(seed):
        r=emit(dict(business_date=day),seed)
        assert validate_a_receipt(r,day,selector_pointer=work+'/selector.ptr',backtest_pointer=work+'/backtest.ptr')
def run(slot,fault,seed=None):
    global seed_kind
    seed_kind=seed
    if mode in ('race','full'):
        from ops.macos_research_panel_daily_gate import run_lanes
        def unavailable(date):
            raise ValueError('fixture upstream unavailable')
        run_lanes(target_date=day,receipt_root=work,a_runner=unavailable,hk_runner=unavailable,lane='A')
    elif seed:
        seed_receipt(seed)
    reg.shanghai_now=lambda:datetime.strptime(day+slot,'%Y%m%d%H%M').replace(tzinfo=ZoneInfo('Asia/Shanghai'))
    os.environ['FAULT']=fault
    if fault=='late':
        reg.shanghai_now=lambda:datetime.strptime(day+'1700','%Y%m%d%H%M').replace(tzinfo=ZoneInfo('Asia/Shanghai'))
    req=DispatchRequest(day,day,day,slot,DispatchMode.LIVE)
    n=len(observed)
    rec=dispatcher.dispatch_due(req,catalog,execute,ledger=ledger).to_dict()
    out=(rec.get('workload_results') or [{}])[0]
    print(slot,seed,fault,[x['rc'] for x in observed[n:]],rec['status'],out.get('status'),out.get('exit_code'),out.get('reason'),str(out.get('stderr',''))[:250],flush=True)
    with open('results.jsonl','a') as f:
        print(json.dumps(dict(slot=slot,seed=seed,fault=fault,os=observed[n:],receipt=rec)),file=f)
    return rec
if mode=='matrix':
    run('1540','late')
    run('1540','silent')
    run('1540','reuse')
    for fault in ('run_id','dispatch_claim_sha256','workload_claim_sha256','batch','asof','expired','manifest','badref','noqfq','nonzero','reuse','fresh_partial'):
        run('1540',fault)
else:
    run('1540','silent','old')
    run('1610','silent','partial')
    run('1630','empty','old')
    run('1640','complete')
    run('1640','silent')
chain=ledger.verify_receipt_chain(day)
print('chain',chain)
assert chain==(True,[])
rows=[json.loads(x) for x in Path('results.jsonl').read_text().splitlines()]
children=[json.loads(x) for x in Path('child.jsonl').read_text().splitlines()]
assert len(children)==len(observed) and all(x['denied']==2 for x in children)
for x,y in zip(rows,children):
    r=x['receipt']
    output=r['workload_results'][0]
    assert y['context']['run_id']==r['run_id']
    disk=json.loads((ledger.root/r['receipt_path']).read_bytes())
    assert disk['status']==r['status'] and disk['workload_results']==r['workload_results']
    assert output['exit_code']==x['os'][0]['rc']
    if x['fault']=='silent': assert x['os'][0]['stdout']=='' and output['exit_code']==7
    if mode in ('after','matrix','full'):
        if x['fault']=='complete':
            assert r['status']=='SUCCEEDED' and output['provider_invoked'] and output['source_recomputed']
            assert output['data_available_at'].endswith('+08:00') and output['asof_trade_date']==day
            assert output['source_manifest_sha256']==sha(next(Path('.').glob('qfq_*/candidate_receipt.json')).read_bytes())
            for key in ('slot','run_id','dispatch_claim_sha256','workload_claim_sha256'):
                assert output[key]==y['context'][key]
        else:
            assert r['status']=='FAILED' and not r['succeeded_workload_ids']
            assert output['status']==('PARTIAL' if x['fault']=='fresh_partial' else 'FAILED')
            assert not {'dated_source_receipt','daily_derivatives','source_result'} & output.keys()
if mode!='matrix':
    assert rows[-1]['receipt']['status']=='CONCURRENCY_SKIPPED' and len(observed)==4 and len(ledger.list_receipts(day))==4
if mode in ('before','race'):
    assert rows[1]['receipt']['status']=='SUCCEEDED' and rows[2]['receipt']['status']=='SUCCEEDED'

