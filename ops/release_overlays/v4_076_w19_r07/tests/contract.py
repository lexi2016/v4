from pathlib import Path
import httpx,json,os,hashlib,concurrent.futures,time,math
pid=int(Path('new.pid').read_text())
expected=json.loads((Path(os.environ['U'])/'assets/display.receipt.json').read_bytes())
base='http://127.0.0.1:18874'
c=httpx.Client(base_url=base,transport=httpx.HTTPTransport(uds=os.environ['SOCKET']) if os.environ.get('SOCKET') else None,trust_env=False,timeout=20)
def status():
 s=c.get('/api/v4/runtime/history-status').json()
 assert s['pid']==pid and s['protected_open_denials']==0 and s['rss_peak_bytes']<=250*1048576
 return s['rss_peak_bytes']/1048576
def get(path,**kw):return c.get(path,**kw).raise_for_status()
def sha(b):return hashlib.sha256(b).hexdigest()
print('start',pid,status(),flush=True)
runtime=get('/api/v4/runtime-graph/frontend-build').json()
assert runtime['api_release_id']==os.environ['SREL'][:12] and runtime['candidate_commit_sha']==json.loads((Path(os.environ['U'])/'forward.json').read_bytes())['candidate_commit']
card='/api/v4/preselection-pools/top200-card?date='
assert sha(get(card+'20261214').content)=='65e017651464a49fca273984f5deba431850a4b5695478a87080f0dc3fc35b07'
assert get(card+'20261211').json()['available'] is False
u='/api/v4/research/lane'
for a in ('identity','gzip','gzip;q=0'):
 for q in ('research_date=20261211&publication_id='+expected['pin'],):
  r=get(u+'?'+q,headers={'accept-encoding':a})
  assert sha(r.content)==expected['full']['sha256'] and (r.headers.get('content-encoding')=='gzip')==(a=='gzip')
p=u+'/summary?date=20261211&publication_id='+expected['pin']
gen='&generation='+expected['full']['sha256']
assert all(get(p+x).json().get('available') is False for x in ['&offset=1','&offset=20','&publication_id=bad','&date=20261210','&generation=wrong'])
assert get(u+'/summary?date=20261214').json()['available'] is False
assert c.get(u+'?date=20261211&date=20261210').status_code==422
assert get(u+'/evidence?date=20261211&offset=0').json()['available'] is False
first=get(p)
assert len(first.content)<100000 and first.json()['total']==5289
for i in [0,20,5280]:
 page=get(p+gen+'&offset='+str(i)).json()
 assert page['offset']==i and len(page['items'])==min(20,5289-i)
 detail=get(u+'/evidence?date=20261211&offset='+str(i)+'&publication_id='+expected['pin']+gen).json()
 assert detail['item']['stock_code']==page['items'][0]['stock_code']
pool=get('/api/v4/preselection-pools?date=20261214&limit=200&offset=0').json()
groups={g['pool_id']:g for g in pool['pools']}
assert groups['B1-60']['pool_size']==5 and groups['OLD28_R1']['pool_size']==0 and groups['OLD28_R1']['status']=='BLOCKED_NON_R1'
assert all(groups[k]['source_binding']['pit_certified'] is False for k in ('B1-60','OLD28_R1'))
assert pool['market_totals']==dict(A=5,HK=0)
print('strict',pid,status(),len(first.content),flush=True)
ref={r['path']:r['sha256'] for r in map(json.loads,(Path(os.environ['U'])/'reference/evidence/concurrency_latency.jsonl').read_bytes().splitlines())}
urls=list(expected['archive'])
def read(i):
 k=urls[i%4];s=time.monotonic()
 r=get(k,headers={'accept-encoding':'identity'})
 ms=(time.monotonic()-s)*1000
 assert sha(r.content)==ref[k]
 return k,ms
def bulk():
 with c.stream('GET',u+'?date=20261211',headers={'accept-encoding':'identity'}) as res:
  res.raise_for_status();raw=hashlib.sha256()
  for v in res.iter_bytes(65536):
   raw.update(v);time.sleep(.008)
  assert raw.hexdigest()==ref[u+'?date=20261211']
for i in range(4):read(i)
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
 task=executor.submit(bulk)
 measures=list(executor.map(read,range(400)));task.result()
p99={k:sorted(ms for url,ms in measures if url==k)[98] for k in urls}
with c.stream('GET',u+'?date=20261211',headers={'accept-encoding':'identity'}) as r:next(r.iter_bytes())
assert sha(get(u+'?date=20261211').content)==ref[u+'?date=20261211']
Path('evidence/slow.json').write_text(json.dumps(dict(pid=pid,p99=p99,raw=measures,first_bytes=len(first.content),rss=status(),identity=runtime),indent=1))
print('slow',p99,status(),flush=True)
assert max(p99.values())<200
