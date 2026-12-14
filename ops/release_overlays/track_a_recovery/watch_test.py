from pathlib import Path
import runpy
m=runpy.run_path('watch.py')
m['policy']()
for today,expected in [('2026-12-11',('2026-12-11','2026-12-14')),('2026-12-13',('2026-12-11','2026-12-14')),('2026-12-15',('2026-12-15','2026-12-16'))]:
    assert m['sessions'](today)==expected
try:m['sessions']('2030-01-01')
except ValueError:pass
else:raise AssertionError
print("Friday, weekend, Tuesday, missing calendar OK")
g=m['opening'].__globals__
day,_=m['sessions'](m['now']().date().isoformat())
g.update(DAY=day,YMD=day.replace('-',''),PROBE=m['HOME']/'Library/Application Support/com.top200.hub.research/probes'/(day.replace('-','')+'-scheduled'))
try:m['opened'](g['PROBE']/'other.json')
except ValueError as e:assert str(e)=='SCOPE'
else:raise AssertionError
assert m['now']()>=m['stamp']('09:31')
assert m['snapshot'](g['PROBE']/'summary.json')[0]['raw_jsonl_sha256']==m['snapshot'](g['PROBE']/'observations.jsonl','raw')[1]
m['inspect'](m['opening'])
