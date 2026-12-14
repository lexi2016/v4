import os,hashlib,json,sys,csv,collections
from pathlib import Path as P
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def read(p):return json.loads(p.read_bytes())
def pinned(ref):
 p=P(ref["path"]);assert p.resolve(strict=True)==p and sha(p)==ref["sha256"];return p
assert __debug__
g=P(os.environ['G']); d=P.cwd(); j=P(os.environ['J'])
for f,h in read(j/'audit/seal.json').items():assert sha(g/f)==h
p=P(os.environ['L'])/'state/storage_governance_v2/paired/current.json'
ref=read(p)['current'];pair=read(pinned(ref));sp=pinned(pair['identity']['adjustment_snapshot']);s=read(sp)
target=s['asof_date'];cov=s['daily_symbol_coverage'];miss=set(cov['factor_excluded_target_codes'])
assert pair['identity']['generation_id']==read(j/'evidence/status.json')['prior_generation']
assert miss=={r['证券代码'] for r in csv.DictReader(next((j/'evidence').glob('151*.csv')).open(encoding='utf-8-sig'))}
for r in pair['roles'].values():
 assert read(pinned(r['producer_receipt']))['daily_symbol_coverage']==cov
sys.path.insert(0,str(g))
import ops
ops.__path__=[str(d/'src/ops'),str(g/'ops')]
from ops import research_panel_factor_cache as fc, research_panel_qfq as q
assert P(fc.__file__).resolve()==d/'src/ops/research_panel_factor_cache.py'
assert fc.local_event_policy(target-1) is None
policy=fc.local_event_policy(target)
assert policy['effective_from']==target and fc.local_event_policy(target+1)==policy
assert dict(policy,effective_from=target+1)==read(g/'contracts/a_share_event_recovery.json')
config=read(pinned(s['research_cache_configuration']))
codes=s['research_factor_receipts']['requested_codes']
old=fc.research_cache_plan(codes,target=target,config_ref=s['research_cache_configuration'])
assert fc.canonical_sha(old)==s['research_factor_receipts']['plan_sha256']
fp=d/'evidence/input.json'
raw=json.dumps(dict(config,local_event_recovery=policy),sort_keys=True).encode()
if not fp.exists():fp.write_bytes(raw)
assert fp.read_bytes()==raw
config_ref=dict(path=str(fp),sha256=sha(fp))
new=fc.research_cache_plan(codes,target=target,config_ref=config_ref)
changed={k for k in codes if old['symbols'][k]['route']!=new['symbols'][k]['route']}
assert changed==miss
expected=read(j/'evidence/ledger.json')
assert set(expected)==changed
for k in codes:
 a,b=old['symbols'][k],new['symbols'][k]
 if k not in changed:
  if a.get('receipt',{}).get('configuration'):a['receipt']['configuration']=config_ref
  assert a==b,k
 elif k.endswith('.BJ'):
  assert b['receipt']['status']=='UNSUPPORTED_MARKET' and expected[k]['status']=='UNSUPPORTED_MARKET'
 else:
  ev=fc.research_carry_events(b['receipt'],k,target,19000101,plan=new)[0]
  assert fc.canonical_sha(ev)==expected[k]['sha256']
assert read(p)['current']==ref
assert all(k in cov['raw_quarantined_target_codes'] for k,v in new['symbols'].items() if v['route']=='REFRESH_REQUIRED')
print('verified',target,len(changed),'same original plan',s['research_factor_receipts']['plan_sha256'],'other routes unchanged',len(codes)-len(changed),'BJ fallback separately required, no publish')
