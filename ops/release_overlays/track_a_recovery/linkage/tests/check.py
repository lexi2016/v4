from pathlib import Path
import runpy,sys,os,json,ast,hashlib,datetime,threading,contextvars
from unittest.mock import patch
d=Path(__file__).absolute().parents[1]
src=d.parent/'stage/src'
shared=Path(json.loads((Path(os.environ['ST'])/'stage_center_tick_config.json').read_bytes())['shared_data_root'])
assert shared.is_relative_to(Path(os.environ['L'])) and shared.resolve()==shared
sys.path.insert(0,str(shared))
from scripts.live_acquisition import pytdx_hq as mod
assert Path(mod.__file__).is_relative_to(shared)
fn=ast.parse((src/'minute.py').read_text()).body[-1]
ns={};exec(compile(ast.Module([fn],type_ignores=[]),'minute.py','exec'),ns)
collect=ns['_bounded_a_minutes']
day='2026-12-15';compact='20261215';stage='STAGE_0930_0935'
ctx=contextvars.ContextVar('test')
ctx.set('receipt')
lock=threading.Lock()
batches=[]
def fake(py,date,s,b,**kw):
 assert ctx.get()=='receipt' and kw['market']=='A_SHARE' and kw['timeout_seconds']<=25
 assert 0<len(b)<=32 and (not any(i.startswith('BJ.') for i in b) or all(i.startswith('BJ.') for i in b))
 with lock:batches.append(tuple(b))
 return mod._failure('READ_OK',error='',cannot_confirm=[],rows=[dict(code=c) for c in b],requested=len(b),completed=len(b))
codes=['SH.'+str(600000+i) for i in range(2501)]+['BJ.920097','SZ.000001']
def no(*a,**kw):raise AssertionError('real provider forbidden')
with patch.object(mod,'collect_pytdx_hq_minute',fake):
 result=collect(mod,sys.executable,compact,stage,codes,no)
 assert [r['code'] for r in result.rows]==codes and len(set(sum(batches,())))==len(codes)==sum(map(len,batches))
 print('injected',len(result.rows),'batches',len(batches),'BJ separate',('BJ.920097',) in batches,'market',mod.MARKET_BJ)
 for bad in [codes+[codes[-1]],['HK.00700'],['SZ.x'],['SH.'+str(600000+i) for i in range(8193)]]:
  try:collect(mod,sys.executable,compact,stage,bad,no)
  except ValueError:continue
  raise AssertionError('bad scope')
 with patch('time.monotonic',side_effect=[0]+[100]*500):
  a=collect(mod,sys.executable,compact,stage,codes,no)
  assert a.status=='READ_FAILED' and set(a.no_data_codes)==set(codes)
 print('duplicate, wrong market, invalid, 8193 fail closed and budget expired all explicit')
s=runpy.run_path(str(src/'sender.py'));r=runpy.run_path(str(d/'src/receiver.py'))
safety=s['SAFE'];now=datetime.datetime.fromisoformat(day+'T09:35:10+08:00')
ts=now.isoformat()
art=('code,trade_date,temporal_cutoff_safe,window_start,window_end,update_time,bar_count,last_price,open_price,high_price,low_price,volume,turnover\n'+''.join(f'{code},{compact},True,{day}T09:31:00,{day}T09:35:00,{day}T09:35:00,5,12,11,13,10,100,1200\n' for code in codes)).encode()
h=hashlib.sha256(art).hexdigest()
timing=dict(deadline_met=True,natural_verified=True,final_receipt=dict(receipt_durable=True),events=[dict(phase='SCHEDULER_WAKE',trade_date=compact,evaluated_at_is_synthetic=False,wall_time_utc=ts),dict(phase='RAW_PUBLISH_COMPLETED',market='A_SHARE',wall_time_utc=ts)])
dispatch=dict(trade_date=compact,stage_id=stage,runner='stage_center',schema_version='stage_center.runner.receipt.v1',dispatch_mode='NATURAL',recorded_at=ts,RESEARCH_ONLY=True,write_performed=True,bundle_id='test',end_to_end_deadline=timing,**safety)
raw=dict(trade_date=compact,stage_id=stage,market='A_SHARE',run_id='test',role='A_SHARE_1MIN_STAGE_0930_0935',owner='stage_center',source_id='pytdx_hq',status='READY',row_count=len(codes),requested_rows=len(codes),cutoff_at='09:35:00',temporal_cutoff_safe=True,artifact_sha256=h,manifest_sha256=h,**safety)
bundle=dict(owner='stage_center',trade_date=compact,stage_id=stage,bundle_id='test',markets=dict(A_SHARE=dict(receipt_sha256=h,manifest_sha256=h,artifact_sha256=h,run_id='test')),**safety)
packet=s['build_stage_packet'](dispatch,raw,h,h,art,bundle,h,day=day,stage=stage,owner_manifest_sha=h,now=now)
d1={'.'.join(reversed(c.split('.'))):dict(name='fixture') for c in codes}
def receive(p,t=now):
 return r['stage_group_for_d1'](p,day=day,stage=stage,owner_manifest_sha=h,now=t,d1=d1)
rows,proof=receive(packet)
assert len(rows['candidate_rows'])==2503 and [v['symbol'] for v in rows['candidate_rows']]==list(d1)
for p,t in [({**packet,'artifact_raw':packet['artifact_raw']+'x'},now),(packet,now+datetime.timedelta(seconds=119)),({**packet,'trade_date':'2026-12-14'},now)]:
 try:receive(p,t)
 except ValueError:continue
 raise AssertionError('not rejected')
