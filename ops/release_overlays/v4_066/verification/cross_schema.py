from ops.research_panel_logical import parquet
from ops.research_panel_qfq import panel_contract
from ops.research_panel_trade_date import trade_date_scalar
from pathlib import Path
import json,hashlib,math,sys
e=json.load(open(sys.argv[1]))
cols=sorted(set(e['selector']['fields'])&set(e['backtest']['fields']))
def read(k):
 p=Path(e[k]['path']); h=hashlib.sha256(p.read_bytes()).hexdigest()
 assert panel_contract(p)['generation_id']==e[k]['generation']==e['selector']['generation']
 t=parquet.read_table(p,columns=cols,filters=[('trade_date','=',trade_date_scalar(parquet.read_schema(p),20261211))])
 assert hashlib.sha256(p.read_bytes()).hexdigest()==h and len(t)==5448
 keys=[str(c)+'|'+str(d) for c,d in zip(t['ts_code'].to_pylist(),t['trade_date'].to_pylist())]
 digest=hashlib.sha256(('\n'.join(keys)+'\n').encode()).hexdigest()
 assert len(set(keys))==5448 and digest==e[k]['ordered_keys'][0]
 print(k,h,digest,len(t),flush=True,file=sys.stderr)
 return t,keys,dict(sha256=h,ordered_keys=digest,rows=len(keys))
a,k,s=read('selector')
b,l,t=read('backtest')
def different(x,y):
 return x!=y and not (type(x)==type(y)==float and math.isnan(x) and math.isnan(y))
import pyarrow as pa
diff={}
physical={}
casts={}
for c in cols:
 u,v=a[c].to_pylist(),b[c].to_pylist()
 if c=='trade_date':u,v=list(map(str,u)),list(map(str,v))
 physical[c]=sum(different(x,y) for x,y in zip(u,v))
 if a[c].type==pa.float64() and b[c].type==pa.float32():
    casts[c]='selector.double -> backtest.float32'
    u=a[c].cast(b[c].type).to_pylist()
 diff[c]=sum(different(x,y) for x,y in zip(u,v))
print(json.dumps(dict(generation=e['selector']['generation'],selector=s,backtest=t,normalization='trade_date to YYYYMMDD str, paired NaN equal; exact schema cast only, no epsilon',physical=physical,physical_total=sum(physical.values()),casts=casts,order_diff=sum(x!=y for x,y in zip(k,l)),fields=diff,total=sum(diff.values())),indent=2))
assert k==l and sum(diff.values())==0
