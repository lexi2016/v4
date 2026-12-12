import sys,json,hashlib,os
from pathlib import Path
from ops.research_panel_logical import parquet as pq
from ops.research_panel_trade_date import trade_date_scalar
from ops.research_panel_qfq import panel_contract
sha=lambda b:hashlib.sha256(b).hexdigest()
d=Path(sys.argv[1]);a=Path.cwd()
deploy=json.loads((d/'deploy_1212/DEPLOYMENT_RECEIPT.json').read_bytes())
journal=Path(deploy['steady']['journal'])
assert sha(journal.read_bytes())==deploy['steady']['journal_sha256']
out={'deploy_sha256':sha((d/'deploy_1212/DEPLOYMENT_RECEIPT.json').read_bytes()),'journal':sha(journal.read_bytes())}
for r in deploy['changes'][:2]:
 p=Path(r['path']);assert p.parent==a/'infrastructure/scheduling' and sha(p.read_bytes())==r['after']
 out[p.name]=r['after']
root=Path.home()/'Library/Application Support/com.lexi.v35.local/state/workspace/数据'
for role,loc in [('selector','data_layer_interface_current/CURRENT_SELECTOR_READY_PANEL.txt'),('backtest','backtest_panel_interface_current/CURRENT_BACKTEST_BASE_PANEL.txt')]:
 ptr=root/loc
 raw=ptr.read_bytes();target=Path(raw.decode('utf-8-sig').strip());stat=target.stat()
 contract=panel_contract(target);schema=pq.read_schema(target)
 assert contract['generation_id']==json.loads((Path(sys.argv[2])/'main_13_seatbelt.json').read_bytes())['generation_id']
 scalar=trade_date_scalar(schema,20261211)
 def read(v):return pq.read_table(target,columns=schema.names,filters=[('trade_date','=',v)])
 x=read(scalar);y=read('20261211' if role=='selector' else 20261211)
 def keys(t):return [f'{c}|{v}' for c,v in zip(t['ts_code'].to_pylist(),t['trade_date'].to_pylist())]
 def digest(k):return sha(('\n'.join(k)+'\n').encode())
 k,l=keys(x),keys(y)
 diff={}
 for name in schema.names:
    u,v=x[name],y[name]
    if u.equals(v):diff[name]=0
    else:
        import math
        diff[name]=sum(i!=j and not (isinstance(i,float) and isinstance(j,float) and math.isnan(i) and math.isnan(j)) for i,j in zip(u.to_pylist(),v.to_pylist()))
 assert target.stat()==stat and ptr.read_bytes()==raw
 out[role]=dict(path=str(target),pointer_sha256=sha(raw),generation=contract['generation_id'],rows=[len(k),len(l)],distinct=len(set(k)),ordered_keys=[digest(k),digest(l)],order_diff=sum(i!=j for i,j in zip(k,l)),fields=diff,field_diffs=sum(diff.values()),type=str(scalar.type))
 print(role,len(k),len(set(k)),len(diff),sum(diff.values()),digest(k),digest(l),file=sys.stderr)
 assert k==l and not sum(diff.values())
print(json.dumps(out,indent=2,ensure_ascii=False))
