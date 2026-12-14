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
paths=json.loads((Path(os.environ['E'])/'livepaths.json').read_bytes());assert len(paths)==134
initial=status();done,thread=monitor('rss_samples.jsonl')
try:
 with (out/'requests_30r.jsonl').open('x') as req,(out/'rss_30r.jsonl').open('x') as log:
  for active in range(1,31):
   start=len(values);at=now();h=status();bad=[]
   for path,expected in paths.items():
    d=fetch(path);write(req,cycle=active,expected=expected,**d)
    if 'top200-hub?' in path:
     assert d['status']==200
    if d['status']!=expected:bad.append(path)
    assert d['status']<500 and thread.is_alive()
   m=settle(start);write(log,cycle=active,started=at,ru_before=h,unexpected=bad,**m)
   print(active,m['steady'],m['peak'],len(bad),flush=True)
   if m['steady']>220 or m['peak']>250:raise RuntimeError('RSS HOLD')
finally:done.set();thread.join();c.close()

