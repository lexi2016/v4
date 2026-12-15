import json,http.client,sys,datetime,hashlib
day=datetime.datetime.now().astimezone().strftime('%Y%m%d')
stage=sys.argv[1];assert stage.startswith('STAGE_') and all(s.isdigit() for s in stage.split('_')[1:])
conn=http.client.HTTPConnection('127.0.0.1',18874,timeout=15)
for route in ('workbench/stage?date='+day+'&stage='+stage,'workbench/stage-batch?date='+day+'&stages='+stage):
 conn.request('GET','/api/v4/'+route)
 r=conn.getresponse();b=r.read(4*1024**2);x=json.loads(b)
 print(stage,route.split('?')[0],r.status,len(b),hashlib.sha256(b).hexdigest()[:12])
 print({k:str(v)[:154] if k in ('status','trade_date','data_status','detail','cannot_confirm','execution_mode','source','stage_id','publication_id','count','a_count','hk_count') else len(v) if isinstance(v,(dict,list)) else '' for k,v in x.items() if isinstance(v,(dict,list)) or k in ('status','trade_date','data_status','detail','execution_mode','stage_id','publication_id','count','a_count','hk_count')})
 if stage in x:print(str(x[stage])[:240])
 for k in ('results','stages','items','data'):
  if k in x:print(k,str(x[k])[:305])
conn.close()
