from pathlib import Path
import hashlib, json, csv, io, collections,os,re,datetime,http.client
sha=lambda b:hashlib.sha256(b).hexdigest()
def pinned(ref):
 p=Path(ref["path"]);assert p.resolve(strict=True)==p
 b=p.read_bytes();assert sha(b)==ref["sha256"]
 return json.loads(b)
d=Path('late/evidence')
def save(path,body):
 p=d/path
 if not p.exists():
  with p.open('xb') as f:f.write(body)
 assert p.read_bytes()==body
 print(path,len(body),sha(body))
def txt(path,vals):
 assert len(vals)==len(set(vals)) and all(re.fullmatch('[0-9]{6}',v) for v in vals)
 save(path,''.join(v+'\r\n' for v in vals).encode())
state=Path(os.environ['L'])/'state'
ref=json.loads((state/'storage_governance_v2/paired/current.json').read_bytes())['current']
pair=pinned(ref)
assert pair['identity']['generation_id']=='6ce49a674f461c389108ab85af8ff4158d28feb88f0e0cd967a7b513a78d9b7f'
sp=pinned(pair['identity']['adjustment_snapshot']);cov=sp['daily_symbol_coverage']
assert str(sp['asof_date']).replace('-','')=='20261214'
market={s.split('.')[0]:s for s in cov['accepted_target_codes']}
assert len(market)==5572 and not cov['factor_excluded_target_codes']
root=state/'data'; ptr=(root/'current/20261215/A_SHARE_STAGE_ACQUISITION_UNIVERSE_V3/current.json').read_bytes()
assert sha(ptr)=='d788713d4877f14b35194ce6510eab1077cbb23f185bffcfd5be1c59b188929e'
p=json.loads(ptr)
art=pinned(dict(path=str(root/p['artifact_relative']),sha256=p['artifact_bytes_sha256']))
roster=[x.split('.')[1] for x in art['codes']]
assert len(set(roster))==len(roster)==340 and art['stage_selection_eligible'] is True
new=(d/'B1-60_0925补算_仅研究5只.txt').read_bytes()
assert sha(new)=='05c5cb17ee454e59084f99f6a7acb6c20d3a28f1934f855f76cb0838fb3d07cd'
dual=new.decode().splitlines()
c=http.client.HTTPConnection('127.0.0.1',18874,timeout=10)
seen=set();links=collections.defaultdict(collections.Counter)
for slot,n,pid in [('0830',457,'f220281da6cabaa93dbe12eef827a9b0c9234913bcf875a51b22784f1970ab74'),('0900',447,'bae1695a2988d32f8efd6188bea606bd5652886a53f635dacd2892879a5944a1')]:
 c.request('GET','/api/v4/research/hourly?archive_date=20261215&slot='+slot)
 r=c.getresponse();a=json.loads(r.read(4*1024**2));assert r.status==200 and a['source_publication_id']==pid
 assert a['execution_mode']=='RECOVERY' and a['count']==len(a['items'])==n and a['archive_date']=='2026-12-15'
 assert a['RESEARCH_ONLY'] is True and all(a[k] is False for k in ('production_allowed','orders_sent','buy_gate_updated'))
 for row in a['items']:
  code=row['stock_code'];assert re.fullmatch(r'[0-9]{6}|HK\.[0-9]{5}',code)
  assert row['article_id'] not in seen
  seen.add(row['article_id']);links[code][slot]+=1
c.close()
assert len(links)==282 and len(seen)==904
outside=set(links)-set(roster)
unknown=sorted(v for v in outside if not v.startswith('HK.') and v not in market)
extra=sorted(v for v in outside if v in market)
print('matches',len(set(links)&set(roster)),'outside',len(outside),'HK separated',sum(x.startswith('HK.') for x in outside),'A registered',extra,'unconfirmed',unknown,'overlap dual',set(dual)&set(extra))
buf=io.StringIO(newline='');out=csv.writer(buf)
out.writerow(['关联代码','08:30条数','09:00条数','09:15正式采集名单','12月14日同代复权核验','研究补交时刻','处置'])
for sym in sorted(links):
 inA=sym in roster
 status='已在正式采集范围' if inA else '港股隔离' if sym.startswith('HK.') else '仅供研究' if sym in market else '身份待核'
 out.writerow([sym,links[sym]['0830'],links[sym]['0900'],int(inA),market.get(sym,'未匹配'),'09:32:50',status])
save('小时研究282个代码逐项核对.csv',buf.getvalue().encode('utf-8-sig'))
if extra:txt('迟到研究_名单外已核A股%d只.txt'%len(extra),extra)
watch=list(dict.fromkeys(dual+extra));txt('双核与小时研究_新增观察%d只.txt'%len(watch),watch)
txt('正式采集340只.txt',roster)
