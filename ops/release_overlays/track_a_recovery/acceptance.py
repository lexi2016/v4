"""Observe V4 owner publications without invoking the scheduler, intake or legacy sources."""
from pathlib import Path
import json,hashlib,os,sys,re
from datetime import datetime
root=Path(__file__).absolute().parent
import ctypes
assert __debug__ and sys.flags.isolated and sys.dont_write_bytecode and Path.cwd()==root
check=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
base=Path.home()/'Library/Application Support/com.lexi.v4.local'
for denied in (base.parent/'com.lexi.v35.local',Path.home()/'Desktop/学习/v4_app',base/'state/research_panel_daily/a_history_authority'):
 for op in ('file-read-data','file-read-metadata','file-write-data'):
  assert check(os.getpid(),op.encode(),1,ctypes.c_char_p(os.fsencode(denied)))==1
os.environ['B']=str(base/'candidates/v4-core-act032p-09cf224049bf-live-20261203')
os.environ['Z']=str(base/'candidates/v4-056-native-hk-stage-paired-20261210-r3/native-addon/v4_core/runner')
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
from v4_core.runner.schedule import MAIN_STAGES
def stage_evidence(day, pin):
 out={}
 for (hour,minute),s in MAIN_STAGES.items():
  name=s.stage_id
  time=f'{hour:02}{minute:02}'
  keys=[k for k in plan['events'] if k.startswith('fixed:'+time+':main_')]
  assert len(keys)==1
  event=plan['events'][keys[0]]
  e=out[name]=dict(state=event['state'],scheduled=event['spec']['scheduled_for'],expires=event['spec']['claim_before'],
    attempts=len(event['attempts']),reason=str(event['history'][-1].get('reason',''))[:220],delivered=False)
  record=owner.publications.read_pinned(pin,day,'stage',name)
  if not record:continue
  body=record['payload']
  assert record['trade_date']==day and record['slot']==body['stage']==name
  assert all(record[k] is False for k in ('buy_gate_updated','orders_sent','production_allowed'))
  assert re.fullmatch('[0-9a-f]{64}',record['input_sha256'])
  e.update(publication=record['publication_id'],input_sha=record['input_sha256'],observed_at=record['observed_at'],
           mode=record['execution_mode'],markets={},delivered=True)
  for m,v in body['markets'].items():
   assert m in ('A','HK')
   items=v['rows']
   assert all(i['market']==m and re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)' if m=='A' else r'[0-9]{5}\.HK',i['symbol'])
             and all(i[k] is False for k in ('buy_gate_updated','orders_sent','production_allowed')) for i in items)
   assert len(items)==len({i['symbol'] for i in items})
   e['markets'][m]=dict(source_rows=v['source_rows'],shown=len(items),origin=v['data_origin'],cutoff=v['cutoff_at'],
            shown_bj=sum(i['symbol'].endswith('.BJ')for i in items),status=v['data_completeness'],gaps=v['gaps'][:6])
  if audit:=body.get('shared_a_source'):
   e['a_receipt']={k:audit.get(k) for k in ('status','shared_requested_rows','shared_raw_rows','rejected_rows','delivered_at',
             'source_declared_cutoff','raw_available_at','manifest_sha256','raw_artifact_sha256','bundle_receipt_sha256','dispatch_sha256')}
 return out
stages=stage_evidence(day,head)
for slot,item in forensic.items():
 if not item.get('publication'): continue
 pub=product('preopen',slot)
 a=pub['payload']
 assert a['checkpoint']==slot and a['refs'].get('d1') in chain
 assert all(a[k] is False for k in ('production_allowed','orders_sent','buy_gate_updated'))
 from collections import Counter
 item['gap_types']=Counter(v.split(':')[0] for v in a['cannot_confirm'])
 prior={'0100':{},'0200':{'0100':'0100'},'0630':{'0100':'0100','0200':'0200'},
        '0810':{'overnight_0630':'0630'},'0850':{'formal_delivery':'0810','overnight_0630':'0630'}}[slot]
 item['references_verified']={key:bool(forensic[when].get('publication') and a['refs'].get(key)==forensic[when]['publication']) for key,when in prior.items()}
 if slot in ('0810','0850'):
  original=chain[a['refs']['d1']]['payload']['pools']
  item['lane_counts']=a['lane_counts']
  item['primary_counts_verified']={k:bool(k in original and a['lane_counts'].get(k)==len(original[k]['rows'])) for k in ('a_share_main_pool','hk_connect_pool')}
 if slot=='0100':
  for v in a['materials']:
   assert datetime.fromisoformat(v['published_at'])<=datetime.fromisoformat(v['first_seen_at'])<=datetime.fromisoformat(a['cutoff_at'])
   assert re.fullmatch('[0-9a-f]{64}',v['article_id']) and re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',v['symbol'])
   if 'handoff_sha256' in v:assert v['selection_eligible'] is False and v['handoff_sha256']==v['source_input_sha256']
  item['distinct_source_paths']=len({v['source_path_sha256'] for v in a['materials'] if v.get('source_path_sha256')})
  item['stock_count']=len({v['symbol'] for v in a['materials']})
  item['article_stock_pairs']=len({(v['symbol'],v['article_id']) for v in a['materials']})

assert read(folder/'manifest.json')==before and read(plan_path)==plan_raw and owner.publications.manifests.active().publication_id==head.publication_id
print(json.dumps(dict(verification_time=now.isoformat(),date=day,plan_sha=sha(plan_raw),manifest_sha=sha(before),composite=head.publication_id,
  changes=rows,checkpoints=forensic,stages=stages,status='PARTIAL',next_session_auto='NOT_PROVEN',production_allowed=False,orders_sent=False,buy_gate_updated=False),ensure_ascii=False,indent=2))
