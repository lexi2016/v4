"""Bounded evidence read. Never run a stage or substitute another date."""
from datetime import date,datetime
from pathlib import Path
from hashlib import sha256
import io,csv,os,sys,json
day=date.fromisoformat(sys.argv[1]).isoformat()
assert day in {'2026-12-15','2026-12-16'} and day<=date.today().isoformat()
compact=day.replace('-','')
h=Path(os.environ['H'])
d=Path(os.environ['L'])/'state/stage'
def data(p):
 assert p.resolve()==p and 0<p.stat().st_size<=4194304
 return p.read_bytes()
def sha(b):return sha256(b).hexdigest()
def verify(stage):
 s='STAGE_'+stage
 raw=data(d/'receipts'/compact/s/'receipt.json')
 r=json.loads(raw)
 a=r['markets']['A_SHARE']
 assert r['dispatch_mode']=='NATURAL' and r['trade_date']==compact and r['stage_id']==s
 if not a.get('source_rows'):
  print(s,'dispatch',sha(raw),a.get('selection_status'),a.get('cannot_confirm'))
  raise ValueError('NO_VERIFIED_SOURCE_ROWS')
 print(s,'dispatch',sha(raw),a['source_rows'],a['requested_rows'],a['selected_rows'],a['selection_status'])
 if stage!='0925':
  b=data(h/'registered_stage_a'/day/(s+'.json'))
  p=json.loads(b)
  assert p['owner_dispatch_sha256']==sha(raw)
  f=p['raw_receipt']
  blob=data(d/'raw/runs'/compact/f['role']/f['run_id']/'artifact.csv')
  assert sha(blob)==sha(p['artifact_raw'].encode())==a['raw_artifact_sha256']==f['artifact_sha256']
  rows=list(csv.DictReader(io.StringIO(blob.decode('utf-8-sig'))))
  lo,hi=(datetime.strptime(compact+n,'%Y%m%d%H%M')for n in stage.split('_'))
  assert len(rows)==len(set(x['code'] for x in rows))==f['row_count']==a['source_rows']
  assert all(x['window_end']==str(hi) and int(x['bar_count'])==(hi-lo).seconds//60 for x in rows)
  print('owner',sha(b),p['provided_at'],'end',hi,r['end_to_end_deadline']['budget_status'])
 items=list((h/'publications'/day/'stage'/s).glob('*.json'))
 assert len(items)==1,('publication count',len(items))
 raw=data(items[0]);n=json.loads(raw);assert n['trade_date']==day and n['execution_mode']=='NATURAL'
 group=n['payload']['markets']['A']
 selected=group['rows']
 assert selected
 if stage=='0925':
  assert group['data_origin']=='ATTESTED_PRESELECTED_INPUT'
  assert group['source_rows']==len(selected)==a['selected_rows']
  path=h/'native_inputs'/day/'staged'
  body=data(path/'a_opening/STAGE_0925.json')
  member=json.loads(body)
  prov=member['upstream_evidence']['auction_owner']
  assert prov['source_rows']==a['source_rows'] and prov['artifact_sha256']==a['raw_artifact_sha256']
  assert prov['dispatch_sha256']==sha(data(d/'receipts'/compact/s/'receipt.json'))
  assert [r['symbol'] for r in selected]==[r['symbol'] for r in member['markets']['A']['rows']]
  assert all(not r['formal_eligible'] and r['recommendation_status']=='WATCH_ONLY' for r in selected)
  print('A auction',sha(body),prov['source_rows'],'sources',len(prov['quarantined']),'excluded')
 else:
  assert group['source_rows']==a['source_rows']
 assert all(x['market']=='A' and x['trade_date']==day and x['stage_id']==s and not any(x[k]for k in ('production_allowed','buy_gate_updated','orders_sent')) for x in selected)
 if stage!='0925' and not r['end_to_end_deadline']['deadline_met']:
  assert all(x['formal_eligible'] is False and x['late_research_only'] is True for x in selected)
 print('Native',sha(raw),n['observed_at'],group['data_origin'],len(selected),group['data_completeness'],sum(bool(x.get('formal_eligible')) for x in selected),'eligible')
 print('research',[(x['slot'],x['matched_candidates'],x['matched_articles'])for x in group.get('late_research',{}).get('sources',[])])
stages='0925 0930_0935 0935_0940 0940_0945 0945_1030 1300_1315 1445_1500'.split()
failed=False
for stage in sys.argv[2:] or stages:
 assert stage in stages
 try:verify(stage)
 except (AssertionError,KeyError,ValueError,OSError,TypeError)as err:
  print(stage,'CANNOT_CONFIRM',type(err).__name__,str(err)[:165]);failed=True
if failed:sys.exit(1)
