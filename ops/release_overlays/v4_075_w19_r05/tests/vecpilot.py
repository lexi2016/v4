"""Synthetic retrieval only. No model download, financial data, trade or service access."""
import os,sys,tempfile,resource,json,hashlib,time,statistics,math,importlib.util
from pathlib import Path
import numpy as np
base=Path.cwd();home=Path.home(); roots=[home/x for x in ('.cache/huggingface/hub','.cache/torch','.cache/modelscope','.cache/rapid-mlx','.ollama/models','.lmstudio/models','.omlx/models','Models','Library/Application Support/oMLX','Library/Caches/huggingface','Library/Caches/torch','Library/Caches/torch_extensions')]
report=dict(host='Apple M5 Max',ram_bytes=137438953472,python=sys.version.split()[0],numpy=np.__version__,seed=7541,network=False,model_loaded=False,mode='SYNTHETIC_RETRIEVAL_ONLY',packages={k:importlib.util.find_spec(k) is not None for k in ('torch','mlx','transformers','safetensors','numpy','faiss','sqlite_vec')})
matches=[];checked={}
for root in roots:
 if not root.exists() or root.resolve()!=root:checked[str(root.relative_to(home))]='unavailable';continue
 count=0
 for d,sub,files in os.walk(root,followlinks=False):
  path=Path(d)
  if len(path.relative_to(root).parts)>=5:sub[:]=[]
  for n in sub+files:
   count+=1
   if 'bge' in n.lower() and 'm3' in n.lower():matches.append(str((path/n).relative_to(home)))
 checked[str(root.relative_to(home))]=count
report.update(cache_names_examined=checked,matches=matches)
rng=np.random.default_rng(report['seed'])
def peak():return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/2**20
report['peak_start_MiB']=peak()
report['trials']=[]
for n in [364,5289,10000]:
 with tempfile.TemporaryDirectory(dir=base/'box') as tmp:
  f=Path(tmp)/'mock.f32'
  start=time.perf_counter()
  with f.open('xb') as w:
   for i in range(0,n,256):
    x=rng.standard_normal((min(256,n-i),1024),dtype=np.float32)
    x/=np.linalg.norm(x,axis=1)[:,None]
    w.write(x.tobytes())
   w.flush();os.fsync(w.fileno())
  elapsed=time.perf_counter()-start
  with f.open('rb') as h:sha=hashlib.file_digest(h,'sha256').hexdigest()
  a=np.memmap(f,dtype='<f4',mode='r',shape=(n,1024));times=[]
  for i in range(101):
   j=int(rng.integers(n));q=a[j].copy();t=time.perf_counter_ns()
   score=a@q;ids=np.argpartition(score,-10)[-10:];top=ids[np.argsort(-score[ids])]
   times.append((time.perf_counter_ns()-t)/1e6)
   assert top[0]==j
  report['trials'].append(dict(n=n,bytes=f.stat().st_size,sha256=sha,build_s=elapsed,first_ms=times[0],p50_ms=statistics.median(times[1:]),p99_ms=sorted(times[1:])[98],peak_process_MiB=peak(),self_match_101=101))
  del a
(base/'evidence/vector-pilot.json').write_text(json.dumps(report,indent=2))
print(matches,[(t['n'],t['p50_ms'],t['p99_ms'],t['peak_process_MiB']) for t in report['trials']])
