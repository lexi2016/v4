"""Offline validator checks. No producer, market query, clock mutation or publication."""
from pathlib import Path
import json, os, sys, runpy, hashlib, datetime, copy, importlib.util
d=Path(__file__).resolve().parents[1]
p=Path(os.environ['ST']);sys.path.insert(0,str(p))
from ops import r21_stage_a_delivery as m
from ops import stage_a_shared_handoff as original
c=json.loads((p/'stage_center_tick_config.json').read_bytes())
compact='20261215';day='2026-12-15'
h=lambda b:hashlib.sha256(b).hexdigest()
r=Path(c['raw_root'])
s=runpy.run_path(str(d/'src/sender.py'))
receiver=runpy.run_path(str(d/'src/receiver.py'))
pin=h((p.parent/'startup-manifest.json').read_bytes())
sys.path.insert(0,str(Path(os.environ['N'])/'runtime_source'))
import v4_core.runner.workflow_owner as owner
import v4_core.runner.native_capture
def module(name,path):
 spec=importlib.util.spec_from_file_location(name,path)
 mod=importlib.util.module_from_spec(spec)
 sys.modules[name]=mod
 exec(compile(path.read_bytes(),str(path),'exec'),mod.__dict__)
 return mod
root=Path(os.environ['F'])/'v4_core/runner'
capture=module('v4_core.runner.native_capture',root/'native_capture.py')
import v4_core.runner
v4_core.runner.native_capture=capture
owner=module('v4_core.runner.workflow_owner',root/'workflow_owner.py')
def seal(packet):
 packet.pop('handoff_payload_sha256',None)
 packet['handoff_payload_sha256']=h((json.dumps(packet,ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n').encode())
def verify(stage, direct=False):
 b=(Path(c['receipt_root'])/compact/stage/'receipt.json').read_bytes();a=json.loads(b)
 bundle_file=r/'bundle_runs'/compact/stage/a['bundle_id']/'receipt.json'
 bundle=json.loads(bundle_file.read_bytes())
 lane=bundle['markets']['A_SHARE']
 rawpath=r/'runs'/compact/stage.replace('STAGE_','A_SHARE_1MIN_STAGE_',1)/lane['run_id']
 rb=(rawpath/'receipt.json').read_bytes()
 assert h(rb)==lane['receipt_file_sha256']
 raw=json.loads(rb);artifact=(rawpath/'artifact.csv').read_bytes()
 assert h(artifact)==lane['artifact_sha256']==raw['artifact_sha256']
 stamp=datetime.datetime.fromisoformat(a['recorded_at']).astimezone(original.ZONE)+datetime.timedelta(seconds=1)
 def build(fn):
  return fn(a,raw,h(b),lane['receipt_sha256'],artifact,bundle,None if direct else h(bundle_file.read_bytes()),day=day,stage=stage,owner_manifest_sha=pin,now=stamp)
 if direct:
  a['bundle_id']=None;bundle=None
  b=json.dumps(a,sort_keys=True).encode()
 packet=build(s['build_stage_packet'])
 if direct:
  # Keep the verified real roster while testing the separate A-only identity path synthetically.
  packet['stage_roster']=dict(previous,dispatch_sha256=h(b),bundle_id=None)
 else:
  packet['stage_roster']=m._roster(c,packet,day,stage)
 seal(packet)
 os.environ['V4_R21_STAGE_A_SCOPE']=json.dumps(dict(stages=[stage],effective_at='2026-12-11T09:00:00+08:00',owner_manifest_sha256='a'*64,current_owner_effective_at='2026-12-12T09:00:00+08:00',current_owner_manifest_sha256=pin,historical_handoff_sha256={}))
 sent=stamp
 stamp+=datetime.timedelta(seconds=2)
 def receive(q,at=stamp):
  return receiver['stage_group_for_d1'](q,day=day,stage=stage,owner_manifest_sha=pin,now=at,d1={})
 group,proof=receive(packet)
 assert proof['delivered_at']==sent.isoformat() and sent < stamp
 assert proof['late_research_only'] and not proof['on_time_verified'] and proof['decision_available_at']==stamp.isoformat()
 assert group['status']=='PARTIAL_WITH_ROWS' and len(group['candidate_rows'])==340
 assert all(v['formal_eligible'] is False and v['late_research_only'] and v['decision_available_at']==stamp.isoformat() for v in group['candidate_rows'])
 role='stage/'+stage
 member=dict(role=role,trade_date=day,capture_mode=capture.REAL_CAPTURE,markets={'A':group},observed_at=stamp.isoformat(),source_timestamp=group['cutoff_at'],**s['SAFE'])
 capture.validate_capture_member(member,day,role,stamp)
 result=owner._stage(day,stage,member,stamp)['markets']['A']
 assert result['data_completeness']=='PARTIAL' and result['source_rows']==340 and len(result['rows'])==10
 assert all(x['recommendation_status']=='WATCH_ONLY' for x in result['rows'])
 for case in ('sha','wrong_day','missing_roster','manual','bad_artifact','synthetic','wrong_budget','missing_true_time','late','before','bad_scope','future_final','bad_safety','bad_count'):
  q=copy.deepcopy(packet);t=q['owner_dispatch']['end_to_end_deadline'];at=stamp
  if case=='sha':q['provided_at']=stamp.isoformat(timespec='seconds')
  if case=='wrong_day':q['trade_date']='2026-12-14'
  if case=='missing_roster':q.pop('stage_roster')
  if case=='manual':q['owner_dispatch']['dispatch_mode']='RECOVERY'
  if case=='bad_artifact':q['artifact_raw']+='x'
  if case=='synthetic':t['original_wake']['evaluated_at_is_synthetic']=True
  if case=='wrong_budget':t['budget_ns']=1
  if case=='missing_true_time':t['natural_verified']=True
  if case=='late':at+=datetime.timedelta(seconds=119)
  if case=='before':at=sent-datetime.timedelta(microseconds=1)
  if case=='bad_scope':q['stage_roster']['active'].popitem()
  if case=='future_final':t['final_receipt']['wall_time_utc']=stamp.isoformat()
  if case=='bad_safety':q['orders_sent']=True
  if case=='bad_count':q['raw_receipt']['requested_rows']+=1
  if case!='sha':seal(q)
  try:receive(q,at)
  except ValueError:continue
  raise AssertionError(case)
 print('OFFLINE',stage,h(b)[:16], 'simulated A-only' if direct else 'original A lane','340 scored, 10 WATCH_ONLY PARTIAL; rejected 14; no publication')
 return packet['stage_roster']
for key in ['STAGE_0930_0935','STAGE_0935_0940','STAGE_0940_0945']:
 previous=verify(key)
 verify(key,True)
