"""Bounded manual correction, no pointer promotion and no natural receipt."""
import json,os,sys,plistlib,hashlib,ctypes,datetime,shutil
from pathlib import Path as P

def read(p):return json.loads(p.read_bytes())
def pinned(r):
 p=P(r['path']);assert p.resolve(strict=True)==p and hashlib.sha256(p.read_bytes()).hexdigest()==r['sha256']
 return p
def main():
 assert __debug__ and sys.flags.isolated and sys.dont_write_bytecode
 fence=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
 assert all(fence(os.getpid(),action,0)==1 for action in [b'network-outbound',b'network-inbound'])
 e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
 assert e['V4_APP_ROOT']==os.environ['G']
 for k,v in e.items():
  if k.startswith('V4_'):os.environ[k]=v
 app=P(e['V4_APP_ROOT']);sys.path.insert(0,str(app))
 from ops import research_panel_qfq as q, research_storage_pair as pair
 from ops.research_a_daily_physical import scheduled_storage,require_configured_space
 from ops.research_panel_logical import validate_closure
 from ops.research_panel_trade_date import trade_date_scalar
 m=P(e['V4_RELEASE_MANIFEST_PATH'])
 os.environ['V4_RELEASE_MANIFEST_SHA256']=q.sha(m)
 assert read(P('evidence/activation.json'))['new']['release_manifest_sha256']==q.sha(m)
 assert q._release_tuple_bound() and all(q.sha(app/k)==h for k,h in read(P('audit/seal.json')).items())
 assert read(m)['release_id']==e['V4_RELEASE_ID']
 data=P(e['V4_RESEARCH_PANEL_A_DATA_ROOT']);tdx=P(e['V4_RESEARCH_PANEL_A_TDX_ROOT']);runs=P(e['V4_RESEARCH_PANEL_A_RETURN_ROOT'])
 pointers=pair.pointers(data); current=P(e['V4_STORAGE_PAIR_ROOT'])/'current.json'
 start=current.read_bytes();oldref=read(P('evidence/verified-blocks.json'))['pair']
 assert json.loads(start)['current']==oldref
 old=read(pinned(oldref));target=old['identity']['asof_date'];assert target==20261214
 prev=old['identity']['adjustment_snapshot'];before=read(pinned(prev));coverage=before['daily_symbol_coverage']
 required=set(coverage['accepted_target_codes'])|set(coverage['factor_excluded_target_codes'])
 assert len(required)==coverage['raw_accepted_count']==5572
 src=q.input_path(data);root=src.parent
 assert q.sha(src)==prev['sha256'] and q.daily_factor_retry_due(src,target)
 frozen=read(root/'qfq_expected_current.json')
 q.check_baseline(pointers,frozen)
 assert read(root/'qfq_publication.json')['status']=='COMMITTED'
 for role,r in old['roles'].items():
  assert str(pinned(r))==frozen['roles'][role]['target_path']
  assert q._generation_tuple_compatible(q.panel_contract(P(r['path'])),src)
 now=datetime.datetime.now().astimezone()
 assert now.strftime('%Y%m%d')=='20261215' and now.hour<4
 backups={}
 for name in ['tdx_official_adjustment_fallback.json','qfq_factor_cache_binding.json']:
  path=root/name
  assert path.resolve(strict=True)==path
  b=path.read_bytes();dest=P('proof/restore')/q.sha(path)
  if not dest.exists():dest.write_bytes(b)
  assert dest.read_bytes()==b
  backups[name]=b
 print('BEFORE',target,oldref['id'],len(required),flush=True)
 with scheduled_storage():
  require_configured_space()
  try:
   result=q.run_daily_rebuild(driver_path=app/'ops/vendor/data_layer_daily_formula_increment_update_v1.py',
     formula_path=P(e['V4_RESEARCH_PANEL_A_CANONICAL_FORMULA']).resolve(),contract_csv=P(e['V4_RESEARCH_PANEL_A_CONTRACT_CSV']).resolve(),
     tdx_root=tdx,data_root=data,pointers=pointers,return_root=runs,target=target,publish=False,refresh_inputs=True,workers=2,
     compute_backend='thread',storage_layout='arrow_blocks_v1')
   assert result['status']=='CANDIDATE_READY' and result['target_date']==target
   n=result['daily_symbol_coverage']
   assert n['original_sync']==coverage['original_sync'] and n['raw_quarantined_target_codes']==coverage['raw_quarantined_target_codes']
   assert not n['factor_excluded_target_codes'] and set(n['accepted_target_codes'])==required
   snap=read(pinned(result['adjustment_snapshot']))
   assert snap['research_factor_receipts']['invocation_provider_call_count']==0
   assert 'TDX' in str(snap['symbols']['920023.BJ'])
   for role,r in old['roles'].items():
    path=P(result['candidates'][role]); assert q.sha(path)==result['candidate_sha256'][role]
    assert result['baseline_panel_sha256'][role]==r['sha256']
    validate_closure(path)
    f=q.pq.ParquetFile(path)
    cs=f.read(columns=['ts_code'],filters=[('trade_date','=',trade_date_scalar(f.schema_arrow,target))]).column(0).to_pylist()
    assert len(cs)==len(set(cs))==len(required) and set(cs)==required
    print(role,len(cs),result['counts'][role],flush=True)
   q._json(P('evidence/candidate.json'),dict(generation_id=result['generation_id'],run_dir=result['run_dir'],target=target,
     sha256=q.sha(P(result['run_dir'])/'candidate_receipt.json'),origin='MANUAL_CORRECTION_CANDIDATE',published=False))
  finally:
   with q.publication_lock(data):
    assert current.read_bytes()==start
    q.check_baseline(pointers,frozen)
    if q.sha(src)!=prev['sha256']:
     other=read(src)
     assert other['asof_date']==target and other['daily_symbol_coverage']['original_sync']==coverage['original_sync']
     assert q.sha(root/'adjustment_snapshots'/(q.sha(src)+'.json'))==q.sha(src)
     q.publish_adjustment_snapshot(src,before)
    for name,b in backups.items():
     if (root/name).read_bytes()!=b:
      assert name=='tdx_official_adjustment_fallback.json' and read(root/name)['asof_date']==target
      q._write(root/name,b)
    assert q.sha(src)==prev['sha256']
    print('UNCHANGED published pointers and active input',flush=True)
if __name__=='__main__':main()
