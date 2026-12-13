import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import hashlib,retirement_rehearsal as subject
from retirement_rehearsal import restore_order,digest
pin=Path(__file__).resolve().parent/"retirement_rehearsal.py"
assert Path(subject.__file__).resolve()==pin
assert hashlib.sha256(pin.read_bytes()).hexdigest()=="0c8e4fbaf82e9c0b6a61e474aa2222d7cc4c3556994cca02188572a653bdc60d"
print("subject",hashlib.sha256(pin.read_bytes()).hexdigest())
def fixture():
 roles={n:dict(domain="mock",label="fixture."+n,owner="fixture",generation="g0",requires=req,running=run,
               config_sha256=digest([n,1]),entry_sha256=digest([n,2])) for n,run,req in [('producer',True,[]),('reader',True,['producer']),('inactive',False,[])]}
 ids=dict(machine="placeholder",batch="example")
 source=dict(roles=roles,kind="retirement.rehearsal.v1",**ids)
 sig=digest(source)
 return (source,sig,dict(stopped=["reader","producer"],manifest_sha256=sig,**ids),dict(
  members={n:dict(v,running=False,healthy=False,listener_clear=True) for n,v in roles.items()},
  exclusive=True,window=True,manifest_sha256=sig,**ids))
def test_offline_order():
 data=fixture(); obs=data[3]['members']
 for step,expected in [(None,['producer','reader']),('producer',['reader']),('reader',[])]:
  if step:obs[step].update(running=True,healthy=True)
  r=restore_order(*data)
  assert r==dict(mode="PLAN_ONLY",would_restore=expected,real_actions=0)
  print('fixture',r)
 for reason in ('unknown','conflict','drift','machine','batch','different_sha','inactive','outside','not_stopped','window','lease','cycle'):
  m,sha,stop,obs=fixture(); p=obs['members']['producer']
  if reason=='unknown':del p['running']
  if reason=='conflict':p['listener_clear']=False
  if reason=='drift':p['generation']='g1'
  if reason=='machine':stop['machine']='wrong'
  if reason=='batch':stop['batch']='another'
  if reason=='different_sha':p['config_sha256']='0'*64
  if reason=='inactive':stop['stopped'].append('inactive')
  if reason=='outside':stop['stopped'].append('unknown')
  if reason=='not_stopped':stop['stopped'].pop()
  if reason=='window':obs['window']=False
  if reason=='lease':obs['exclusive']=False
  if reason=='cycle':
   m['roles']['producer']['requires']=['reader']
   sha=stop['manifest_sha256']=obs['manifest_sha256']=digest(m)
  try:restore_order(m,sha,stop,obs)
  except ValueError:print(reason,'rejected')
  else:raise RuntimeError(reason)
 for k,v in [('domain',True),('owner',1),('generation',[]),('label','bad label'),('requires','reader'),('requires',['reader','reader'])]:
  m,_,stop,obs=fixture()
  m['roles']['producer'][k]=obs['members']['producer'][k]=v
  sha=stop['manifest_sha256']=obs['manifest_sha256']=digest(m)
  try:restore_order(m,sha,stop,obs)
  except ValueError:print('schema',k,'rejected')
  else:raise RuntimeError(k)
 print('21 cases PASS, zero service actions')

if __name__ == "__main__":
 test_offline_order()
