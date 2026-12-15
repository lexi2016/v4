from pathlib import Path
import sys,os,json,copy
sys.path.insert(0,str(Path(os.environ['X'])/'r16_v4_core'))
from v4_core.publication_index import _native_research
d='2026-12-15'
base=Path(os.environ['H'])/'publications'/d/'research'
records={}
for f in sorted(base.glob('*/*.json')):
 if f.parent.name not in ('0830','0900','1000','1100','1200','1300','1400'):continue
 x=json.loads(f.read_bytes())
 if x['payload'].get('articles'):
  assert x['trade_date']==d and x['slot']==f.parent.name and x['publication_id']==f.stem
  records[x['slot']]=x
assert len(records)==7
before=copy.deepcopy(records)
p=_native_research(records,d)[0][0]
assert before==records
assert p==_native_research(dict(reversed(list(records.items()))),d)[0][0]
print('offline',len(records),p['hourly_raw_count'],p['article_count'],p['duplicate_count'],p['stock_pool_count'])
assert (p['hourly_raw_count'],p['article_count'],p['duplicate_count'],p['stock_pool_count'])==(3335,736,2599,420)
assert sum(len(v['batch_origins']) for v in p['articles'])==3335
assert max(len(v['batch_origins'])for v in p['articles'])==7
for x in p['articles']:
 origins=x['batch_origins']
 assert x['first_ingested_at']==min(records[o['slot']]['observed_at'] for o in origins)
 assert all(o['publication_id']==records[o['slot']]['publication_id'] for o in origins)
raw=records['0830']['payload']['articles'][0]
for k in ('source_title','stock_code','evidence_sentence','published_at','body_text'):
 records['0830']['payload']['articles']=[raw,dict(raw,**{k:'600001' if k=='stock_code' else 'different'})]
 assert _native_research({'0830':records['0830']},d)[0][0]['article_count']==2
print('content differences preserved; same input stable; first receipt & batch provenance verified')
r2=dict(raw,source_type='independent',source_name='other',url='different')
records['0830']['payload']['articles']=[raw,r2]
data=_native_research({'0830':records['0830']},d)[0][0]
assert len(data['articles'])==1 and len(data['articles'][0]['batch_origins'])==2
assert data['hourly_source_counts']=={'zsxq':1,'independent':1}
from v4_core.api import five_observation as five
from tempfile import TemporaryDirectory
from unittest.mock import patch
v=five._bound_input('20261215');assert v['symbols']==5572
with TemporaryDirectory(dir='pzero/web/tests') as td:
 root=Path(td).absolute()
 q=root/'research/a_model_observation/20261215.recovery.json';q.parent.mkdir(parents=True)
 r=Path('pzero/web/recovery.json').read_bytes();q.write_bytes(r)
 with patch.object(five,'STATE',root):
  b=five._verified_recovery(v)
  assert b['regime']=='R2' and len(b['rows'])==5 and not b['stage_selection_eligible']
  for key,val in [('generation','f'*64),('pair','e'*64),('target_date','20261216'),('market','X'),('symbols',5421)]:
   try:five._verified_recovery({**v,key:val})
   except (OSError,ValueError):pass
   else:raise AssertionError(key)
  q.write_bytes(r.replace(b'R2',b'R1'))
  try:five._verified_recovery(v)
  except ValueError:pass
  else:raise AssertionError('tamper')
print('independent origins and raw source counts; V4 managed receipt read, tamper, generation, pair, date, market and count verified')
