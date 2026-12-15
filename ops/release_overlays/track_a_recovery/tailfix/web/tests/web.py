import httpx,os,hashlib,json
from pathlib import Path
addr=os.environ.get('SOCKET')
c=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=18)
def get(url):
 r=c.get(url);r.raise_for_status();return r.json()
d=Path(os.environ['D'])/'tailfix/web'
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
v=get('/api/v4/readonly/a-stage-roster?date=20261215')
assert v['day']=='20261215' and v['source_day']=='2026-12-14' and v['stage_selection_eligible'] is False
rows=v["rows"]
print('roster',len(rows),'names',sum(bool(i['name'])for i in rows),v['roster_sha256'])
assert len({i['symbol'] for i in rows})==340
if not addr:
 assert all(i['name'] for i in rows)
 assert next(i['name']for i in rows if i['symbol']=='920627.BJ')=='力王股份'
 assert a['rows'][4]['display_alias']['name']=='力王股份'
for stamp in ['20261213','20260230','20261215&date=20261214']:
 assert not get('/api/v4/readonly/a-stage-roster?date='+stamp)['available']
v=get('/api/v4/research/day?archive_date=20261214')
h=v['hourly_recovery_inventory']
print('hours',len(h['verified_slots']),h['missing_slots'],h['source_rows'],h['exact_rows'],h['unique_evidence'],h['symbols'])
assert h['archive_date']=='20261214' and h['missing_slots']==['1500'] and not h['authoritative'] and h['exact_rows']>=h['unique_evidence']>0
assert h['publication_id']==v['publication_id'] and not v['authoritative']
v=get('/api/v4/research/workbench/days/2026-12-14')
assert v['status']=='PARTIAL' and not v['formal_workbench_available'] and v['observation_date']=='2026-12-15'
assert v['observation_roster']['rows']==rows
assert c.get('/api/v4/research/workbench/days/2026-12-14?revision='+'0'*64).status_code==404
print('workbench verified observation only. Bad revision rejected.')
for day in ['20261214','20261215']:
 r=c.get('/api/v4/readonly/cross-line-board?date='+day);o=r.json()
 if day=='20261214':assert o['trade_date']=='2026-12-14' and len(r.content)==87096
 else:assert o['day']=='2026-12-15' and o['available'] is False and o['reason']=='NO_APPROVED_RECEIPT'
 print(day,len(r.content),o.get('reason','verified'))
assert c.get('/api/v4/readonly/cross-line-board?date=20260230').status_code==400
print('date and safety checks passed')
