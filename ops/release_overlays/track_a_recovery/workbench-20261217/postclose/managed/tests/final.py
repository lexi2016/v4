import os,sys,json,pathlib,hashlib
P=pathlib.Path
d=P.cwd()
sys.path[:0]=[str(d/'stage'),os.environ['M']]
import research_close_groups as app,dualcore_freeze as dc
app.CAL=P(os.environ['M'])/'contracts/trading_calendar_2026.json'
app.OUT=d/'proof2'
print('panel',app.panel('20261217')[0]['id'],flush=True)
for key in sys.argv[1:]:
 try:
  print(app.calculate(key,'20261217','MANUAL_RECOVERY',dc),flush=True)
  print(app.calculate(key,'20261217','MANUAL_RECOVERY',dc))
 except app.subprocess.CalledProcessError as exc:
  print(exc.stderr[-900:]);raise
