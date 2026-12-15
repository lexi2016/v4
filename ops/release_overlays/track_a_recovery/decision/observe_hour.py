"""Read the committed hourly evidence using Main and Native contracts, without replay."""
from pathlib import Path
import hashlib,json,os,sys,datetime,http.client
sys.path.insert(0,str(Path.cwd()))
from hourly_check import contract
from intake import read,sha,env
now=datetime.datetime.now().astimezone();day=now.date().isoformat()
compact=day.replace('-','');slot=sys.argv[1]
h=Path(os.environ['H'])
task=json.loads((h.parent/'logs/plan_ledger'/day/'plan.json').read_bytes())['events'][f'fixed:{slot}:hourly_research']
print(now.isoformat(),task['state'],task['history'][-1],len(task['attempts']))
for attempt in task['attempts'][-1:]:
 print(attempt['execution_mode'],attempt.get('business_outcome'),str(attempt.get('reason'))[:150])
registered=contract()
p=h/'registered_hourly_archives'/day/(slot+'.json')
if p.exists():
 b=read(p);obj=json.loads(b);proof=obj['shared_publication'];completion=proof['completion_witness']
 print('registered',sha(b),obj['handoff_at'],list(obj.get('owner_evidence',{})))
 conf=registered['_registration']()['current_owner_contract']
 root=Path(conf['data_root']);ledger=Path(conf['ledger_root'])
 assert root==Path(env('com.lexi.v4.scheduler')['V4_DATA_ROOT'])
 for num,(base,ref,digest) in enumerate([(ledger,completion['receipt_ref'],completion['receipt_sha256']),(root,proof['receipt_ref'],proof['receipt_sha256']),(root,proof['artifact_ref'],proof['artifact_sha256']),(root,f'research/incoming/{compact}/{slot}.json.publication.json',proof['input_publication_sha256']),(root,f'research/incoming/{compact}/{slot}.json',proof['source_input_sha256'])]):
  assert (base/ref).resolve().is_relative_to(base)
  raw=read(base/ref,digest,16*1024**2)
  if num==2:archive=json.loads(raw)
 print('owner 5/5','slot',slot,'articles',len(archive['articles']),'stocks',len(archive['stock_pool']),'finished',completion['finished_at'])
else: print('mailbox absent')
c=http.client.HTTPConnection('127.0.0.1',18874,timeout=10)
c.request('GET',f'/api/v4/research/hourly?archive_date={compact}&slot={slot}');r=c.getresponse()
a=json.loads(r.read(8*1024**2));print('api',r.status,{k:a.get(k) for k in ('archive_date','slot','execution_mode','status','count','source_publication_id')})
ref=a.get('source_publication_id')
if ref:
 rec=json.loads(read(h/'publications'/day/'research'/slot/(ref+'.json')))
 body=rec['payload']
 print('native',rec['execution_mode'],rec['observed_at'],body.get('source_mode'),body.get('article_count'),body.get('stock_pool_count'),str(body.get('cannot_confirm'))[:200])
 if p.exists() and a['count']>0:
  assert rec['publication_id']==ref and a['archive_date']==day and str(a['slot'])==slot and a['count']==len(body['articles'])==len(archive['articles'])
  assert {t['article_id'] for t in a['items']}=={t['article_id'] for t in archive['articles']}
  print('verified original and API IDs',len(a['items']))
