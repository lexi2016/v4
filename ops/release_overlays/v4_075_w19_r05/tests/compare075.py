import json,math,hashlib
from pathlib import Path
summary={}
for run in ('before','revised','final8','live'):
 d=Path(run)/'evidence'
 if not (d/'concurrency_summary.json').exists():continue
 rows=[json.loads(s) for s in (d/'concurrency_latency.jsonl').read_bytes().splitlines()]
 assert len(rows)==500
 def p99(R):return sorted(v['ms'] for v in R)[math.ceil(len(R)*.99)-1]
 ref={r['path']:[r['bytes'],r['sha256']] for r in rows}
 assert len(ref)==5 and all([r['bytes'],r['sha256']]==ref[r['path']] and r['status']==200 for r in rows)
 checks=json.load(open(d/'concurrency_summary.json'))['tiers']['4']
 assert checks['max_inflight']==4
 c=[r for r in rows if '/research/lane?' not in r['path']]
 g=[r for r in rows if '/research/lane?' in r['path']]
 summary[run]=dict(pid=rows[0]['pid'],started=rows[0]['at'],finished=rows[-1]['at'],core_ms=p99(c),full_ms=p99(g),all_ms=p99(rows),max_inflight=4,contracts=ref,samples=len(rows),byte_match=True,steady=checks['steady'],peak=checks['peak'])
 if run in ('live','final8'):assert ref==summary['revised']['contracts']
 print(run,summary[run]['core_ms'],p99(g),p99(rows))
Path('evidence/comparison.json').write_text(json.dumps(summary,indent=2))
