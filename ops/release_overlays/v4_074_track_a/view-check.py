import os,time,sys,subprocess,json,hashlib
from pathlib import Path
import httpx
pid=int(sys.argv[1])
uds=sys.argv[2] if len(sys.argv)>2 else None
T=httpx.HTTPTransport(uds=uds) if uds else httpx.HTTPTransport(trust_env=False)
url='http://127.0.0.1:18874'
def rss():
 return int(subprocess.check_output(['ps','-p',str(pid),'-o','rss=']).strip())/1024
codes=['300745.SZ','603933.SH','603048.SH','605580.SH','603331.SH']
names=['欣锐科技','睿能科技','浙江黎明','恒盛能源','百达精工']
with httpx.Client(base_url=url,transport=T,timeout=15,trust_env=False) as c:
 def read(p):
  r=c.get(p);r.raise_for_status();return r.json()
 for n in range(3):
  st=read('/api/v4/runtime/history-status')
  assert st['pid']==pid and st['protected_open_denials']==0
  assert c.get('/openapi.json').status_code==200
  a=read('/api/v4/preselection-pools?date=20261214&limit=200')
  assert a['market_totals']['A']==5 and a['market_totals']['HK']==0 and a['status']=='PARTIAL_WITH_ROWS'
  g={x['pool_id']:x for x in a['pools']}; b=g['B1-60'];o=g['OLD28_R1']
  assert [r['symbol'] for r in b['rows']]==codes==[r['symbol'] for r in a['a_all_pool_rows']]
  assert [r['display_name'] for r in b['rows']]==names
  assert o['status']=='BLOCKED_NON_R1' and not o['rows'] and o['pool_size']==0
  assert all(i['source_binding']['pit_certified'] is False and i['source_binding']['natural_slot'] is False for i in [b,o])
  assert all(r['stage_selection_eligible'] is False for r in b['rows'])
  assert [r['symbol'] for k in (0,2,4) for r in read('/api/v4/preselection-pools?date=20261214&limit=2&offset='+str(k))['a_all_pool_rows']]==codes
  for other in ['20261211','20261215']:
   data=read('/api/v4/preselection-pools?date='+other+'&limit=5')
   assert all(i['pool_id'] not in ('B1-60','OLD28_R1') for i in data['pools'])
   if other=='20261211':
    assert data['market_totals']=={'A':498,'HK':100} and data['input_fingerprint']=='7b8432272e2a62cf6ec64f4b5a4f6a977df479049e9c01432df2877230a78764'
  if not n:print(json.dumps(dict(symbols=codes,names=names,group=o['status'],totals=a['market_totals'],pit_certified=False,coverage=a.get('subpool_coverage_summary')),ensure_ascii=False))
  time.sleep(2)
  st=read('/api/v4/runtime/history-status')
  assert st['pid']==pid and st['protected_open_denials']==0
  steady=rss();peak=st['rss_peak_bytes']/1048576
  print('PASS round',n+1,pid,steady,peak,flush=True)
  assert steady<=220 and peak<=250
