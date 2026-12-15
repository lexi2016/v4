import sys,os,json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(os.environ['X'])/'r16_v4_core'))
import v4_core.api.panel_coverage as m
read=m.read
for case in ('corrupt','next','split','swap','rollback','mixed'):
 def altered(path,*args,**kw):
  global n
  b=read(path,*args,**kw)
  j=json.loads(b)
  if path.name=='current.json':
   n+=1
   if case=='swap' and n==2:return b+b' '
   if case=='rollback':j['current']=j['rollback']
   if case=='corrupt':j['current']['sha256']='0'*64
  if 'roles' in j:
   if case=='split':j['roles']['backtest']['producer_receipt']['sha256']='1'*64
   if case=='mixed':j['identity']['market_basis']['A']['price_basis']='RAW'

  if 'counts' in j and case=='next':j['asof_date']+=1
  return json.dumps(j).encode()
 n=0
 with patch.object(m,'read',altered):
  try:m.project('20261214')
  except (ValueError,FileNotFoundError):print(case,'rejected')
  else:raise AssertionError(case)

def refuse_supplement(path,*args,**kw):
 assert not path.name.endswith('.supplement.json')
 return read(path,*args,**kw)
with patch.object(m,'read',refuse_supplement):
 result=m.project('20261214')
 assert result['symbols']==5572 and not {'available_at','corrected_at'}.intersection(result)
 print('unbound or replaced supplement ignored')
