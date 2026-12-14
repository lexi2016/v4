from pathlib import Path
import sys,json,hashlib,datetime,collections,httpx,re
def getdata(file):return json.loads(Path(file).read_bytes())
f=getdata('evidence/'+sys.argv[1]+'.json')
prior=getdata('evidence/pre0100.json')
date=f['date'].replace('-','')
assert __debug__ and date=='20261215'
assert re.fullmatch('[a-f0-9]{64}',f['composite'])
with httpx.Client(base_url='http://127.0.0.1:18874',trust_env=False,timeout=8) as c:
 def get(route):
  r=c.get(route);assert r.status_code==200;return r.json()
 h=get('/healthz')
 p=get('/api/v4/preselection-pools?date='+date+'&limit=200&offset=0')
 t=get('/api/v4/tasks/status?date='+date)
assert p['publication_id']==t['publication_id']==f['composite']
assert p['selected_date']==t['business_date']==p['trade_date']==date
for x in [t,p]:
 assert x['RESEARCH_ONLY'] and all(x[k] is False for k in ['production_allowed','buy_gate_updated','orders_sent'])
assert p['market_totals']=={'A':37,'HK':100}
rows=p['unified_rows']
assert len(rows)==len(set((v['market'],v['symbol']) for v in rows))==137
assert collections.Counter(v['market'] for v in rows)==p['market_totals']
for v in rows:
 assert v['trade_date']==v['target_date']==date
 assert re.fullmatch(r'[0-9]{6}\.(SZ|SH|BJ)' if v['market']=='A' else r'[0-9]{5}\.HK',v['symbol'])
sources={}
for mr in f['changes'][-2:]:
 m=mr['market']
 assert mr['publication_id']==p['input_fingerprint']
 api,=[i for i in p['pools'] if i['market']==m and i.get('source_binding')]
 assert api['source_binding']==next(iter(mr['sources'].values()))==next(iter(next(r for r in prior['changes'][-2:] if r['market']==m)['sources'].values()))
 sources[m]=api['source_binding']['source_sha256']
plan=t['native_plan']
print(json.dumps(dict(observed_at=datetime.datetime.now().astimezone().isoformat(),health=h,trade_date=date,publication=f['composite'],d1=p['input_fingerprint'],sources=sources,totals=p['market_totals'],ordered_symbols_sha256=hashlib.sha256('\n'.join(v['symbol'] for v in rows).encode()).hexdigest(),pool_status=p['status'],plan_status=plan['status'],plan_ledger_matches=bool(plan.get('ledger_sha256')==f['plan_sha']),attempts=plan.get('recorded_attempt_count'),source_binding_equal=True,go=False),indent=2))
if sys.argv[1]=='real0100':
 Path('tests/observed.cjs').write_text(Path('tests/combined.cjs').read_text().replace('4b0e120495c6',f['composite'][:12]))
