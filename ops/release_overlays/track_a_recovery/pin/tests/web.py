"""Only GET existing same-day stage publications. Never trigger a job."""
import httpx,os,hashlib,json,math
from pathlib import Path
addr=os.environ.get("SOCKET")
c=httpx.Client(base_url="http://127.0.0.1:18874",transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=15)
def get(url):return c.get(url).raise_for_status().json()
d=Path(os.environ["D"])/"hkStage"; mode=os.environ.get('BASELINE')=='1'
plan=json.loads((d.parent/'pin/webplan.json').read_bytes())
assert get('/healthz')['status']=='ok'
identity=get('/api/v4/runtime-graph/frontend-build')
assert identity['api_release_id']=='9d04a7edf764' and identity["candidate_commit_sha"]==plan["base" if mode else "commit"]
day=os.environ['CHECK_DAY']
assert len(day)==8 and day.isdigit()
scope=get('/api/v4/preselection-pools?date='+day+'&limit=200&offset=0')
assert scope['market_totals']==dict(A=340,HK=100)
h=lambda r:hashlib.sha256(json.dumps(r,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
covered=[]
for st in ['0925','0930_0935','0935_0940','0940_0945','0945_1030']:
 url='/api/v4/workbench/stage?date='+day+'&stage=STAGE_'+st+'&limit=50'
 plain=get(url)
 pin=plain['publication_id']
 assert len(pin)==64
 x=get(url+'&owner_live=true&publication_id='+pin)
 assert x['publication_id']==pin
 historical=get(url+'&publication_id='+pin)
 assert not any('display_alias' in r for r in historical.get('unified_rows',[]))
 assert [r.get('display_alias') for r in plain['unified_rows']]==[r.get('display_alias') for r in x['unified_rows']]
 print(st,'active owner pin',pin[:12],'plain parity, non-opt-in isolated')
 assert x['trade_date']==day and x['stage_id']=='STAGE_'+st
 hk=x['markets']['HK']; rows=hk['rows']
 assert len(rows)==10 and all(not r['formal_eligible'] and not r['orders_sent'] and not r['production_allowed'] for r in rows)
 def pin(r):return (r['symbol'],r['rank'],r.get('stage_score'),r.get('stage_rtdata_score'),r.get('current_change_pct'))
 obj=[h([pin(r) for r in rows]),h([pin(r) for r in x['markets']['A']['rows']])]
 chk=d/'evidence'/('frozen-'+st+'.json')
 if mode:
  with chk.open('x') as f:json.dump(obj,f)
 else:assert obj==json.loads(chk.read_bytes())
 if st=='0945_1030':
  assert hk['source_rows']==62 and all(r['stage_window_complete'] is False and not r.get('hk_window_change_pct') and r.get('pct_chg')==r['current_change_pct'] for r in rows)
  assert sum(r.get('stage_rtdata_score')==41 for r in rows)==8
 elif st!='0925' and not mode:
  for r in rows:
   assert math.isfinite(r['hk_day_change_pct']) and abs(r['hk_window_change_pct']-r['current_change_pct'])<0.0001,(r["symbol"],r.keys())
  if st=='0935_0940':
   z=next(r for r in rows if r['symbol']=='00604.HK')
   assert round(z['hk_day_change_pct'],2)==6.02 and round(z['hk_window_change_pct'],2)==-2.22
 a=x['markets']['A']
 if st=='0925':
  print(a.get("cannot_confirm"),a.get("auction_diagnostic_sha256"))
  assert not a['rows'] and a['auction_diagnostic_sha256']=='04e23903cb945863ee59f00f69ca12df123f60c95713967f4ae8559b61aacb4e'
  assert {'AUCTION_BLIND_FAIL_CLOSED','AUCTION_FINAL_PROVIDER_EXHAUSTED'}<=set(a['cannot_confirm'])
 else:
  u=[r for r in x['unified_rows'] if r['market']=='A']
  assert len(a['rows'])==len(u)==10
  assert all('display_alias' not in r for r in rows)
  for r,t in zip(a['rows'],u,strict=True):
   assert (r['symbol'],r.get('display_alias'))==(t['symbol'],t.get('display_alias'))
   alias=r.get('display_alias')
   if alias:
    assert alias['target_date']==day and alias['display_only'] is True and len(alias['sha256'])==64
    assert alias['source'] in ('研究池','五池观察') and not r.get('name') and r.get("formal_eligible") is False
    covered.append((r['symbol'],alias['source']))
   if r['symbol']=='300895.SZ':assert alias and alias['name']=='铜牛信息'
  print(st,'missing',[r['symbol'] for r in u if not r.get('display_alias')])
 print(st,len(rows),sum('hk_window_change_pct' in v for v in rows),obj[0][:12],obj[1][:12],flush=True)
print('Web release, 340/100, market separation and historical ranks verified',flush=True)

print('display-only',len(covered),len(set(covered)))
assert len(covered)==39 and len(set(covered))==31
