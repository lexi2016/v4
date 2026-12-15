"""Read-only delivery scenarios using isolated miniature fixtures and the real pair validator."""
import os,sys,json,hashlib,tempfile,types
from pathlib import Path
from unittest.mock import patch
base=Path('close/intake').resolve();sys.path.insert(0,os.environ['M'])
from ops.research_storage_pair import canonical, SCHEMA
from ops import research_a_daily_physical as api
src=base/'stage'/Path(api.__file__).name
api=types.ModuleType('candidate')
exec(compile(src.read_bytes(),str(src),'exec'),vars(api))
sha=lambda b:hashlib.sha256(b).hexdigest()
def save(path,value):
 path.parent.mkdir(parents=True,exist_ok=True)
 b=json.dumps(value).encode();path.write_bytes(b);return dict(path=str(path),sha256=sha(b))
def case(issue):
 with tempfile.TemporaryDirectory(dir=base/'tests') as td,patch.dict(os.environ,HOME=td):
  local=Path(td);state=local/'Library/Application Support/com.lexi.v4.local/state';root=state/'storage_governance_v2/paired'
  dest=state/'research_panel_daily/receipts';dest.mkdir(parents=True);data=local/'data';data.mkdir()
  runs=data/'runs';gen='a'*64;run=runs/('qfq_'+gen[:20]);day=20261215
  os.environ.update(V4_STORAGE_PAIR_ROOT=str(root),V4_STORAGE_PAIR_DATA_ROOT=str(data),V4_RESEARCH_PANEL_A_RETURN_ROOT=str(runs))
  paths={r:str(data/r) for r in ['selector','backtest']};hashes={r:sha(r.encode())for r in paths}
  args=dict(generation_id=gen,input_sha256='c'*64,asof_date=day)
  q=dict(**args,target_date=day,run_dir=str(run),candidates=paths,candidate_sha256=hashes,
       status='CANDIDATE_READY',daily_symbol_coverage=dict(target_date=day),RESEARCH_ONLY=True,
       production_allowed=False,orders_sent=issue=='unsafe',buy_gate_updated=False)
  ref=save(run/'candidate_receipt.json',q)
  ready=dict(q,**paths,selector_pointer_ready=True,backtest_pointer_ready=True)
  ready['status']='FAILED' if issue=='failed' else 'READY';save(run/'stage_status.json',ready)
  roles={k:dict(path=p,producer_receipt=ref,sha256=hashes[k]) for k,p in paths.items()}
  if issue=='split':roles['backtest']['producer_receipt']={}
  if issue=='wrong-hash':roles['selector']['sha256']='5'*64
  pair=dict(schema=SCHEMA,identity=args,roles=roles);pair['id']=canonical(pair)
  refpair=save(root/'generations'/(pair['id']+'.json'),pair)
  save(root/'current.json',dict(current=dict(refpair,id=pair['id'])))
  auth=dict(generation_id=gen,source_sha256=args['input_sha256'])
  target=dest/(ref['sha256']+'.json')
  if issue=='poison':target.write_bytes(b'untouched')
  if issue=='symlink':target.symlink_to(ref['path'])
  if issue=='date':day+=1
  if issue=='unbound':pair['roles']['backtest']['path']='other'
  try:out=api.deliver_coverage_receipt(data,day,auth,paths,pair)
  except (ValueError,OSError,RuntimeError):
   assert issue!='success'
   if issue=='poison':assert target.read_bytes()==b'untouched'
   elif issue=='symlink':assert target.is_symlink()
   else:assert not target.exists()
  else:
   assert issue=='success' and out['status']=='DELIVERED'
   first=target.stat();assert target.read_bytes()==Path(ref['path']).read_bytes() and first.st_nlink==1
   assert api.deliver_coverage_receipt(data,day,auth,paths,pair)==out
   assert target.stat().st_ino==first.st_ino
  print('PASS',issue)
for key in ['success','unsafe','failed','split','wrong-hash','poison','symlink','date','unbound']:case(key)
