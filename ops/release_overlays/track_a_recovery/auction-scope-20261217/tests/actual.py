"""In-memory audit of immutable inputs. No business run or replay of the scheduler."""
import json,os,sys,hashlib,importlib.util
from pathlib import Path
from collections import Counter
sys.path.insert(0,os.environ["ST"])
from infrastructure import a_auction_final as a
from stage_center.candidate_input import read_candidate_input
from stage_center.acquisition import SourceResult,StageUniverseBinding,build_plan
from stage_center.selection import select_a_0925_auction
r=Path(os.environ["R"]); day='20261217'; root=Path(os.environ['L'])/'state/data'
spec=importlib.util.spec_from_file_location('stage_center.a_share_membership',r/'src/member.py')
m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)
c=read_candidate_input(root,day)
obs=(Path(os.environ['O'])/'evidence/observation.json').read_bytes()
assert hashlib.sha256(obs).hexdigest()=='2821c160fe9c5a9bd3207c5f9b1bb3ecb81297ac132fa9e21679bec5a496cd84'
doc=json.loads(obs)
# Same immutable bytes already authenticated by the owner reader before the audit.
raw=(root/'stage_inputs'/a._receipt_relative(day)).read_bytes()
o=json.loads(raw)
o['receipt_sha256']=hashlib.sha256(raw).hexdigest()
assert hashlib.sha256(a._canonical(o['batch'])).hexdigest()==doc['batch_sha256'] and o['requested_codes']==list(c.codes)
assert o['receipt_sha256']==doc['owner_sha256'] and o['batch_sha256']==doc['batch_sha256'] and c.current_sha256==doc['roster_sha256']
assert o['batch']['source_authority']=='FUTU_WAITING_OPEN_TWO_PRINTS'
assert not any('is_final_auction_match' in row for row in o['batch']['rows'])
scope=m.resolve_membership(c,day,environ={})
b=StageUniverseBinding.ready(market="A_SHARE",trade_date=day,role='A_SHARE_STAGE_ACQUISITION_UNIVERSE_V2',codes=scope.codes,source_run_id=c.run_id,sha256=c.current_sha256,evidence=scope.evidence)
plan=build_plan(root,day,'STAGE_0925',candidate=c,universe_bindings={'A_SHARE':b})
assert m.opening_owner_plan(plan).codes_for('A_SHARE')==c.codes
assert len(c.codes)==281 and len(scope.codes)==278 and set(c.codes)-set(scope.codes)=={'A.159922','A.560010','A.588080'}
rows=a._stage_rows(o,a.auction_clocks(day)[0])
missing=tuple(z['code'] for z in o['exchange_partition']['quarantined']+o['batch']['quarantined'])
source=scope.source(SourceResult('a_share_final_auction','PARTIAL_WITH_ROWS',rows=rows,requested_rows=281,missing_symbols=missing))
assert len(source.rows)==212 and len(source.missing_symbols)==66
assert set(source.missing_symbols)|{v['code'] for v in source.rows}==set(b.codes)
from stage_center.live_collectors import production_selection_builders
builder=production_selection_builders("STAGE_0925")["A_SHARE"]
raw=dict(artifact_sha256=o["batch_sha256"],status=source.status,requested_rows=source.requested_rows,missing_symbols=source.missing_symbols,cannot_confirm=["LATE_REVIEW_ONLY","NO_EXPLICIT_FINAL_MARKER"],source_evidence=["FUTU_WAITING_OPEN_TWO_PRINTS"])
result=builder(source,plan,raw)
print('OFFLINE projection only',len(rows),len(source.rows),len(source.missing_symbols),len(result['rows']))
print([(x['code'],x['score'],y['symbol'],y['score']) for x,y in zip(result['rows'],doc['rows'])])
assert [(v['code'][2:],v['score'])for v in result['rows']]==[(v['symbol'][:6],v['score'])for v in doc['rows']]
assert all(v['formal_eligible'] is False for v in result['rows'])
print('10/10 exactly matched symbol, rank and score. No eligibility or original upstream final field.')
