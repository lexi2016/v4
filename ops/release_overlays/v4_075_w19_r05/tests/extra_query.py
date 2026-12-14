import asyncio,runpy,json,os
from pathlib import Path
mod=runpy.run_path(str(Path(os.environ['K'])/'v4_core/api/display_archive.py'))
cls=mod['DisplayArchive']
async def trial():
 a=cls.__new__(cls);a.day='20261211';a.pin='PIN';a.bulk=asyncio.Semaphore(1)
 hits=[]
 async def original(scope,receive,send):
  assert a.bulk.locked()
  hits.append(scope['query_string'].decode())
 async def nope(*args):raise AssertionError('unapproved archive read')
 for q in (b'date=20261211&symbol=test',b'research_date=20261211&limit=1',b'date=20261211&owner_live=true',b'date=20261211&publication_id=mismatch'):
  assert await a.dispatch(dict(path=mod['LANE'],method='GET',query_string=q),nope,nope,original,None)
 assert len(hits)==4 and not a.bulk.locked()
 print(json.dumps(dict(test='synthetic dispatch boundary',original_reader=hits,bulkhead_released=True)))
asyncio.run(trial())
