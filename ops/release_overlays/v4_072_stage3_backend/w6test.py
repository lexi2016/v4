from pathlib import Path
import sys, os
sys.path.insert(0,os.environ["H"])
sys.path.insert(0,str(Path('backend/hub').resolve()))
import w6_control as control
import hub_e1_sources as candidate
from w6_contract import reconcile
assert all('/backend/hub' in item.__file__ for item in [control,candidate])
try:candidate.v4_reader()
except ValueError as e:
 assert 'source drift' in str(e)
 print("candidate reader correctly refuses uninstalled V4 bridge")
else:raise AssertionError("unexpected installed deployment")
# Run the new read-only inspector against the *currently installed* pinned V4 reader independently.
del sys.modules['hub_e1_sources']
sys.path.pop(0)
import hub_e1_sources as installed
assert Path(installed.__file__).parent==Path(os.environ['H'])
for day in ['2026-12-11','2026-12-14']:
 r=control.discover_v4(day)
 import json
 print(json.dumps(r))
 assert r['current']==(dict(count=317,sha256='3aead1e9c76ce3ca7653c1b33c12708fddcd28e8c80592514eb256f6328d3082') if day.endswith('11') else None)
 assert not r['registry'] and not r['dualcore']
try:control.discover_v4('../2026-12-11')
except ValueError:pass
else:raise AssertionError('invalid date')
codes=[f'{i}.SH' for i in range(600000,600514)]
assert reconcile(codes[:200],codes)['requested_n']==514
for lock,asked in [(codes,codes),(codes[:1],codes+[codes[0]]),(codes[:1],[])]:
 try:reconcile(lock,asked)
 except ValueError:pass
 else:raise AssertionError('count gate')
print("514 requested; frozen limits retained; duplicate, empty, cross-date, unpinned bridge rejected")
