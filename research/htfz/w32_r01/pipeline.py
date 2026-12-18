import sys,time,resource,os
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from signals import *
tic=time.monotonic()
phase=sys.argv[1]
check()
def build():
 p=Path('private')/phase
 p.mkdir(exist_ok=True)
 (p/'evidence').mkdir()
 os.chdir(p)
 try:u=market['build']()
 finally:os.chdir('../..')
 log=pd.read_csv(p/'evidence/daily.csv',dtype={'date':str})
 assert dict(zip(log.date,log.sha256))==ref['daily']
 assert json.loads((p/'evidence/inputs.json').read_text())['files']==ref['aux']
 return u
u=build()
if phase=='seal':
 x=freeze_signals(u)
else:
 meta=json.load(open('evidence/signal_lock.json'))
 assert meta['sha']==digest('evidence/seal.parquet') and meta['freeze']==digest('FREEZE.md')
 x=pd.read_parquet('evidence/seal.parquet')
 tech(u)
 from outcomes import evaluate
 evaluate(u,x)
stats=dict(phase=phase,wall=time.monotonic()-tic,peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
print(stats)
Path(f'evidence/{phase}_run.json').write_text(json.dumps(stats))
