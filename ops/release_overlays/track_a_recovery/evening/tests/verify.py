"""Isolated contract regression. Never call the live scheduler or the selection engine."""
import os,sys,json,hashlib,tempfile,importlib.util,datetime as dt
from pathlib import Path as P
from unittest.mock import patch
d=P.cwd()/'evening'
sys.path[:0]=[str(P(os.environ['X'])/'r16_v4_core'),os.environ['M']]
from v4_core.api import five_observation as r, panel_coverage as panel
from v4_core.api.verified_reader import require
from infrastructure.owned_io import SafeRoot
spec=importlib.util.spec_from_file_location('preview',d/'main/stage/dualcore_freeze.py')
w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
sha=lambda b:hashlib.sha256(b).hexdigest()
target='20261216'
binding=r._bound_input(target)
assert binding['symbols']==5572
eligible=sorted(panel._coverage('20261215')[1]['daily_symbol_coverage']['accepted_target_codes'])
signal=binding['signal_date']
class Clock(dt.datetime):
 @classmethod
 def now(cls,tz=None):return dt.datetime(2026,12,16,8,10,tzinfo=w.ZONE)
def raises(fn):
 try:fn()
 except r.ERRORS:return
 raise AssertionError('accepted invalid proof')
def case(where,regime,fault=None):
 with patch.object(P,'home',return_value=where),patch.object(r,'datetime',Clock):
  r.STATE=where/'Library/Application Support/com.lexi.v4.local/state'
  source=dict(w.FLAGS,mode='DAILY_SIGNED',source_verified=True,date=signal,pit_certified=False,
              factor_exclusions=0,raw_key_failures_in_signed_set=0,NO_CUTOVER_POLICY=True,
              source_generation=binding['generation'],paired=dict(id=binding['pair']),
              source=dict(sha256=binding['receipt_sha256']),observed_at=signal+'T23:03:03+08:00',
              market_info=dict(trade_date=signal,universe_quote_rows=5572,market_regime=regime,breadth_valid=5400,above_ma60=800 if regime=='R1' else 2000))
  if fault=='old':source['source_generation']='0'*64
  if fault=='recovery':source['mode']='RECOVERY_RESEARCH_ONLY'
  if fault=='pair':source['paired']['id']='0'*64
  inc=w.wire(source)
  manifest=w.wire(dict(increments=[dict(files={'receipt':dict(sha256=sha(inc))})]))
  meta=dict(w.FLAGS, owner="V4_MAIN_0800", signal_date=signal,target_trade_date="2026-12-16",config_sha256=w.CONFIG)
  stocks,receipts,legs={},{},{}
  for key in (['B1-60','OLD28_R1'] if regime=='R1' else ['B1-60']):
   codes=[c for c in eligible if c.endswith('.SZ')][:5]
   csv=('ts_code\n'+'\n'.join(codes)+'\n').encode()
   stocks[key]=[dict(ts_code=c,name='隔离样本')for c in codes]
   stamp='08:30:00' if fault=='late' and key=='B1-60' else '08:01:12'
   rec=w.wire(dict(meta,contract_id=key,market_regime=regime,row_count=5,observed_at='2026-12-16T'+stamp+'+08:00',artifact_sha256=sha(csv),artifact_bytes=len(csv),inputs_sha256=sha(manifest),scores_sha256=sha(b'test'),run_mode='NATURAL'))
   receipts[key]=rec.decode()
   legs[key]=dict(receipt=dict(bytes=len(rec),sha256=sha(rec)),artifact=dict(bytes=len(csv),sha256=sha(csv)))
  if fault=='tamper':stocks['B1-60'].reverse()
  idx=w.wire(dict(meta,frozen_sources=dict(pools=legs)))
  result=w._display(target,manifest,idx,dict(sha256=sha(idx)),inc,receipts,stocks)
  assert result['status']=='PUBLISHED'
  if fault in ('old','pair','recovery'):raises(lambda:r.natural(binding));return
  v=r.natural(binding)
  assert v['groups']['航天发展A']['count'] is None and v['stage_selection_eligible'] is False
  assert v['groups']['B1-60']['count']==(None if fault else 5)
  assert v['groups']['OLD28_R1']['count']==(5 if regime=='R1' else None)
  assert (v['groups']['OLD28_R1']['status']=='NOT_RUN')==(regime!='R1')
  raises(lambda:w._display(target,manifest,idx,dict(sha256=sha(idx)),inc,receipts,stocks))
  file=r.STATE/'research/a_model_observation/natural'/(result['sha256']+'.json')
  file.write_bytes(file.read_bytes()+b' ')
  raises(lambda:r.natural(binding))
with tempfile.TemporaryDirectory(dir=d/'tests') as tmp:
 for n,mode in enumerate(('R1','R2','old','recovery','pair','late','tamper')):
  case(P(tmp)/str(n),'R2' if mode=='R2' else 'R1',None if mode.startswith('R') else mode)
  print('ISOLATED',mode,'pass')
