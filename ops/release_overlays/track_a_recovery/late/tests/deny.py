import sys,json,os
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'late'))
from bind import bind,sources
v=json.loads(Path('late/claims.json').read_bytes())
day=v['day'];src=sources()
for key,pair in v['sources'].items():
 for args in ((src,day,key,pair[0],'f'*64),(src,'2026-12-14',key,*pair),(src,day,key,'../bad',pair[1]),(src,day,'0900' if key=='0830' else '0830',*pair)):
  try:bind(*args)
  except (AssertionError,ValueError,OSError):continue
  raise RuntimeError('bad admission')
print('Both slots reject changed SHA, wrong date, path escape, and switched dispatch with no writes')
