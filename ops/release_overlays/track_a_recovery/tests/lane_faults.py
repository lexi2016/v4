import os,sys,json,copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,os.environ['X']+'/r16_v4_core')
from v4_core.api import registered_lane as r
h=Path(os.environ['H'])
checkpoint=json.loads(next((h/'publications/2026-12-15/preopen/0100').glob('*.json')).read_bytes())
ref='2026-12-15/preopen/0100'
reads=SimpleNamespace(day='2026-12-14',compact='20261214',read_product=lambda *_:checkpoint,
 snapshot=SimpleNamespace(references={ref:checkpoint['publication_id']},publication_id='a'*64),
 publication=SimpleNamespace(owned={}))
assert r._registered(reads,h,'2300')[0]['article_count']==484
for mode in ['different-slot','missing','hash','calendar','not-natural','wrong-day','pinned-id','flag']:
 x=copy.deepcopy(checkpoint)
 wrong=copy.copy(reads)
 wrong.read_product=lambda *_:x
 root=h
 if mode=='different-slot':slot='0900'
 else:slot='2300'
 if mode=='missing':root=h/'missing'
 if mode=='hash':
  for row in x['payload']['materials']:row['handoff_sha256']='b'*64
 if mode=='calendar':x['payload']['calendar_sha256']='c'*64
 if mode=='not-natural':x['execution_mode']='RECOVERY'
 if mode=='wrong-day':wrong.day,wrong.compact='2026-12-11','20261211'
 if mode=='pinned-id':x['publication_id']='a'*64
 if mode=='flag':x['payload']['orders_sent']=True
 try:r._registered(wrong,root,slot)
 except (KeyError,ValueError,OSError):pass
 else:raise AssertionError(mode)
payload=dict(endpoint_mode='EXACT',execution_mode='RECOVERY',status='LIVE_HOURLY',stock_research_timeline=[],stock_research_daily=[],zsxq_hourly={'items':[]})
for override in [dict(endpoint_mode='LATEST'),dict(execution_mode='NATURAL'),dict(stock_research_timeline=[1]),dict(stock_research_daily=[1]),dict(zsxq_hourly={'items':[1]})]:
 p=payload|override
 assert r.registered_lane(reads,p,h) is p
reads.snapshot=None
assert r.registered_lane(reads,payload,h) is payload
print('same-slot exact authenticated control, 8 invalid archives/checkpoints rejected, 6 nonempty/mode/unpinned cases preserved')
