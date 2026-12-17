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
 assert [r['symbol'] for r in w['rows']]==json.loads((b/'evidence/stage-base.json').read_bytes())[stage] and all(names[r['symbol']] for r in w['rows'])
 print(stage,len(w['rows']),names[w['rows'][0]['symbol']],hashlib.sha256(json.dumps(w['rows'],sort_keys=True).encode()).hexdigest())
print('identity',identity['api_release_id'],identity['candidate_commit_sha'])

url='/api/v4/research/workbench/days/'
assert c.get('/research-panel/display-terms.js').content==(b/'staticChecked/panel/display-terms.js').read_bytes()
for key in ['2026-12-17','2026-12-18']:
 q=get(url+key+'/research-groups')
 print(key,[(k,len(v['rows'])) for k,v in q['groups'].items()])
 assert q['target']==key.replace('-','') and not q['stage_selection_eligible']
 if key=='2026-12-17':assert len(q['groups']['dual']['rows'])==5
 if not addr:
  assert len(q['groups']['qgqm']['rows'])==(11 if key=='2026-12-17' else 2)
  if key=='2026-12-17':assert len(q['groups']['htfz']['rows'])==20
assert get(url+'2026-12-17/daily-numeric')['count']==495
for day,code,close in [('2026-12-17','000037.SZ',7.76),('2026-12-16','002077.SZ',14.17),('2026-12-17','603983.SH',28.75)]:
 x=get(url+day+'/research-stock/'+code)
 assert x['symbol']==code and x['close']==close and x['source']==day and not x['stage_selection_eligible']
 print(day,code,close)
for path in ['2026-12-17/research-stock/00001.HK','2026-12-17/research-stock/000037.SZ?fake=1','2026-12-19/research-groups','2026-12-18/research-stock/000037.SZ']:
 assert c.get(url+path).status_code==404,path
