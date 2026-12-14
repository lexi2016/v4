"""Exercise only locally archived files under a policy that denies all legacy sources."""
import json,os,sys,csv,collections
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,os.environ['X']+'/r16_v4_core')
from v4_core.api import wechat_observation as w
d='20261215'
doc=w.project(d)
assert doc['target']==d and doc['article_date']=='20261214' and doc['receipt_sha256']=='b3729ef7de792a19d3c810b4c5f6fbb7532138d3d461c451cfd5a33147f7e933'
assert doc['evidence_sha256']=='3579bdbc876881d236865ff5b514a584ffe7ca3d055eacfee40bad6c393c6303'
assert [x['symbol'] for x in doc['items']]==['601633.SH','603166.SH','688795.SH']
assert not any(v['trade_signal'] or v['stage_selection_eligible'] for v in doc['items'])
base=Path(os.environ['WE'])
prior=list(csv.DictReader((base/'performance_20261214_all_listings.csv').read_text(encoding='utf-8-sig').splitlines()))
assert len(prior)==len({(i['market'],i['code']) for i in prior})==44
for row in prior:
 assert not any(row[name] for name in ('pre_close','close','previous_trade_date','pct_chg','currency','basis','rank'))
obs=collections.Counter(i['market'] for i in prior if i['observed_pre_close_unverified'] and i['observed_close_unverified'])
assert obs=={'A':21,'HK':20}
print('prior observed',dict(obs),'formal 0/44, no ranks. Missing pairs',[(i['market'],i['code']) for i in prior if not (i['observed_pre_close_unverified'] and i['observed_close_unverified'])])
original=w.read
for field,value in [('target','20261214'),('orders_sent',True),('bad_code','02333.HK'),('digest','f'*64),('missing',None)]:
 def fail(path,*a,**kw):
  if path.name=='pending_sync.json':
   p=json.loads(original(path,*a,**kw))
   if field=='bad_code':p['pending'][0]['code']=value
   elif field=='digest':p['files']['summary.json']=value
   elif field=='missing':raise FileNotFoundError()
   else:p[field]=value
   return json.dumps(p).encode()
  return original(path,*a,**kw)
 with patch.object(w,'read',fail):
  try:w.project(d)
  except (ValueError,FileNotFoundError):pass
  else:raise AssertionError(field)
for day in ('../foo','20261216','20261213','20260231'):
 try:w.project(day)
 except (ValueError,FileNotFoundError):pass
 else:raise AssertionError(day)
print('package+7 SHA, 3 watch-only, source links, wrong day, unsafe flags, tamper and missing rejection OK')
