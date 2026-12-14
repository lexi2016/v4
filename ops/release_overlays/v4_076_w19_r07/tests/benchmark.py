import subprocess,os,json,statistics,time,hashlib,re,sys,gzip,plistlib,threading,ctypes,math,datetime
from pathlib import Path
sys.path.insert(0,os.environ['SD'])
from embed import encode
E=Path('evidence')
def sha(b):return hashlib.sha256(b).hexdigest()
p=Path(os.environ['L'])/'assets/research.json.gz'
body=gzip.decompress(p.read_bytes());digest=sha(body)
assert digest=='fd3bde3db0f92c780225dec4183d4df58eaf84a9516697c71a20cd5ac3bb031e'
rows=json.loads(body)['zsxq_hourly']['items']
texts=[];refs=[];seen=set()
for i,r in enumerate(rows):
 s=r['evidence_sentence']
 if r['stock_code'].startswith('HK') or len(s)<65 or s in seen or re.search(r'https?|[@#]|[0-9]{6,}|[a-zA-Z0-9._]+\.(com|cn)|微信|电话|群号|联系|作者|研究员',s):continue
 seen.add(s)
 text=re.sub(r'【[^】]*】|\[[^\]]*\]|[（(].{1,24}?[)）]','',s.replace(r['stock_name'],'某公司'))[:120]
 if len(text)<32:continue
 texts.append(text);refs.append(dict(row=i,source_sha256=sha(s.encode()),masked_sha256=sha(text.encode())))
 if len(texts)==32:break
assert len(texts)==32
frozen=json.dumps(dict(source=digest,refs=refs),ensure_ascii=False,indent=2).encode()
(E/'frozen32.json').write_bytes(frozen)
Path('private/masked32.json').write_text(json.dumps(texts,ensure_ascii=False))
key=json.loads(Path(os.environ['V4_BGE_AUTH']).read_bytes())['api_key']
pid=int(subprocess.check_output(['lsof','-nP','-a','-iTCP:1934','-sTCP:LISTEN','-t']))
lib=ctypes.CDLL('/usr/lib/libproc.dylib')
def rss():
 v=(ctypes.c_uint64*32)()
 assert lib.proc_pidinfo(pid,4,0,ctypes.byref(v),ctypes.sizeof(v))>=16
 return v[1]/1048576
def gpu():
 x=subprocess.check_output(['ioreg','-r','-c','IOAccelerator','-d','1','-l'])
 return tuple(int(re.search(b'"'+re.escape(k)+b'"=([0-9]+)',x)[1]) for k in (b'In use system memory (driver)',b'In use system memory',b'Alloc system memory'))
obs=[];end=threading.Event()
def monitor():
 while not end.is_set():
  obs.append([time.time(),rss(),gpu()]);end.wait(.15)
t=threading.Thread(target=monitor,daemon=True);t.start()
report={'started':datetime.datetime.now().astimezone().isoformat(),'source':digest,'samples':sha(frozen),'pid':pid,'device':'mps','internal_batch':1,'dim':1024,'finite':True,'batches':[]}
ref=None
try:
 warm,_=encode([texts[0]],key,15)
 for n in (1,4,8):
  times=[];out=[];tokens=0
  for i in range(0,32,n):
   tick=time.monotonic();v,k=encode(texts[i:i+n],key,20);times.append(1000*(time.monotonic()-tick));out+=v;tokens+=k
  if ref is None:ref=out
  report['batches'].append(dict(request_batch=n,requests=len(times),tokens=tokens,p50_ms=statistics.median(times),p99_ms=max(times),texts_s=32000/sum(times),tokens_s=tokens*1000/sum(times),max_norm_err=max(abs(math.hypot(*v)-1) for v in out),min_cos_vs_single=min(math.sumprod(v,w)/(math.hypot(*v)*math.hypot(*w)) for v,w in zip(out,ref)),samples_ms=times))
 v,_=encode([texts[0],texts[0]],key,15)
 report['duplicate_max_abs']=max(abs(x-y) for x,y in zip(*v));assert report['duplicate_max_abs']<1e-5
 pairs=[['同名异股','甲公司披露订单，证券代码600001','甲公司披露订单，证券代码600002'],['否定','公司已确认收到采购订单','公司未确认收到采购订单'],['日期','12月10日披露产能投放','12月11日披露产能投放'],['市场','沪市甲公司公告股东增持','港交所甲公司公告股东增持']]
 report['controls']=[]
 for label,a,b in pairs:
  vv,_=encode([a,b],key,15);report['controls'].append([label,a,b,math.sumprod(*vv)/(math.hypot(*vv[0])*math.hypot(*vv[1]))])
finally:
 end.set();t.join()
assert obs and all(x['max_norm_err']<1e-4 and x['min_cos_vs_single']>.9999 for x in report['batches'])
report.update(driver_scope='system AGX, bytes, NOT per-process',rss_MiB_start=obs[0][1],rss_MiB_max=max(x[1] for x in obs),driver_counter_peak=max(x[2][0] for x in obs),gpu_in_use_peak=max(x[2][1] for x in obs),gpu_alloc_peak=max(x[2][2] for x in obs),measurements=obs)
(E/'benchmark.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print([(k['request_batch'],round(k['texts_s'],2),round(k['p50_ms'],1),round(k['p99_ms'],1)) for k in report['batches']]);print(report['controls']);print(len(obs),report['rss_MiB_max'],report['driver_counter_peak'],report['gpu_in_use_peak'])
