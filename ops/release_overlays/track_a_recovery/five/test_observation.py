from pathlib import Path
import sys
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).absolute().parent))
from sample import *
def reject(call):
 try:call()
 except (ValueError,OSError,KeyError):return
 raise AssertionError('unexpected acceptance')
reject(lambda:inputs(roots,pins,context[0],cal.next_session('A',t).date.replace('-',''),context[2]))
reject(lambda:inputs(roots,pins,context[0],context[1],'0'*64))
reject(lambda:inputs(roots,pins|{'primary':'0'*64},*context))
partial=inputs(roots,pins|{'supplement':'0'*64},*context)
assert [x['count']for x in partial['groups'].values()]==[5,None,None,None,10]
read_normal=Archive.load
for kind in ('missing','market','digest','misdate'):
 def injected(self,name):
  if name.endswith('/B1-60.json') and 'receipts/' not in name:
   if kind=='missing':raise FileNotFoundError()
   d=read_normal(self,name)
   if kind=='market':d['market']='HK'
   if kind=='digest':d['source_sha256']='0'*64
   if kind=='misdate':d['rows'][0]['target_date']=context[0]
   return d
  return read_normal(self,name)
 with patch.object(Archive,'load',injected):
  result=inputs(roots,pins,*context)
  assert [g['count'] for g in result['groups'].values()]==[None,5,36,None,10]
  assert result['groups']['B1-60']['status']=='ISOLATED'
  assert not any(n.startswith('01_') and n.endswith('.txt')for n in files(summarize(result,v192,original['source_binding']['source_sha256'],receipt['publication_id'])))
print('stale target, generation, digest rejected. Missing, HK, hash, date faults isolated by lane. Other lanes remain readable.')
