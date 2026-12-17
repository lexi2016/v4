import json,sys
from pathlib import Path
r=list(map(json.loads,Path(sys.argv[1]).read_text().splitlines()))
assert len(r)==12
assert [v['key'] for v in r]==['v192','dual','htfz','qgqm','qgqm','numeric','qgqm','dual','v192','v192','','v192']
assert all(v['visible']>0 and v['missing']==0 for v in r)
assert r[0]['opts']==['192 选股 · 19 只','双核选股 · 5 只','航天发展选股 · 20 只','千股千面选股 · 11 只']
assert r[5]['opts'][0]=='192 选股 · 50 只' and r[5]['opts'][-1]=='收盘数值候选 · 495 只'
assert [v.get('code') for v in r[:7]]==['000676.SZ','300745.SZ','603988.SH','002077.SZ','603501.SH','000037.SZ','688820.SH']
assert r[7].get('code') is None and r[9].get('code')=='000676.SZ' and r[10].get('code') is None and r[11]['code']==r[0]['code']
assert '白线' in r[5]['stock'] and '7.76' in r[5]['stock'] and '142.94' in r[6]['stock']
print('12 checks passed, first and last observation, each group, paging, search, close, absent source, date isolation')
