import os,sys,hashlib,json
from pathlib import Path as P
sys.path.insert(0,os.environ['G'])
from ops import research_panel_logical as logical
from ops.research_panel_trade_date import trade_date_scalar
def checked(r):
 p=P(r['path']); assert p.resolve(strict=True)==p and hashlib.sha256(p.read_bytes()).hexdigest()==r['sha256']
 return p
def load(r):return json.loads(checked(r).read_bytes())
p=P(os.environ['L'])/'state/storage_governance_v2/paired/current.json'
ref=json.loads(p.read_bytes())['current'];pair=load(ref);q=load(pair['identity']['adjustment_snapshot']);c=q['daily_symbol_coverage']
a=set(c['accepted_target_codes']);b=set(c['factor_excluded_target_codes']);day=c['target_date']
print('date',day,'pair',ref['id'],'raw',c['raw_accepted_count'],'excluded',len(b),'expected',len(a),flush=True)
assert not a&b and len(a|b)==c['raw_accepted_count']
for k,r in pair['roles'].items():
 f=logical.LogicalFile(checked(r));bad=[]
 for block in f.blocks:
  try:f._check(block)
  except Exception as ex:bad.append((str(ex),P(block['path']).name))
 print(k,'blocks',len(f.blocks),'bad',len(bad),bad[:3],flush=True)
 assert not bad
 rows=f.read(columns=['ts_code','trade_date'],filters=[('trade_date','=',trade_date_scalar(f.schema_arrow,day))])
 active=rows.column('ts_code').to_pylist()
 assert len(active)==len(a) and set(active)==a
 print(k,len(active),'unique',len(set(active)),'sha',hashlib.sha256('\n'.join(sorted(a)).encode()).hexdigest(),flush=True)
assert json.loads(p.read_bytes())['current']==ref
