"""Verify producer clock coverage from the pinned adjustment snapshot; never write a certificate."""
import json,hashlib,collections,sys,re
from pathlib import Path
source=json.load(open(sys.argv[1]))['adjustment']
raw=Path(source['path']).read_bytes()
assert hashlib.sha256(raw).hexdigest()==source['sha256']
a=json.loads(raw)
f=a['research_factor_receipts']
out={k:f[k] for k in ['asof_date','finished_at','provider_revision_scope_limit','historical_PIT','provider_revision_coverage','no_provider_refresh','provider_call_count','counts']}
out['generation_snapshot_sha256']=source['sha256']
out['selector_methods']=collections.Counter(v['source_method'] for v in a['symbols'].values())
refs=[(c,r['native_update_receipt']) for c,v in a['symbols'].items() for r in v['raw_files'] if r.get('native_update_receipt')]
results=collections.Counter()
proof=hashlib.sha256()
for code,r in sorted(refs,key=lambda x:x[0]):
 p=Path(r['path'])
 assert not re.search('VAL12|VAULT',str(p),re.I) and p.resolve()==p and p.parent.name=='native_daily_history'
 raw=p.read_bytes()
 assert hashlib.sha256(raw).hexdigest()==r['sha256']
 proof.update((code+'|'+r['sha256']+'\n').encode())
 doc=json.loads(raw)
 results['verified']+=1
 for key in ('data_available_at','observed_at','effective_at'):
    results[key]+=int(bool(doc.get(key)))
out.update(native_receipt_counts=results,native_ordered_sha256=proof.hexdigest())
print(json.dumps(out,indent=2,ensure_ascii=False))
