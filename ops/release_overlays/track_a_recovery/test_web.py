import os,hashlib,json,httpx
from pathlib import Path
addr=os.getenv('SOCKET')
client=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=7)
def get(url):return client.get(url).raise_for_status()
assert get('/healthz').json()['status']=='ok'
info=get('/api/v4/runtime-graph/frontend-build').json()
assert info['api_release_id']=='9d04a7edf764'
assert info['candidate_commit_sha']==json.loads((Path(os.environ['D'])/'webplan.json').read_bytes())['commit']
p=get('/api/v4/preselection-pools?date=20261215&limit=200&offset=0').json()
assert p['trade_date']==p['selected_date']=='20261215' and p['market_totals']=={'A':37,'HK':100}
assert all(p[k] is False for k in ('orders_sent','buy_gate_updated','production_allowed'))
print('release',info['api_release_id'],p['market_totals'],flush=True)
board='/api/v4/readonly/cross-line-board'
r=get(board)
assert hashlib.sha256(r.content).hexdigest()==r.headers['x-source-sha256']=='825200bfdf9bab6fa0646aaada879452211beefad1aa785bd27ebe9deda9628e'
assert len(r.content)==87096 and r.json()['trade_date']=='2026-12-14'
assert client.get(board+'?date=20261215').status_code>=400
print('board',len(r.content),len(r.json()['task_breakdown']),flush=True)
card='/api/v4/preselection-pools/top200-card?date='
assert hashlib.sha256(get(card+'20261214').content).hexdigest()=='65e017651464a49fca273984f5deba431850a4b5695478a87080f0dc3fc35b07'
assert get(card+'20261215').json()['available'] is False
catalog=get('/api/v4/research/semantic/catalog').json()
s=get('/api/v4/research/lane/summary?date=20261211&publication_id='+catalog['pin']).json()
assert s.get('total')==5289
print('archived report mentions',s['total'])
t=get('/api/v4/runtime/history-status').json()
assert t['rss_peak_bytes']<=250*1048576 and t['protected_open_denials']==0
print('peak',t['rss_peak_bytes']/1048576)
