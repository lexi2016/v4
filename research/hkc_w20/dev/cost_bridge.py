"""Pathwise accounting from two pinned DEV ledgers. No fresh simulation."""
import os, csv, io, json, hashlib, sys
from collections import Counter
from pathlib import Path
sys.path.insert(0,str(Path(os.environ['B'])/'src'))
from market import gross,charges,slide
pins={'fills':'ee2a7653ec6c8171e6165bc6eca84310aeb24e39de20f4a1b23d210a928acaab','daily':'c282ad91e25117e7c59196e56ceff139384fbb689b545b2d957456aaf0ce214f'}
def read(key):
    buf=(Path(os.environ['W'])/'dev/stats'/(key+'.csv')).read_bytes()
    assert hashlib.sha256(buf).hexdigest()==pins[key]
    return [r for r in csv.DictReader(io.StringIO(buf.decode())) if r['tag']=='C']
d,f=read('daily'),read('fills')
result={}
for k in [1,5]:
    a=Counter()
    days=[r for r in d if int(r['ticks'])==k]
    assert len(days)==903 and all('2018'<=x['date'][:4]<='2021' and not int(x['residual']) for x in days)
    for r in f:
        if int(r['ticks'])!=k:continue
        q=int(r['shares']);op=float(r['op']);side=r['side'];g=int(r['gross'])
        date=days[int(r['t'])]['date'];px=slide(op,k if side=='B' else -k,date,'HIST')
        assert g==gross(q,px)
        fees=charges(date,g,'HIST')
        assert tuple(int(r[x]) for x in 'stamp sfc af trade tariff settlement commission flat'.split())==fees
        for field,value in [('gross',g),('stamp',fees[0]),('commission',fees[6]),('other',sum(fees)-fees[0]-fees[6]),('slip',abs(g-gross(q,op)))]:
            a[field]+=value
            a[side+'_'+field]+=value
        a[side]+=1
        a['slip_below10' if op<10 else 'slip_ge10']+=abs(g-gross(q,op))
    a['carry']=sum(int(r['carry']) for r in days)
    a['net']=int(days[-1]['nav'])-100000000
    a['friction']=sum(a[x] for x in ['slip','commission','stamp','other','carry'])
    a['pre_cost_on_actual_path']=a['net']+a['friction']
    a['annual_turnover']=a['gross']*.5/(sum(int(r['nav']) for r in days)/903)*365.25/1457
    result[k]=dict(a)
delta={x:result[5][x]-result[1][x] for x in result[1]}
gap=-delta['net']
assert gap==delta['friction']-delta['pre_cost_on_actual_path']
doc=dict(units='HK cents except B/S counts and annual_turnover ratio',pins=pins,result=result,delta5minus1=delta,net_gap=gap)
Path('bridge.json').write_text(json.dumps(doc,indent=2))
print(doc)
