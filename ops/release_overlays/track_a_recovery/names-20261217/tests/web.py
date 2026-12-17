from pathlib import Path
import os,hashlib,json,httpx
addr=os.getenv('SOCKET');b=Path(os.environ['B'])
c=httpx.Client(base_url='http://127.0.0.1:18874',trust_env=False,transport=httpx.HTTPTransport(uds=addr) if addr else None,timeout=7)
def get(url):
 r=c.get(url);r.raise_for_status();return r.json()
assert get('/healthz')['status']=='ok'
identity=get('/api/v4/runtime-graph/frontend-build')
assert identity['api_release_id']=='9d04a7edf764' and identity['candidate_commit_sha']==json.loads((b/'webplan.json').read_bytes())['commit']
for day,n in [('20261215',340),('20261216',367),('20261217',281)]:
 data=get('/api/v4/readonly/a-stage-roster?date='+day)
 assert data['available'] and day==data['day'] and data['display_only'] and len(data['rows'])==n and data['market']=='A'
 assert not any(data[k] for k in ('production_allowed','buy_gate_updated','orders_sent','stage_selection_eligible'))
 names={r['symbol']:r['name'] for r in data['rows']}
 print(day,len(names),sum(bool(v) for v in names.values()),data['roster_sha256'],data.get('opening_name_sha256'),flush=True)
 if day=='20261216':assert names['302132.SZ']=='中航成飞'
assert data['roster_sha256']=='92033e8ffeaaab0faab005f8935b342148484f091a6d2c9488e41dee569590f1'
assert data['opening_name_sha256']=='3ae673a6281a0e13e8bcc7eefb8cc004876388b1010ccd7d5a9694f3c4671a83'
assert all(names['A.'+k] is None for k in ('159922','560010','588080'))
assert names['002708.SZ']=='光洋股份' and names['688209.SH']=='英集芯' and names['603666.SH']=='亿嘉和' and names['301252.SZ']=='同星科技'
for stage in ('0930_0935','0935_0940','0940_0945'):
 w=get('/api/v4/workbench/stage?date=20261217&stage=STAGE_'+stage+'&market=A_SHARE&limit=10')
 assert w['trade_date']=='20261217' and w['stage_id']=='STAGE_'+stage
 assert len(w['rows'])==10 and all(names[r['symbol']] for r in w['rows'])
 print(stage,len(w['rows']),names[w['rows'][0]['symbol']],hashlib.sha256(json.dumps(w['rows'],sort_keys=True).encode()).hexdigest())
print('identity',identity['api_release_id'],identity['candidate_commit_sha'])
