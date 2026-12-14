"""Verify the Main V192 receipt against its original shared artifacts and stage only A."""
import base64,hashlib,importlib.util,json,os,plistlib,re,runpy,sys
from datetime import datetime
from pathlib import Path
def sha(raw): return hashlib.sha256(raw).hexdigest()
def read(p,pin=None,limit=8*1024**2):
    s=p.lstat()
    if (p.resolve(strict=True)!=p or not p.is_file() or s.st_uid!=os.getuid() or
        s.st_size>limit or s.st_nlink!=1 or s.st_mode&0o022): raise ValueError('unsafe '+p.name)
    raw=p.read_bytes()
    if s!=p.stat() or (pin and sha(raw)!=pin): raise ValueError('changed '+p.name)
    return raw
def require(ok,reason):
    if not ok: raise ValueError(reason)
def env(label):
    p=plistlib.loads(read(Path.home()/'Library/LaunchAgents'/(label+'.plist')))
    require(p['Label']==label,'label')
    return p['EnvironmentVariables']
def runtime():
    e=env('com.lexi.v4core.r21-plan-admitted')
    addon=Path(os.environ['Z']).parents[1]
    entry=addon/'launch/plan_r21_d1_research_display_addon.py'
    read(entry,e['V4_DYNAMIC_D1_ADDON_ENTRY_SHA256'])
    info=runpy.run_path(str(entry))
    role,_=info['_role_inventory'](e['V4_NATIVE_OWNER_ADDON_ROLE_PIN'],'native_owner_addon_runtime',addon)
    pins=role['binding']
    base=Path(os.environ['B'])/'runtime_source'
    rel=json.loads(read(base/'release_manifest.json',pins['base_release_sha256']))
    os.environ.update(V4_RELEASE_MANIFEST_SHA256=pins['base_release_sha256'],V4_CANDIDATE_COMMIT_SHA=rel['candidate_commit_sha'])
    for key,h in rel['files'].items():
        if key.startswith('v4_core/') and key.endswith('.py'): read(base/key,h)
    sys.path.insert(0,str(base))
    import v4_core.runner.workflow_owner
    for mod in ['native_capture','workflow_owner']:
        name='v4_core.runner.'+mod
        p=addon/'v4_core/runner'/(mod+'.py')
        raw=read(p,pins['modules'][name]['sha256'])
        spec=importlib.util.spec_from_file_location(name,p)
        m=importlib.util.module_from_spec(spec)
        sys.modules[name]=m
        exec(compile(raw,str(p),'exec'),m.__dict__)
        setattr(v4_core.runner,mod,m)
    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar
    key=rel['session_calendar']
    cal=SessionCalendar.from_bytes(read(base/key,rel['files'][key]),rel['files'][key],require_v2=True)
    cfg=V4Config.from_env(base.parent/'home',api_port=18874,enable_native_workflows=True)
    return cal,cfg,m.WorkflowOwner(cfg)
def package(day,cal,now):
    from v4_core.runner.native_d1 import next_market_session_binding,build_d1,SOURCE_SCHEMA
    from v4_core.runner.native_capture import REAL_CAPTURE,STAGING_SCHEMA,validate_capture_member
    from v4_core.runner.state import json_bytes
    from v4_core.contracts.workflows import SAFE
    e=env('com.lexi.v4.scheduler')
    compact=day.replace('-','')
    prior=cal.previous_session('A',day).date
    calendar=next_market_session_binding(prior,'A',cal)
    folder=Path(e['V4_DATA_ROOT'])/'preselection_pools'/compact
    key='a_d1_premarket_pool'
    lane='a_share_main_pool'
    name=key+'.json'
    path=folder/name
    r=json.loads(read(folder/'receipts'/name))
    a=json.loads(read(path,r['artifact_sha256']))
    role='A_SHARE_V192_PREMARKET_POOL_V3'
    rid=a['source_run_id']
    require(json.loads(read(folder/'manifest.json'))[key]==r['artifact_sha256']
            and r['pool_id']==a['pool_id']==key and a['artifact_role']==role and a['market']=='A'
            and a['trade_date']==r['trade_date']==a['target_date']==compact
            and a['signal_date']==prior.replace('-','') and r['source_run_id']==rid
            and r['source_sha256']==a['source_artifact_sha256']==a['source_sha256']
            and a['status']=='V192_CANDIDATE_READY' and a['stage_selection_eligible'] is True
            and all(a[k] is False for k in SAFE) and re.fullmatch('[a-zA-Z0-9_-]+',rid),'Main authority')
    rel=Path('runs')/compact/role/rid
    require(a['source_path']==str(rel/'artifact.csv'),'path')
    group=dict(source_contract=role,signal_date=prior,target_date=day,**SAFE)
    for item,suffix in [('manifest','json'),('receipt','json'),('artifact','csv')]:
        raw=read(Path(e['V4_SHARED_DATA_ROOT'])/rel/(item+'.'+suffix),a['source_'+item+'_sha256'])
        group[item+'_'+suffix+'_b64']=base64.b64encode(raw).decode()
        group[('source' if item=='artifact' else item)+'_sha256']=sha(raw)
        if item=='receipt':
            receipt=json.loads(raw)
            require(receipt['run_id']==rid,'run')
            group['available_at']=receipt['finished_at']
    inputs=dict(schema=SOURCE_SCHEMA,lanes={lane:group},calendars={'A':calendar},**SAFE)
    pools,rejected=build_d1(day,inputs,now,calendar=cal)
    require(not rejected and set(pools)=={lane},str(rejected))
    rows=pools[lane]['rows']
    require(len(rows)==r['source_row_count']==len(a['rows'])>0 and
            [x['symbol'] for x in rows]==[x['ts_code'] for x in a['rows']] and all(x['symbol']=='A.'+x['ts_code'][:6] for x in a['rows']),'main row parity')
    item=dict(role='pool/d1',trade_date=day,source_timestamp=group['available_at'],observed_at=now.isoformat(),
        capture_mode=REAL_CAPTURE,fixture=False,d1_preparation=True,native_d1_inputs=inputs,RESEARCH_ONLY=True,**SAFE)
    validate_capture_member(item,day,'pool/d1',now)
    raw=json_bytes(item)
    idx=json_bytes(dict(schema=STAGING_SCHEMA,capture_mode=REAL_CAPTURE,capture_owner='v4_core.shared_formal_d1_intake',
        trade_date=day,fixture=False,sources={'pool/d1':dict(path=sha(raw)+'.json',sha256=sha(raw))},RESEARCH_ONLY=True,**SAFE))
    return raw,idx,pools[lane]
