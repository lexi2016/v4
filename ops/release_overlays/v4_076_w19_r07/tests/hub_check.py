import os,json,hashlib
from pathlib import Path
p=lambda x:Path(os.environ[x])
names=['precapture','stage'];bridge='infrastructure/a_auction_final.py'
pins=[('b7862622af20f8f2ce2dba21f7df82cfa668391c7270b4df66acf6e29c88e072','7a2b32cbbb7462e8c8a8d1f506c81fa15f98dd6ffa333c2f6c0fb7f7c3f7016a'),('853a993fbc95e61aae037ba6881a87323d7071ac76bde84987c446cea27ae16f','222fdbdb1ca62df1bed202ac5c6393eecaee8753dbfa61600d4031da88a84742')]
R=p('Y')/'v13/private/backend'
meta=R/'rollback.json'
assert hashlib.sha256(meta.read_bytes()).hexdigest()=='35b37f5be7e38d18db41946b7cf116f08bb0f8a13437ee04046b047e7a96d832'
rows=json.loads(meta.read_bytes())['rows']
out=[]
for i,(b,r) in enumerate(pins):
 w='w6_v4_readers.json';cfg=(p('R09')/'candidate' if i else p('HUB'))/w
 paths={'reader':cfg}
 for j,n in enumerate(names):
  record=rows[(5,9)[j]]
  assert record['role']==n+'/'+bridge and record['backup']==str(R/str(record['id']))
  paths[n]=p('Y')/'backend'/n/bridge if i else Path(record['backup'])
 if i:paths['reader_v73']=p('PRE')/'backend/hub'/w
 details={}
 for k,path in paths.items():
  assert path==path.resolve() and path.is_file()
  raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest()
  assert digest==(r if k.startswith('reader') else b)
  if k.startswith('reader'):assert json.loads(raw)['bridge_sha256']==b
  details[k]=dict(bytes=len(raw),sha256=digest)
 assert paths['precapture'].read_bytes()==paths['stage'].read_bytes()
 out.append(dict(limit=[400,600][i],verified=details))
print(json.dumps(dict(generations=out,scope='Hub reader 400 managed file and byte backups V4-074 v13 #5 #9, candidate W7 R09 + V4-073 and V4-074',live_four_labels_read=False,live_runtime_binding='NOT_CHECKED',changed=False),indent=2))
