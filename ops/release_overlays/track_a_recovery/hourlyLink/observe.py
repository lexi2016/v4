from pathlib import Path
from datetime import datetime
import os,sys,json,hashlib
l=Path(os.environ['L'])/'state'
n=Path(os.environ['N'])/'home'
now=datetime.now().astimezone()
day=now.date().isoformat()
compact=day.replace('-','')
stage=sys.argv[1]
event=sys.argv[2]
def read(p):return json.loads(p.read_bytes())
d=read(n/'logs/plan_ledger'/day/'plan.json')['events'][event]
print(now.isoformat(),event,d['state'],d['history'][-1],len(d['attempts']))
for a in d['attempts'][-1:]:
 print(a['execution_mode'],a.get('business_outcome'),str(a.get('reason'))[:150])
p=l/'stage/receipts'/compact/stage/'receipt.json'
if p.exists():
 b=p.read_bytes();a=json.loads(b);print('dispatch',hashlib.sha256(b).hexdigest()[:16],a['trade_date'],a['dispatch_mode'],a.get('status'),a.get('recorded_at'),str(a.get('candidate_current_sha256'))[:12])
 for k,t in a['markets'].items():
  print(k,{x:t.get(x) for x in ('status','requested_rows','source_rows','selected_rows','selection_status','source_status')},str(t.get('cannot_confirm'))[:180])
else:print('no dispatch yet')
p=n/'data/registered_stage_a'/day/(stage+'.json')
if p.exists():
 a=read(p);print('mailbox',a['provided_at'],a['raw_receipt']['row_count'],len(a.get('stage_roster',{}).get('active',{})),a.get('roster_gap'))
for path in (n/'data/publications'/day/'stage'/stage).glob('*.json'):
 a=read(path);print('native',path.stem[:12],a['execution_mode'],[(k,t.get('source_rows'),len(t.get('rows',[]))) for k,t in a['payload']['markets'].items()])
