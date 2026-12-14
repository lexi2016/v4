import os,sys,json,asyncio,hashlib,copy,urllib.parse,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(os.environ['SD']).parent))
from display_archive import DisplayArchive
from semantic.relay import Relay,PREFIX
from semantic.search_worker import Index
cfg=json.load(open('forward.json'))['inputs']
archive=DisplayArchive(Path(os.environ['REPORT_ROOT']),cfg['display_archive'])
meta=copy.deepcopy(cfg['semantic'])
async def query(r,m,**kw):
 args=dict(date='20261211',mode='search',query='算力' if m=='A' else '电影',generation=meta[m]['generation'])|kw
 scope=dict(type='http',method='GET',query_string=urllib.parse.urlencode(args).encode(),path=PREFIX+m)
 res=[]
 async def send(x):
  if x.get('body'):res.append(json.loads(x['body']))
 await r.handle(scope,None,send)
 return res[0]
async def main(folder):
 meta['socket_dir']=folder
 r=Relay(meta,archive)
 all_ids=set();offsets=set();out={}
 for m in ('A','HK'):
  c=meta[m]
  idx=Index(Path(meta['index_root'])/m/c['day']/c['generation'],m,c['generation'],c['manifest'])
  assert not idx.matrix.flags.writeable
  for row in idx.mapping:
   all_ids.add(row['id']);offsets.add(row['offset'])
  result=await query(r,m)
  assert result['method']=='keyword' and result['market']==m and result['day']==c['day'] and result['items']
  assert not (await query(r,m,date='20261212'))['available']
  assert not (await query(r,m,generation=meta['HK' if m=='A' else 'A']['generation']))['available']
  assert not (await query(r,m,mode='sources'))['available']
  out[m]=len(result['items'])
  c['paragraphs']='0'*64
  assert not (await query(r,m))['available']
  try:Index(idx.root,m,c['generation'],'0'*64)
  except ValueError:pass
  else:raise AssertionError()
 assert len(all_ids)==5289 and offsets==set(range(5289))
 print(json.dumps(dict(uds_unavailable_keyword_rows=out,unique_ids=5289,complete_offsets=True,read_only_vectors=True,wrong_generation_denied=2,wrong_date_denied=2,bad_projection_denied=2,bad_manifest_denied=2)))
with tempfile.TemporaryDirectory(dir=Path.cwd()/'box') as folder:asyncio.run(main(folder))
