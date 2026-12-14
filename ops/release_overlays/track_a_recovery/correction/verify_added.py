"""Read-only exact date comparison, output only the membership changes."""
import os,sys,json,plistlib,hashlib,math,csv
from pathlib import Path as P
e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
os.environ.update({k:v for k,v in e.items() if k.startswith('V4_')})
sys.path.insert(0,e['V4_APP_ROOT'])
from ops import research_panel_qfq as q
from ops.research_panel_trade_date import trade_date_scalar
def pinned(r):
 p=P(r['path']);assert p.resolve(strict=True)==p and q.sha(p)==r['sha256']
 return p
def read(p):return json.loads(p.read_bytes())
def rows(path):
 f=q.pq.ParquetFile(path)
 fields=['ts_code','open','high','low','close']
 t=f.read(columns=fields,filters=[('trade_date','=',trade_date_scalar(f.schema_arrow,20261214))])
 result={}
 for code,o,h,l,c in zip(*(t.column(k).to_pylist() for k in fields),strict=True):
  assert code not in result and all(math.isfinite(v) for v in (o,h,l,c)) and 0<l<=min(o,c)<=max(o,c)<=h,code
  result[code]=(o,h,l,c)
 return result
os.environ['V4_RELEASE_MANIFEST_SHA256']=q.sha(P(e['V4_RELEASE_MANIFEST_PATH']))
old=read(pinned(read(P('evidence/verified-blocks.json'))['pair']))
info=read(P('evidence/candidate.json'))
candidate=read(pinned(dict(path=str(P(info['run_dir'])/'candidate_receipt.json'),sha256=info['sha256'])))
ledger=P(os.environ['J'])/'evidence/151只逐股回放.csv'
assert q.sha(ledger)=="cbd30210c964dddee6b2aa6e1112a0646a27fed6c84ff3ffaf7bcc67e7b920be"
with ledger.open(encoding='utf-8-sig') as f:
 source={r['证券代码']:r['逐股回放路径'] for r in csv.DictReader(f)}
assert len(source)==151
panel={}
for k in ('selector','backtest'):
 a=rows(pinned(old['roles'][k]))
 b=rows(pinned(dict(path=candidate['candidates'][k],sha256=candidate['candidate_sha256'][k])))
 assert len(a)==5421 and len(b)==5572 and set(b)-set(a)==set(source)
 assert all(b[code]==value for code,value in a.items())
 panel[k]=b
 print(k,len(b),'old OHLC unchanged',len(a),'added',len(source),flush=True)
assert panel['selector']==panel['backtest']
out=P('evidence/复权差额逐股核对.csv')
with out.open('x',encoding='utf-8-sig',newline='') as f:
 w=csv.writer(f);w.writerow(['行情日','证券代码','复权依据','选股与回测开高低收一致','候选收盘价','候选数据代次'])
 for code in sorted(source):
  w.writerow(['2026-12-14',code,source[code],'是',b[code][-1],info['generation_id']])
print(q.sha(out))
