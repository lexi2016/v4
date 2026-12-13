"""Exercise the exact runtime verifiers with projected files. No process or task activation."""
import os,sys,json,plistlib,importlib.util
from unittest.mock import patch
from project import *
sys.path.insert(0,str(ACTIVE[0]))
from ops import run_v4_macos_scheduler_daemon as sched
from infrastructure.owned_io import SafeRoot
s=importlib.util.spec_from_file_location("projected_supervisor",RUN/"backend/supervisor/stage7_slot_supervisor.py")
stage=importlib.util.module_from_spec(s)
s.loader.exec_module(stage)
original_read=SafeRoot.read_bytes
original_owned=stage._owned
scope=json.loads((FOLDER/'scope.json').read_bytes())
assert scope['kind']=='ISOLATED_INCOMPLETE_NEVER_LOAD'
overlay={Path(ROWS[int(i)]['target']):FOLDER/i for i in scope['affected']}
for q,file in overlay.items():
    assert digest(file.read_bytes())==scope['affected'][file.name][1]
    before(int(file.name))
loaded=[plistlib.loads((FOLDER/str(i)).read_bytes()) for i in (14,18,22,27)]
readset=set()
def route(p):
    assert p.is_relative_to(V) and '..' not in p.parts
    readset.add(p)
    return overlay.get(p,p)
def owner_read(self,rel,*,max_bytes):
    p=route(self.root/rel)
    return original_read(SafeRoot(p.parent),p.name,max_bytes=max_bytes)
def owned(p,limit):
    return original_owned(route(p),limit)
def check(i,fail):
    env=dict(loaded[i]['EnvironmentVariables'])
    app=ACTIVE[i]
    path=Path(env['V4_RELEASE_MANIFEST_PATH'])
    blob=route(path).read_bytes()
    manifest=json.loads(blob)
    idx=manifest['application_inventory']['entries']
    assert manifest['application_inventory']['aggregate_sha256']==digest(wire(idx)[:-1])
    if i<2:
        key=('V4_MAIN_CURRENT_ROLE_PIN','V4_STAGE_CURRENT_ROLE_PIN')[i]
        if fail:env[key]=json.dumps(dict(json.loads(env[key]),role_sha256='f'*64))
        if i==0:
            sched._verify_main_runtime_role(env[key],app,env['V4_RELEASE_ID'],manifest)
            assert Path(env['V4_RUNTIME_ROOT'])/'venvs/v4-mac/bin/python'==Path(sys.executable)
            assert env['V4_DATA_ROOT']==str(T/'data') and env['V4_DISPATCH_LEDGER_ROOT']==str(LEDGER)
            assert json.loads(env['V4_DUALCORE_INTAKE_PIN'])==json.loads((HERE/'evidence/intake.json').read_bytes())
            assert 'V4_DUALCORE_CONFIG_PIN' not in env
        else:
            cmd,receipts=stage.stage_binding(Path(loaded[i]['ProgramArguments'][2]),env)
            assert env['V4_RELEASE_MANIFEST_SHA256']==digest(blob) and receipts==T/'stage/receipts'
            assert cmd==[sys.executable,'-B',str(app/'ops/run_stage_center_nodes.py'),'--config',str(app/'stage_center_tick_config.json')]
        return len(json.loads((FOLDER/'30').read_bytes())['roles'][RUNTIME_ROLES[i]]['members'])
    assert i==2
    if fail:env['V4_RELEASE_MANIFEST_SHA256']='f'*64
    if env['V4_RELEASE_MANIFEST_SHA256']!=digest(blob):raise ValueError('AP_MANIFEST_PIN_MISMATCH')
    argv=loaded[i]['ProgramArguments']
    assert argv==[sys.executable,'-B',str(app/'ops/run_stage_center_nodes.py'),'--config',
                  str(app/'stage_center_tick_config.json'),'--node','PRECAPTURE_A_0925']
    for f in idx:
        assert f['kind']=='file' and f['path'] and not Path(f['path']).is_absolute()
        p=route(app/f['path'])
        assert p.resolve()==p and p.is_file()
        raw=p.read_bytes()
        assert digest(raw)==f['sha256'] and len(raw)==f['size'],f['path']
    return len(idx)
with patch.object(SafeRoot,'read_bytes',owner_read),patch.object(stage,'_owned',owned):
    for i in (0,1,2):
        readset.clear()
        print(labels[i],check(i,False),'members',len(readset),'actual or projected paths',flush=True)
        try:check(i,True)
        except (sched.DaemonConfigurationError,ValueError) as e:
            assert 'PIN_MISMATCH' in str(e)
            print('denied',str(e),flush=True)
        else:raise AssertionError('bad pin')
for j in (1,2):
    cfg=json.loads((FOLDER/str((21,26)[j-1])).read_bytes())
    assert all(cfg[k]==str(v) for k,v in PAIRS.items())
    assert cfg['candidate_acquisition_root']==str(T/'data')
    assert loaded[j]['EnvironmentVariables']['V4_RUNTIME_GRAPH_INBOX']==str(T/'data/runtime_graph/v4/inbox')
assert loaded[3]['EnvironmentVariables']['V4_NATIVE_STAGE_HANDOFF_ROLE_PIN']==loaded[1]['EnvironmentVariables']['V4_STAGE_CURRENT_ROLE_PIN']
print('paired Stage+AP 10/10 config fields, pinned Stage consumer, Hub bridge unchanged')
print('ISOLATED ONLY. Unbound',len(scope['unbound']),'No startup authorization.')
