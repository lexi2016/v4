import os,hashlib,json,httpx
from pathlib import Path
addr=os.getenv('SOCKET')
client=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=7)
def get(url):return client.get(url).raise_for_status()
assert get('/healthz').json()['status']=='ok'
info=get('/api/v4/runtime-graph/frontend-build').json()
assert info['api_release_id']=='9d04a7edf764'
assert info['candidate_commit_sha']==json.loads((Path(os.environ['D'])/'five/webplan.json').read_bytes())['commit']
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

w='/api/v4/readonly/wechat-research?date='
ob=get(w+'20261215').json()
assert ob['available'] and ob['receipt_sha256']=='b3729ef7de792a19d3c810b4c5f6fbb7532138d3d461c451cfd5a33147f7e933'
assert ob['target']=='20261215' and ob['article_date']=='20261214'
assert [i['symbol'] for i in ob['items']]==['601633.SH','603166.SH','688795.SH']
assert all(i['market']=='A' and i['stage_selection_eligible'] is False and i['trade_signal'] is False for i in ob['items'])
pool=next(i for i in p['pools'] if i['pool_id']=='wechat_public_account_v3_preselect')
assert pool['pool_size']==0 and pool['status']=='CANNOT_CONFIRM'
for wrong in ['20261215&date=20261215','20261213','20261216','20260230','20261215&path=bad']:
 assert get(w+wrong).json()['available'] is False
groups=get('/api/v4/research/semantic/A?date=20261211&mode=topics').json()
assert groups['available'] and groups['guarded'] and groups['total']==groups['topics']==664 and groups['parts']==666
print('WeChat observation 3, formal 0, A 37, HK 100. Guarded 664 topics. Negative gates 5/5.')

w='/api/v4/readonly/a-model-observation?date='
obs=get(w+'20261215').json()
assert obs['market']=='A' and obs['stage_selection_eligible'] is False and obs['observation_count']==56 and obs['no_st_count']==53
assert obs['groups']['航天发展A']['count'] is None and obs['groups']['OLD28_R1']['regime']=='R2' and obs['groups']['真193']['strict']==[]
for x in ('20261216','20261214','20261215&date=20261215','../../bad'):
 assert get(w+x).json()['available'] is False
print('isolated API 5 groups 4 computed, partial preview 56/53, wrong date and duplicate parameter rejected')
