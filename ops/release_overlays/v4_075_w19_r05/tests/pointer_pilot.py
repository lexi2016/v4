"""Isolated failure-injection model. No live inputs or service calls."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json,os,hashlib,fcntl,itertools
def enc(doc):return json.dumps(doc,sort_keys=True,separators=(',',':')).encode()
def sha(d):return hashlib.sha256(d).hexdigest()
def flush(p,b):
 with p.open('xb') as f:f.write(b);f.flush();os.fsync(f.fileno())
def commit(d,expected,n,tag,fail):
 with (d/'lock').open('a') as f:
  fcntl.flock(f,fcntl.LOCK_EX)
  p=d/'current'
  if sha(p.read_bytes())!=expected:return 'stale'
  files={}
  for i,name in enumerate(('main','native')):
   q=d/(str(n)+name);b=enc([tag,name]);flush(q,b);files[name]=[q.name,sha(b)]
   if fail==i:return
  tmp=d/('tmp'+str(n));flush(tmp,enc(dict(seq=n,previous=expected,refs=files)))
  if fail==2:return
  os.replace(tmp,p)
  if fail==3:return
  fd=os.open(d,os.O_RDONLY);os.fsync(fd);os.close(fd)
def read(d):
 doc=json.loads((d/'current').read_bytes())
 vals=[]
 for name,(file,dig) in doc['refs'].items():
  b=(d/file).read_bytes();assert sha(b)==dig
  vals.append(json.loads(b)[0])
 assert len(vals)==2 and vals[0]==vals[1]
 return vals[0]
results=[]
for fail in range(5):
 with TemporaryDirectory(dir='.') as s:
  d=Path(s);flush(d/'current',b'init');commit(d,sha(b'init'),1,'legacy',9)
  old=sha((d/'current').read_bytes());commit(d,old,2,'new',fail)
  tag=read(d);assert tag==('new' if fail>=3 else 'legacy')
  if fail>=3:assert commit(d,old,4,'stale',9)=='stale'
  commit(d,sha((d/'current').read_bytes()),3,'legacy',9)
  assert read(d)=='legacy'
  results.append(tag)
def decide(t,ready,claimed):
 if claimed:return 'NO_DUPLICATE'
 if t>=120:return 'MISSED'
 if t<0:return 'NOT_OPEN'
 if ready:return 'CLAIM'
 return 'ALERT' if t>=90 else 'WAIT'
checks=[(-1,1,0,'NOT_OPEN'),(0,1,0,'CLAIM'),(0,0,0,'WAIT'),(89,0,0,'WAIT'),(90,0,0,'ALERT'),(119,1,0,'CLAIM'),(120,1,0,'MISSED'),(121,0,0,'MISSED'),(121,1,1,'NO_DUPLICATE')]
for t,r,c,expect in checks:assert decide(t,r,c)==expect
pairs={('H0','R0'):400,('H1','R1'):600}
combos=list(itertools.product(('H0','H1','unknown'),('R0','R1','unknown'),(399,400,401,599,600,601)))
allowed=[[a,b,n] for a,b,n in combos if n<=pairs.get((a,b),0)]
assert len(allowed)==7 and all(a[-1]==b[-1] for a,b,n in allowed)
print(json.dumps(dict(mode='synthetic only, no service change or power loss test',checkpoint_visible=results,reverse=5,stale_denied=2,time_edges=len(checks),example_soft=90,example_hard=120,bridge_cases=len(combos),allowed=allowed,denied=len(combos)-len(allowed)),indent=2))
