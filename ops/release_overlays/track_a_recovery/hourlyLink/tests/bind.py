import os,json,runpy,sys,plistlib,hashlib
from pathlib import Path
from unittest.mock import patch
d=Path('hourlyLink')
rows=json.loads((d/'plan.json').read_bytes())
overlay={Path(v['dst']):Path(v['src']) for v in rows}
for v in rows:
 for key,side in [('dst','before'),('src','after'),('backup','before')]:
  assert hashlib.sha256(Path(v[key]).read_bytes()).hexdigest()==v[side]
for r in rows[-3:]:
 a,b=[plistlib.loads(Path(r[f]).read_bytes()) for f in ('backup','src')]
 aa,bb=a.pop('EnvironmentVariables'),b.pop('EnvironmentVariables')
 assert a==b and aa.keys()==bb.keys()
 changes={k for k,v in aa.items() if v!=bb[k]}
 assert changes<=set('V4_NATIVE_FORMAL_MAIN_ROLE_PIN V4_NATIVE_STAGE_HANDOFF_ROLE_PIN V4_NATIVE_OWNER_ADDON_ROLE_PIN V4_MAIN_CURRENT_ROLE_PIN V4_STAGE_CURRENT_ROLE_PIN V4_DYNAMIC_D1_ADDON_ENTRY_SHA256'.split())
 print('unchanged',a['Label'],'argv/schedule/other env',sorted(changes))
entry=runpy.run_path(str(d/'src/entry.py'))
old=entry['_owned_bytes'];env=plistlib.loads((d/'src/com.lexi.v4core.r21-plan-admitted.plist').read_bytes())['EnvironmentVariables']
def read(path,*a,**kw):
 return old(overlay.get(path,path),*a,**kw)
with patch.dict(entry['_read_role'].__globals__,_owned_bytes=read):
 add=Path(os.environ['F'])
 owner,_=entry['_role_inventory'](env['V4_NATIVE_OWNER_ADDON_ROLE_PIN'],'native_owner_addon_runtime',add)
 pins=owner['binding']
 for tag,key,role,module,prior in [('formal_hourly_archive','V4_NATIVE_FORMAL_MAIN_ROLE_PIN',entry['_FORMAL_MAIN_ROLE'],'hourly','formal'),('stage_a_handoff','V4_NATIVE_STAGE_HANDOFF_ROLE_PIN','stage_center_current_runtime','receiver','stage')]:
  registered=pins[tag]
  scope=entry['_producer_registration']({k:v for k,v in registered.items() if k!='module_sha256'},env,key,role,pins['historical_handoffs'][prior])
  path=d/('src/'+module+'.py')
  assert hashlib.sha256(path.read_bytes()).hexdigest()==registered['module_sha256']
  m=runpy.run_path(str(path))
  m['validate_registration'](scope)
  if prior=='formal':
   assert scope['current_owner_contract']['delivery_manifest_sha256']==hashlib.sha256((d/'src/main-manifest.json').read_bytes()).hexdigest()
  print('registered',tag,registered['module_sha256'][:12])
sys.path.insert(0,os.environ['M'])
from ops.run_v4_macos_scheduler_daemon import _verify_main_runtime_role
from infrastructure.owned_io import SafeRoot
orig=SafeRoot.read_bytes
ma=Path(os.environ['M'])
def read_main(self,name,*a,**kw):
 if name=='ops/r21_formal_hourly_delivery.py':return (d/'src/main.py').read_bytes()
 return orig(self,name,*a,**kw)
with patch.object(SafeRoot,'read_bytes',read_main):
 e=plistlib.loads((d/'src/com.lexi.v4.scheduler.plist').read_bytes())['EnvironmentVariables']
 token=json.loads(e['V4_MAIN_CURRENT_ROLE_PIN']);token['path']=str((d/'src/index.json').absolute())
 _verify_main_runtime_role(json.dumps(token),ma,e['V4_RELEASE_ID'],json.loads((d/'src/main-manifest.json').read_bytes()))
 before=json.loads(plistlib.loads((d/'backup/com.lexi.v4.scheduler.plist').read_bytes())['EnvironmentVariables']['V4_MAIN_CURRENT_ROLE_PIN'])
 source=json.loads(Path(before['path']).read_bytes())['roles']['main_scheduler_current_runtime']['members']
 after=json.loads((d/'src/index.json').read_bytes())['roles']['main_scheduler_current_runtime']['members']
 assert source.keys()==after.keys() and [k for k in source if source[k]!=after[k]]==['ops/r21_formal_hourly_delivery.py']
 print('Main producer',len(source),'files verified, 1 delivery change only, prior correction preserved')
