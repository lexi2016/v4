from pathlib import Path
import os,sys,json,importlib.util,types,time,threading,statistics
sys.path.insert(0,os.environ['ST'])
from stage_center.candidate_input import read_candidate_input
from infrastructure.a_auction_final import _A_EXCHANGE
base=Path(os.environ['L'])/'state'
c=read_candidate_input(base/'data','20261215')
codes=[_A_EXCHANGE[i[2:4]]+'.'+i[2:] for i in c.codes]
owner=json.loads((base/'stage/receipts/20261215/STAGE_1445_1500/receipt.json').read_bytes())
events={e['phase']:e['wall_time_utc'] for e in owner['end_to_end_deadline']['events'] if e.get('market') in (None,'A_SHARE')}
print('ACTUAL 20261215 UTC',events)
for tag in ('backup','src'):
 spec=importlib.util.spec_from_file_location('stage_center._live_collectors_parts.a_minute','tailfix/open/'+tag+'/minute.py')
 m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
 adapter=types.SimpleNamespace(_validate_codes=lambda a:a,PYTDX_HQ_BATCH_SIZE=32,MARKET_BJ=2,_merge_batch_results=lambda a,b:a)
 lock=threading.Lock()
 def run(_,py,day,stage,batch,process,remaining):
  global peak,active
  with lock:
   active+=1;peak=max(peak,active)
  assert len(batch)<=32 and len({c.startswith("BJ.")for c in batch})==1
  time.sleep(.08)
  with lock: active-=1
  return types.SimpleNamespace(rows=[dict(code=c)for c in batch])
 m._close_batch=run
 times=[]
 for i in range(5):
  active=peak=0;t=time.perf_counter()
  batches=m._bounded_a_minutes(adapter,None,'20261215','STAGE_1445_1500',codes,None)
  times.append(round(1000*(time.perf_counter()-t),3))
  assert sorted(r['code']for b in batches for r in b.rows)==sorted(codes)
  assert len(batches)==12 and peak==(3 if tag=='backup' else 6)
 print('OFFLINE',tag,'12 batches, 80ms stub, real 340 scope, max active',peak,'median ms',statistics.median(times),times)
