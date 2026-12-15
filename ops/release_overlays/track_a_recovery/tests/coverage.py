from pathlib import Path
import json,os,httpx,hashlib
addr=os.getenv('SOCKET')
d=Path(os.environ['D'])
client=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=15)
def get(path):return client.get(path).raise_for_status().json()
assert get('/healthz')['status']=='ok'
f=get('/api/v4/runtime-graph/frontend-build')
assert f['api_release_id']=='9d04a7edf764' and f['candidate_commit_sha']==json.loads((d/'coverage/webplan.json').read_bytes())['commit']
p=get('/api/v4/preselection-pools?date=20261215&limit=200&offset=0')
assert p['market_totals']=={'A':37,'HK':100} and p['input_fingerprint']==json.loads((d/'evidence/connect-observed.json').read_bytes())['d1']
assert get('/api/v4/readonly/a-model-observation?date=20261215')['observation_count']==56
u='/api/v4/research/lane?research_date='
x=get(u+'20261214&publication_id='+p['publication_id'])
print('observed',x.get('registered_hourly_display'),x['cannot_confirm'][:7],x.get('research_quality_summary'),flush=True)
assert x['registered_hourly_display']['archive_sha256']=='d6efd3c7e39da501604eeacf74f727859a6baa136df308767b1a74a1a9821cf4'
assert x['research_date']=='20261214' and x['publication_id']==p['publication_id'] and x['execution_mode']=='RECOVERY'
assert x['daily_archive_status']=='NOT_MATERIALIZED' and all(x[k] is False for k in ['production_allowed','buy_gate_updated','orders_sent'])
a=json.loads(json.loads((Path(os.environ['H'])/'registered_hourly_archives/2026-12-14/2300.json').read_bytes())['archive_raw'])
for key,k,col in [('stock_research_timeline','articles','article_id'),('stock_research_daily','stock_pool','stock_code')]:
 assert [r[col] for r in x[key]]==[r[col] for r in a[k]]
 assert all(r['stage_selection_eligible'] is r['selection_eligible'] is r['formal_eligible'] is False for r in x[key])
 print(key,len(x[key]),'exact order',flush=True)
assert len(x['stock_research_timeline'])==484 and len(x['stock_research_daily'])==307
assert 'registered_hourly_display' not in get(u+'20261215')
assert 'registered_hourly_display' not in get(u+'20261213')
assert client.get(u+'20261214&publication_id='+'0'*64).status_code>=400
m=get('/api/v4/runtime/history-status')
print('peak',m['rss_peak_bytes']/1048576,'history denials',m['protected_open_denials'])
assert m['rss_peak_bytes']<=250*1048576 and m['protected_open_denials']==0
url='/api/v4/readonly/a-panel-coverage?date='
v=get(url+'20261214')
assert v['available'] and v['day']=='20261214' and v['symbols']==5572 and v['quarantined']==270
assert 'corrected_at' not in v and not v['stage_selection_eligible']
for key in ['20261213','20261215','20261214&date=20261215','20260229']:
 assert not get(url+key)['available']
print('coverage',v)
