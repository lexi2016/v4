import hashlib, os, json, sys, socket
from pathlib import Path

def sha(data):
    return hashlib.sha256(data).hexdigest()

def emit(ctx,kind):
    day=ctx['business_date']
    partial=kind in ('partial','fresh_partial')
    counts=dict(target_count=1, accepted_count=1, quarantine_count=0)
    r=dict(schema_version='v3.macos.research_panel_receipt.v1',lane='A',target_date=day,
           status='PARTIAL' if partial else 'READY', production_allowed=False,buy_gate_updated=False,
           orders_sent=False,row_count=1,coverage_rate=1,accepted_target_date_file_count=1,
           reconciliation=counts,backtest_pointer_ready=True, **counts)
    if partial:
        r['authority_status']='REBUILD_REQUIRED'
    for role in ['selector','backtest']:
        path=Path(role+'.bin').absolute()
        if not path.exists():
            path.write_text(role)
            Path(role+'.ptr').write_text(str(path))
        r[role]=str(path)
        r[role+'_sha256']=sha(path.read_bytes())
    r['sha256']=sha(('selector:'+r['selector_sha256']+'\nbacktest:'+r['backtest_sha256']+'\n').encode())
    if kind not in ('partial','empty','old'):
        owner=dict(pid=os.getpid(),started=str(os.times().elapsed))
        gen=sha(json.dumps(ctx).encode())
        root=Path.cwd()
        run=root/('qfq_'+gen[:20])
        run.mkdir(exist_ok=True)
        paths={key:r[key] for key in ('selector','backtest')}
        identity=dict(asof_date=int(day),generation_id=gen,input_sha256=r['sha256'])
        manifest=dict(schema='v4.immutable_pair.v1',identity=identity,roles={k:dict(path=v) for k,v in paths.items()})
        pair_id=sha(json.dumps(manifest,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode())
        target=root/'pair'/'generations'/(pair_id+'.json')
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(dict(manifest,id=pair_id)))
        pair=dict(id=pair_id,path=str(target),sha256=sha(target.read_bytes()))
        (root/'pair'/'current.json').write_text(json.dumps(dict(current=pair)))
        def ref(name,status):
            p=run/name
            p.write_text(json.dumps(dict(status=status,generation_id=gen,target_date=int(day),run_dir=str(run),input_sha256=r['sha256'],candidates=paths,selector_pointer_ready=True,backtest_pointer_ready=True,**paths)))
            return dict(path=str(p),sha256=sha(p.read_bytes()))
        provider=dict(schema='v4.natural_source_provider_invocation.v1',status='PASS',exit_code=0,
            provider_task_name='tdxpy_daily_vipdoc_sync_v1',provider_run_id=day+'-'+gen[:16]+'-1',
            parent_dispatcher_pid=os.getppid(),producer_process=owner,dispatch=ctx,target_date=day)
        q=dict(schema='v4.qfq_natural_physical_execution.v1',status='PAIRED_OWNER_READY',pair=pair,dispatch=ctx,
            provider_invocation=provider,already_current=False,claim_owner=owner,attempt=1,
            task_key=gen,claim_token_sha256=gen,registry_row_sha256=gen,target_date=day,
            generation_id=gen,input_sha256=r['sha256'],return_root=str(root),run_dir=str(run),
            candidate_receipt=ref('candidate_receipt.json','CANDIDATE_READY'),
            ready_receipt=ref('stage_status.json','READY'))
        r['sync']=dict(target_date=day,natural_dispatch_context=ctx,provider_invocation=provider)
        r['formula']=dict(authority=dict(generation_id=gen,source_sha256=r['sha256']),natural_execution=q)
        r['source_manifest_sha256']=q['candidate_receipt']['sha256']
        if kind=='batch': r['batch_id']='old'
        if kind=='asof': r['asof_trade_date']='20261210'
        if kind=='badref': (run/'stage_status.json').write_text('{}')
        if kind=='manifest': r['source_manifest_sha256']='0'*64
        if kind=='noqfq': del r['formula']['natural_execution']
        if kind=='expired': r['data_available_at']='2020-01-01T01:00:00+08:00'
    Path('a-'+day+'.json').write_text(json.dumps(r))
    return r

if __name__=='__main__':
    ctx=json.loads(os.environ['V4_NATURAL_DISPATCH_CONTEXT_JSON'])
    assert ctx['dispatcher_pid']==os.getppid()
    for probe in (lambda:socket.create_connection(('127.0.0.1',1),timeout=1),
                  lambda:Path('../deny-'+ctx['run_id']).open('x')):
        try: probe()
        except PermissionError: continue
        sys.exit(91)
    kind=os.environ['FAULT']
    with open('child.jsonl','a') as f:
        print(json.dumps(dict(pid=os.getpid(),denied=2,kind=kind,context=ctx)),file=f)
    if kind=='silent': sys.exit(7)
    if kind=='reuse': sys.exit(0)
    if kind in ('run_id','dispatch_claim_sha256','workload_claim_sha256'):
        ctx[kind]='0'*len(ctx[kind])
    r=emit(ctx,kind)
    print(json.dumps(dict(status=r['status'],overall_status=r['status'],target_date=r['target_date'],
        lanes={'A':{k:r[k] for k in ('status','target_date','sha256')}})))
    if kind=='nonzero': sys.exit(7)
