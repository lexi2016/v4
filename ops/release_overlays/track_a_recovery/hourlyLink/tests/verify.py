import sys,os,runpy,json,hashlib,copy
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
sys.path.insert(0,str(Path.cwd()))
from hourly_check import contract
installed=contract()
h=Path(os.environ['H'])
d=Path('hourlyLink')
day,slot='2026-12-15','0900'
cpath=h/installed['relative_path'](day,slot)
packet=json.loads(cpath.read_bytes())
moment=datetime.fromisoformat(packet['handoff_at'])
pin=installed['enabled_owner_pin'](day,slot)
try:installed['read_handoff'](h,day,slot,pin,moment)
except ValueError as exc:assert str(exc)=='FORMAL_HOURLY_V4_ORIGINALS_NOT_BOUND'
else:raise AssertionError('missing baseline failure')
print('LIVE gap reproduced V4_ORIGINALS_NOT_BOUND, not published')
sys.path.insert(0,os.environ['M'])
send=runpy.run_path(str(d/'src/main.py'),run_name='ops.fixture')
mod=runpy.run_path(str(d/'src/hourly.py'))
scope=installed['_registration']()
profile=scope['current_owner_contract']
profile['delivery_manifest_sha256']=packet['owner_manifest_sha256']
source=send['SafeRoot'](Path(profile['data_root']))
proof=packet['shared_publication']
e=send['_witness_files'](Path(profile['ledger_root']),source,proof,'20261215',slot)
incoming=source.read_bytes('research/incoming/20261215/0900.json',max_bytes=16*1024*1024)
assert hashlib.sha256(incoming).hexdigest()==proof['source_input_sha256']
e['source_manifest']=json.loads(incoming)['source_manifest']
packet['owner_evidence']=e
def check(q):
 q=copy.deepcopy(q)
 q.pop('handoff_payload_sha256',None)
 q['handoff_payload_sha256']=hashlib.sha256((json.dumps(q,ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n').encode()).hexdigest()
 return mod['_validate_capsule'](q,day,slot,pin,moment)
with patch.dict(os.environ,V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE=json.dumps(scope)):
 result=check(packet)
 assert len(result['articles'])==447 and len(result['stock_pool'])==268
 print('isolated actual 0900 originals validated at original handoff clock',len(result['articles']),len(result['stock_pool']),result['status'])
 for key in e:
  fake=copy.deepcopy(packet)
  if key=='source_manifest':fake['owner_evidence'][key]['hourly_slot']='1100'
  else:fake['owner_evidence'][key]+=' '
  try:check(fake)
  except ValueError:continue
  raise AssertionError('mutated '+key)
 for bad in ({'archive_raw':packet['archive_raw']+' '},{'slot':'1000'},{'owner_manifest_sha256':'f'*64},{'native_stage_eligible':True}):
  try:check({**packet,**bad})
  except ValueError:continue
  raise AssertionError('invalid cap')
 print('8 negatives fail closed under recomputed packet check; no wall clock credit and no writes')
