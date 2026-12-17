import json,sys
from pathlib import Path
r=list(map(json.loads,Path(sys.argv[1]).read_text().splitlines()))
assert len(r)==15
assert [v['key'] for v in r]==['v192','dual','htfz','qgqm','qgqm','numeric','qgqm','dual','htfz','v192','v192','v192','v192','','v192']
assert all(v['visible']>0 and v['missing']==0 for v in r)
assert r[0]['opts']==['192 选股 · 19 只','双核选股 · 5 只','航天发展选股 · 20 只','千股千面选股 · 11 只']
assert r[5]['opts'][0]=='192 选股 · 50 只' and r[5]['opts'][-1]=='收盘数值候选 · 495 只'
assert [v.get('code') for v in r[:7]]==['000676.SZ','300745.SZ','603988.SH','002077.SZ','603501.SH','000037.SZ','688820.SH']
assert r[7]['code']=='300745.SZ' and r[8]['code']=='002060.SZ'
assert r[12].get('code')=='000676.SZ' and r[13].get('code') is None and r[14]['code']==r[0]['code']
assert r[9]['code']=='000678.SZ' and r[10]['code']=='300767.SZ' and '192 红色隔离' in r[10]['stock']
for v in [r[7],r[8]]:
 assert '人工恢复' in v['stock'] and '2026-12-18' in v['source']
 assert v['opts'][1:3]==['双核选股 · 5 只','航天发展选股 · 20 只']
assert '白线' in r[5]['stock'] and '7.76' in r[5]['stock'] and '142.94' in r[6]['stock']
print('15 checks passed, first and last observation, each group, paging, search, close, absent source, date isolation')
