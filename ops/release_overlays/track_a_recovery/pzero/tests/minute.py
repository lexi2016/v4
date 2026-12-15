import sys,os,json,runpy,pathlib,datetime,types,importlib.util,tempfile
P=pathlib.Path; d=P(__file__).resolve().parents[1];sys.path.insert(0,os.environ['ST'])
sys.path.insert(0,os.environ['Y'])
from scripts.live_acquisition import pytdx_hq as hq
from infrastructure.owned_io import SafeRoot
def mod(name,key):
 spec=importlib.util.spec_from_file_location(name,d/'src'/(key+'.py'))
 m=importlib.util.module_from_spec(spec);sys.modules[name]=m;spec.loader.exec_module(m);return m
sender=mod('ops.stage_a_shared_handoff','sender')
delivery=mod('ops.r21_stage_a_delivery','delivery')
minute=mod('stage_center._live_collectors_parts.a_minute','minute')
receiver=mod('rx','receiver')
with tempfile.TemporaryDirectory(dir=d/'tests') as path:
 store=SafeRoot(path); rel=sender.relative_path('2026-12-16','STAGE_1300_1315')
 assert receiver.relative_path('2026-12-16','STAGE_1300_1315')==rel
 delivery._publish_once(store,rel,b'{"revision": 1}\n')
 try:delivery._publish_once(store,rel,b'{"revision": 2}\n')
 except FileExistsError:pass
 else:raise AssertionError('rewritten')
 assert receiver.read_packet(path,'2026-12-16','STAGE_1300_1315')=={'revision':1}
 print('isolated Darwin atomic exclusive rename, read-back, duplicate rejected')
for stage in sorted(sender.STAGES):
 day='20261216';labels=minute._window_labels(day,stage)
 for mode in ('complete','short','hole','dup','foreign'):
  calls=[]
  def run(*args,**kw):
   data=json.loads(kw['input']);calls.append(data['codes'])
   raw=[]
   for code in data['codes']:
    rowtimes=list(labels)
    if code=='SZ.000001':
     if mode=='short':rowtimes.pop()
     elif mode=='hole':rowtimes.pop(1)
     elif mode=='dup':rowtimes.append(rowtimes[1])
     elif mode=='foreign':rowtimes[-1]=rowtimes[-1].replace('12-16','12-15')
    for i,t in enumerate(rowtimes):
     raw.append(dict(code=code,time_key=t,open=2,low=1,high=5,close=4 if i==len(labels)-1 else 2,volume=5,turnover=21,last_close=2))
   payload=dict(raw_rows=raw,errors=[],no_data_codes=[],requested_code_count=len(data['codes']),completed_code_count=len(data['codes']))
   return types.SimpleNamespace(returncode=0,stdout=hq.MARKER+json.dumps(payload))
  result=minute._bounded_a_minutes(hq,sys.executable,day,stage,['SZ.000001','BJ.920001','SH.600000'],run)
  assert len(calls)==2 and ['BJ.920001']in calls
  assert len(result.rows)==(3 if mode=='complete' else 2),(result,mode)
  for row in result.rows:
   assert row['window_end']==labels[-1] and row['last_price']==4 and row['bar_count']==len(labels) and row['volume']==5*len(labels) and row['turnover']==21*len(labels)
  if mode!='complete':assert result.status=='DATA_PARTIAL' and any('WATERMARK_NOT_PROVEN' in s for s in result.cannot_confirm)
 print('SIMULATION',stage,len(labels),'complete + short/hole/duplicate/wrong date, no Futu or outside request')
