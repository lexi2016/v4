from pathlib import Path
PID=int(Path("new.pid").read_text())
import json,os,subprocess,time,datetime,threading,httpx,hashlib,statistics as st,sys
from pathlib import Path
out=Path('evidence');base='http://127.0.0.1:18874'
def now():return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')
def write(f,**kw):print(json.dumps(dict(at=now(),pid=PID,**kw),ensure_ascii=False),file=f,flush=True)
import ctypes
proc=ctypes.CDLL('/usr/lib/libproc.dylib')
def rss():
 buf=(ctypes.c_uint64*32)()
 if proc.proc_pidinfo(PID,4,0,ctypes.byref(buf),ctypes.sizeof(buf))<16:raise RuntimeError('proc_pidinfo')
 return buf[1]/1048576
c=httpx.Client(transport=httpx.HTTPTransport(uds=os.environ['SOCKET']) if os.environ.get('SOCKET') else None,base_url=base,trust_env=False,timeout=60,headers={'accept-encoding':'identity'})
def status():
 m=c.get('/api/v4/runtime/history-status').raise_for_status().json()
 assert m['pid']==PID and m['protected_open_denials']==0 and m['status']=='HISTORICAL_SOURCE_UNAVAILABLE'
 return m['rss_peak_bytes']/1048576
def fetch(url):
 assert url.startswith('/') and not url.startswith('//') and '://' not in url and '8873' not in url
 at=now();a=time.perf_counter_ns();r=c.get(url);end=time.perf_counter_ns()
 return dict(started=at,path=url,status=r.status_code,ms=(end-a)/1e6,bytes=len(r.content),sha256=hashlib.sha256(r.content).hexdigest(),t0=a,t1=end)
def monitor(name):
 global active,values
 active=0;values=[]
 def watch():
  with (out/name).open('x') as log:
   while not done.is_set():
    v=rss();values.append(v);write(log,cycle=active,rss_MiB=v);done.wait(.04)
 done=threading.Event();thread=threading.Thread(target=watch,daemon=True);thread.start()
 return done,thread
def settle(start):
 time.sleep(4);peak=status();assert thread.is_alive() and len(values)-start>40
 return dict(steady=max(values[-40:]),end=values[-1],sample_peak=max(values[start:]),ru_maxrss_MiB=peak,peak=max(max(values),peak),samples=len(values)-start,protected_open_denials=0)
import concurrent.futures as cf,collections,math
urls=['/api/v4/research/lane?date=20261211','/api/v4/review?date=20261211','/api/v4/manager-workbench/days/20261211','/api/v4/workbench/stage-batch?date=20261211','/api/v4/preselection-pools?date=20261211&limit=200&offset=0']
def stats(rows,elapsed):
 s=sorted(x['ms'] for x in rows)
 return dict(n=len(rows),**{k:s[math.ceil(len(s)*p/100)-1] for k,p in [('p50',50),('p95',95),('p99',99),('max',100)]},rps=len(rows)/elapsed,status=collections.Counter(r['status'] for r in rows),byte_counts=collections.Counter(r['bytes'] for r in rows))
def overlap(rows):
 a=0;m=0
 for t,step in sorted([(r[k],d) for r in rows for k,d in [('t0',1),('t1',-1)]]):
  a+=step;m=max(m,a)
 return m
summary={'method':'closed loop FIFO; fixed 100 x 5 per tier, 20 blocks each with four leading simultaneous lanes and one interleaved lane; nearest rank; ms incl full body; rps over tier wall; sha outside latency; HTTP/1.1 identity','tiers':{}}
done,thread=monitor('concurrency_samples.jsonl')
try:
 with (out/'concurrency_latency.jsonl').open('x') as log:
  for active in [4]:
   h=status();start=len(values);at=now()
   seq=([0]*4+[1,2,3,4]*2+[0]+[1,2,3,4]*3)*20
   with cf.ThreadPoolExecutor(max_workers=active) as pool:
    t=time.perf_counter();rows=[]
    def block(i):
     if stop.is_set():return None
     r=fetch(urls[i])
     if r['status']>=500 or values[-1]>250:stop.set()
     return r
    stop=threading.Event()
    for j,r in enumerate(pool.map(block,seq)):
     if r is not None:write(log,cycle=active,index=j,**r);rows.append(r)
    elapsed=time.perf_counter()-t
   m=settle(start)
   per={url:stats([r for r in rows if r['path']==url],elapsed) for url in urls if any(r['path']==url for r in rows)}
   summary['tiers'][str(active)]=dict(started=at,elapsed_s=elapsed,ru_before=h,all=stats(rows,elapsed),routes=per,max_inflight=overlap(rows),max_lane_inflight=overlap([r for r in rows if r['path']==urls[0]]),**m)
   (out/'concurrency_summary.json').write_text(json.dumps(summary,indent=2))
   print(active,len(rows),elapsed,m,flush=True)
   if m['peak']>250 or m['steady']>220 or stop.is_set():break
finally:done.set();thread.join();c.close()

