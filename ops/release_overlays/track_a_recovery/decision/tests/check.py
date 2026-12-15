"""Isolated, read-only check using the committed Native snapshot. No market acquisition or publication."""
import sys,json,os,copy,hashlib,importlib.util,datetime
from pathlib import Path
d=Path.cwd();sys.path.insert(0,str(d))
from intake import runtime
from hourly_check import contract
contract()
calendar,cfg,old=runtime()
def module(name,path):
 spec=importlib.util.spec_from_file_location(name,path)
 mod=importlib.util.module_from_spec(spec);sys.modules[name]=mod
 exec(compile(path.read_bytes(),str(path),'exec'),mod.__dict__)
 return mod
formal=module('v4_core.runner.formal_hourly_archive',Path(os.environ['Z'])/'formal_hourly_archive.py')
owner=module('v4_core.runner.workflow_owner',d/'decision/src/owner.py')
pub=old.publications;new=owner.WorkflowOwner(cfg)
day='2026-12-15'
stamp=owner.aware_timestamp
cutoff=stamp(day+'T09:35:00+08:00')
before=stamp(day+'T09:25:00+08:00')
head=pub.manifests.resolve('5b0431b57691e3d74621ec268004961e3907b17657ced8c0f3aff7a9f42aafca')
for slot in ('0830','0900'):
 r=pub.read_pinned(head,day,'research',slot)
 assert owner._late_hourly_material(r,day,slot,before) is None
 g=owner._late_hourly_material(r,day,slot,cutoff)
 assert g['publication_id']==r['publication_id']
 assert new._research_for_overnight(day,slot,cutoff)[0]['publication_id']==g['publication_id']
 assert new._research_for_overnight(day,slot,before)[1] is False
 print('verified',slot,len(g['payload']['articles']),g['observed_at'])
 for key,value in [('production_allowed',True),('orders_sent',True),('selection_eligible',True),('native_stage_eligible',True),('natural_execution_verified',True),('source_dispatch_sha256','0'*64),('source_observed_at',day+'T10:00:00+08:00'),('archive_date','20261214'),('article_count',0),('decision_available_at',day+'T09:25:00+08:00')]:
  x=copy.deepcopy(r);x['payload'][key]=value
  try:owner._late_hourly_material(x,day,slot,cutoff)
  except (ValueError,KeyError):continue
  raise AssertionError(key)
 x=copy.deepcopy(r);x['payload']['articles'][0]['stock_code']='000002'
 try:owner._late_hourly_material(x,day,slot,cutoff)
 except ValueError:pass
 else:raise AssertionError('changed article')
 print('11 tamper checks refused')
stage='STAGE_0930_0935'
stage_path=Path(os.environ['L'])/'state/stage/receipts/20261215'/stage/'receipt.json'
raw=stage_path.read_bytes();assert hashlib.sha256(raw).hexdigest().startswith('97119502cc2025d3')
receipt=json.loads(raw)
codes=(d/'late/evidence/正式采集340只.txt').read_bytes()
assert hashlib.sha256(codes).hexdigest()=='d60a60e4dc83a399e2e6f98869cf336d8eb1c2237cc19e843535cd0ab8353d48'
def sym(x):
 if '.' in x:return '.'.join(x.split('.')[::-1])
 return x+'.'+('SH' if x.startswith(('60','68')) else 'SZ' if x.startswith(('00','30')) else 'BJ')
source={'observed_at':cutoff.isoformat(),'markets':{'A':{'candidate_rows':[{'symbol':sym(k)} for k in codes.decode().splitlines()]}},'upstream_evidence':{'d1_composite_id':head.publication_id,'d1_publication_id':head.references[day+'/pool/d1']}}
base={'markets':{'A':{'rows':[{'symbol':sym(x['code']),'rank':x['rank'],'score':x['score']} for x in receipt['markets']['A_SHARE']['rows']]},'HK':{'rows':[]}}}
def test(st,src):
 payload=copy.deepcopy(base)
 new._attach_late_research(src,payload,day,st,cutoff)
 out=payload['markets']['A'].pop('late_research',None)
 assert payload==base
 return out
assert test('STAGE_0925',source) is None
value=test(stage,source)
assert len(value['sources'])==2 and not value['rejected_slots']
print('OFFLINE evidence by slot',[(x['slot'],x['matched_candidates'],x['matched_articles'],len(x['selected_evidence'])) for x in value['sources']])
wrong=copy.deepcopy(source);wrong['upstream_evidence']['d1_publication_id']='a'*64
assert test(stage,wrong)['rejected_slots']==['STAGE_RESEARCH_SCOPE_UNBOUND']
from unittest.mock import patch
read=pub.read_pinned
def bad(snapshot,day,kind,slot):
 if slot=='0830':raise ValueError('wrong')
 return read(snapshot,day,kind,slot)
with patch.object(new.publications,'read_pinned',side_effect=bad):
 check=test(stage,source)
 assert check['rejected_slots']==['0830'] and [x['slot'] for x in check['sources']]==['0900']
items,gaps=new._overnight_materials({'A':day},day,cutoff)
late=[r for r in items if 'handoff_slot' in r]
print('OFFLINE materials',len(late),len({r['symbol'] for r in late}))
assert len(late)>800 and all(x['selection_eligible'] is False and not x['symbol'].endswith('.HK') and not x['symbol'].startswith('699041') for x in late)
print('PARTIAL only; unchanged rankings; slot isolation; invalid D1 pin and early stage denied; no publication')
