"""Check the producer, handoff, original Native receipt, and projected page independently."""
from pathlib import Path
import sys,json,hashlib,http.client,os,datetime
h=Path(os.environ['H']);s=Path(os.environ['L'])/'state';stage=sys.argv[1]
now=datetime.datetime.now().astimezone();day=now.date().isoformat();compact=day.replace('-','')
sha=lambda b:hashlib.sha256(b).hexdigest()
event=f'fixed:{stage[-4:]}:main_stage'
ledger=json.loads((h.parent/'logs/plan_ledger'/day/'plan.json').read_bytes())
e=ledger['events'][event]
print('at',now.isoformat(),'time',stage,'ledger',e['state'],e['history'][-1])
dispatch=s/'stage/receipts'/compact/stage/'receipt.json'
if dispatch.exists():
 b=dispatch.read_bytes();obj=json.loads(b);raw=obj['markets']['A_SHARE']
 assert obj['trade_date']==compact and obj['stage_id']==stage
 print('upstream',obj['dispatch_mode'],obj['recorded_at'],sha(b)[:16],raw['requested_rows'],raw['source_rows'],raw['selected_rows'],raw['selection_status'])
 print('deadline',obj['end_to_end_deadline']['budget_status'],obj['end_to_end_deadline']['natural_verified'],'research slots',sorted({x.get('latest_research_slot') or 'none' for x in raw['rows']}))
mail=h/'registered_stage_a'/day/(stage+'.json')
if mail.exists():
 pack=json.loads(mail.read_bytes())
 assert pack['owner_dispatch_sha256']==sha(b)
 print('registered',pack['provided_at'],len((pack.get('stage_roster') or {}).get('active',{})),pack.get('roster_gap'))
for path in sorted((h/'publications'/day/'stage'/stage).glob('*.json')):
 rec=json.loads(path.read_bytes())
 print('native',rec['execution_mode'],rec['observed_at'],rec['publication_id'][:16])
 branch=rec['payload']['markets'].get('A')
 if not branch:print('NO A in native publication');continue
 print('Native A',branch['source_rows'],len(branch['rows']),branch['data_completeness'],str(branch.get('gaps'))[:245])
 proof=rec['payload'].get('shared_a_source') or {}
 print('clock',{k:proof.get(k) for k in ('delivered_at','decision_available_at','late_research_only','on_time_verified')})
 assert proof['dispatch_sha256']==sha(b) and proof['stage_candidate_sha256']==obj['candidate_current_sha256']
 if proof.get('late_research_only'):
  assert proof['on_time_verified'] is False and branch['data_completeness']=='PARTIAL'
  assert proof['delivered_at']<=proof['decision_available_at']<=rec['observed_at']
  assert all(x['recommendation_status']=='WATCH_ONLY' for x in branch['rows'])
 tag=branch.get('late_research')
 if tag:
  assert tag['selection_eligible'] is tag['score_updated'] is False
  print('research gaps',tag['rejected_slots'])
  for x in tag['sources']:
   assert x['available_at']<=tag['cutoff_at']
   print('research',x['slot'],x['publication_id'][:12],x['matched_candidates'],x['matched_articles'],len(x['selected_evidence']))
 else:print('NO LATE RESEARCH EVIDENCE')
c=http.client.HTTPConnection('127.0.0.1',18874,timeout=10)
c.request('GET',f'/api/v4/workbench/stage-batch?date={compact}&stages={stage}');resp=c.getresponse()
page=json.loads(resp.read(4*1024**2))
a=page['stages'][stage]
print('page',resp.status,page['trade_date'],a['status'],a['selected_a_rows'],a['selected_hk_rows'],page['publication_id'][:12])
c.close()
