"""Offline synthetic samples exercise the exact producer transport and classifier."""
import ast,os,sys,types,pickle
from pathlib import Path
import pandas as pd,pyarrow as pa
from unittest.mock import patch
sys.path.insert(0,os.environ['M'])
from ops import research_panel_qfq as owner
def load(p):
 m=types.ModuleType('delta');m.__file__=str(p)
 raw=p.read_bytes();exec(compile(raw,str(p),'exec'),vars(m))
 node,=[n for n in ast.walk(ast.parse(raw)) if isinstance(n,ast.Assign) and getattr(n.targets[0],'id',None)=='stock_frames']
 def transport(frames,code):
  ns={'frames':frames,'currents':roles,'code':code}
  exec(compile(ast.Module([node],type_ignores=[]),str(p),'exec'),ns)
  return pickle.loads(pickle.dumps(ns['stock_frames']))
 return m,transport
roles=('selector','backtest')
schemas={r:pa.schema([('trade_date',pa.int64())]) for r in roles}
fields=('driver_sha256','formula_sha256','user_formula_sha256','field_contract_sha256')
rules=dict.fromkeys(fields,'x')
state=dict(currents=dict.fromkeys(roles),schemas=schemas,source_semantics=rules,driver=None,
           baseline_hashes={},identity={},target=20261215,run_dir=Path.cwd()/'close/tests/unused',
           contracts={r:rules for r in roles},retained_history=None)
raw=pd.DataFrame([[20261215,1,1,1,1,1,1]],columns='trade_date open high low close vol amount'.split())
def run(m,io,mode,code):
 frames={r:({code:pa.table({'trade_date':[20261214]})} if i in mode else {}) for i,r in enumerate(roles)}
 item={'events':[]}
 c=dict(state,snapshot={'symbols':{code:item}},recovered={})
 old={'asof_date':20261214,'symbols':{}}
 m._PROCESS_STATE=state
 payload=(code,item,None,20261214,io(frames,code),None,None)
 with patch.object(owner,'resolved_raw_history',return_value=raw),patch.object(owner,'rebuild_symbol',return_value=None):
  result=m._delta_process_task(payload)
  baseline=m._stock_work(vars(owner),c,code,frames,old,schemas,rules)
  for k in ('record','dependency','kind','patches'):
   assert result[k]==baseline[k],k
  assert result['record']['logical_rows']=={r:int(i in mode) for i,r in enumerate(roles)}
  assert not any(result['record']['has_target'].values())
  return result['kind']
old,oldio=load(Path('close/backup/research_panel_delta.py'))
new,newio=load(Path('close/stage/research_panel_delta.py'))
for mask,code in [((),'688130.SH'),((1,),'002305.SZ'),((0,),'000001.SZ'),((0,1),'920627.BJ')]:
 try:run(old,oldio,mask,code)
 except KeyError as e:assert e.args==(('backtest',) if mask==(0,) else ('selector',)); print('before',code,e)
 else: assert len(mask)==2
 print('after',code,mask,run(new,newio,mask,code),'single-process parity')
for bad in ({'selector':None},{**dict.fromkeys(roles),'extra':None}):
 try:run(new,lambda f,c:bad,(),'000001.SZ')
 except ValueError as e:assert str(e)=='DELTA_PROCESS_ROLE_MISMATCH'
 else:raise AssertionError('transport loss accepted')
print('PASS 4 layouts, 2 malformed payloads, no quotes written or inferred')
