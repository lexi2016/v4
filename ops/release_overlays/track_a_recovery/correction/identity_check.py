from pathlib import Path as P
import os,sys,plistlib,json
e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
os.environ.update({k:v for k,v in e.items() if k.startswith('V4_')})
app=P(os.environ['G']);sys.path.insert(0,str(app))
from ops import research_panel_qfq as q
from ops.research_a_daily_physical import scheduled_storage
r=json.loads((P(os.environ['RUNQ'])/'stage_status.json').read_bytes())
s=json.loads(P(r['adjustment_snapshot']['path']).read_bytes())
args=dict(driver_path=app/'ops/vendor/data_layer_daily_formula_increment_update_v1.py',formula_path=P(e['V4_RESEARCH_PANEL_A_CANONICAL_FORMULA']).resolve(),contract_csv=P(e['V4_RESEARCH_PANEL_A_CONTRACT_CSV']).resolve())
with scheduled_storage():
 a=q.generation_identity(s,**args,input_root=P(r['adjustment_snapshot']['path']).parents[1])
 print('identity mismatches',[k for k,v in a.items() if r[k]!=v])
 assert all(r[k]==v for k,v in a.items())
