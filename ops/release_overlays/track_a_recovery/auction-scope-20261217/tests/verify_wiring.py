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
from infrastructure import a_auction_final as m
from stage_center.acquisition import StageUniverseBinding,build_plan
from dataclasses import replace
spec=importlib.util.spec_from_file_location('stage_center.a_share_membership',p/'src/member.py')
mem=importlib.util.module_from_spec(spec);sys.modules[spec.name]=mem;spec.loader.exec_module(mem)
root=Path(os.environ['L'])/'state/data'
real=read_candidate_input(root,'20261217'); assert real.current_sha256=='92033e8ffeaaab0faab005f8935b342148484f091a6d2c9488e41dee569590f1'
day='20261216';edge,deadline,_=m.auction_clocks(day)
c=SimpleNamespace(codes=tuple(real.codes),current_sha256='7'*64,run_id='TEST-FIXTURE',trade_date=day)
scope=m._scope(c,day);parts=m._partition(scope)
assert len(parts['quarantined'])==4 and len(parts['effective_codes'])==277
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
 membership=mem.resolve_membership(c,day,environ={})
 assert len(membership.codes)==278 and len(c.codes)==281
 b=StageUniverseBinding.ready(market="A_SHARE",trade_date=day,role=candidate_input.ROLE,codes=membership.codes,source_run_id=c.run_id,sha256=c.current_sha256,evidence=membership.evidence)
 plan=build_plan(td,day,'STAGE_0925',candidate=c,universe_bindings={'A_SHARE':b})
 assert 'AUCTION_STAGE_ROOT_OR_SCOPE_UNBOUND' in m.collect_stage_final(td,plan,now=tick).cannot_confirm
 for bad in [replace(b,codes=b.codes[:-1]),replace(b,codes=b.codes[::-1]),replace(b,codes=c.codes),replace(b,sha256='0'*64),replace(b,trade_date='20261215'),replace(b,source_run_id='other')]:
  try:mem.opening_owner_plan(replace(plan,universe_bindings={'A_SHARE':bad}))
  except ValueError:pass
  else:raise AssertionError('scope drift')
 req=mem.opening_owner_plan(plan)
 assert len(req.codes_for('A_SHARE'))==281 and plan.codes_for('A_SHARE')==b.codes
 original=m.collect_stage_final(td,req,now=tick)
 src=membership.source(original)
 assert len(src.rows)==274 and len(src.missing_symbols)==4 and src.requested_rows==278
 from stage_center.raw_store import RAW_FIELDS
 projected=tuple({k:row[k] for k in RAW_FIELDS} for row in src.rows)
 assert mem.opening_raw_matches(td,c,src.source_evidence,projected)
 for changed in [projected[:-1],projected[::-1],(dict(projected[0],last_price=99),*projected[1:])]:
  assert not mem.opening_raw_matches(td,c,src.source_evidence,changed)
 print('SIMULATION full signature 281 / equity 278 / supported 274 / excluded 4 BJ and 3 funds, six scope and three raw mutations rejected')
 assert m.evidence_matches_admission(td,c,src.source_evidence)
 # Only the isolated A collector. Stop at the existing temporal check before any stage publication.
 import stage_center.runner as facade
 from stage_center import live_collectors
 assert set(c.codes)-set(membership.codes)=={'A.159922','A.560010','A.588080'}
 c.source_evidence=('fixture only',)
 spec2=importlib.util.spec_from_file_location('stage_center._runner_parts.slot_fixture',p/'src/runner.py')
 runner=importlib.util.module_from_spec(spec2);spec2.loader.exec_module(runner)
 config=SimpleNamespace(injected_test_mode=False,candidate_acquisition_root=Path(td),raw_root=Path(td)/'capture',a_auction_root=Path(td),shared_data_root=Path(td),python_path=sys.executable,hk_auction_root=None,hk_stage_replay_root=None,selection_builders={'A_SHARE':None})
 config.raw_root.mkdir()
 actor=SimpleNamespace(config=config,collectors={},_existing_slot=lambda *a:('ABSENT',{}))
 class Observed(BaseException):pass
 found=[]
 def stop_after_filter(scope,value,pl,**kwargs):
  found.append(value)
  assert pl.codes_for('A_SHARE')==membership.codes
  raise Observed
 runner._optional_temporal_observation_authorization=stop_after_filter
 local=vars(facade).copy()
 local.update(_resolve_stage_market_scope=lambda *a,**k:('A_SHARE',),read_candidate_input=lambda *a:c,_validate_exact_selection_inputs=lambda *a,**k:())
 with patch.object(m,'_wall_now',side_effect=tick),patch.object(mem,'resolve_membership',return_value=membership):
  try:runner._StageCenterRunner__run_one_body(local,actor,SimpleNamespace(trade_date=day,stage_id='STAGE_0925',status='DUE'),historical_backfill=False,backfill_run_id=None,historical_markets=None)
  except Observed:pass
 assert len(found)==1 and found[0].rows==src.rows and found[0].requested_rows==278, str(found[0].cannot_confirm)[:160]
 files=list(config.raw_root.rglob('*.json'))
 assert len(files)==1
 capture_doc=json.loads(files[0].read_bytes())
 assert tuple(capture_doc['requested_codes'])==c.codes and capture_doc['authorizes_selection'] is False
 print('SIMULATION StageRunner actual A production collector → signed 281 scope → immutable request capture → membership 278, exact three ETFs excluded before scoring')
 sel=select_a_0925_auction(src.rows,day,'2'*64,source_status=src.status,requested_rows=278,missing_symbols=src.missing_symbols,cannot_confirm=src.cannot_confirm,source_evidence=src.source_evidence)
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
 raw=dict(owner='stage_center',trade_date=day,stage_id=t,market='A_SHARE',source_id='a_share_final_auction',source_evidence=src.source_evidence,requested_rows=278,row_count=274,artifact_sha256=sha(artifact),missing_symbols=list(src.missing_symbols),**m.FLAGS)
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
