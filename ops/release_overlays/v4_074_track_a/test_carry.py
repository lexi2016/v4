import os,sys,json,importlib.util,copy
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from datetime import datetime
import pytest
sys.path.insert(0,os.environ['NAT'])
import v4_core.runner as runner
runner.__path__.insert(0,str(Path(os.environ['NR']).resolve()))
import v4_core.runner.stage_a_shared_handoff as stage
from v4_core.runner import plan
from v4_core.runner.workflow_owner import REAL_CAPTURE
def load(p):
 spec=importlib.util.spec_from_file_location('v4_core.runner.checked_owner',p)
 mod=importlib.util.module_from_spec(spec)
 sys.modules[spec.name]=mod
 spec.loader.exec_module(mod)
 return mod.WorkflowOwner
day='2026-12-14'
now=datetime.fromisoformat(day+'T15:02:10+08:00')
at=day+'T15:01:30+08:00'
def run(cls,scenario):
 row={'symbol':'600000.SH'}
 group={'candidate_rows':[row],'status':'READY'}
 proof={'shared_aggregate_pit':True,'rejected_rows':[],'shared_raw_rows':1,'shared_requested_rows':1,'raw_artifact_sha256':'d'*64,'manifest_sha256':'e'*64}
 claim={'status':'READY',**proof}
 obj=NS(config=NS(data_dir=Path.cwd()/'box'))
 rec={'trade_date':day,'observed_at':at,'input_sha256':'f'*64,'payload':{'shared_a_source':claim},'execution_mode':'NATURAL'}
 source={'markets':{'A':group,'HK':{'status':'READY'}},'capture_mode':REAL_CAPTURE,'observed_at':at,'upstream_evidence':{'shared_stage_a':claim,'market_counts':{'A':{'eligible_d1_rows':1,'same_window_verified':1}}}}
 if scenario=='HK_ONLY':del source['markets']['A']
 if scenario=='A_ONLY':del source['markets']['HK']
 if scenario=='neither':source['markets']={}
 if scenario=='counts':source['upstream_evidence']['market_counts']={}
 if scenario=='bad_hash':rec['input_sha256']='0'*64
 if scenario=='late':source['observed_at']=day+'T15:03:00+08:00'
 if scenario=='partial':group['status']='PARTIAL'
 snapshot=copy.deepcopy(source)
 with patch.object(stage,'owner_pin',return_value='c'*64),patch.object(stage,'read_packet',return_value={}) as rp,patch.object(stage,'stage_group_for_d1',return_value=(group,proof)):
  try:
   bound,sha,pr=cls._registered_stage7_a_input(obj,rec,source,'f'*64,now)
   assert scenario in ('A_ONLY','both') and source==snapshot and pr==proof
   return 'BOUND'
  except ValueError as ex:
   assert scenario not in ('A_ONLY','both') and not rp.called and source==snapshot
   return str(ex)
old=load(Path(os.environ['NR'])/'workflow_owner.py')
try:run(old,'HK_ONLY')
except KeyError as ex:assert ex.args==('A',); print('original KeyError A reproduced')
else:raise AssertionError
new=load(Path('backend/native/workflow_owner.py'))
for case in ('HK_ONLY','A_ONLY','both','neither','counts','bad_hash','late','partial'):print(case,run(new,case))
