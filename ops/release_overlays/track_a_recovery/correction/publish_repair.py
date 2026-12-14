"""One-shot manual A-only supplement via original paired owner. No stage reissue."""
import sys,os
from pathlib import Path as P
sys.path.insert(0,str(P(__file__).resolve().parent))
from prepare_pair import prepare,read,pinned,datetime,json,hashlib
sys.path.pop(0)

def main():
 assert sys.argv[1:] in (['check'],['commit'])
 frozen=P('evidence/transaction.json')
 commit=sys.argv[1]=='commit'
 def seal():
  return {k:hashlib.sha256(P(k).read_bytes()).hexdigest() for k in ['prepare_pair.py','publish_repair.py','publish.sb','evidence/candidate.json',str(frozen)]}
 if commit:
  pins=read(P('audit/pair-review.json'))
  assert pins==dict(verdict='VERDICT: PASS',sha256=seal())
 owner,t,paths,pub,controls,snap=prepare(read(frozen) if commit else None)
 from ops.research_a_daily_physical import scheduled_storage,require_configured_space,pair_reference
 q=owner.qfq
 prev,new=t['previous_snapshot'],t['new_snapshot']
 before={k:pub._decoded(v) for k,v in t['before'].items()}
 after={k:pub._decoded(v) for k,v in t['after'].items()}
 folder=P('proof/restore').resolve()
 fallback=owner.snapshot_path.with_name('tdx_official_adjustment_fallback.json')
 oldfile=folder/'99db5efdcbfa630338ec94bed80070292c73bd932bf070cb7cadfeb2ecaa03c8'
 addfile=folder/'e2217697a06106cec14ff00a4d3e68391e072ff0f832fcefc4b294156fe1df9c'
 assert all(f.resolve(strict=True)==f and q.sha(f)==f.name for f in (oldfile,addfile))
 assert set(read(addfile)['symbols'])-set(read(oldfile)['symbols'])=={'920023.BJ'}
 assert new['sha256']=='64e1b90cf15504da120d12856f54385d1e0a97c0e296a4fd585de6909f5c52a4'
 t.update(fallback_before=oldfile.name,fallback_after=addfile.name)
 out=owner.run_path/'manual_supplement'
 with scheduled_storage(),q.publication_lock(owner.data_root):
  require_configured_space()
  owner.pair.publication_preflight()
  assert all(p.resolve(strict=True)==p for p in controls.values())
  def matches(expected):
   return all(p.read_bytes()==expected[k] for k,p in controls.items())
  def window():
   now=datetime.datetime.now(pub.ZONE)
   assert now.strftime('%Y%m%d')=='20261215' and now.hour<4
   assert datetime.datetime.fromisoformat(t['prepared_at'])<=now
   return now
  assert not out.is_symlink()
  prepared=out/'prepared.json';receipt_path=out/'receipt.json'
  assert not prepared.is_symlink() and not receipt_path.is_symlink()
  candidate=read(pinned(t['artifacts']['candidate']))
  pinned(t['artifacts']['stage'])
  assert all(q.sha(paths[k])==candidate['candidate_sha256'][k] for k in paths)
  assert q.turnover_watch_unchanged(json.loads(after['readiness'])['turnover_watch'])
  if not commit:
   assert matches(before) and not out.exists()
   assert q.sha(owner.snapshot_path)==prev['sha256'] and q.sha(fallback)==oldfile.name
   assert not frozen.exists()
   window()
   q._json(frozen,t)
   assert read(frozen)==t
   print('PROBE_ONLY',seal(),flush=True);return
  assert seal()==pins['sha256'] and read(frozen)==t
  ref=dict(path=str(prepared),sha256=q.sha(frozen))
  if prepared.exists():assert read(pinned(ref))==t
  if prepared.exists() and controls['managed'].read_bytes()==before['managed']:
   assert not receipt_path.exists()
   journal=pub._journal(before,paths,controls)
   known={pub._bytes(dict(journal,status=x)) for x in ('PREPARED','ROLLED_BACK','ROLLED_BACK_AFTER_INTERRUPTION')}
   observed=pub._observed(controls,before,after,known)
   assert observed['managed']==before['managed']
   assert q.sha(owner.snapshot_path) in {prev['sha256'],new['sha256']} and q.sha(fallback) in {oldfile.name,addfile.name}
   window()
   assert all(p.read_bytes()==observed[k] for k,p in controls.items())
   pub._restore(owner,controls,observed,before)
   assert matches(before)
   if q.sha(owner.snapshot_path)==new['sha256']:q.publish_adjustment_snapshot(owner.snapshot_path,read(pinned(prev)))
   if q.sha(fallback)==addfile.name:q._write(fallback,oldfile.read_bytes())
  if matches(before):
   assert not receipt_path.exists()
   assert q.sha(owner.snapshot_path)==prev['sha256'] and q.sha(fallback)==oldfile.name
   q.check_baseline(owner.pointers,json.loads(before['baseline']))
   for item in (prev,new):
    for key in (q.canonical_sha(read(pinned(item))),item['sha256']):
     pinned(dict(path=str(owner.snapshot_path.parent/'adjustment_snapshots'/(key+'.json')),sha256=item['sha256']))
   window()
   if not out.exists():out.mkdir(mode=0o700)
   if not prepared.exists():assert pub._append(prepared,t)==ref
   assert read(pinned(ref))==t
   try:
    window()
    q._write(fallback,addfile.read_bytes())
    q.publish_adjustment_snapshot(owner.snapshot_path,snap)
    assert q.sha(owner.snapshot_path)==new['sha256']
    assert q.load_snapshot(owner.snapshot_path,owner.target)==snap
    assert matches(before)
    window()
    pub._advance(owner,paths,controls,t)
   except BaseException:
    if matches(before):
     if q.sha(owner.snapshot_path)==new['sha256']:q.publish_adjustment_snapshot(owner.snapshot_path,read(pinned(prev)))
     if q.sha(fallback)==addfile.name:q._write(fallback,oldfile.read_bytes())
     assert q.sha(owner.snapshot_path)==prev['sha256'] and q.sha(fallback)==oldfile.name
    raise
  assert matches(after) and read(pinned(ref))==t
  assert q.sha(owner.snapshot_path)==new['sha256'] and q.sha(fallback)==addfile.name
  assert q.pointer_ready(owner.pointers['selector'],owner.target,owner.snapshot_path)
  binding=pair_reference(owner.data_root,owner.target,dict(generation_id=t['generation_id'],source_sha256=q.canonical_sha(snap)),paths)
  assert binding==json.loads(after['managed'])['current']
  now=window()
  when=read(receipt_path)['available_at'] if receipt_path.exists() else now.isoformat()
  assert datetime.datetime.fromisoformat(t['prepared_at'])<=datetime.datetime.fromisoformat(when)<=now
  receipt=dict(status='MANUAL_RESEARCH_CORRECTION',asof_date=owner.target,available_at=when,
    pair=binding,prepared=ref,generation_id=t['generation_id'],symbols=t['symbols'],raw_quarantine=t['raw_quarantine'],added=t['added'],original_cutoff_preserved_in_backup=True,
    natural_execution_verified=False,pit_certified=False,production_allowed=False,buy_gate_updated=False,orders_sent=False)
  result=pub._ref(receipt_path,pub._bytes(receipt))
  if not receipt_path.exists():assert pub._append(receipt_path,receipt)==result
  assert read(pinned(result))==receipt
  q._json(P('evidence/supplement.json'),result)
  print('COMMITTED',result)
if __name__=='__main__':main()
