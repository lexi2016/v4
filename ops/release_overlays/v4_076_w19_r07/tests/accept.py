import json,math,sys,hashlib,os,collections,statistics
from pathlib import Path
U=Path(os.environ['U']); matrix=json.loads((Path(os.environ['PRE'])/'livepaths.json').read_bytes())
assert len(matrix)==134
def get(f):return json.loads(f.read_bytes())
def lines(f):return [json.loads(l) for l in f.read_bytes().splitlines()]
def n99(v):return sorted(v)[math.ceil(len(v)*.99)-1]
def compare(run,after):
 root=U/run;out=root/'evidence';pid=int((root/'new.pid').read_text())
 serial=lines(out/'requests_30r.jsonl');mixed=lines(out/'concurrency_latency.jsonl')
 assert all(x['pid']==pid for x in serial+mixed)
 rounds=lines(out/'rss_30r.jsonl')
 assert len(rounds)==30 and len(serial)==4020 and all(not x['unexpected'] for x in rounds)
 assert all({r['path']:r['status'] for r in serial if r['cycle']==n}==matrix for n in range(1,31))
 stats=get(out/'concurrency_summary.json')['tiers']['4']
 assert stats['max_inflight']==4 and len(mixed)==500 and all(x['status']==200 for x in mixed)
 reference={x['path']:(x['bytes'],x['sha256']) for x in lines(U/'reference'/'evidence/concurrency_latency.jsonl')}
 samples=lines(U/'reference'/'evidence/concurrency_latency.jsonl')
 assert len(samples)==500 and all(x['pid']==21243 and x['status']==200 and (x['bytes'],x['sha256'])==reference[x['path']] for x in samples)
 assert len(reference)==5 and all((x['bytes'],x['sha256'])==reference[x['path']] for x in mixed)
 assert all(sum(x['path']==k for x in mixed)==100 for k in reference)
 core=[x for x in mixed if '/research/lane?' not in x['path']]
 p99={k:n99([x['ms'] for x in mixed if x['path']==k]) for k in reference}
 result=dict(pid=pid,requests=len(serial),matrix=134,cycles=30,expected=collections.Counter(matrix.values()),errors=0,concurrency=4,observations=len(mixed),p99_ms=p99,core_ms=n99([x['ms'] for x in core]),all_ms=n99([x['ms'] for x in mixed]),peak=max(stats['peak'],max(x['peak'] for x in rounds)),steady=max(stats['steady'],max(x['steady'] for x in rounds)),byte_match=500)
 if after:
  slow=get(out/'slow.json');screen=get(out/'snap-memory.json');ui=get(out/'check.json')
  assert slow['pid']==pid and max(slow['p99'].values())<200 and slow['first_bytes']<100000
  assert result['core_ms']<200 and all(p99[x['path']]<200 for x in core)
  assert all(not ui[k] for k in ('errors','failed','external'))
  assert all((out/('offline-'+name+str(w)+'.png')).stat().st_size>5000 for w in (887,390) for name in ('card','daily','board','report','dual','stage','drawer','unique','topics','sources','semantic','hongkong'))
  result.update(steady=max(result['steady'],screen['steady']),peak=max(result['peak'],screen['peak'],slow['rss']),summary_bytes=slow['first_bytes'],slow_read=slow['p99'],screens=24,console_errors=0,page_errors=0,offline_requests=0)
  assert result['steady']<=220 and result['peak']<=250
  semantic=get(out/'semantic.json')
  assert semantic['pid']==pid and semantic['p99_ms']<1000 and semantic['n']==200
  result.update(search_p99=semantic['p99_ms'],search_n=semantic['n'],delta=round(result['steady']-get(U/'evidence/reference-result.json')['steady'],5),semantic_delta=semantic['delta'])
  assert result['delta']<=2 and result['semantic_delta']<=2
  if run.startswith('final'):
   roster=lines(out/'roster.jsonl')
   assert len(roster)==115 and all(r['status']==200 and r['len'] and not r['errors'] and not r['failed'] and not r['blocked'] for r in roster)
   result.update(route_scenarios=115,raw_state_cases=sum(bool(r['untranslated']) for r in roster))
 return result
if __name__=='__main__':
 run=sys.argv[1];v=compare(run,run!='reference')
 (U/'evidence'/(run+'-result.json')).write_text(json.dumps(v,indent=2))
 print(v)
