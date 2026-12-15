"""Frozen synthetic quote records only. No SDK, network, scheduler, original input or output."""
from pathlib import Path
import os,sys,hashlib,json,ast,tempfile
from datetime import datetime,timedelta
base=Path(os.environ['N'])/'runtime_source';sys.path.insert(0,str(base))
from v4_core.runner import native_capture as original
from v4_core.runner.state import json_bytes
from v4_core.strategies.stage_scoring import score_hk_stage
from v4_core.runner.workflow_owner import _stage
root=Path('hkStage')
src=root/'src/native_capture.py'
source=src.read_bytes()
tree=ast.parse(source)
selected=[n for n in tree.body if (isinstance(n,ast.FunctionDef) and n.name=='_build_stage_worker_entry') or (isinstance(n,ast.Assign) and getattr(n.targets[0],"id",None)=='_HK_RECEIPT_HELPER')]
assert len(selected)==2
ctx={'Path':Path,'json':json}
exec(compile(ast.Module(body=selected,type_ignores=[]),str(src),'exec'),ctx)
worker=base/'v4_core/runner/futu_stage_worker.py'
assert hashlib.sha256(worker.read_bytes()).hexdigest()==json.loads((base/'release_manifest.json').read_bytes())['files'][str(worker.relative_to(base))]
day='2026-12-15'
with tempfile.TemporaryDirectory(dir=root) as temp:
 path=ctx['_build_stage_worker_entry'](Path(temp),worker,day)
 # Entry checks the real preimage. No worker arguments are supplied and the operational entry rejects before all I/O.
 env={}
 assert len(sys.argv)==1
 try:exec(compile(path.read_bytes(),str(path),'exec'),env)
 except ValueError as e:assert 'not enough values to unpack' in str(e),e
 else:raise AssertionError('unsealed launch')
 assert env['ns']['__file__']==str(worker) and env['patched'].count('result = _hk_pull(')==1
 assert env['patched'].count('FUTU_STAGE_WORKER_EXECUTION_SHA_MISMATCH')==1
 pull=env['ns']['_hk_pull']
cut=datetime.fromisoformat(day+'T10:30:00+08:00');lo=cut-timedelta(minutes=2)
fixed=cut+timedelta(seconds=4); h=lambda data:hashlib.sha256(json_bytes(data)).hexdigest()
def item(i,**extras):
 return dict(dict(code=f'HK.{i:05}',name=f'sample-{i}',update_time=day+' 10:29:01',open_price=8.0,prev_close_price=9.5,last_price=10.0,high_price=11.0,low_price=7.0,turnover=25000000.),**extras)
wanted={f'HK.{i:05}':{'symbol':f'{i:05}.HK','name':'Sample'} for i in range(100)}
records=[item(i) for i in range(62)]+[item(i,update_time=day+' 10:30:01') for i in range(62,98)]
records+=[item(98,update_time=day+' 10:27:59'),item(99,turnover=float('nan'))]
records[0].update(update_time=day+' 10:28:00');records[1].update(update_time=day+' 10:30:00')
class Frame:
 def __init__(self,rows):self.rows=rows
 def to_dict(self,orient):assert orient=='records';return self.rows
class Fake:
 def __init__(self,rows,code,audit):self.rows=rows;self.code=code;self.audit=audit
 def get_market_snapshot(self,batch):
  self.audit.append(len(batch));return self.code,Frame(self.rows)
 def close(self):self.audit.append('closed')
def call(rows,status=0,market='HK',scope=wanted,clock=fixed,baseline=False):
 audit=[]
 args=({market:scope},{market:len(scope)},day,cut,lo)
 kw=dict(clock=lambda:clock,open_quote=lambda:Fake(rows,status,audit),ensure_budget=lambda:None)
 fn=original._pull_futu_stage_rows
 result=fn(*args,**kw) if baseline else pull(fn,*args,**kw)
 assert audit==[len(scope),'closed']
 return result
old=call(records,baseline=True);result=call(records)
m,c,b=result;qq=m['HK']['candidate_rows'];assert len(qq)==62 and m['HK']['status']=='PARTIAL'
assert b[0]['original_eligible_rows_sha256']==old[2][0]['eligible_rows_sha256']
assert h(qq)==b[0]['eligible_rows_sha256']
assert [{k:v for k,v in r.items() if k!='turnover_hkd_yi'} for r in qq]==old[0]['HK']['candidate_rows']
assert all(r['stage_window_complete'] is False and 'stage_close_position' not in r and 'stage_window_change_pct' not in r and r['turnover_hkd_yi']==0.25 for r in qq)
assert score_hk_stage(qq[0])-score_hk_stage(old[0]['HK']['candidate_rows'][0])==6
a=c['HK']['snapshot_evidence'];exc=a['excluded'];assert len(exc)==38
assert (exc['HK.00062']['reason'],exc['HK.00098']['reason'],exc['HK.00099']['reason'])==('AFTER_UPPER_BOUND','BEFORE_LOWER_BOUND','FUTU_NONFINITE_QUOTE')
m['HK']['cutoff_at']=cut.isoformat()
out=_stage(day,'STAGE_0945_1030',{'markets':m},fixed)
assert len(out['markets']['HK']['rows'])==10 and all(r['stage_rtdata_score']==score_hk_stage(qq[0]) and r['recommendation_status']=='WATCH_ONLY' for r in out['markets']['HK']['rows'])
for rows,status,reason in [([],0,'NOT_RETURNED'),([],1,'PROVIDER_ERROR'),([item(0,update_time=None)],0,'FUTU_NO_UPDATE_TIME'),([item(0,last_price=0)],0,'FUTU_STAGE_QUOTE_VALUES_INVALID'),([item(0,update_time='2026-12-14 10:30:00')],0,'FUTU_WRONG_UPDATE_DATE')]:
 a=call(rows,status)[1]['HK']['snapshot_evidence']
 assert len(a['excluded'])==100 and a['excluded']['HK.00000']['reason']==reason
a=call([item(0),item(0),item(500)])[1]['HK']['snapshot_evidence']
assert (a['duplicate_rows'],a['unrequested_rows'],len(a['excluded']))==(1,1,99)
args=([item(0,code='SH.600000')],0,'A',{'SH.600000':{'symbol':'600000.SH','name':'sample'}})
assert call(*args)==call(*args,baseline=True)
try:call(records,clock=cut+timedelta(seconds=119))
except ValueError as e:assert 'OUTSIDE_WINDOW' in str(e)
else:raise AssertionError('admitted outside original worker deadline')
print('Synthetic only. Sealed worker preimage, original bounds, 100/62/38, nonfinite, missing, wrong date, zero price, duplicate, unknown, no response, provider failure, A parity, identical raw admission, HKD/1e8, frozen score, WATCH_ONLY and 119 s verified.')
