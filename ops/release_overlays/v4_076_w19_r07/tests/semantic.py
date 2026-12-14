import collections,os,json,time,concurrent.futures,threading,statistics
from pathlib import Path
exec((Path(os.environ['U'])/'tests/uds_rounds.py').read_text().split('paths=json.loads')[0])
k='/api/v4/research/semantic/'
catalog=c.get(k+'catalog').raise_for_status().json()
assert catalog['A']!=catalog['HK'] and catalog['day']=='20261211'
def call(m,mode='search',query='光模块',**kw):
 r=c.get(k+m,params={'date':'20261211','mode':mode,'query':query,'generation':catalog[m],**kw}).raise_for_status().json()
 if r.get('available'):assert r['market']==m and r['generation']==catalog[m] and len(r['items'])<=20
 return r
for m in ['A','HK']:
 assert not call(m,date='20261210')['available'] and not call(m,generation='x')['available']
 assert not call(m,mode='sources',part=65535)['available']
 a=call(m,'unique');assert a['rows']==(5281 if m=='A' else 8)
 b=call(m,'topics');d=call(m,'members',part=b['items'][0]['part'])
 f=call(m,'sources',part=d['items'][0]['part'])
 assert f['items'] and all(r['code'].startswith('HK.')==(m=='HK') for r in f['items'])
bar=threading.Barrier(10)
def burst(i):
 bar.wait()
 return call('A').get('reason','OK')
with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
 counter=collections.Counter(ex.map(burst,range(10)))
assert counter['BUSY'] and counter['OK'] and not set(counter)-{'OK','BUSY'}
prompts=['光模块扩产的主要原因','新能源汽车供应链','订单能否兑现','美国算力投资最新进展','公司否认收购','电影票房','存储需求','国产算力']
samples=[];result={}
for m in ('A','HK'):
 assert call(m)['method']=='search'
time.sleep(2);start=rss()
for i in range(200):
 m='A' if i<100 else 'HK'
 tick=time.monotonic()
 r=call(m,query=prompts[i%8] if m=='A' else '电影票房及预售')
 samples.append((time.monotonic()-tick)*1000)
 assert r['method']=='search' and len(r['items'])==(20 if m=='A' else 1)
time.sleep(3);end=rss()
report=dict(pid=PID,n=len(samples),p99_ms=sorted(samples)[197],p50_ms=statistics.median(samples),each_p99=[sorted(v)[98] for v in [samples[:100],samples[100:]]],peak=status(),delta=end-start,before=start,after=end,burst=counter,samples=samples)
(out/'semantic.json').write_text(json.dumps(report))
print('semantic',str(report)[:280],flush=True)
assert max(report['each_p99'])<1000 and end-start<=2
