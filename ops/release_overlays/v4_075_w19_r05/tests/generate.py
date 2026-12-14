"""One-shot packaging of the verified, immutable archive from the original 18874 reader."""
import hashlib,os,json,stat,gzip,shutil
from pathlib import Path
U=Path.cwd()
def wire(obj):return json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
def sha(data):return hashlib.sha256(data).hexdigest()
def ref(data):return dict(bytes=len(data),sha256=sha(data))
def store(name,raw):
 p=U/'assets'/name
 if p.exists():assert p.read_bytes()==raw
 else:
  t=p.with_suffix(p.suffix+'.tmp')
  with t.open('xb') as h:
   h.write(raw);h.flush();os.fchmod(h.fileno(),0o400);os.fsync(h.fileno())
  os.replace(t,p)
 assert p.read_bytes()==raw
 return ref(raw)
def meta(p):
 assert p.resolve()==p
 if not p.exists():return None
 st=p.stat()
 assert stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)
 return [st.st_dev,st.st_ino,st.st_mode,st.st_size,st.st_mtime_ns,st.st_ctime_ns]
def freeze(doc,body,seen,urls):
 day=doc['research_date'].replace('-','')
 assert day=='20261211' and doc['endpoint_mode']=='EXACT' and doc['RESEARCH_ONLY'] and not any(doc[k] for k in ['production_allowed','buy_gate_updated','orders_sent'])
 paths=sorted(set(seen))
 def capture():return {s:meta(Path(s)) for s in paths}
 original=capture()
 card=Path(os.environ['CARD'])
 assert card.resolve()==card
 raw=card.read_bytes()
 assert len(raw)==668963 and sha(raw)=='65e017651464a49fca273984f5deba431850a4b5695478a87080f0dc3fc35b07'
 items=doc['zsxq_hourly']['items'];assert len(items)==5289
 # Offsets into compressed, individually seekable pages. No duplicate document bodies.
 pages=[];index=bytearray()
 for i in range(0,len(items),20):
  part=items[i:i+20]
  page=wire(dict(date=day,publication_id=doc['publication_id'],sha256=sha(body),offset=i,total=len(items),
   items=[{k:str(row[k] or '')[:n] for k,n in [('stock_code',20),('stock_name',40),('source_title',150),('source_name',64),('catalyst',120),('evidence_sentence',180),('theme',40)]} for row in part]))
  assert len(page)<100000
  packed=gzip.compress(page,compresslevel=5,mtime=0)
  pages.append([len(index),len(packed),sha(packed)]);index.extend(packed)
 packed=gzip.compress(body,compresslevel=6,mtime=0)
 assert gzip.decompress(packed)==body
 receipt=dict(day=day,pin=doc['publication_id'],full=ref(body),pages=pages,files={
  'research.json.gz':store('research.json.gz',packed),'summary.gz':store('summary.gz',bytes(index)),
  card.name:store(card.name,raw)},dependencies=original,archive=urls)
 assert capture()==original
 print('receipt',store('display.receipt.json',wire(receipt)),receipt['files'])

import os,sys,runpy,json,hashlib,asyncio,httpx,stat
from pathlib import Path
U=Path.cwd();Y=Path(os.environ['Y']);K=Path(os.environ['S'])
sys.path.insert(0,str(K));boot=runpy.run_path(str(K/'launch/serve_act032_read_only.py'))
manifest=json.loads((Path(os.environ['L'])/'release_manifest_live_18874.json').read_bytes())
manifest['private_state_root']=str(U/'box/builder')
mf=U/'builder.json';mf.write_text(json.dumps(manifest))
app=boot['build_app'](mf,hashlib.sha256(mf.read_bytes()).hexdigest())
pub=Path(manifest['inputs']['publication_root'])
roots=[str(pub)+'/',manifest['inputs']['owner_root']+'/']
def take(path):
 if isinstance(path,str) and path.startswith(tuple(roots)):seen.add(path)
seen=set()
def hook(name,args):
 if name in ('open','os.listdir','os.scandir'):take(args[0])
sys.addaudithook(hook)
orig=os.stat
def trace(path,*a,**kw):
 take(os.fspath(path) if not isinstance(path,int) else path)
 return orig(path,*a,**kw)
os.stat=trace
async def run():
 async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://localhost:18874',headers={'accept-encoding':'identity'}) as c:
  seen.clear()
  expected={x['path']:x['sha256'] for x in map(json.loads,open('revised/evidence/concurrency_latency.jsonl'))}
  assert expected=={x['path']:x['sha256'] for x in json.load(open('evidence/drift.json'))}
  last=None
  for round in range(2):
   if round:seen.clear()
   outputs={}
   for url in expected:
    r=await c.get(url)
    assert r.status_code==200 and hashlib.sha256(r.content).hexdigest()==expected[url]
    if 'lane?' in url:body=r.content;doc=r.json()
    else:outputs[url]=expected[url]
   os.stat=orig
   snap={x:meta(Path(x)) for x in seen}
   if last:
    assert all(meta(Path(x))==v for x,v in last.items())
    freeze(doc,body,set(last)|set(snap),outputs)
   else:last=snap;os.stat=trace
  return

asyncio.run(run())
