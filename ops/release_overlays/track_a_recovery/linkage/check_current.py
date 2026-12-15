from pathlib import Path
import json,os,hashlib,collections,datetime
d=Path(os.environ['L'])/'state/data'
path=d/'current/20261215/A_SHARE_STAGE_ACQUISITION_UNIVERSE_V3/current.json'
sha=lambda x:hashlib.sha256(x).hexdigest()
raw=path.read_bytes()
c=json.loads(raw)
assert c['status']=='READY' and c['trade_date']=='20261215'
p=d/c['artifact_relative']
a=p.read_bytes()
assert p.resolve()==p and p.is_relative_to(d) and sha(a)==c['artifact_bytes_sha256']
doc=json.loads(a)
assert doc['trade_date']==c['trade_date'] and doc['authority']=='STRICT_PHYSICAL_POOL_SNAPSHOT' and doc['stage_selection_eligible'] is True
assert doc['status']=='READY' and doc['source_merge_role']=='STAGE_ACQUISITION_INPUT'
codes=doc['codes'];sources=doc['code_sources']
assert len(codes)==len(set(codes))==len(sources)==c['row_count']==doc['row_count'] and set(codes)==sources.keys() and all(sources.values())
assert sha(json.dumps(codes,separators=(',',':')).encode())==doc['codes_sha256']==c['codes_sha256']
for k in ('orders_sent','production_allowed','buy_gate_updated'):assert c[k] is False and doc[k] is False
log=Path(os.environ['L'])/'state/stage/logs/scheduler/stdout.log'
with log.open('rb') as f:
 f.seek(-32768,2)
 line=next(json.loads(b) for b in reversed(f.read().splitlines()) if b'PREP_0915' in b and b'20261215' in b and any(n.get('node_id')=='PREP_0915' and n.get('dispatch_mode')=='NATURAL' for n in json.loads(b)['nodes']))
node=next(v for v in line['nodes'] if v['node_id']=='PREP_0915')
assert node['dispatch_mode']=='NATURAL' and node['status']=='READY' and line['trade_date']==c['trade_date']
print(json.dumps(dict(observed_at=datetime.datetime.now().astimezone().isoformat(),node=node,run=c['run_id'],current_sha=sha(raw),artifact_sha=sha(a),count=len(codes),by_source=dict(collections.Counter(k for v in sources.values() for k in v)),overlap=sum(len(v)>1 for v in sources.values()),sets=dict(collections.Counter('|'.join(sorted(v)) for v in sources.values())),BJ=sum(i.startswith('A.92') for i in codes)),indent=2))
