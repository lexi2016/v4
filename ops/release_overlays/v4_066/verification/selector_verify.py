from pathlib import Path
import hashlib,sys,json,math
from ops.materialize_d1_review_lanes import _selector_rows
from ops.research_panel_logical import parquet
res=json.load(open(sys.argv[1]))
pins=json.load(open(sys.argv[2]))['production_sha256']
for p,h in pins.items():
 assert hashlib.sha256(Path(p).read_bytes()).hexdigest()==h
p=Path(res['selector']['path'])
rows,binding=_selector_rows(p,"20261211")
cols=['trade_date','ts_code','name','pct_chg','amount']
direct=parquet.read_table(p,columns=cols,filters=[('trade_date','=','20261211')]).to_pylist()
def key(rows):return hashlib.sha256(''.join(f"{r['ts_code']}|{r['trade_date']}\n" for r in rows).encode()).hexdigest()
def diff(a,b):return a!=b and not (type(a)==type(b)==float and math.isnan(a) and math.isnan(b))
assert len(rows)==len(direct)==5448
assert key(rows)==key(direct)==res['backtest']['ordered_keys'][0]==res['selector']['ordered_keys'][0]
counts={k:sum(diff(a[k],b[k]) for a,b in zip(rows,direct)) for k in cols}
assert not sum(counts.values())
print(json.dumps(dict(ordered_key_sha=key(rows),materialized_count=len(rows),direct_count=len(direct),pins=pins,field_diffs=counts,selector_sha=binding['sha256']),indent=2))
