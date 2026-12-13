"""Offline overlay tests. Only emit numbered exhibits inside this run. No launchd or service writes."""
from pathlib import Path
import copy, csv, json, os, plistlib, sys
from hashlib import sha256

HERE=Path(__file__).absolute().parent
RUN=HERE.parent
sys.path.insert(0,str(RUN))
from inventory import V,T,pl,labels,jobs
if not __debug__ or Path.cwd()!=RUN or RUN.resolve()!=RUN:
    raise RuntimeError('WORKSPACE')
FOLDER=HERE/'private/overlay'
BOOK=RUN/'v13/private/backend/rollback.json'
ROWS=json.loads(BOOK.read_bytes())['rows']
ACTIVE=[Path(os.environ[key]) for key in ('M','ST','AP')]
LEDGER=T/'main_dispatcher'
SHARED=T/'workspace/v3_shared_data/.runtime/data'
OLD=V.parent/'com.lexi.v35.local'
PROTECTED=Path.home()/'Desktop/学习/v4_app'
RUNTIME_ROLES=('main_scheduler_current_runtime','stage_center_current_runtime')
MAIN='main_formal_hourly_to_native'
OWNER='native_owner_addon_runtime'
REG=V/'config/v4_060_w13_r04_deployment_roles.json'
PAIRS={'hk_snapshot_shared_store_root':SHARED,'preselection_source_root':T/'data',
       'research_scheduler_ledger_root':LEDGER,'v4_morning_news_root':SHARED,'v4_research_data_root':T/'data'}
