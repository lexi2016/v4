from pathlib import Path
import csv,hashlib,io,json,sys,os,datetime
d=Path('late/evidence')
root=Path(os.environ["B"])/'state/data/dualcore_freeze/20261215'
run=root/'recovery/092511_463881'
def fetch(ref):
 path=Path(ref['path'])
 assert path.resolve()==path and path.is_relative_to(root)
 b=path.read_bytes()
 assert len(b)==ref['bytes'] and hashlib.sha256(b).hexdigest()==ref['sha256']
 return b
r=json.loads(Path('../V4_W12_R08_1215_PIPELINE_REMEDIATION_20261215/logs/recovery.log').read_bytes().splitlines()[-1])['result']
assert r['index']['sha256']=='2b84f8354be2a0a14e64b8ea75e1a52975fc29a1ff3952e2bb24a3dc9f6faf2a'
a=json.loads(fetch(r['index']))
p=a['frozen_sources']['pools']['B1-60']
rec=json.loads(fetch(p['receipt']))
for node in [rec,a]:
 assert node['run_mode']=='RECOVERY' and node['strict_authority'] is False and node['market']=='A' and node['signal_date']=='2026-12-14' and node['target_trade_date']=='2026-12-15' and node['FIT']==0 and node['RESEARCH_ONLY'] is True and all(node[k] is False for k in ('orders_sent','production_allowed','buy_gate_updated'))
 for ref in node['original_failure'].values():fetch(ref)
assert rec['artifact_sha256']==p['artifact']['sha256'] and rec['row_count']==5
rows=[v['ts_code'] for v in csv.DictReader(io.StringIO(fetch(p['artifact']).decode('utf-8-sig')))]
assert rows==[v['ts_code'] for v in r['rows']] and len(set(rows))==5 and all(v.endswith(('.SH','.SZ','.BJ')) for v in rows)
t=Path('富途分组核对_20261215_0833/8873原汇总_340只.txt').read_bytes()
assert hashlib.sha256(t).hexdigest()=='2026b8c38f142b93b0f9cde6f866b0ba584fe96942ca272e3c1260a3a08b89ce'
extra=''.join(x[:6]+'\r\n' for x in rows).encode()
assert not set(extra.splitlines())&set(t.splitlines())
for name,body in [('B1-60_0925补算_仅研究5只.txt',extra),('正式采集340加迟到研究5_仅核对345只.txt',t+extra)]:
 path=d/name
 if not path.exists():
  with path.open('xb') as f:f.write(body)
 assert path.read_bytes()==body
 print(name,len(body.splitlines()),hashlib.sha256(body).hexdigest())
print(rec['observed_at'],r['status'],rec['strict_authority'])
