from datetime import datetime
import tempfile,json,os
from pathlib import Path
from unittest.mock import patch
from ops import minute_store as store,minute_daily as runner,minute_hook as hook
from ops.minute_feed import grid,validate
from ops.minute_report import publish
def bars(day,lane,half=False):
 return [(day,t,1.0,2.0,1.0,1.1,2,2.1) for t in grid(lane,half)]
class Fake:
 endpoint='test'
 missing=True
 def __init__(self,lane):self.lane=lane
 def get(self,sym,day,half):
  if self.missing and sym=='000001.SZ':raise ValueError("GAP")
  return bars(day,self.lane,half)
 def close(self):pass
day='20261218'
for lane in ('A','HK'):
 b=bars(day,lane)
 for rows in [b[1:],b[:-1]+b[:1],bars("20261217",lane),b[:-1]+[(day,b[-1][1],1,0,2,1,3,5)]]:
  try:validate(rows,lane,day,False)
  except ValueError:pass
  else:raise AssertionError()
assert len(validate(bars(day,'HK',True),'HK',day,True))==150
with tempfile.TemporaryDirectory(dir="cases") as tmp,patch.object(store,'scope',return_value=(["000001.SZ","600519.SH"],{"source":"test"})):
 root=Path(tmp);static=root/'static'
 for x in ('dist/assets','panel'):(static/x).mkdir(parents=True)
 result=store.collect(root,day,'A',Fake)
 assert result['quarantined']==1
 publish(root,[result],static)
 Fake.missing=False
 good=store.collect(root,day,'A',Fake)
 assert good['received']==2 and good['rows']==480
 doc=publish(root,[good],static)
 assert (static/'dist/assets/market-minutes.json').read_bytes()==store.wire(doc)
 with patch.object(Fake,'get',side_effect=AssertionError()):
  assert store.collect(root,day,'A',Fake)['sha256']==good['sha256']
 from ops import minute_report as report
 # Both projection files already exist. Simulate failure after the owner commit.
 def no_acquire(*args):
  raise AssertionError("READY should not re-fetch")
 now=datetime.strptime(day+"1635","%Y%m%d%H%M")
 for rel in ("dist/assets/market-minutes.json","panel/market-minutes.svg"):
  def interrupted(path,data):
   if path==static/rel:raise OSError("simulated projection interruption")
   store.atomic(path,data)
  store.atomic(static/rel,b"stale")
  with patch.object(report,'atomic',side_effect=interrupted):
   try:publish(root,[good],static)
   except OSError as exc:assert "simulated" in str(exc)
   else:raise AssertionError("interruption not reached")
  committed=(root/'manifest.json').read_bytes()
  assert (static/rel).read_bytes()==b"stale"
  outcome=runner.refresh(day,now,root,static,no_acquire)
  assert (static/'dist/assets/market-minutes.json').read_bytes()==committed
  assert (static/'panel/market-minutes.svg').read_bytes()==report.svg(json.loads(committed))
  assert (root/'manifest.json').read_bytes()==committed and outcome["status"]=="REPAIRED"
  assert runner.refresh(day,now,root,static,no_acquire)["status"]=="NO_CHANGE"
 print("PASS 2/2 stale projections repaired without acquisition or manifest rewrite")
 prior=(root/'manifest.json').read_bytes()
 for t in [result,dict(good,day='20261217')]:
  try:publish(root,[t],static)
  except ValueError:pass
  else:raise AssertionError()
 assert prior==(root/'manifest.json').read_bytes()
 block=next(root.rglob("*.parquet"))
 store.atomic(block,b"bad")
 try:store.collect(root,day,'A',Fake)
 except ValueError:pass
 else:raise AssertionError("corrupt part")
for slot in ('1635','1725','1825','2255'):
 assert hook.due(datetime.strptime('20261221'+slot,'%Y%m%d%H%M'))=='minutes'
for stamp in ('202612191205','202612202205','202612210745','202612210825','202612210855'):
 assert hook.due(datetime.strptime(stamp,'%Y%m%d%H%M'))=='risk'
print("PASS missing, duplicate, wrong day, OHLC, early close, isolation, retry, digest, cache, no fallback, scheduling")
