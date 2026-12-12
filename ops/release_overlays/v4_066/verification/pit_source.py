from ops.research_panel_qfq import panel_contract
from pathlib import Path
import sys,json,hashlib,collections
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
p=Path(json.load(open(Path(sys.argv[1])/'m5b.json'))['selector']['path'])
x=panel_contract(p);r=x['generation_manifest_path'];y=json.load(open(r))
s=x['adjustment_snapshot'];assert sha(s['path'])==s['sha256']
a=json.load(open(s['path']))
refs={k:sha(Path('ops')/name) for k,name in [('adapter_sha256','research_panel_qfq.py'),('delta_owner_sha256','research_panel_delta.py'),('logical_reader_sha256','research_panel_logical.py')]}
assert refs=={k:x[k] for k in refs}
print(json.dumps(dict(selector_sha=sha(p),generation=x['generation_id'],refs=refs,manifest_sha=sha(r),adjustment=s,footer={k:x.get(k) for k in ['pit_certified','generation_manifest_path','price_provider','target_trade_date','cutoff']},owner={k:y.get(k) for k in ['status','final_status','pit_certified','authority','selector','target_trade_date','cutoff']},observed_at=a['observed_at'],historical_PIT=a['historical_PIT'],total=len(a['symbols']),per_symbol_clocks={k:sum(k in v for v in a['symbols'].values()) for k in ['data_available_at','observed_at','effective_at']},event_fields=sorted(set().union(*(e.keys() for z in a['symbols'].values() for e in z['events']))),raw_fields=sorted(set().union(*(e.keys() for z in a['symbols'].values() for e in z['raw_files'] if isinstance(e,dict))))),indent=2))
