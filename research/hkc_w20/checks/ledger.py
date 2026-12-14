"""Standalone second accounting pass. No simulation, market imports or strategy calls."""
from collections import defaultdict,Counter
import csv,json,sys
from decimal import Decimal,ROUND_HALF_UP
from pathlib import Path
if not __debug__:raise RuntimeError("validation requires assertions")

def audit(root,account_count=10):
    assert __debug__
    def records(file):
        with (root/(file+'.csv')).open() as h:
            for row in csv.DictReader(h):
                yield (row['tag'],int(row['ticks']),int(row['t'])),row
    fills=defaultdict(list)
    marks=defaultdict(dict)
    for key,r in records('fills'):fills[key].append(r)
    for key,r in records('marks'):
        assert r['code'] not in marks[key]
        marks[key][r['code']]=(int(r['shares']),Decimal(r['mark']))
    books={}
    for key,r in records('daily'):
        tag,k,t=key
        book=books.setdefault((tag,k),dict(tag=tag,ticks=k,n=0,cash=100000000,due=Counter(),qty=Counter(),
            max_cents={x:0 for x in ['cash','rec','mv','nav']}))
        assert book['n']==t and '2018'<=r['date']<'2022'
        book['n']+=1
        outstanding=book['due']
        qty=book['qty']
        cash=book['cash']+outstanding.pop(t,0)-int(r['carry'])
        for f in fills.pop(key,[]):
            symbol=f['code']
            assert symbol.startswith('HK.') and f['side'] in ('B','S')
            buy=f['side']=='B'
            n=int(f['shares'])
            assert n>0 and int(f['issued'])<t and int(f['due'])==(t if buy else t+2)
            gross=round_cent(n,Decimal(f['px']))
            fees=sum(int(f[j]) for j in 'stamp sfc af trade tariff settlement commission flat'.split())
            net=(-gross if buy else gross)-fees
            assert gross==int(f['gross']) and net==int(f['net'])
            qty[symbol]+=n if buy else -n
            assert qty[symbol]>=0
            if buy:cash+=net
            else:outstanding[t+2]+=net
        prices=marks.pop(key,{})
        assert {c:q for c,q in qty.items() if q}=={c:q for c,(q,_) in prices.items()}
        mv=sum(round_cent(n,price) for n,price in prices.values())
        rec=sum(outstanding.values())
        for col,x in dict(cash=cash,rec=rec,mv=mv,nav=mv+cash+rec).items():
            book['max_cents'][col]=max(book['max_cents'][col],abs(x-int(r[col])))
        book['cash']=cash
    assert not marks and not fills and len(books)==account_count
    assert all(b['n']==903 and max(b['max_cents'].values())==0 for b in books.values())
    return [{k:b[k] for k in ['tag','ticks','n','max_cents']} for b in books.values()]

def round_cent(n,price):
    return int((n*price*100).quantize(Decimal(1),rounding=ROUND_HALF_UP))

if __name__=='__main__':print(json.dumps(audit(Path(sys.argv[1])),indent=2))
