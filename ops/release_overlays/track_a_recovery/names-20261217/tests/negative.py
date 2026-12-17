"""Isolate display-only corruption checks, no writes to registered inputs."""
from pathlib import Path
import os,sys,json,hashlib
from unittest.mock import patch
src=Path(os.environ['X'])/'r16_v4_core'
sys.path.insert(0,str(src))
from v4_core.api import panel_coverage as pc
day='20261217'
base=pc.STATE/'data/stage_inputs/final_opening'/day/'STAGE_0925'
r=pc.decode(pc.read(base/'receipt.json'));run=r['candidate_run_id'];pin=r['candidate_current_sha256'];codes=r['requested_codes']
expected=pc._opening_names(day,run,pin,codes)
assert expected[0]['002708.SZ']=='光洋股份'
for args in [(day,run+'x',pin,codes),(day,run,'0'*64,codes),(day,run,pin,codes[::-1]),(day,run,pin,codes[:-1])]:
 assert pc._opening_names(*args)==({},None)
print('wrong run, roster SHA, order and truncation rejected')
orig=pc.read
for mode in ['no_receipt','seal_changed','bad_batch','disagree','date_changed','wrong_symbol','wrong_market','flag']:
 x=json.loads(json.dumps(r))
 if mode=='flag':x['orders_sent']=True
 if mode=='wrong_market':x['batch']['market']='HK'
 if mode=='disagree':x['batch']['print_proof']['SZ.002708'][1]['quote']['name']='样本冲突'
 if mode=='wrong_symbol':x['batch']['print_proof']['SZ.002708'][0]['quote']['code']='SH.002708'
 if mode=='date_changed':x['batch']['print_proof']['SZ.002708'][0]['end']='2026-12-18T09:25:01+08:00'
 sha=lambda data:hashlib.sha256(data).hexdigest()
 blob=lambda d:json.dumps(d,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
 x['batch_sha256']=sha(blob(x['batch'])) if mode!='bad_batch' else '0'*64
 seal=blob(dict(owner_receipt_sha256=sha(blob(x)),batch_sha256=x['batch_sha256']))
 def read(path,expected=None,**kwargs):
  global count
  if path.name=='receipt.json.seal.json':
   count+=1
   return seal if count<2 or mode!='seal_changed' else b'{}'
  if path.name=='receipt.json':
   if mode=='no_receipt':raise FileNotFoundError()
   assert sha(blob(x))==expected
   return blob(x)
  return orig(path,expected,**kwargs)
 count=0
 with patch.object(pc,'read',side_effect=read):
  names,h=pc._opening_names(day,run,pin,codes)
  assert '002708.SZ' not in names
  if mode in ('date_changed','disagree','wrong_symbol'):assert names['688209.SH']=='英集芯'
  else:assert names=={} and h is None
 print(mode,'PASS')
