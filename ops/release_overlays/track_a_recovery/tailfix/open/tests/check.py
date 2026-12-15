"""Offline fixtures only, no original slot re-execution and no network."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys,os,importlib.util,datetime,json,hashlib,tempfile,copy
p=Path(__file__).resolve().parents[1]
sys.path.insert(0,os.environ['ST'])
from stage_center.candidate_input import read_candidate_input
from stage_center.selection import select_a_0925_auction
from stage_center import candidate_input
from infrastructure.owned_io import SafeRoot
spec=importlib.util.spec_from_file_location('auction',p/'src/auction.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
root=Path(os.environ['L'])/'state/data'
real=read_candidate_input(root,'20261215'); assert real.current_sha256.startswith('d788713d4877')
day='20261216';edge,deadline,_=m.auction_clocks(day)
c=SimpleNamespace(codes=tuple(real.codes),current_sha256='7'*64,run_id='TEST-FIXTURE',trade_date=day)
scope=m._scope(c,day);parts=m._partition(scope)
assert len(parts['quarantined'])==5 and len(parts['effective_codes'])==335
seen=[]
class Adapter:
 def final_auction_batch(self,codes,**kwargs):
  seen.extend(codes)
  assert all(m._A_EXCHANGE[k[2:4]]in ('SH','SZ')for k in codes)
  rows=[dict(code=k,ts_code=k[2:]+'.'+m._A_EXCHANGE[k[2:4]],trade_date=day,is_final_auction_match=True,market_event_time=edge.isoformat(),data_available_at=edge.isoformat(),snapshot_ts_bjt=edge.isoformat(),auction_price_0925=10,preclose=10,auction_volume_shares=500,auction_amount_rmb=5000,auction_open_gap_pct=0)for k in codes]
  return dict(provider='TDX',source_authority='TEST_FIXTURE',provider_batch_id='TEST',trade_date=day,market='A_SHARE',rows=rows)
def tick():return edge+datetime.timedelta(seconds=1)
def ack(store,relative):
 return store.read_bytes(relative),m._epoch_ns(tick())
with tempfile.TemporaryDirectory(dir=p/'tests') as td,patch.object(candidate_input,'read_candidate_input',return_value=c),patch.object(m,'_read_stamped_ack',side_effect=ack):
 cfg=dict(a_auction_root=td,candidate_acquisition_root=td,safety=m.FLAGS)
 o=m.precapture_final_a_opening(cfg,day,sleep=lambda delay:None,now=tick,providers=[('TDX',Adapter())])
 assert o['status']==m.READY and seen==parts['effective_codes']
 plan=SimpleNamespace(candidate_input=c,codes_for=lambda market:c.codes,trade_date=day)
 src=m.collect_stage_final(td,plan,now=tick)
 assert len(src.rows)==335 and src.status=='PARTIAL_WITH_ROWS' and len(src.missing_symbols)==5,src.cannot_confirm
 assert m.evidence_matches_admission(td,c,src.source_evidence)
 sel=select_a_0925_auction(src.rows,day,'2'*64,source_status=src.status,requested_rows=340,missing_symbols=src.missing_symbols,cannot_confirm=src.cannot_confirm,source_evidence=src.source_evidence)
 print('SIMULATION',len(c.codes),'supported',len(seen),'BJ isolated',len(src.missing_symbols),'selected',len(sel['rows']),sel['selection_status'])
 assert len(sel['rows'])>0
 from stage_center.raw_store import RAW_FIELDS
 import csv,io
 from datetime import datetime as dt
 s=io.StringIO()
 w=csv.DictWriter(s,fieldnames=RAW_FIELDS,extrasaction='ignore');w.writeheader();w.writerows(src.rows)
 artifact=s.getvalue().encode()
 sha=lambda b:hashlib.sha256(b).hexdigest()
 sel['raw_artifact_sha256']=sha(artifact)
 sel['source_evidence']=list(sel['source_evidence'])+['candidate_current_sha256='+c.current_sha256,'candidate_run_id='+c.run_id]
 t="STAGE_0925"
 raw=dict(owner='stage_center',trade_date=day,stage_id=t,market='A_SHARE',source_id='a_share_final_auction',source_evidence=src.source_evidence,requested_rows=340,row_count=335,artifact_sha256=sha(artifact),missing_symbols=list(src.missing_symbols),**m.FLAGS)
 event=dict(schema_version='stage_center.runner.receipt.v1',runner='stage_center',dispatch_mode='NATURAL',write_performed=True,recorded_at=tick().isoformat(),trade_date=day,stage_id=t,markets={'A_SHARE':sel},end_to_end_deadline={'original_wake':dict(evaluated_at_is_synthetic=False,trade_date=day),'final_receipt':{'receipt_durable':True},'deadline_met':False,'natural_verified':False},**m.FLAGS)
 def mod(n,p):
  spec=importlib.util.spec_from_file_location(n,p)
  z=importlib.util.module_from_spec(spec)
  sys.modules[n]=z;spec.loader.exec_module(z);return z
 sys.modules['infrastructure.a_auction_final']=m
 import ops.stage_a_shared_handoff
 bridge=mod('ops.delivery_p0',p/'src/delivery.py')
 home=Path(td)/'isolated'
 (home/'data').mkdir(parents=True)
 class Clock(dt):
  @classmethod
  def now(cls,tz=None):return tick()
 bridge.datetime=Clock
 def submit(e=event):
  return bridge._opening_drop(cfg,home,json.dumps(e).encode(),json.dumps(raw).encode(),artifact,'1'*64)
 for label,val in [('dispatch_mode','REPLAY'),('recorded_at',deadline.isoformat()),('trade_date','20261215'),('orders_sent',True)]:
  try:submit(dict(event,**{label:val}))
  except (ValueError,KeyError,FileNotFoundError):pass
  else:raise AssertionError(label)
 result=submit()
 try:submit()
 except FileExistsError:pass
 else:raise AssertionError('duplicate')
 sys.path.insert(0,str(Path(os.environ['N'])/'runtime_source'))
 import v4_core.runner.workflow_owner
 import v4_core.runner.native_capture
 r=Path(os.environ['F'])/'v4_core/runner'
 capture=mod('v4_core.runner.native_capture',r/'native_capture.py')
 import v4_core.runner
 v4_core.runner.native_capture=capture
 workflow=mod('v4_core.runner.workflow_owner',r/'workflow_owner.py')
 native=SimpleNamespace(data_dir=home/'data')
 roles=frozenset({'stage/'+t})
 assert roles <= capture._native_window_roles(edge)
 pin=result['capsule_sha256']
 members,ev=capture._staged(home/'data/native_inputs/2026-12-16/staged',pin,'2026-12-16',tick(),roles)
 member=json.loads(members['stage/'+t])
 out=workflow._stage('2026-12-16',t,member,tick())
 assert set(out['markets'])=={'A'} and len(out['markets']['A']['rows'])==10 and out['markets']['A']['data_completeness']=='PARTIAL'
 assert all(not r['formal_eligible'] and r['recommendation_status']=='WATCH_ONLY'for r in out['markets']['A']['rows'])
 print('SIMULATION Native staged index SHA, temporal validation and 10 attested observations, duplicate, replay, future, wrong day and unsafe dispatch rejected')
 for field,value in [('is_final_auction_match',False),('trade_date','20261215'),('data_available_at',(deadline+datetime.timedelta(seconds=1)).isoformat()),('auction_price_0925',0),('ts_code','920001.BJ')]:
  changed=copy.deepcopy(o['batch']);changed['rows'][0][field]=value
  try:m._validate_batch(changed,dict(scope,requested_codes=seen),edge,tick())
  except ValueError:pass
  else:raise AssertionError(field)
 q=Path(td)/m._receipt_relative(day)
 doc=json.loads(q.read_bytes());doc['exchange_partition']['quarantined'].pop();q.write_bytes(m._canonical(doc))
 try:m.read_final_auction(td,c)
 except ValueError as exc:assert 'PARTITION' in str(exc)
 else:raise AssertionError('unbound partition')
 print('SIMULATION rejected tamper, non-final, bad date/time/value/exchange; no history or natural claims')
# Recorded early snapshots are single reads. Never count them as paired proof.
for old in ('20261201','20261203','20261204','20261210'):
 f=root/'stage_inputs/native_opening'/old/'STAGE_0925/snapshot.json'
 cap=json.loads(f.read_bytes())
 ok=total=0
 for b in cap['raw_batches']:
  if b['source']!='FUTU_OPEND_READ_ONLY_SNAPSHOT':continue
  for q in b['raw_rows']:
   total+=1
   packet=dict(quote=q,phase=None,phase_at=b['capture_started_at'],start=b['capture_started_at'],end=b['captured_at'])
   try:m._print(packet,m.auction_clocks(old)[0],q['code'],m._clock(b['captured_at']))
   except ValueError:pass
   else:raise AssertionError('unverified phase accepted')
   try:m._print(dict(packet,phase='WAITING_OPEN'),m.auction_clocks(old)[0],q['code'],m._clock(b['captured_at']))
   except (ValueError,KeyError,TypeError):pass
   else:ok+=1
 print('ACTUAL_SINGLE',old,total,'price-only DIAGNOSTIC simulated phase',ok,'proved',0)
class Frame(list):
 def to_dict(self,mode):return self
class Context:
 def get_market_state(self,chunk):
  return 0,Frame(dict(code=k,market_state='WAITING_OPEN') for k in chunk)
 def get_market_snapshot(self,chunk):
  return 0,Frame(dict(code=k,update_time='2026-12-16 09:30:00',name='样本',volume=0 if k.endswith(seen[0][2:]) else 200,open_price=10,high_price=10,low_price=10,last_price=10,prev_close_price=9.95,suspension=False,sec_status='NORMAL',bid_price=9.99,ask_price=10,turnover=2000) for k in chunk)
def clock():
 clock.i+=1
 return edge+datetime.timedelta(milliseconds=clock.i*100+2000)
clock.i=0
with patch('time.sleep'):
 batch=m._opening_prints(SimpleNamespace(_prepared_context=Context()),clock,seen,edge,deadline)
assert len(batch['rows'])==334 and len(batch['quarantined'])==1
m._validate_batch(batch,dict(scope,requested_codes=seen),edge,clock())
assert len(m._canonical(batch))<2*1024*1024
for key,val in [('open_price',0),('high_price',11),('volume',.5),('bid_price',10),('turnover',1990),('update_time','2026-12-15 09:30:00'),('update_time','2026-12-16 09:25:17'),('is_virtual',True),('is_final_auction_match',False),('suspension',True),('sec_status','SUSPENDED')]:
 bad=copy.deepcopy(batch)
 packet=list(bad['print_proof'].values())[1][1]
 packet['quote'][key]=val
 try:m._print(packet,edge,packet['quote']['code'],edge+datetime.timedelta(seconds=10))
 except ValueError:pass
 else:raise AssertionError(key)
 try:m._validate_batch(bad,dict(scope,requested_codes=seen),edge,deadline)
 except ValueError:pass
 else:raise AssertionError('tamper')
print('SIMULATION Futu derived confirmation, 334 stable, 1 no volume, 5 BJ isolated, contradictory evidence rejected')
assert all('is_final_auction_match' not in r and r['match_basis']==m._COMBO for r in batch['rows'])
class Combined:
 def final_auction_batch(self,codes,**kwargs):return batch
def ready():return edge+datetime.timedelta(seconds=12)
def sealed(store,relative):return store.read_bytes(relative),m._epoch_ns(ready())
with tempfile.TemporaryDirectory(dir=p/'tests') as td,patch.object(candidate_input,'read_candidate_input',return_value=c),patch.object(m,'_read_stamped_ack',side_effect=sealed):
 cfg=dict(a_auction_root=td,candidate_acquisition_root=td,safety=m.FLAGS)
 o=m.precapture_final_a_opening(cfg,day,sleep=lambda delay:None,now=ready,providers=[('FUTU',Combined())])
 assert o['status']==m.READY, o.get('provider_errors')
 src=m.collect_stage_final(td,plan,now=ready)
 assert len(src.rows)==334 and len(src.missing_symbols)==6,src.cannot_confirm
 sel=select_a_0925_auction(src.rows,day,'2'*64,source_status=src.status,requested_rows=340,missing_symbols=src.missing_symbols,cannot_confirm=src.cannot_confirm,source_evidence=src.source_evidence)
 assert len(sel['rows'])==10
 try:m.read_hub_auction_admission(td,c,ready)
 except ValueError:pass
 else:raise AssertionError('partial hub')
 s=io.StringIO()
 w=csv.DictWriter(s,fieldnames=RAW_FIELDS,extrasaction='ignore');w.writeheader();w.writerows(src.rows)
 artifact=s.getvalue().encode()
 sel['raw_artifact_sha256']=sha(artifact)
 sel['source_evidence']=list(sel['source_evidence'])+['candidate_current_sha256='+c.current_sha256,'candidate_run_id='+c.run_id]
 raw.update(source_evidence=src.source_evidence,row_count=334,artifact_sha256=sha(artifact),missing_symbols=list(src.missing_symbols))
 event.update(recorded_at=ready().isoformat(),markets={'A_SHARE':sel})
 home=Path(td)/'isolated';(home/'data').mkdir(parents=True)
 Clock.now=classmethod(lambda cls,tz=None:ready())
 result=submit(event)
 assert result['quarantined']==6
 print('SIMULATION derived proof through seal, Stage and staging, full Hub denied, no provider flag generated')
