from pathlib import Path
import os,hashlib,json,httpx
addr=os.getenv('SOCKET');b=Path(os.environ['B'])
c=httpx.Client(base_url='http://127.0.0.1:18874',trust_env=False,transport=httpx.HTTPTransport(uds=addr) if addr else None,timeout=7)
def get(url):
 r=c.get(url);r.raise_for_status();return r.json()
assert get('/healthz')['status']=='ok'
identity=get('/api/v4/runtime-graph/frontend-build')
assert identity['api_release_id']=='9d04a7edf764' and identity['candidate_commit_sha']==json.loads((b/'webplan.json').read_bytes())['commit']
for name in ('display-terms.js','workbench-host/dot/shell/workbench.local.mjs'):
 r=c.get('/research-panel/'+name)
 assert r.status_code==200 and r.content==(b/'staticChecked/panel'/name).read_bytes(),(name,r.status_code)
for day,n in [('20261215',340),('20261216',367)]:
 v=get('/api/v4/readonly/a-stage-roster?date='+day)
 assert v['available'] and v['day']==day and len(v['rows'])==n and not v['stage_selection_eligible']
 if n==367:assert any(x['symbol']=='302132.SZ' and x['name']=='中航成飞' for x in v['rows'])
 print(day,n,sum(bool(x['name']) for x in v['rows']),v['roster_sha256'])
url='/api/v4/research/workbench/days/'
for s,t,n,k in [('2026-12-15','2026-12-16',444,36),('2026-12-16','2026-12-17',420,19)]:
 a=get(url+t+'/daily-numeric?basis=observation')
 assert a==get(url+s+'/daily-numeric')
 assert a['source_date']==s and a['observation_date']==t and a['count']==len(a['rows'])==n and len(a['v192']['symbols'])==k
 assert a['formal_workbench_available'] is False and a['orders_sent'] is False and a['stage_selection_eligible'] is False
 print(s,t,n,k,a['manifest_sha256'],a['historical_pair'])
assert c.get(url+'2026-12-16/daily-numeric?basis=bad').status_code==404
assert c.get(url+'2026-12-18/daily-numeric?basis=observation').status_code==404
assert get('/api/v4/readonly/a-panel-coverage?date=20261215')['available'] is False
print('OK',identity['api_release_id'])
