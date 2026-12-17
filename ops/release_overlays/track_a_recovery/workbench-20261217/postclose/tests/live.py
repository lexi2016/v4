import os,json,hashlib,subprocess,re,pathlib,csv,urllib.request
P=pathlib.Path
def get(route):
 with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:18874/'+route,timeout=10) as r:
  assert r.status==200
  return json.load(r)
assert get('healthz')['status']=='ok'
print('release',get('api/v4/runtime-graph/frontend-build')['api_release_id'])
names=[]
for day in ['17','18']:
 res=get('api/v4/research/workbench/days/2026-12-'+day+'/research-groups')
 assert res['source']=='202612'+str(int(day)-1) and res['target']=='202612'+day and res['market']=='A' and not res['stage_selection_eligible']
 groups=res['groups']
 print(day,[(key,len(v['rows']),v['status']) for key,v in groups.items()])
 assert [len(groups[k]['rows']) for k in ['dual','htfz','qgqm']]==[5,20,11 if day=='17' else 2]
 if day=='17':continue
 for key in ['dual','htfz']:
  marker='20261218.'+key+'.sha256'
  sha=(P('proof2')/marker).read_text()
  data=(P('proof2')/('20261218.'+key+'.'+sha+'.json')).read_bytes()
  assert hashlib.sha256(data).hexdigest()==sha==groups[key]['sha']
  d=json.loads(data)
  for a,b in zip(d['rows'],groups[key]['rows'],strict=True):
   assert all(a[k]==b[k] for k in ('name','rank','symbol','lane'))
   names.append([a['lane'],a['rank'],a['symbol'],a['name'],'2026-12-17','2026-12-18','人工恢复 · 仅研究',sha])
assert len(names)==25
print('two groups verified',len(names),len(set(v[2] for v in names)))
dst=P('evidence/12月18日双核和航天发展研究名单.csv')
if not dst.exists():
 with dst.open('x',encoding='utf-8-sig') as f:
  w=csv.writer(f);w.writerow(['组别','组内排名','股票代码','名称','信号日','观察日','状态','SHA-256']);w.writerows(names)
assert list(csv.reader(dst.open(encoding='utf-8-sig')))[1:]==[[str(v) for v in r] for r in names]
for group in ['B1-60','A_HTFZ_LIVE','B_HTFZ058_PROP2']:
 p=P('evidence')/(group+'_20261218.txt')
 b=''.join(v[2][:6]+'\r\n' for v in names if v[0]==group).encode()
 if not p.exists():
  with p.open('xb') as f:f.write(b)
 assert p.read_bytes()==b
 print(group,'TXT',len(b)//8,hashlib.sha256(b).hexdigest())
pid=subprocess.check_output(['lsof','-nP','-iTCP:18874','-sTCP:LISTEN','-t'],text=True).strip()
assert pid.isdigit()
out=subprocess.check_output(['ps','-p',pid,'-o','pgid=,rss='],text=True)
pgid,rss=map(int,out.split())
group=[s.split() for s in subprocess.check_output(['ps','-A','-o','pid=,pgid=,rss=,comm='],text=True).splitlines() if s.split()[1]==str(pgid)]
print('Web',pid,int(rss)/1024,'group',[(s[0],int(s[2])/1024) for s in group],sum(int(s[2]) for s in group)/1024)
