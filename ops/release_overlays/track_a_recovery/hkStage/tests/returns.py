"""Synthetic tests for HK stage card attribution. Does not rank securities."""
from pathlib import Path
import os,sys
sys.path.insert(0,str(Path(os.environ['X'])/'r16_v4_core'))
from v4_core.runner.main_windows import _hk_changes
day="2026-12-15"
start,end=day+" 09:36:00",day+" 09:40:00"
raw=dict(bar_count='5',window_start=start,window_end=end,update_time=end,bar_time=end[-8:],last_price="0.44",prev_close_price="0.415",open_price="0.45")
sel=dict(source_last_bar_time=end,last_price=.44)
def check(row=raw,card=sel):
 return _hk_changes(row,card,day,'STAGE_0935_0940')
assert {k:round(v,2) for k,v in check().items()}=={'hk_day_change_pct':6.02,'hk_window_change_pct':-2.22}
for edit in (dict(bar_count="4"),dict(window_start=day+" 09:37:00"),dict(window_end=day+" 09:39:00"),dict(open_price="0"),dict(open_price='nan'),dict(bar_time='09:39:59')):
 x=check(raw|edit)
 assert 'hk_window_change_pct' not in x and 'hk_day_change_pct' in x
for e in ('nan','0','-5',None,'inf'):
 x=check(raw|dict(prev_close_price=e))
 assert 'hk_day_change_pct' not in x and 'hk_window_change_pct' in x
for edit in (dict(last_price=.45),dict(source_last_bar_time=day+' 09:39:00'),dict(source_last_bar_time=None)):
 assert check(raw,sel|edit)=={}
print('00604 synthetic values, separate denominators, 14 incomplete, mismatch and nonfinite cases verified')
