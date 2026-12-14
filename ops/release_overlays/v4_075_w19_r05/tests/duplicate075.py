from pathlib import Path
import httpx,os,json
pid=int(Path('new.pid').read_text())
log=[]
with httpx.Client(base_url='http://127.0.0.1:18874',trust_env=False,transport=httpx.HTTPTransport(uds=os.environ['SOCKET'])) as c:
 assert c.get('/api/v4/runtime/history-status').json()['pid']==pid
 for q in ['date=20261211&date=20261210','date=20261210&date=20261211','date=20261211&date=20261211','research_date=20261211&date=20261210','date=20261211&publication_id=x&publication_id=y']:
  r=c.get('/api/v4/research/lane?'+q)
  assert r.status_code==422 and r.json()['detail']=='AMBIGUOUS_DATE_OR_PIN'
  log.append([q,r.status_code,r.json()['detail']])
print(json.dumps(dict(pid=pid,outcomes=log),indent=2))
