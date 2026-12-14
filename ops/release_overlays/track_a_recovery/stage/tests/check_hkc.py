"""Use the pinned 100-symbol roster in memory. No OpenD connection, writes or subscriptions."""
import os,sys,importlib.util
from pathlib import Path
from datetime import datetime,timedelta
sys.path.insert(0,str(Path.cwd()))
from intake import runtime
cal,cfg,owner=runtime()
day='2026-12-15'
pool=owner.publications.read(day,'pool','d1')
group=pool['payload']['pools']['hk_connect_pool']
assert group['status']=='READY' and not group['cannot_confirm'] and group['source_binding']['role']=='HK_CONNECT_D1_TOP100_0_2'
wanted={'HK.'+r['symbol'][:-3]:r for r in group['rows'] if r['symbol'].endswith('.HK') and r['target_date']==day.replace('-','')}
assert len(wanted)==100
spec=importlib.util.spec_from_file_location('v4_core.runner.check_capture',Path('stage/src/capture.py'))
m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)
class Feed:
 def __init__(self,stale=False):self.stale=stale;self.calls=0
 def get_market_snapshot(self,codes):
  assert codes==list(wanted)
  self.calls+=1
  return 0,self
 def to_dict(self,orient):
  return [dict(code=k,update_time=('2026-12-14' if self.stale and i==0 else day)+' '+clock.strftime('%H:%M:%S'),last_price=12,low_price=11,high_price=12,prev_close_price=11,open_price=11,turnover=1000) for i,k in enumerate(wanted)]
 def close(self):self.closed=True
seen=[]
for stage in m.STAGE_CLOCKS:
 role='stage/'+stage
 if stage=='STAGE_0925':continue
 clock=m.role_cutoff(day,role)
 assert m.futu_stage_role(clock)==role
 for stale in (True,False):
  feed=Feed(stale)
  markets,counts,batches=m._pull_futu_stage_rows({'HK':wanted},{'HK':100},day,clock,clock-timedelta(seconds=120),clock=lambda:clock,open_quote=lambda:feed,ensure_budget=lambda:None)
  assert feed.calls==1 and feed.closed and set(markets)=={'HK'} and len(batches)==1
  assert len(markets['HK']['candidate_rows'])==100-int(stale) and counts['HK']['out_of_window_or_invalid']==int(stale)
 seen.append(stage)
print('actual sealed HKC roster 100; injected windows',len(seen),sorted(seen),'1 batch each, stale -> 99; zero network/history')
