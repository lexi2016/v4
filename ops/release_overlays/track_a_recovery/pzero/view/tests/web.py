import httpx,os,hashlib,json
from pathlib import Path
addr=os.environ.get('SOCKET')
c=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=18)
def get(url):
 r=c.get(url);r.raise_for_status();return r.json()
d=Path(os.environ['D'])/'pzero/view'
plan=json.loads((d/'webplan.json').read_bytes())
assert get('/healthz')['status']=='ok'
identity=get('/api/v4/runtime-graph/frontend-build')
assert identity['api_release_id']=='9d04a7edf764' and identity['candidate_commit_sha']==plan['commit']
print('verified',identity['api_release_id'],plan['commit'])
v=get('/api/v4/readonly/a-model-observation?date=20261215')
print(v.keys())
assert v['available'] and v['mode']=='OFFLINE_REPLAY' and v['coverage']==5421
b=v['current_input']
assert b['symbols']==5572 and b['generation']!=v['generation'] and v['groups']['航天发展A']['count'] is None
if not addr:
 r=v['verified_recovery']
 assert r['mode']=='RECOVERY' and len(r['rows'])==5 and not r['stage_selection_eligible']
 print('active recovery',r['regime'],len(r['rows']))
else:
 assert 'verified_recovery' in v and len(v['verified_recovery']['rows'])==5
print('V4 pair',b['symbols'],b['generation'][:16],'historical preview',v['coverage'])
for day in ('20261213','20261214'):
 v=get('/api/v4/readonly/a-model-observation?date='+day)
 assert not v['available'] and 'current_input' not in v and 'verified_recovery' not in v
x=get('/api/v4/research/lane?research_date=20261215')
a=x['stock_research_timeline'];q=x['research_quality_summary']
print('lane',x['research_date'],len(a),len(x['stock_research_daily']),q.get('duplicate_count'),q.get('raw_item_count'),len(x['stock_pool_quarantined']))
assert x['research_date']=='20261215' and len({t['content_fingerprint']for t in a})==len(a)
assert len(a)+q['duplicate_count']==q['raw_item_count'] and q['duplicate_count']>=2599
assert sum(len(t['batch_origins'])for t in a)==q['raw_item_count']
for day in ('20261214','20261215'):
 x=get('/api/v4/research/day?archive_date='+day)
 print(day,x['status'],x['coverage']['ready_slots'],list(x.get('hourly_recovery_inventory',{}).get('verified_slots',{})))
 assert x['archive_date']==day and not x['authoritative'] and x['status']=='NOT_MATERIALIZED'
print('OK original release, dates, dedup, trace, missing formal day, no promotion')

r=get('/api/v4/workbench/stage?date=20261215&stage=STAGE_1445_1500&market=A')
a=r['markets']['A']
stage='STAGE_1445_1500'
source=r['source_index']['stage/'+stage]
assert source['product_publication_id']=='68e6a813700074ac1ea2e99564fcc63186ba870a6896259535d1fece101c16fe'
assert a['source_rows']==a['requested_rows']==340 and a['selected_rows']==10
native=Path(os.environ['H'])/'publications/2026-12-15/stage'/stage/(source['product_publication_id']+'.json')
published=json.loads(native.read_bytes())['payload']['markets']['A']['rows']
assert all([(x['symbol'],x['stage_score']) for x in group]==[(x['symbol'],x['stage_score']) for x in published]for group in (a['rows'],r['rows'],r['unified_rows']))
assert all(x['formal_eligible'] is False and x['recommendation_status']=='WATCH_ONLY' for x in a['rows'])
assert not r['natural_verified'] and not r['buy_gate_updated']
print('close matched Native',a['execution_mode'],len(a['rows']),a['rows'][0]['stage_score'],'source',a['source_evidence'][:4])
assert a['stage_center_comparison']['scores']['002086.SZ']==121.771654
r=get('/api/v4/workbench/stage?date=20261215&stage=STAGE_0930_0935&market=A')
assert 'NATIVE_STAGE_A_DELIVERY_UNCONFIRMED' in r['markets']['A']['cannot_confirm']
print('owner-only provenance preserved')
