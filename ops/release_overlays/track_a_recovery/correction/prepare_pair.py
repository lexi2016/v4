"""Prepare a bounded after-cutoff research correction. Never change the supplied signal date."""
from types import SimpleNamespace
from pathlib import Path as P
import datetime,os,sys,plistlib,json,hashlib,ctypes
def read(p):return json.loads(p.read_bytes())
def pinned(r):
 p=P(r['path']);assert p.resolve(strict=True)==p and hashlib.sha256(p.read_bytes()).hexdigest()==r['sha256']
 return p
def prepare(reuse=None):
 assert __debug__ and sys.flags.isolated and sys.dont_write_bytecode
 fence=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
 assert all(fence(os.getpid(),action,0)==1 for action in [b'network-outbound',b'network-inbound'])
 e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
 assert e['V4_APP_ROOT']==os.environ['G']
 os.environ.update({k:v for k,v in e.items() if k.startswith('V4_')})
 app=P(e['V4_APP_ROOT']);sys.path.insert(0,str(app))
 from ops import research_panel_qfq as q,research_storage_pair as store,a_qfq_recovery_publish as pub
 from ops.research_panel_turnover import load_daily
 from ops.research_storage_governance import configured_policy
 from ops.selector_pointer_contract import next_trading_day,build_selector_pointer_contract
 m=P(e['V4_RELEASE_MANIFEST_PATH'])
 os.environ['V4_RELEASE_MANIFEST_SHA256']=q.sha(m)
 assert read(P('evidence/activation.json'))['new']['release_manifest_sha256']==q.sha(m)
 assert q._release_tuple_bound() and all(q.sha(app/k)==h for k,h in read(P('audit/seal.json')).items())
 data=P(e['V4_RESEARCH_PANEL_A_DATA_ROOT']);tdx=P(e['V4_RESEARCH_PANEL_A_TDX_ROOT']);runs=P(e['V4_RESEARCH_PANEL_A_RETURN_ROOT'])
 root,_=store.settings(data);src=q.input_path(data)
 info=read(P('evidence/candidate.json'));gen=info['generation_id'];run=runs/('qfq_'+gen[:20])
 assert str(run)==info['run_dir'] and info['target']==20261214 and q.sha(run/'candidate_receipt.json')==info['sha256']
 candidate=read(run/'candidate_receipt.json');snapref=candidate['adjustment_snapshot'];snap=read(pinned(snapref))
 args=dict(driver_path=app/'ops/vendor/data_layer_daily_formula_increment_update_v1.py',formula_path=P(e['V4_RESEARCH_PANEL_A_CANONICAL_FORMULA']).resolve(),contract_csv=P(e['V4_RESEARCH_PANEL_A_CONTRACT_CSV']).resolve())
 owner=SimpleNamespace(qfq=q,pair=store,pointers=store.pointers(data),pair_root=root,current_path=root/'current.json',data_root=data,tdx_root=tdx,
   snapshot_path=src,journal_path=src.with_name('qfq_publication.json'),target=20261214,run_path=run,formula_args=args,intent=dict(generation_id=gen,snapshot_sha256=snapref['sha256']))
 controls=pub._controls(owner)
 if reuse is not None:
  assert reuse['controls']=={k:str(p) for k,p in controls.items()} and reuse['generation_id']==gen
  assert reuse['new_snapshot']==snapref
  return owner,reuse,{k:P(candidate['candidates'][k]) for k in owner.pointers},pub,controls,snap
 before={k:pub._optional(p) for k,p in controls.items()}
 assert all(before.values()) and json.loads(before['journal'])['status']=='COMMITTED'
 original=json.loads(before['baseline']);previous=json.loads(before['managed']);prior=json.loads(before['contract'])
 q.check_baseline(owner.pointers,original)
 assert previous['current']==read(P('evidence/verified-blocks.json'))['pair']
 old=read(pinned(previous['current']));prev=old['identity']['adjustment_snapshot']
 assert q.sha(src)==prev['sha256'] and prior['selector_sha256']==old['roles']['selector']['sha256']
 assert all(q.sha(pinned(r))==candidate['baseline_panel_sha256'][k] for k,r in old['roles'].items())
 priorcov=read(pinned(prev))['daily_symbol_coverage'];cov=snap['daily_symbol_coverage']
 assert cov['original_sync']==priorcov['original_sync'] and cov['raw_quarantined_target_codes']==priorcov['raw_quarantined_target_codes']
 assert len(cov['accepted_target_codes'])==5572 and not cov['factor_excluded_target_codes']
 assert set(cov['accepted_target_codes'])==set(priorcov['accepted_target_codes'])|set(priorcov['factor_excluded_target_codes'])
 added=set(cov['accepted_target_codes'])-set(priorcov['accepted_target_codes'])
 assert len(added)==151 and len(cov['raw_quarantined_target_codes'])==270
 assert len(priorcov['accepted_target_codes'])==5421 and set(priorcov['factor_excluded_target_codes'])==added
 assert not set(cov['accepted_target_codes']).intersection(cov['raw_quarantined_target_codes'])
 for ref,val in [(prev,read(pinned(prev))),(snapref,snap)]:
  for key in (q.canonical_sha(val),ref['sha256']):
   pinned(dict(path=str(src.parent/'adjustment_snapshots'/(key+'.json')),sha256=ref['sha256']))
 turnover=load_daily(data,tdx,owner.target);turnover.verify_binding();assert turnover.failure is None
 identity=q.generation_identity(snap,**args,input_root=src.parent);identity['turnover_input_sha256']=turnover.identity
 paths,pair,refs=pub._validate_candidate(owner,snap,identity)
 assert pair['identity']['generation_id']==gen and pair['identity']['adjustment_snapshot']==snapref
 now=datetime.datetime.now(pub.ZONE);assert now.strftime('%Y%m%d')=='20261215' and now.hour<4
 calendar=P(e.get('V4_REVIEW_CORE_CALENDAR_PATH') or app/'contracts/market_calendar_2026.json')
 assert next_trading_day('20261214',calendar)=='20261215' and prior['source_date']=='20261214'
 contract=build_selector_pointer_contract(selector_path=paths['selector'],source_date='20261214',target_trade_date='20261215',
   cutoff=prior['cutoff'],generation=gen,producer='ops.research_panel_qfq.manual_after_cutoff',source_manifest_path=run/'candidate_receipt.json',
   source_manifest_sha256=info['sha256'],expected_sha256=pair['roles']['selector']['sha256'],published_at=now.isoformat(),
   extra_metadata=dict(origin='MANUAL_CORRECTION',pit_certified=False,natural_execution_verified=False))
 contract.update(signal='RECOVERY_RESEARCH_ONLY',pit_safe=False,temporal_cutoff_safe=False,published_at=None,cutoff=None,cutoff_at=None,recovery_prepared_at=now.isoformat())
 journal=pub._journal(before,paths,controls)
 after={k:journal['after'][k].encode() for k in paths}
 baseline=dict(schema=original['schema'],roles={k:dict(pointer_path=str(controls[k]),pointer_sha256=hashlib.sha256(after[k]).hexdigest(),
  target_path=str(p),target_sha256=pair['roles'][k]['sha256']) for k,p in paths.items()})
 pairpath=root/'generations'/(pair['id']+'.json')
 policy=configured_policy()
 assert not policy or policy['keep_completed']==2
 managed=dict(schema=store.SCHEMA,current=dict(pub._ref(pairpath,pub._bytes(pair)),id=pair['id']),rollback=previous['current'])
 after.update(contract=pub._bytes(contract),journal=pub._bytes(dict(journal,status='COMMITTED')),baseline=pub._bytes(baseline),
              readiness=pub._bytes(pub._readiness(owner,snap,turnover)),managed=pub._bytes(managed))
 prepared=dict(symbols=len(cov['accepted_target_codes']),raw_quarantine=len(cov['raw_quarantined_target_codes']),added=len(added),prepared_at=now.isoformat(),generation_id=gen,artifacts=refs,previous_snapshot=prev,new_snapshot=snapref,
  controls={k:str(p) for k,p in controls.items()},before={k:pub._encoded(v) for k,v in before.items()},
  after={k:pub._encoded(v) for k,v in after.items()},selector_contract=contract)
 print('validated',gen,pair['id'],len(cov['accepted_target_codes']),flush=True)
 return owner,prepared,paths,pub,controls,snap
if __name__=='__main__':prepare()
