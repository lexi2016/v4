import json,plistlib,os,sys
from pathlib import Path as P
from unittest.mock import patch
e=plistlib.loads(P(os.environ['JOB']).read_bytes())['EnvironmentVariables']
os.environ.update({k:v for k,v in e.items() if k.startswith("V4_")})
sys.path.insert(0,os.environ['X']+'/r16_v4_core')
from v4_core.api import panel_coverage as pc
proof=P(os.environ['G'])/'proof'
read=pc.read
def mapped(path,*args,**kwargs):
 if path.parent==pc.STATE/'research/a_model_observation' and (proof/path.name).exists():path=proof/path.name
 return read(path,*args,**kwargs)
with patch.object(pc,'read',mapped):
 obs=pc.research_groups('2026-12-17');aft=pc.research_groups('2026-12-18')
 assert [len(g['rows']) for g in obs['groups'].values()]==[5,20,11]
 assert len(aft['groups']['qgqm']['rows'])==2
 for g in [obs,aft]:
  print(g['source'],g['target'],[(k,len({v['symbol'] for v in r['rows']})) for k,r in g['groups'].items()])
 for k in ['dual','htfz','qgqm']:
  def fault(path,*args,**kwargs):
   if ('natural' if k=='dual' else k) in path.name:raise ValueError('invalid seal')
   return mapped(path,*args,**kwargs)
  with patch.object(pc,'read',fault):
   q=pc.research_groups('2026-12-17')
   assert q['groups'][k]['rows']==[] and all(q['groups'][j]==obs['groups'][j] for j in obs['groups'] if j!=k)
 print('each missing role withheld independently')
for d,s in [('2026-12-17','00001.HK'),('2026-12-18','000037.SZ'),('2026-12-17','../../target')]:
 try:pc.research_detail(d,s)
 except pc._READ_ERRORS:continue
 raise RuntimeError('unsafe date or code accepted')
print('bad symbol, HK and absent date rejected')
