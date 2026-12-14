"""Read exact stock universe through original paired downstream, without scoring or overwriting daily product."""
import os,sys,json,plistlib,hashlib
from pathlib import Path as P
e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
os.environ.update({k:v for k,v in e.items() if k.startswith('V4_')})
sys.path.insert(0,e['V4_APP_ROOT'])
from ops import research_storage_pair as pair,research_panel_qfq as q,research_panel_daily_product as daily
from ops.research_panel_trade_date import trade_date_scalar
root=P(e['V4_RESEARCH_PANEL_A_DATA_ROOT']);day=20261214
os.environ['V4_RELEASE_MANIFEST_SHA256']=q.sha(P(e['V4_RELEASE_MANIFEST_PATH']))
info=json.loads(P('evidence/candidate.json').read_bytes())
with pair.request_binding(root) as lease:
 assert lease.manifest['identity']['generation_id']==info['generation_id']
 required=set(json.loads(P(lease.manifest['identity']['adjustment_snapshot']['path']).read_bytes())['daily_symbol_coverage']['accepted_target_codes'])
 for role,path in lease.paths.items():
  f=q.pq.ParquetFile(path)
  t=f.read(columns=['ts_code','close'],filters=[('trade_date','=',trade_date_scalar(f.schema_arrow,day))])
  codes=t.column(0).to_pylist()
  assert len(codes)==len(set(codes))==5572 and set(codes)==required
  assert all(v and 0<v<float('inf') for v in t.column(1).to_pylist())
  print(role,len(codes),hashlib.sha256('\n'.join(sorted(codes)).encode()).hexdigest(),flush=True)
 c=daily.SourceContext(root,day)
 assert c.generation==info['generation_id']
 cov=c.snapshot['daily_symbol_coverage'];required=set(cov['accepted_target_codes'])
 print('original downstream',len(c.source_scope),len(c.scope),c.generation,flush=True)
 gaps=set(c.scope)-required
 assert len(required)==5572 and len(c.scope)==5579 and required<=set(c.scope)
 assert gaps=={'002305.SZ','002717.SZ','301611.SZ','603213.SH','688121.SH','688130.SH','688496.SH'}
 assert gaps<=set(cov['raw_quarantined_target_codes'])
 print('still quarantined',sorted(gaps))
 c.unchanged()
