from pathlib import Path
import os,hashlib,json,httpx
addr=os.getenv('SOCKET');b=Path(os.environ['B'])
c=httpx.Client(base_url='http://127.0.0.1:18874',trust_env=False,transport=httpx.HTTPTransport(uds=addr) if addr else None,timeout=7)
def get(url):
 r=c.get(url);r.raise_for_status();return r.json()
assert get('/healthz')['status']=='ok'
identity=get('/api/v4/runtime-graph/frontend-build')
assert identity['api_release_id']=='9d04a7edf764' and identity['candidate_commit_sha']==json.loads((b/'webplan.json').read_bytes())['commit']
raw=(b/'evidence/observation.json').read_bytes()
hashval=hashlib.sha256(raw).hexdigest()
r=c.get('/assets/opening-review-'+hashval+'.json')
print('asset',r.status_code,len(r.content),hashval,flush=True)
assert r.status_code==200 and r.content==raw
for stage in ['STAGE_0925','STAGE_0930_0935']:
 w=get('/api/v4/workbench/stage?date=20261217&stage='+stage+'&market=A_SHARE&limit=10')
 print(stage,w['status'],w.get('publication_id'),flush=True)
 assert w['trade_date']=='20261217' and w['stage_id']==stage and w['status']==('CANNOT_CONFIRM' if stage=='STAGE_0925' else 'PARTIAL_WITH_ROWS')
print('verified identity',identity['api_release_id'],identity['candidate_commit_sha'])
