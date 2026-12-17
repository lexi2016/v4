from urllib.request import urlopen
from collections import Counter
import time, json
def fetch(path):
 with urlopen('http://127.0.0.1:18874/api/v4/'+path,timeout=10) as f:return json.load(f)
day='2026-12-17';base='research/workbench/days/'
for date in [day,'2026-12-18']:
 data=fetch(base+date+'/research-groups')
 target=date.replace('-','')
 assert data['target']==target and not data['stage_selection_eligible']
 source=data['source'];sd=source[:4]+'-'+source[4:6]+'-'+source[6:]
 groups={k:[r['symbol'] for r in v['rows']] for k,v in data['groups'].items()}
 pool=fetch('preselection-pools?date='+target+'&limit=200&offset=0')
 v192=next(p for p in pool['pools'] if p['pool_id']=='a_d1_premarket_pool')
 if v192['source_binding']['role']=='A_SHARE_V192_PREMARKET_POOL_V3':
  assert v192['source_binding']['signal_date']==sd and all(r['target_date']==target and r['signal_date']==source and r['market']=='A' for r in v192['rows'])
  assert v192['complete'] and v192['pool_size']==len(v192['rows'])==50 and v192['red_quarantine_count']==1
  groups['v192']=[r['symbol'] for r in v192['rows']]
 else:
  assert v192['source_binding']['target_date']==target and v192['source_binding']['signal_date']==source
  groups['v192']=[r['ts_code'] for r in v192['rows']]
 counts=Counter(s for rows in groups.values() for s in set(rows))
 print(sd,date,{k:len(set(v)) for k,v in groups.items()},'unique',len(counts),'multi',sum(c>1 for c in counts.values()),'mode',pool['execution_mode'])
 errors=[];hits=0
 for symbol in sorted(counts):
  try:row=fetch(base+sd+'/research-stock/'+symbol)
  except OSError as exc:errors.append((symbol,str(exc)));continue
  assert row['symbol']==symbol and row['source']==sd and not row['stage_selection_eligible'] and not row['orders_sent'] and row['close']>0
  hits+=1;time.sleep(.04)
 print('same day prices',hits,'unconfirmed',errors)