def deliver(day,expected,apply=False,source=None,count=None):
    cal,cfg,owner=runtime()
    from v4_core.contracts.workflows import ZONE
    from v4_core.runner.native_capture import collect_native_inputs
    from v4_core.runner.state import writer_lease,publish_bytes
    now=lambda: datetime.now(ZONE)
    raw,idx,lane=package(day,cal,now())
    path=owner.inputs/day
    prev=owner.publications.read(day,'pool','d1')
    require(prev and prev['publication_id']==expected and prev['execution_mode']=='PREPARED_D1'
            and prev['payload']['calendar_sha256']==cal.sha256,'predecessor')
    pools=prev['payload']['pools']
    key='a_share_main_pool'
    if pools.get(key)==lane:
        return dict(status='NOOP',added=0,reason='already published',publication=expected)
    require(key not in pools and all(v['market']!='A' for v in pools.values()),'existing A generation needs separate review')
    require(all(k=='hk_connect_pool' and len(v['rows'])==100 for k,v in pools.items()),'retain prior HK')
    pin=sha(read(path/'manifest.json'))
    binding,generation=owner._d1_source_at(day,now())
    require(generation and binding['sha256']==prev['payload']['owner_source_sha256'],'unpublished generation')
    require(owner.staged_d1_source(day,asof=now(),calendar=cal) is None,'other intake pending')
    result=dict(before=expected,prior_manifest=pin,day=day,added=len(lane['rows']),source=lane['source_binding'],
        generation=generation['generation']+1,staged_digest=sha(idx),member_digest=sha(raw),retained=list(pools))
    if not apply:return dict(status='DRY_RUN',**result)
    require(lane['source_binding']['source_sha256']==source and len(lane['rows'])==int(count),'source drift')
    require(apply==pin,'manifest CAS')
    folder=path/'staged'
    with writer_lease(folder,cfg.logs_dir,'native-registered-d1-'+day) as lease:
        require(sha(read(path/'manifest.json'))==pin and
                owner.publications.read(day,'pool','d1')['publication_id']==expected,'stale intake')
        for data in (raw,idx):
            dest=folder/(sha(data)+'.json')
            require(not os.path.lexists(dest),'staged conflict')
            publish_bytes(dest,data,lease=lease,expected=None)
            read(dest,sha(data))
    require(owner.staged_d1_source(day,asof=now(),calendar=cal)==(sha(idx),sha(raw)),'staging')
    receipt=collect_native_inputs(cfg,day,staged_pin=sha(idx),staged_roles=frozenset({'pool/d1'}),
                                  admit=True,prepare_d1=True,clock=now)['admission']
    require(receipt['status']=='ADMITTED' and receipt['d1_generation']==result['generation'],'admission')
    pub=owner.prepare_d1(day,asof=now(),calendar=cal,expected_source_sha256=sha(raw))
    after=owner.publications.read(day,'pool','d1')
    require(after['publication_id']==pub['publication_id'] and after['payload']['pools']=={**pools,key:lane}
            and after['payload']['prior_d1_publication_id']==expected,'publication parity')
    return dict(status='VERIFIED_D1_PARTIAL',**result,admission=receipt,publication=pub,
                checked_at=now().isoformat(),manifest=sha(read(path/'manifest.json')))
if __name__=='__main__':
    print(json.dumps(deliver(*sys.argv[1:]),indent=1))
