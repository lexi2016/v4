import os,sys,runpy,json,plistlib,importlib.util
from pathlib import Path
from hashlib import sha256
from datetime import datetime
d=Path.cwd()
sys.path.insert(0,str(d))
import intake
cal,cfg,owner=intake.runtime()
from v4_core.contracts.workflows import ZONE
from v4_core.runner import workflow_owner as w
h=Path(os.environ['H']);z=Path(os.environ['Z'])
p=json.loads(Path('stage/plan.json').read_bytes())
live=sys.argv[1:]==['live']
for r in p:
 assert sha256(Path(r['dst'] if live else r['src']).read_bytes()).hexdigest()==r['after']
entry=runpy.run_path(str(z.parents[1]/'launch/plan_r21_d1_research_display_addon.py' if live else d/'stage/src/entry.py'))
e=intake.env('com.lexi.v4core.r21-plan-admitted')
role,_=entry['_role_inventory'](e['V4_NATIVE_OWNER_ADDON_ROLE_PIN'],'native_owner_addon_runtime',z.parents[1])
b=role['binding']
profile=entry['_producer_registration']({k:v for k,v in b['formal_hourly_archive'].items() if k!='module_sha256'},e,'V4_NATIVE_FORMAL_MAIN_ROLE_PIN',entry['_FORMAL_MAIN_ROLE'],b['historical_handoffs']['formal'])
os.environ['V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE']=json.dumps(profile)
name='v4_core.runner.formal_hourly_archive'
spec=importlib.util.spec_from_file_location(name,z/'formal_hourly_archive.py' if live else d/'stage/src/hourly.py')
m=importlib.util.module_from_spec(spec);sys.modules[name]=m;spec.loader.exec_module(m)
day='2026-12-15';now=datetime.now(ZONE)
active,_=w.available_adjacent_sessions(cal,day,previous=True)
assert now.date().isoformat()==day
values,gaps=owner._overnight_materials(active,day,now)
print('V4 only',now.isoformat(),'evidence',len(values),'slots',len({v['handoff_slot'] for v in values}),'gaps',len(gaps))
assert len(values)==6169 and all(v['selection_eligible'] is False for v in values)
assert len({v['handoff_slot'] for v in values})==12
slot='1000'
source='2026-12-14'
capsule=json.loads((h/m.relative_path(source,slot)).read_bytes())
contract=profile['current_owner_contract']
assert m._attested_overnight(contract,capsule,source,slot,True)
for s,t,o in [(source,slot,False),(day,slot,True),(source,'0900',True)]:
 assert not m._attested_overnight(contract,capsule,s,t,o)
capsule['slot']='2300'
assert not m._attested_overnight(contract,capsule,source,slot,True)
try:m._verify_original_publication(contract,capsule,capsule['shared_publication'],'20261214',slot)
except ValueError as exc:assert 'V4_ORIGINALS_NOT_BOUND' in str(exc)
else:raise AssertionError('retired path active')
print('scope, day, missing, forged, legacy root rejected')