def digest(b):return sha256(b).hexdigest()
def wire(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()+b'\n'
def sha(x):return digest(wire(x))
def before(i):
    r=ROWS[i]
    assert i==r['id']
    p=Path(r['target'])
    assert not '..' in p.parts and (p.is_relative_to(V/'candidates') or p==REG or
        p in [Path.home()/'Library/LaunchAgents'/(l+'.plist') for l in labels[:4]])
    assert p.resolve()==p
    if not r['old']:
        assert i==12 and not os.path.lexists(p)
        return None
    backup=BOOK.parent/str(i)
    assert str(backup)==r['backup'] and backup.resolve()==backup and backup.stat().st_mode&0o777==0o400
    raw=backup.read_bytes()
    assert p.stat().st_mode&0o777==r['mode'] and digest(raw)==r['old'] and raw==p.read_bytes()
    return raw

def update_manifest(raw,group,app,overlay):
    doc=json.loads(raw)
    inv=doc['application_inventory']
    rows=inv['entries']
    assert sha256(wire(rows)[:-1]).hexdigest()==inv['aggregate_sha256'] and len(rows)==inv['entry_count']
    assert doc['release_id']==app.parent.name and doc['app_root']==str(app)
    for i in group:
        p=Path(ROWS[i]['target']).relative_to(app).as_posix()
        b=overlay[i]
        for seq in (rows,doc['app_files']):
            match=[r for r in seq if r['path']==p]
            if not match:
                assert i==12
                row={'path':p}
                if seq is rows:row.update(kind='file',mode='0644')
                seq.append(row)
            else:
                row,=match
                assert row['sha256']==ROWS[i]['old']
            row.update(sha256=digest(b),size=len(b))
    inv.update(aggregate_sha256=digest(wire(rows)[:-1]),entry_count=len(rows))
    return doc

def pin(env,key,registry,name,prior):
    ref=json.loads(env[key])
    assert ref['path']==str(REG) and ref['role_sha256']==sha(prior[name])
    ref['role_sha256']=sha(registry[name])
    env[key]=wire(ref).decode().strip()

def projection(out):
    from infrastructure.scheduling import execution_ledger
    from ops import run_v4_macos_scheduler_daemon as daemon
    from importlib.util import spec_from_file_location,module_from_spec
    spec=spec_from_file_location('stage',RUN/'backend/supervisor/stage7_slot_supervisor.py')
    stage=module_from_spec(spec);spec.loader.exec_module(stage)
    assert Path(execution_ledger.__file__).is_relative_to(ACTIVE[0])
    source={i:before(i) for i in range(len(ROWS))}
    assert digest(source[30])=='544e96aa0a8e6e920cacec7ba15b2134bb8cca0ec5a1e927f427689098f09175'
    assert digest((HERE/'main/ops/dualcore_freeze.py').read_bytes())=='864a796cd22615da9508fd80e008ce11e74444acd54d0f9932d634e6de31723d'
    overlay={0:(HERE/'main/ops/dualcore_freeze.py').read_bytes()}
    for i in (3,4,6,10,11,12,13):
        f=RUN/'backend'/ROWS[i]['role']
        assert f.resolve()==f and f.is_relative_to(RUN)
        overlay[i]=f.read_bytes()
    assert digest(source[5])==digest(source[9]) and digest(source[5]).startswith('b7862622')
    reg=json.loads(source[30]); prior=copy.deepcopy(reg['roles']); roles=reg['roles']
    changes=copy.deepcopy(pl[:4])
    env=[p['EnvironmentVariables'] for p in changes]
    unresolved=[]
    table=[]
    for row in csv.DictReader((RUN/'evidence/loaded32.csv').open()):
        i=labels.index(row['label']);k=row['key']
        old=env[i][k]
        assert digest(old.encode())==row['value_sha256']
        if k=='V4_A_SYNC_TRUSTED_CAS_INPUTS':
            path=None;result='EXACT_HISTORICAL_CAS_ONLY'
        elif k=='V4_RESEARCH_DAILY_PRODUCT_CONFIG':
            path=None;result='PRODUCT_CONFIGURATION_UNBOUND'
        elif k=='V4_RUNTIME_ROOT':path=V/'runtime';result='NATIVE_INTERPRETER'
        elif k=='V4_DISPATCH_LEDGER_ROOT':path=LEDGER;result='REGISTERED_OFFLINE'
        else:
            path=T/Path(old).relative_to(OLD/'state')
            result='NATIVE_PATH_ONLY'
            if k=='V4_RUNTIME_GRAPH_INBOX':result='PRODUCER_CREATES_ON_COMMIT'
            elif k=='V4_RESEARCH_PANEL_A_RETURN_ROOT':result='NO_VERIFIED_A_DAILY_OUTPUT'
        if path is not None:
            assert path.is_relative_to(V) and '..' not in path.parts and path.resolve()==path
            if not path.exists() and result!='PRODUCER_CREATES_ON_COMMIT':
                if result=='NATIVE_PATH_ONLY':result='MISSING_SAME_GENERATION'
                path=None
        if path is None:
            del env[i][k]
            if result!='EXACT_HISTORICAL_CAS_ONLY':unresolved.append(k)
        else:env[i][k]=str(path)
        table.append([i,k,result,None if path is None else path.relative_to(V).as_posix()])
    assert len(table)==32
    for i in (21,26):
        cfg=json.loads(source[i])
        for key,p in PAIRS.items():
            assert cfg[key].startswith(str(OLD)+'/') and p.is_dir() and p.resolve()==p
            cfg[key]=str(p)
        assert cfg['candidate_acquisition_root']==str(T/'data')
        overlay[i]=wire(cfg)
    assert all(json.loads(overlay[21])[k]==json.loads(overlay[26])[k] for k in PAIRS)
    env[0]['V4_DUALCORE_INTAKE_PIN']=wire(json.loads((HERE/'evidence/intake.json').read_bytes())).decode().strip()
    assert 'V4_DUALCORE_CONFIG_PIN' not in env[0]
    # Never manufacture replacements for the archived exact-date witness.
    for k in ('V4_A_DAILY_D30_SELECTOR_BINDING_PATH','V4_A_DAILY_D30_SELECTOR_BINDING_SHA256',
              'V4_A_DAILY_TYPED_END_FACT_PATH','V4_A_DAILY_TYPED_END_FACT_SHA256'):
        del env[0][k]
    unresolved.append('D30_ARCHIVE_NOT_REBOUND')
    env[1]['V4_STAGE7_OS_SUPERVISOR_SHA256']=digest(overlay[13])
    env[3]['V4_SHARED_DATA_ROOT']=str(SHARED)
    for j,(i,group) in enumerate(((15,[0]),(19,[10,11,12,21]),(23,[6,26]))):
        doc=update_manifest(source[i],group,ACTIVE[j],overlay)
        overlay[i]=wire(doc)
        if j==2:
            env[j]['V4_RELEASE_MANIFEST_SHA256']=digest(overlay[i])
            assert changes[j]['ProgramArguments'][-2:]==['--node','PRECAPTURE_A_0925']
            continue
        scope=(daemon._main_runtime_file,stage._stage_runtime_file)[j]
        members={r['path']:{k:r[k] for k in ('size','sha256')} for r in doc['application_inventory']['entries']
                 if r['kind']=='file' and scope(r['path'])}
        name=RUNTIME_ROLES[j]
        prev=roles[name]['members']
        delta={k for k in prev.keys()|members.keys() if prev.get(k)!=members.get(k)}
        assert delta=={Path(ROWS[z]['target']).relative_to(ACTIVE[j]).as_posix() for z in group},delta
        roles[name]['members']=members
        pin(env[j],('V4_MAIN_CURRENT_ROLE_PIN','V4_STAGE_CURRENT_ROLE_PIN')[j],roles,name,prior)
    roles[MAIN].update(data_root=str(T/'data'),ledger_root=str(LEDGER))
    assert sha(roles[MAIN])==json.loads((RUN/'evidence/ledger-after.json').read_bytes())['inspection']['role_sha256']
    for i in (3,4):
        key='v4_core.runner.'+Path(ROWS[i]['target']).stem
        record=roles[OWNER]['binding']['modules'][key]
        assert record['sha256']==ROWS[i]['old']
        record['sha256']=digest(overlay[i])
    for name,key in ((OWNER,'V4_NATIVE_OWNER_ADDON_ROLE_PIN'),(MAIN,'V4_NATIVE_FORMAL_MAIN_ROLE_PIN'),
                     (RUNTIME_ROLES[1],'V4_NATIVE_STAGE_HANDOFF_ROLE_PIN')):
        pin(env[3],key,roles,name,prior)
    for j,i in enumerate((14,18,22,27)):
        assert not any(str(x) in json.dumps(env[j],ensure_ascii=False) for x in (OLD,PROTECTED))
        overlay[i]=plistlib.dumps(changes[j],fmt=plistlib.FMT_BINARY if source[i].startswith(b'bplist') else plistlib.FMT_XML)
    overlay[30]=wire(reg)
    assert len(overlay[30])<=1024*1024 and len(overlay[19])<=4*1024**2
    out.mkdir(mode=0o700,exist_ok=False)
    for i,raw in overlay.items():
        with (out/str(i)).open('xb') as f:f.write(raw)
    report=dict(kind='ISOLATED_INCOMPLETE_NEVER_LOAD',rows=table,unbound=unresolved,
                current_registry=digest(source[30]),projected_registry=digest(overlay[30]),
                role_delta={n:[sha(prior[n]),sha(v)] for n,v in roles.items() if v!=prior[n]},
                members={n:len(roles[n]['members']) for n in RUNTIME_ROLES},inline_native=10,
                unchanged_bridge=digest(source[5]),affected={str(i):[ROWS[i]['old'],digest(raw)] for i,raw in overlay.items()})
    (out/'scope.json').write_bytes(wire(report))
    print('ISOLATED_ONLY',len(table),10,report['members'],len(unresolved),len(overlay),list(report['role_delta']))

if __name__=='__main__':
    sys.path.insert(0,str(ACTIVE[0]))
    projection(FOLDER)
