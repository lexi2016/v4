"""Run in a read-only audit interpreter with Main's active app and owner patch root."""
from pathlib import Path
import sys,os,hashlib,json,plistlib,types
from unittest.mock import patch
root=Path(os.environ["D"])/"evening/owner"
e=plistlib.loads((Path(os.environ["LA"])/"com.lexi.v4.scheduler.plist").read_bytes())['EnvironmentVariables']
app=Path(e['V4_APP_ROOT']); sys.path.insert(0,str(app))
name='research_panel_formula_groups_daily.py'
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
assert 'V4_RELEASE_MANIFEST_SHA256' not in e and e.get('V4_MAIN_CURRENT_ROLE_PIN')
from ops.run_v4_macos_scheduler_daemon import _loaded_daemon_identity
os.environ.pop('V4_RELEASE_MANIFEST_SHA256',None)
os.environ.update({k:e[k] for k in ('V4_MAIN_CURRENT_ROLE_PIN','V4_APP_ROOT','V4_RELEASE_ID','V4_RELEASE_MANIFEST_PATH')})
with patch('subprocess.run',return_value=types.SimpleNamespace(stdout='Tue Dec 15 21:00:00 2026')) as stub:
    actual=_loaded_daemon_identity(e['V4_RELEASE_ID'])
    assert stub.call_count==1 and stub.call_args.args[0][:3]==['/bin/ps','-p',str(os.getpid())]
    print('isolated ps timestamp fixture only')
manifest=Path(e['V4_RELEASE_MANIFEST_PATH'])
key='V4_RELEASE_MANIFEST_SHA256'
assert actual['release_manifest_sha256']==os.environ[key]==sha(manifest)
print('verified via Main role',sha(manifest))
def load(src):
    module=types.ModuleType('audit')
    module.__file__=str(app/'ops'/name)
    exec(compile(src.read_bytes(),str(src),'exec'),module.__dict__)
    return module
def check_projection(module):
    p=types.SimpleNamespace(configure=lambda:None,save_json=None,save_csv=None)
    class ReachedProjection(Exception):pass
    def boundary():
        assert p.MAIN_MANIFEST==manifest and p.MAIN==app
        raise ReachedProjection
    p.main=boundary
    with patch.object(module,'_load_module',return_value=p):
        try: module._run_projection('20261215',{},e,module._checked_assets(module.FORMULA_ASSET_ROOT),root/'stage',1)
        except ReachedProjection: return True
    raise AssertionError
try:check_projection(load(root/'backup'/name))
except KeyError as err: assert err.args==(key,); print('old projection rejects missing plist pin before calculation')
else: raise AssertionError
active='--active' in sys.argv
src=(app/'ops' if active else root/'stage')/name
assert sha(src)==json.loads((root/'plan.json').read_bytes())[0]['after']
mod=load(src)
assert mod._verified_main_manifest(e)==manifest and check_projection(mod)
print('verified projection reached calculation boundary',sha(src),'active code',active)
static={k:v for k,v in e.items() if k!='V4_MAIN_CURRENT_ROLE_PIN'}|{key:sha(manifest)}
assert mod._verified_main_manifest(static)==manifest
def rejected(cfg):
    try: mod._verified_main_manifest(cfg)
    except ValueError as exc: print('reject',str(exc));return
    raise AssertionError
for cfg in (e|{key:sha(manifest)},static|{key:'0'*64},static|{key:''}):rejected(cfg)
for k in ('V4_MAIN_CURRENT_ROLE_PIN','V4_APP_ROOT','V4_RELEASE_ID','V4_RELEASE_MANIFEST_PATH',key):
    with patch.dict(os.environ,{k:'0'*64}):rejected(e)
with patch.dict(os.environ):
    del os.environ[key]
    rejected(e)
b=Path(e['V4_WORKBENCH_HOST_BINDING']);assert sha(b)==e['V4_WORKBENCH_HOST_BINDING_SHA256']
s=mod._source_identity('20261215',e,json.loads(b.read_bytes()))
assert s['observation_date']=='2026-12-16' and s['generation'].startswith('a343496b')
print('source',s['source_date'],s['observation_date'],s['generation'],'natural NOT_RUN')
