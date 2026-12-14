"""Offline recheck of the exact archive under a changed publication pointer."""
import asyncio,os,runpy,json,hashlib
from pathlib import Path
m=runpy.run_path(str(Path(os.environ['K'])/'v4_core/api/display_archive.py'))
root=Path('assets').absolute()
def sha(name):return hashlib.sha256((root/name).read_bytes()).hexdigest()
a=m['DisplayArchive'](root,dict(receipt=sha('display.receipt.json'),offsets=sha('offsets.json')))
old=json.load(open('private/round7/display.receipt.json'))['dependencies']
current=a.deps.copy()
assert a.current()
async def main():
 heads=[p for p,v in current if p.endswith('/publications/composite/active.json')]
 head,=heads
 a.deps=[(p,tuple(old[p]) if p==head else v) for p,v in current]
 assert not a.current() and a.current(True)
 hits=[];digest=hashlib.sha256()
 async def original(scope,recv,send):
  assert a.bulk.locked()
  hits.append(scope['path'])
 async def send(message):
  digest.update(message.get('body',b''))
 async def call(path,query):
  return await a.dispatch(dict(type='http',method='GET',path=path,headers=[],query_string=query.encode()),None,send,original,None)
 assert await call(m['LANE'],'date=20261211') and hits==[m['LANE']]
 assert await call(m['LANE'],'date=20261211&publication_id='+a.pin)
 assert len(hits)==1 and digest.hexdigest()==a.meta['full']['sha256']
 digest=hashlib.sha256()
 assert await call(m['SUMMARY'],'date=20261211')
 assert digest.hexdigest()==hashlib.sha256(b'{"available":false,"reason":"ARCHIVE_CHANGED"}').hexdigest()
 digest=hashlib.sha256()
 assert await call(m['SUMMARY'],'date=20261211&publication_id='+a.pin)
 assert digest.hexdigest()==hashlib.sha256(a.page(0)).hexdigest()
 a.deps=[(p,() if p.endswith('/'+a.pin+'.json') else v) for p,v in current]
 assert not a.current(True)
 print(json.dumps(dict(real_old_pointer_metadata=True,mode='isolated stale reference injection',unbound_to_original=len(hits),pinned_full_and_summary_verified=True,unbound_summary_closed=True,changed_composite_rejected=True)))
asyncio.run(main())
