import urllib.request,json,sys,subprocess,os
from pathlib import Path
def fetch(t):
 with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:18874/api/v4/preselection-pools?date='+t+'&limit=200&offset=0') as f:q=json.load(f)
 q['pools']=[p for p in q['pools'] if p['pool_id']=='a_d1_premarket_pool']
 return {k:q[k] for k in ('pools','trade_date','orders_sent','production_allowed','buy_gate_updated','RESEARCH_ONLY','ok','selected_date','requested_date','source_mode') if k in q}
subprocess.run(['node','tests/native.cjs',str(Path(os.environ['X'])/os.environ['DD'])],input=json.dumps([fetch(t) for t in ['20261217','20261218']]).encode(),check=True)
