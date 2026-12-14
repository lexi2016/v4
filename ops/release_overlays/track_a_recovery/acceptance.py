"""Observe V4 owner publications without invoking the scheduler, intake or legacy sources."""
from pathlib import Path
import json,hashlib,os,sys,re
from datetime import datetime
root=Path(__file__).absolute().parent
sys.path.insert(0,str(root))
from intake import runtime, read,sha
cal,cfg,owner=runtime()
from v4_core.contracts.workflows import ZONE
from v4_core.runner.state import json_bytes
now=datetime.now(ZONE)
day=sys.argv[1] if len(sys.argv)>1 else now.date().isoformat()
assert __debug__ and re.fullmatch(r'\d{4}-\d{2}-\d{2}',day) and day<=now.date().isoformat()
head=owner.publications.manifests.active()
def product(kind,slot):
 return owner.publications.read_pinned(head,day,kind,slot)
record=product('pool','d1')
if not record:raise SystemExit('MISSING_D1_NO_SUCCESS_RECEIPT')
folder=cfg.data_dir/'native_inputs'/day
before=read(folder/'manifest.json')
manifest=json.loads(before)
assert manifest['trade_date']==day
chain={}
p=record
while p:
 assert p['publication_id'] not in chain and len(chain)<32 and p['execution_mode']=='PREPARED_D1'
 body=p['payload']
 assert body['target_date']==day and body['calendar_sha256']==cal.sha256
 chain[p['publication_id']]=p
 prior=body.get('prior_d1_publication_id')
 if not prior:break
 p=owner.publications.read(day,'pool','d1',publication_id=prior)
 assert p and p['publication_id']==prior
rows=[]
previous={'A':set(),'HK':set()}
for pub,x in reversed(list(chain.items())):
 b=x['payload']
 ver,=[v for v in manifest['d1_source_versions'] if v['generation']==b['owner_source_generation']]
 h=ver['binding']['sha256']
 assert ver['drop_sha256']==b['owner_drop_sha256'] and h==b['owner_source_sha256'] and re.fullmatch('[0-9a-f]{64}',h)
 assert ver['binding']['path']=='inbox/payloads/'+h+'.json'
 source=json.loads(read(folder/ver['binding']['path'],h))
 assert source['trade_date']==day and source['observed_at']==b['owner_source_observed_at']
 assert ver['available_at']==b['owner_source_admitted_at']
 times=[datetime.fromisoformat(t) for t in (source['source_timestamp'],source['observed_at'],ver['available_at'],x['observed_at'])]
 assert times==sorted(times) and times[-1]<=now
 for market in ['A','HK']:
  groups={n:v for n,v in b['pools'].items() if v['market']==market}
  if not groups:continue
  symbols=set()
  for n,g in groups.items():
   for r in g['rows']:
    assert r['market']==market and r['target_date'] in (day,day.replace('-',''))
    assert re.fullmatch(r'\d{6}\.(SH|SZ|BJ)' if market=='A' else r'\d{5}\.HK',r['symbol'])
    if r.get('stage_selection_eligible') is not False and r.get('source_merge_role')!='SOURCE_ONLY':symbols.add(r['symbol'])
  added=len(symbols-previous[market])
  origin=b.get('retained_lane_publications',{})
  carried=[name for name in groups if name in origin]
  for n in carried:
   assert chain[origin[n]]['payload']['pools'][n]==groups[n]
  delivery=None if len(carried)==len(groups) else source['source_timestamp']
  pending=[s for s in b.get('cannot_confirm',[]) if s.partition(':')[0] not in groups and
      (s.startswith('a_') if market=='A' else s.startswith('hk_'))]
  rows.append(dict(market=market,trade_date=day,publication_id=pub,generation=ver['generation'],
    delivered_at=None if delivery is None else source['observed_at'],provider_time=delivery,accepted_at=None if delivery is None else ver['available_at'],
    published_at=x['observed_at'],count=len(symbols),added=added,removed=len(previous[market]-symbols),
    change='新增' if added else '零新增',retained=carried,missing=pending,
    rejected={k:v for k,v in b.get('rejected_pools',{}).items() if k.startswith('a_' if market=='A' else 'hk_')},
    sources={k:v['source_binding'] for k,v in groups.items()}))
  previous[market]=symbols
plan_path=Path(os.environ['B'])/'home/logs/plan_ledger'/day/'plan.json'
plan_raw=read(plan_path)
plan=json.loads(plan_raw);assert plan['execution_date']==day and plan['origin']=='NATURAL_ADMITTED_OWNER'
forensic={}
for slot in ('0100','0200','0630','0810','0850'):
 k,event=next((k,v) for k,v in plan['events'].items() if k.startswith('fixed:'+slot+':'))
 p=product('preopen',slot)
 item=forensic[slot]=dict(state=event['state'],attempts=len(event['attempts']),scheduled=event['spec']['scheduled_for'],reason=str(event['history'][-1].get('reason',''))[:200])
 if not p:continue
 a=p['payload'];assert a['trade_date']==day and p['execution_mode']=='NATURAL'
 assert a['calendar_sha256']==cal.sha256 and sha(json_bytes(a))==p['input_sha256']
 assert datetime.fromisoformat(event['spec']['scheduled_for'])<=datetime.fromisoformat(p['observed_at'])<datetime.fromisoformat(event['spec']['claim_before'])
 item.update(publication=p['publication_id'],observed_at=p['observed_at'],status=a['status'],gap_count=len(a.get('cannot_confirm',[])),references=a.get('refs',{}))
 if slot=='0100':
  items=a.get('materials',[])
  assert a['refs']['d1'] in chain
  item.update(material_rows=len(items),article_ids=len({v['article_id'] for v in items}),
              slots=sorted({v['handoff_slot'] for v in items if 'handoff_slot' in v}),
              excluded_from_selection=sum(v.get('selection_eligible') is False for v in items))
  if not items:item['result']='FAILED_EMPTY'
assert read(folder/'manifest.json')==before and read(plan_path)==plan_raw and owner.publications.manifests.active().publication_id==head.publication_id
print(json.dumps(dict(verification_time=now.isoformat(),date=day,plan_sha=sha(plan_raw),manifest_sha=sha(before),composite=head.publication_id,
  changes=rows,checkpoints=forensic,status='PARTIAL',next_session_auto='NOT_PROVEN',production_allowed=False,orders_sent=False,buy_gate_updated=False),ensure_ascii=False,indent=2))
