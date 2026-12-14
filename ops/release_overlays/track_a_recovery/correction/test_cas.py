"""Exercise every possible mixed predecessor without writing to any panel."""
import os,sys,json,itertools
from pathlib import Path as P
sys.path.insert(0,os.environ['G'])
from ops import a_qfq_recovery_publish as pub
from types import SimpleNamespace
d=json.loads(P('evidence/transaction.json').read_bytes())
before={k:pub._decoded(v) for k,v in d['before'].items()}
after={k:pub._decoded(v) for k,v in d['after'].items()}
ks=pub.BEFORE_ROLES
controls={k:k for k in ks}
known={pub._bytes(dict(json.loads(after['journal']),status=x)) for x in ('PREPARED','ROLLED_BACK','ROLLED_BACK_AFTER_INTERRUPTION')}
def put(k,v):
 assert k!='managed'
 state[k]=v
owner=SimpleNamespace(qfq=SimpleNamespace(_write=put))
pub._optional=lambda k:state[k]
n=0
for flags in itertools.product((False,True),repeat=len(ks)-1):
 for alternate in (None,*known):
  state={k:(after if flag else before)[k] for k,flag in zip(ks,(*flags,False))}
  if alternate:state['journal']=alternate
  observed=pub._observed(controls,before,after,known)
  pub._restore(owner,controls,observed,before)
  assert state==before
  n+=1
for k in ks:
 state=before.copy();state[k]=b'unknown'
 try:pub._observed(controls,before,after,known)
 except Exception as e:assert 'CONCURRENT_CHANGE' in str(e)
 else:raise AssertionError(k)
print(n,'in-memory restorations, 7 unknown states rejected. No disk mutations tested.')
