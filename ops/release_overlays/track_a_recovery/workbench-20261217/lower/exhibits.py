"""Offline, immutable display-only intake. Input folders supplied by the owner."""
from pathlib import Path as P
from hashlib import sha256
import os,json,csv,io,sys,re
base=P.cwd()/'incoming'
def digest(p):return sha256(p.read_bytes()).hexdigest()
def j(p):return json.loads(p.read_bytes())
def load(p):return list(csv.DictReader(io.StringIO(p.read_text(encoding='utf-8-sig'))))
def safe(d):
 assert d['RESEARCH_ONLY'] is True and all(d[k] is False for k in ('buy_gate_updated','orders_sent','production_allowed'))
def pack(kind,signal,target,items,sources):
 assert items and len(items)<=80
 assert all(re.fullmatch(r'[0-9]{6}\.(SZ|SH|BJ)',it['symbol']) and it['name'] for it in items)
 doc=dict(schema='research.group.v1',market='A',kind=kind,source=signal,target=target,rows=items,hashes={p.name:digest(p) for p in sources},RESEARCH_ONLY=True,orders_sent=False,production_allowed=False,buy_gate_updated=False,stage_selection_eligible=False)
 if kind=="qgqm":doc["selector_sha256"]=d["panel_info"]["selector_sha256"] if target=="20261217" else j(test)["suites"]["test_9_governance_immutable_anchors_and_readonly"]["selector_1217_sha256"]
 raw=(json.dumps(doc,sort_keys=True,ensure_ascii=False)+'\n').encode()
 f=base/(target+'.'+kind+'.json')
 if f.exists():assert f.read_bytes()==raw
 else:f.write_bytes(raw)
 print(f.name,len(items),digest(f))
def row(v,lane,k):return dict(symbol=v['ts_code'],name=v['name'],lane=lane,rank=k)
q,h,n=map(P,sys.argv[1:])
p=q/'QGQM_20261217_'; get=lambda suffix:p.with_name(p.name+suffix)
txt=get('FUTU_FINAL.txt'); c=get('CANDIDATES_FULL.csv');summary=get('SUMMARY.json');receipt=get('DRIVE_RECEIPT.json')
d=j(summary);safe(d['governance']);assert d['panel_info']['max_trade_date']=='20261216'
assert digest(txt)==next(r['sha256'] for r in j(receipt)['files'] if r['file']==txt.name)
codes=txt.read_text(encoding='utf-8-sig').splitlines()
assert set(codes)==set(d['passed_codes6']) and len(codes)==d['passed_count']
by={r['code6']:r for r in load(c)}
assert all(by[k]['ts_code'][:6]==k for k in codes)
pack('qgqm','20261216','20261217',[row(by[k],'千股千面 · 冻结观察',i) for i,k in enumerate(codes,1)],[txt,c,summary,receipt])
receipt=h/'HTFZ_SELECT_20261217_RECEIPT.json';doc=j(receipt);safe(doc['redlines']);assert doc['audit_selftest']['status']=='PASS'
items=[];refs=[receipt]
for key,label,track in [('LIVE','LIVE 观察','A_HTFZ_LIVE'),('PROP2','Prop2 观察','B_HTFZ058_PROP2')]:
 c=h/('HTFZ_SELECT_20261217_'+key+'.csv')
 assert digest(c)==next(r['sha256'] for r in doc['verified_drive_deliverables'] if r['file']==c.name)
 vals=load(c);refs.append(c)
 assert len(vals)==10
 for i,v in enumerate(vals,1):
  assert v['obs_date']==doc['observation_date']=='2026-12-17' and v['signal_date']==doc['signal_date']=='2026-12-16' and v['track']==track and int(v['rank'])==i
  items.append(row(v,label,i))
pack('htfz','20261216','20261217',items,refs)
c=n/'QGQM_186_20261218_SELECTION.csv';test=n/'QGQM_186_UNIT_TESTS.json';txt=n/'QGQM_20261218_FUTU_186.txt'
checks={l.split()[-1]:l.split()[0] for l in (n/'SHA256SUMS.txt').read_text(encoding='utf-8-sig').splitlines() if l.strip()}
assert all(digest(p)==checks[p.name] for p in (c,test,txt))
assert j(test)['overall_status']=='PASS'
vals=load(c)
assert [v['ts_code'][:6] for v in vals]==txt.read_text(encoding='utf-8-sig').splitlines()
assert all(v['asof_date']=='20261217' and v['target_trade_date']=='20261218' and v['RESEARCH_ONLY']=='True' for v in vals)
pack('qgqm','20261217','20261218',[row(v,'千股千面 · 盘前观察',i) for i,v in enumerate(vals,1)],[c,test,txt])
