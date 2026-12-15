import httpx,os,hashlib,json
from pathlib import Path
addr=os.environ.get('SOCKET')
c=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=9)
def get(url):
 r=c.get(url);r.raise_for_status();return r.json()
d=Path(os.environ['D'])/'evening'
plan=json.loads((d/'webplan.json').read_bytes())
assert get('/healthz')['status']=='ok'
identity=get('/api/v4/runtime-graph/frontend-build')
assert identity['api_release_id']=='9d04a7edf764' and identity['candidate_commit_sha']==plan['commit']
r=c.get('/research-panel/display-terms.js')
assert r.status_code==200 and r.content==(d/'distChecked/research-panel/display-terms.js').read_bytes()
x=get('/api/v4/readonly/a-panel-coverage?date=20261215')
assert x['available'] and x['day']=='20261215' and x['basis']=='QFQ_ASOF' and x['symbols']==5572 and x['quarantined']==270 and x['pair']=='9787adcc57e00b0623e514cdf38588483049662caa8c8d24ecc0c20fb28f9312'
assert not get('/api/v4/readonly/a-panel-coverage?date=20261214')['available']
assert get('/api/v4/readonly/a-stage-roster?date=20261215')['available']
print('verified',identity['api_release_id'],plan['commit'],x['generation'],hashlib.sha256(r.content).hexdigest())
base='/api/v4/research/workbench/days/'
path=base+'2026-12-15/daily-numeric'
num=get(path)
assert num==get(base+'2026-12-16/daily-numeric?basis=observation')
assert num['manifest_sha256']=='29008c37d5bbc9f548dd028dc7325214b154ce10659aea44ee4f9843b3e25705'
assert num['product_sha256']=='5152794fbdb72af88f69097e168c409fb7a137379abf8803240d987108b0da12'
assert num['count']==len(num['rows'])==len({r['symbol'] for r in num['rows']})==444 and num['unknown']==401
assert len(num['v192']['symbols'])==36 and num['formal_workbench_available'] is False and num['stage_selection_eligible'] is False
assert len({r['symbol'] for r in num['rows']} & set(num['v192']['symbols']))==5
assert sum(not r['name'] for r in num['rows'])==9
print('numeric',num['status'],num['count'],num['source_date'],num['observation_date'],num['groups'],'V192',len(num['v192']['symbols']),'overlap 5')
for url in [base+'2026-12-14/daily-numeric',base+'2026-12-16/daily-numeric',path+'?revision=bad',path+'?basis=observation',base+'2026-12-19/daily-numeric?basis=observation']:
 assert c.get(url).status_code==404,url
for target in ('20261215','20261216','20261217'):
 out=get('/api/v4/readonly/a-model-observation?date='+target)
 print('five',target,out['available'],out.get('mode'),out.get('current_input',{}).get('symbols'))
 assert out['stage_selection_eligible'] is False and out['orders_sent'] is False
 if target=='20261215':assert out['mode']=='OFFLINE_REPLAY'
 if target=='20261216':assert not out['available'] and out['current_input']['symbols']==5572
 if target=='20261217':assert not out['available'] and not out.get('current_input')
