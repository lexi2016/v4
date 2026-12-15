"""Read exact Main completions. Only expose evidence at recovery time, never backdate."""
import os,sys,json,re,hashlib
from datetime import datetime,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path.cwd()))
from intake import read,sha,env
from hourly_check import contract
zone=ZoneInfo('Asia/Shanghai')
def now():return datetime.now(zone)
def stamp(s):
 t=datetime.fromisoformat(s)
 assert t.utcoffset() is not None
 return t.astimezone(zone)
def safe(b):
 assert isinstance(b,dict) and all(b.get(k) is False for k in ('orders_sent','production_allowed','buy_gate_updated'))
def encoded(x):
 return json.dumps(x,ensure_ascii=False,allow_nan=False,separators=(',',':'),sort_keys=True).encode()
def sources():
 assert __debug__ and env('com.lexi.v4.scheduler')['V4_APP_ROOT']==os.environ['M']
 f=contract()
 h=f['_registration']()['current_owner_contract']
 assert h['delivery_manifest_sha256']==sha(read(Path(os.environ['M']).parent/'startup-manifest.json'))
 return Path(h['data_root']),Path(h['ledger_root']),h
def bind(src,day,slot,receipt,pin):
 data,ledger,role=src
 dispatch,task={'0830':('0833','zsxq_0830'),'0900':('0900','hourly_research')}[slot]
 date=day.replace('-','')
 assert now().date().isoformat()==day and re.fullmatch('[0-9a-f]{32}',receipt)
 start=stamp(day+'T'+slot[:2]+':'+slot[2:]+':00+08:00')
 rel=f'receipts/live/{date}/{dispatch}/{receipt}.dispatch-receipt.json'
 d=json.loads(read(ledger/rel,pin));safe(d)
 assert d['schema_version']=='v3_5.dispatch.v1' and d['run_id']==receipt and d['slot']==dispatch
 assert d['receipt_path']==rel and d['mode']=='LIVE' and d['status']=='SUCCEEDED' and d['release_id']==role['release_id']
 assert all(d[k]==date for k in ('business_date','scheduled_date','target_date'))
 assert sha(encoded({k:v for k,v in d.items() if k!='ledger_sha256'}))==d['ledger_sha256']
 assert all(task in d[k] for k in ('selected_workload_ids','invoked_workload_ids','started_workload_ids','succeeded_workload_ids'))
 w,=[v for v in d['workload_results'] if v['workload_id']==task]
 safe(w);a=w['_authoritative_payload'];safe(a)
 assert w['status']==a['status']=='SUCCEEDED' and type(w['exit_code']) is int and w['exit_code']==0
 assert a['schema_version']=='v3_5.hourly_research_run.v1' and a['capture_origin']=='ORIGINAL_SLOT' and a['slot']==slot
 p=a['hourly_publication'];safe(p)
 assert p['schema_version']=='v4.hourly_research_publication.v1' and p['trade_date']==date and p['slot']==slot and p['mode']=='LIVE' and p['RESEARCH_ONLY'] is True
 assert p['materializer_sha256']==role['materializer_sha256']
 assert read(data/f'research/hourly/publication/live/{date}/{slot}.json')==encoded(p)+b'\n'
 assert p['artifact_ref']==a['payload_path']==f'research/hourly/live/{date}/{slot}.json' and p['artifact_sha256']==a['payload_sha256']
 assert p['receipt_ref']==a['receipt_path']==f'receipts/research/hourly/live/{date}/{slot}.json'
 rr=json.loads(read(data/p['receipt_ref'],p['receipt_sha256']));safe(rr)
 assert rr['slot']==slot and rr['archive_date']==date and rr['payload_sha256']==p['artifact_sha256'] and rr['mode']=='LIVE'
 raw=read(data/p['artifact_ref'],p['artifact_sha256'],3*1024**2)
 incoming=f'research/incoming/{date}/{slot}.json'
 assert incoming==a['source_path']
 b=json.loads(read(data/(incoming+'.publication.json'),p['input_publication_sha256']));safe(b)
 assert b['owner_code']['publication_writer_sha256']==role['publication_writer_sha256']
 assert b['slot']==slot and b['trade_date']==date and b['artifact_ref']==incoming
 assert b['artifact_sha256']==rr['source_input_sha256']==p['source_input_sha256']==a['external_source_sha256']
 man=json.loads(read(data/incoming,p['source_input_sha256'],16*1024**2))['source_manifest']
 assert b['source_manifest_sha256']==sha(encoded(man)+b'\n')
 assert man['trade_date'] in (date,day) and man['hourly_slot']==slot and man['capture_origin']=='ORIGINAL_SLOT'
 assert man['publication_clock_contract']=='ACTUAL_COMPLETION_V1' and man['original_time_capture'] is True
 cutoff=stamp(man['pit_cutoff']);finished=stamp(d['finished_at'])
 out=json.loads(raw);safe(out)
 assert start<=cutoff<=start+timedelta(seconds=59)
 assert start<=stamp(out['source_generated_at'])<=stamp(p['input_available_at'])<=stamp(p['available_at'])<=finished<=now()
 assert out['schema_version']=='v3_5.research_archive.v1' and out['archive_date']==date and out['source_input_sha256']==b['artifact_sha256']
 assert out['write_policy']=='read_only' and out['recommendation_status']=='RESEARCH_ONLY' and out['status'] in ('READY','PARTIAL_WITH_ROWS')
 articles=out['articles'];pool=out['stock_pool']
 assert len(articles)==len({i['dedupe_key'] for i in articles})==rr['article_count']==out['article_count']>0
 assert len(pool)==len({i['stock_code'] for i in pool})==rr['stock_pool_count']==out['stock_pool_count']
 assert all(i['archive_date']==date and i['recommendation_status']=='RESEARCH_ONLY' and i['stock_code'] for i in articles+pool)
 assert {i['stock_code'] for i in pool}<={i['stock_code'] for i in articles}
 assert all(i['dedupe_key'] and i['article_id'] and stamp(i['published_at'])<=start and stamp(i['published_at'])<=stamp(i['first_seen_at'])<=stamp(i['collected_at'])<=cutoff for i in articles)
 record={**out,'status':'PARTIAL','source_status':out['status'],'source_mode':'VERIFIED_LATE_HOURLY_RESEARCH',
  'archive_scope':'HOURLY_RESEARCH_ONLY_NO_STAGE_SELECTION','source_cutoff_at':cutoff.isoformat(),
  'selection_eligible':False,'native_stage_eligible':False,'natural_execution_verified':False,
  'source_observed_at':finished.isoformat(),'source_origin':'ORIGINAL_SLOT','source_dispatch_slot':dispatch,
  'source_dispatch_sha256':pin,'source_ledger_sha256':d['ledger_sha256'],'raw_collector_sha256':p['artifact_sha256'],
  'shared_publication':p,'machine_cards':[],'market_articles':[],
  'cannot_confirm':out['cannot_confirm']+[{'module':'hourly','reason':'LATE_RECOVERY_NOT_ORIGINAL_SLOT'}]}
 return record
