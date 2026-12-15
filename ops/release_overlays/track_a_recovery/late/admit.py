"""One bounded supplemental intake using the Native transaction. Never adjusts the schedule."""
from pathlib import Path
import os,sys,json,hashlib,uuid
sys.path.insert(0,str(Path(__file__).absolute().parent))
from bind import sources,bind,now,read,sha
from intake import runtime
def resolve(owner,day,cases):
 src=sources()
 batch={};skipped={}
 for slot,pair in cases.items():
  try:
   body=bind(src,day,slot,*pair)
   prev=owner.publications.read(day,'research',slot)
   if prev and prev['execution_mode']!='RECOVERY':
    raise ValueError('PRESERVE_REAL_ORIGINAL')
   if not owner._hourly_recovery_improves(day,slot,body['raw_collector_sha256'],body):
    raise ValueError('NO_EVIDENCE_ADVANCE')
   batch[slot]=(body,prev['publication_id'] if prev else None)
  except (KeyError,AssertionError,OSError,TypeError,ValueError) as e:
   skipped[slot]=type(e).__name__+':'+str(e)[:80]
 return batch,skipped
def quiet(logs,day):
 t=now()
 assert t.date().isoformat()==day and any(a<=t.strftime('%H%M%S')<b for a,b in (
  ('093105','093305'),('094815','095615'),('100405','102535'),('103505','105530'),('110505','112515')))
 events=json.loads(read(logs/'plan_ledger'/day/'plan.json'))['events']
 assert events and all(v['state'] not in ('RUNNING','RECOVERY','IN_FLIGHT','CLAIMED','WAITING_INPUT') and not v.get('pending_recovery') for v in events.values())
 with (logs/'schedule-natural.stdout.jsonl').open('rb') as f:
  f.seek(max(0,os.fstat(f.fileno()).st_size-131072))
  last=json.loads(f.read().splitlines()[-1])
 assert last['in_flight']==[] and not last['ledger_issues'] and last['status']=='POLL_COMPLETE'
def main():
 assert __debug__
 v=json.loads(read(Path('late/claims.json').absolute()))
 day=v['day']
 cal,cfg,owner=runtime()
 assert cfg.data_dir==Path(os.environ['H']) and cfg.data_dir==Path(os.environ['B'])/'home/data'
 from v4_core.runner.state import writer_lease
 pub=owner.publications
 head=pub.manifests.active()
 batch,bad=resolve(owner,day,v['sources'])
 plan={'head':head.publication_id,'claims':sha(read(Path('late/claims.json').absolute())),'sources':{
  k:{'prior':old,'body':sha(json.dumps(b,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()),
  'articles':len(b['articles']),'stocks':len(b['stock_pool'])} for k,(b,old) in batch.items()},'skipped':bad}
 pin=sha(json.dumps(plan,sort_keys=True).encode())
 print('PLAN',json.dumps(plan,sort_keys=True),pin,flush=True)
 if sys.argv[1:]==['check']:return
 assert sys.argv[1:]==['apply',pin] and batch
 quiet(cfg.logs_dir,day)
 backup=Path('late/evidence')/('prior-'+head.publication_id+'.json')
 original=read(cfg.data_dir/'publications/composite/active.json')
 assert json.loads(original)=={'publication_id':head.publication_id}
 if not backup.exists():
  with backup.open('xb') as f:f.write(original);f.flush();os.fsync(f.fileno())
 assert read(backup.absolute())==original
 out={}
 with writer_lease(cfg.data_dir,cfg.logs_dir,'registered-hourly-recovery') as lease:
  quiet(cfg.logs_dir,day)
  assert resolve(owner,day,v['sources'])==(batch,bad)
  with pub.transaction() as commit:
   assert commit.publication_id==head.publication_id
   for slot,(body,prev) in batch.items():
    actual=now().isoformat()
    payload={**body,'recovery_executed_at':actual,'decision_available_at':actual,'prior_publication_id':prev}
    run=uuid.uuid4().hex
    rec=pub.publish(day,'research',slot,payload,input_sha256=body['raw_collector_sha256'],
                    observed_at=actual,mode='RECOVERY',run_id=run)
    assert rec['run_id']==run and rec['payload']['natural_execution_verified'] is False
    out[f'{day}/research/{slot}']=rec['publication_id']
  new=pub.manifests.active()
  assert new.publication_id==commit.publication_id and new.references=={**head.references,**out}
  for slot,(body,prev) in batch.items():
   row=pub.read_pinned(new,day,'research',slot)
   assert row['execution_mode']=='RECOVERY' and row['payload']['articles']==body['articles']
   prior=pub.read_pinned(head,day,'research',slot)
   assert (prior['publication_id'] if prior else None)==prev
 print('RECOVERY',now().isoformat(),new.publication_id,out)
if __name__=='__main__':main()
