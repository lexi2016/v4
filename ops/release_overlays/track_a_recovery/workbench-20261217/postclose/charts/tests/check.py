import urllib.request,json,sys,subprocess,os
from pathlib import Path
def fetch(t):
 with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:18874/api/v4/preselection-pools?date='+t+'&limit=200&offset=0') as f:q=json.load(f)
 q['pools']=[p for p in q['pools'] if p['pool_id']=='a_d1_premarket_pool']
 return {k:q[k] for k in ('pools','trade_date','orders_sent','production_allowed','buy_gate_updated','RESEARCH_ONLY','ok','selected_date','requested_date','source_mode') if k in q}
subprocess.run(['node','tests/native.cjs',str(Path(os.environ['X'])/os.environ['DD'])],input=json.dumps([fetch(t) for t in ['20261217','20261218']]).encode(),check=True)
import ast,datetime as dt,re
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace
source=Path(os.environ['X'])/os.environ['AA']/'panel_coverage.py'
fn=next(node for node in ast.parse(source.read_bytes()).body if isinstance(node,ast.FunctionDef) and node.name=='_chart_evidence')
def must(v):
 if not v:raise ValueError()
g=dict(STATE=Path('/nonexistent'),require=must,SHA=re.compile(r'[0-9a-f]{64}'),datetime=dt.datetime,decode=json.loads)
exec(compile(ast.Module(body=[fn],type_ignores=[]),'test','exec'),g)
entry=json.loads(next(open('private/sample')))
def probe(r):
 def read(p,*a,**k):
  if p.name.endswith('sha256'):return b'a'*64
  return json.dumps(r if p.name.startswith('chart.') else {entry['symbol']:'1'*64}).encode()
 g['read']=read
 return g['_chart_evidence'](entry['source'],entry['symbol'],entry['numeric'],entry['row'],entry['generation'],entry['bars'][-1]['p'][3])
assert len(probe(entry)['bars'])==120
for key in ['market','generation','source','symbol','numeric','row','orders_sent','stage_selection_eligible','score_sha','formula','status','future','duplicate','NaN','hold','partial','overlong']:
 r=deepcopy(entry)
 if key=='future':r['bars'][-1]['t']+=1
 elif key=='duplicate':r['bars'][0]=r['bars'][1]
 elif key=='NaN':r['bars'][0]['p'][3]=float('nan')
 elif key=='hold':r['hold']['kb_hold_score_min']=0
 elif key=='partial':r['hold']['kb_hold_score_status']='PARTIAL_UNKNOWN'
 elif key=='overlong':r['bars']*=2
 else:r[key]='bad'
 try:probe(r)
 except ValueError:pass
 else:raise AssertionError(key)
print('chart binding and malformed OHLC, score and dates: 17 negatives PASS')
n=0
for r in map(json.loads,open('private/full2')):
 entry=r
 assert len(probe(r)['bars'])==120
 n+=1
assert n==77
print('77/77 exact display payloads passed isolated validation')