print('synthetic handoff 2503/2503 no truncation, BJ included. Altered, stale and late rejected. network 0')
import copy
sys.path.insert(0,os.environ['ST'])
import ops.stage_a_shared_handoff
sender=runpy.run_path(str(d/'src/delivery.py'),run_name='ops.fixture')
config=json.loads((Path(os.environ['ST'])/'stage_center_tick_config.json').read_bytes())

state=Path(os.environ["L"])/'state'
for slot in ('STAGE_0945_1030','STAGE_1300_1315','STAGE_1445_1500'):
 path=state/'stage/receipts/20261214'/slot/'receipt.json'
 orig=path.read_bytes(); obj=json.loads(orig)
 z=obj['end_to_end_deadline']; section=obj['markets']['A_SHARE']
 wake=next(v for v in z['events'] if v['phase']=='SCHEDULER_WAKE')
 raw_event=next(v for v in z['events'] if v['phase']=='RAW_PUBLISH_COMPLETED' and v.get('market')=='A_SHARE')
 trace=dict(original_wake={k:wake[k] for k in ('trade_date','evaluated_at_is_synthetic','wall_time_utc')},a_raw_available_at=raw_event['wall_time_utc'],deadline_met=z['deadline_met'],natural_verified=z['natural_verified'])
 claim={k:obj[k] for k in packet['owner_dispatch'] if k!='end_to_end_deadline'}
 historical={'owner_dispatch':{**claim,'end_to_end_deadline':trace}}
 hp=dict(dispatch_sha256=hashlib.sha256(orig).hexdigest(),bundle_id=obj['bundle_id'],raw_artifact_sha256=section['raw_artifact_sha256'],shared_requested_rows=section['requested_rows'])
 scope,details=sender['_stage_scope'](config,historical,'2026-12-14',slot,hp)
 assert len(scope)==546 and details['stage_candidate_rows']==548 and not {'A.159915','A.588080'} & scope.keys() and hp['shared_requested_rows']==546
 bound={**hp,**details,"active":scope,"trade_date":'2026-12-14',"stage_id":slot}
 assert r['_stage_scope']({"stage_roster":bound},'2026-12-14',slot,hp)==(scope,details)
 print('read-only historical scope proof',slot,len(scope),hp['shared_requested_rows'],'not replayed')
 for corrupt in ({**hp,'dispatch_sha256':'0'*64},{**hp,'shared_requested_rows':547},{**hp,'raw_artifact_sha256':'a'*64}):
  try:sender['_stage_scope'](config,historical,'2026-12-14',slot,corrupt)
  except ValueError:continue
  raise AssertionError('invalid receipt')
d1={'600000.SH':dict(name='fixture')}
m=r['stage_group_for_d1'].__globals__
roster={'A.'+c[3:]:['a_share_research_recommendation_pool'] for c in codes}
packet['stage_roster']={**{k:proof[k] for k in ('dispatch_sha256','bundle_id','raw_artifact_sha256','shared_requested_rows')},'stage_candidate_sha256':h,'stage_candidate_run_id':compact+'-a_share_stage_acquisition_universe_v3-'+h[:12],'stage_candidate_rows':2503,'stage_provenance_sha256':h,'active':roster,'trade_date':day,'stage_id':stage}
with patch.dict(m,owner_pin=lambda *args:h):
 group,pr=receive(packet)
 assert group['status']=='READY' and len(group['candidate_rows'])==2503
 assert group['candidate_rows'][-2]['symbol']=='920097.BJ' and group['candidate_rows'][-1]['stage_pool_ids']==['a_share_research_recommendation_pool']
 assert (group,pr)==r['stage_group_for_d1'](packet,day=day,stage=stage,owner_manifest_sha=h,now=now,d1={v['symbol']:v for v in group['candidate_rows']})
 import importlib.util
 sys.path.insert(0,str(Path(os.environ['N'])/'runtime_source'))
 import v4_core.runner.workflow_owner as owner
 import v4_core.runner.native_capture
 def module(name,path):
  spec=importlib.util.spec_from_file_location(name,path)
  mod=importlib.util.module_from_spec(spec)
  sys.modules[name]=mod
  exec(compile(path.read_bytes(),str(path),'exec'),mod.__dict__)
  return mod
 capture=module('v4_core.runner.native_capture',d/'src/capture.py')
 import v4_core.runner
 v4_core.runner.native_capture=capture
 owner=module('v4_core.runner.workflow_owner',Path(os.environ['F'])/'v4_core/runner/workflow_owner.py')
 role='stage/'+stage
 member=dict(role=role,trade_date=day,capture_mode=capture.REAL_CAPTURE,markets={'A':group},observed_at=now.isoformat(),source_timestamp=group['cutoff_at'],**safety)
 capture.validate_capture_member(member,day,role,now)
 result=owner._stage(day,stage,member,now)['markets']['A']
 assert result['source_rows']==2503 and len(result['rows'])==10
 print('actual native validator and scorer',result['source_rows'],'ranked,',len(result['rows']),'top; null ranks accepted')
 del roster['A.920097']
 g,p=receive(packet)
 assert g['status']=='PARTIAL_WITH_ROWS' and len(g['candidate_rows'])==1 and not p.get('stage_candidate_sha256')
 assert 'STAGE_A_HANDOFF_SCOPE_MEMBERSHIP' in g['gaps']
for wrong in ['600000.SZ','000001.BJ','510300.SH','000005.HK']:
 try:r['_a_key'](wrong)
 except (KeyError,ValueError):continue
 raise AssertionError('exchange')
print('synthetic verified roster with 1 D1 expanded to 2503; stage7 replay exact; invalid roster intersection=1 PARTIAL; markets isolated')
