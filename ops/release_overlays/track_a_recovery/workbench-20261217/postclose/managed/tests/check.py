import json,os,sys,datetime as dt,tempfile
from pathlib import Path as P
from unittest.mock import patch,Mock
sys.path[:0]=[str(P.cwd()/'stage'),os.environ['M']]
import research_close_groups as a, dualcore_freeze as dc
sys.modules["ops.research_close_groups"]=a
a.CAL=P(os.environ['M'])/'contracts/trading_calendar_2026.json'
a.OUT=P.cwd()/'proof2'
for key in ('dual','htfz'):
 assert a.calculate(key,'20261217','MANUAL_RECOVERY',dc)=='ALREADY_PRESENT'
 assert a.calculate(key,'20261217','PANEL_EVENT',dc)=='ALREADY_PRESENT'
try:a.panel('20261216')
except ValueError:pass
else:raise RuntimeError('cross-day mismatch')
r=json.load(open(next(a.OUT.glob('*.htfz.*.json'))))
assert r['rows']==json.load(open('evidence/today1.raw'))['rows']
r=json.load(open(next(a.OUT.glob('*.dual.*.json'))))
assert r['regime']=='R2' and {v['lane'] for v in r['rows']}=={'B1-60'}
assert dc.inputs(dt.date(2026,12,18))['regime']=='R2'
assert dc.issue_postclose(None,'2026-12-17','2026-12-21')['status']=='NOT_DUE'
with tempfile.TemporaryDirectory(dir=P.cwd()/'proof') as t,patch.object(a.subprocess,'Popen') as call:
 a.OUT=P(t)
 trigger=a.CloseCheck()
 def tick(d):trigger.tick(dt.datetime.fromisoformat('2026-12-'+d+'+08:00'))
 tick('17T14:50');tick('16T20:30');tick('19T19:00')
 assert not call.called
 tick('17T19:50');assert call.call_args.args[0][-1]=='dual'
 call.return_value.poll.return_value=None
 tick('17T19:51');assert call.call_count==1
 call.return_value.poll.return_value=1
 for i in range(52,59):tick('17T19:'+str(i))
 assert [v.args[0][-1] for v in call.call_args_list]==['dual','dual','htfz','htfz']
 print('idle event trigger, in-flight guard, bounded retries, independent groups PASS')
print('stale dates, same bytes replay, R2 isolation, 20 ranked rows parity PASS')
