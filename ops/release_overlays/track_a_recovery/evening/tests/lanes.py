"""Non-production receipt fixtures for independently missing lanes."""
import os,sys,tempfile,hashlib,json
from pathlib import Path as P
sys.path.insert(0,str(P(os.environ['X'])/'r16_v4_core'))
from v4_core.api import five_observation as f, panel_coverage as panel
binding=f._bound_input('20261216')
codes=sorted(panel._coverage('20261215')[1]['daily_symbol_coverage']['accepted_target_codes'])[:3]
wire=lambda o:json.dumps(o,sort_keys=True).encode()
sha=lambda raw:hashlib.sha256(raw).hexdigest()
ref=lambda raw:dict(bytes=len(raw),sha256=sha(raw))
base=dict(f.SAFE,mode='NATURAL',market='A',signal_date='20261215',target_date='20261216',generation=binding['generation'],panel_status='READY')
keys=['真193','航天发展B']
sources={k:sha(k.encode()) for k in keys}
for case in ['both','tamper','old','preview','unverified','future_A','wrong_strict']:
 with tempfile.TemporaryDirectory(dir=P.cwd()/'evening/tests') as t:
  f.STATE=P(t); index=f.STATE/'research/a_model_observation/20261216.json'
  files={}
  for k in keys:
   rows=[dict(ts_code=c,name='样本',position=i+1,market='A',stage_selection_eligible=False,trade_signal=False,s1='UNKNOWN',st=None,basis='离线测试',warning='隔离')for i,c in enumerate(codes)]
   doc=dict(base,status='NATURAL',rows=rows,source_sha256=sources[k],pool_id=k,count=3,reason='仅测试')
   if k==keys[0]:
    doc.update(evaluated=300,original_hits=1,strict=codes[:1],original_codes=codes[:1])
    if case=='wrong_strict':doc.update(strict=['00000.HK'],original_codes=['00000.HK'])
    if case=='preview':doc.update(mode='OFFLINE_REPLAY')
   else:doc.update(screened=3,original_hits=3,original_codes=codes)
   files[f.FILES[k]]=wire(doc)
  if case=='future_A':files[f.FILES['航天发展A']]=wire(doc)
  receipt=dict(base,pair=binding['pair'],producer_receipt_sha256=binding['receipt_sha256'],lane_sources=sources)
  files['观察回执.json']=wire(receipt)
  manifest=wire({k:ref(v)for k,v in files.items()})
  folder=f.STATE/'data/research/a_model_observation/20261216'/sha(manifest)
  folder.mkdir(parents=True);index.parent.mkdir(parents=True)
  (folder/'SHA256_MANIFEST.json').write_bytes(manifest)
  for k,v in files.items():(folder/k).write_bytes(v)
  head=dict(receipt,calendar_sha256=f.PIN,NO_CUTOVER_POLICY='ACTIVE',coverage=5572,missing=0,manifest_sha256=sha(manifest),observation_receipt_sha256=sha(files['观察回执.json']))
  if case=='old':head.update(signal_date='20261214')
  if case=='tamper':(folder/f.FILES[keys[0]]).write_bytes(b'{}')
  if case=='unverified':head.update(producer_receipt_sha256='0'*64)
  index.write_bytes(wire(head))
  if case in ('old','unverified'):
   try:f.combined(binding)
   except f.ERRORS:print('REJECT',case);continue
   raise AssertionError(case)
  for n in range(2):
   result=f.combined(binding)
   assert result['stage_selection_eligible'] is False and result['orders_sent'] is False
   groups=result['groups']
   assert groups[keys[1]]['count']==3 and groups['航天发展A']['count'] is None
   assert groups[keys[0]]['count']==(None if case in ('tamper','preview','wrong_strict') else 3)
  print('ISOLATED',case,'repeat stable','B',groups[keys[1]]['count'],'193',groups[keys[0]]['count'])
