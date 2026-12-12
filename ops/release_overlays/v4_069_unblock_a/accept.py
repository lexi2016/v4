"""Run under deny-network, write-only-temp Seatbelt against a verified candidate."""
import sys,os,runpy,hashlib,json,socket,tempfile
from pathlib import Path
from fastapi.testclient import TestClient
import pytest
from v4_core.read_models.native_access import NativeAccess, _directory, _pinned_file
from v4_core.read_models.natural_selection import historical_aliases

def sha(raw):return hashlib.sha256(raw).hexdigest()
mf=Path(sys.argv[1]);boot=runpy.run_path(str(Path(os.environ['K'])/'launch/serve_act032_read_only.py'))
inputs=json.loads(mf.read_bytes())['inputs']
refs=json.loads(Path(sys.argv[2]).read_bytes())
assert len(refs)==6
with pytest.raises(PermissionError):os.stat(Path.home()/'Library/Application Support/com.lexi.v35.local')
with pytest.raises(PermissionError):socket.socket().connect(('127.0.0.1',1))
with pytest.raises(PermissionError):Path('outside_write').touch(exist_ok=False)
with tempfile.TemporaryDirectory() as td:
 root=Path(td);sample=root/'dated.csv';sample.write_text('ts_code,name,name_observed_on\n600000.SH,测试,2026-12-12\n')
 ref=dict(path=str(sample),sha256=sha(sample.read_bytes()))
 assert historical_aliases(ref,'2026-12-12',{'600000.SH'},root=root)
 assert not historical_aliases(ref,'2026-12-11',{'600000.SH'},root=root)
 assert not historical_aliases(dict(ref,sha256='0'*64),'2026-12-12',{'600000.SH'},root=root)
 with pytest.raises(ValueError):_pinned_file(sample,'0'*64)
 link=root/'link';link.symlink_to(root)
 with pytest.raises(ValueError):_directory(link)
 with pytest.raises(FileNotFoundError):_directory(root/'absent')
 with pytest.raises(ValueError):NativeAccess.verify(dict(inputs,owner_root=str(link)))
 with pytest.raises(ValueError):NativeAccess.verify(dict(inputs,native_roots={}))
 with pytest.raises((OSError,ValueError)):NativeAccess.verify(dict(inputs,historical_replay={'mode':'verified','date':'20261204','sha256':'0'*64}))
 with pytest.raises(ValueError):NativeAccess.verify(dict(inputs,audit_sha256='0'*64))
 with pytest.raises(ValueError):boot['_verified_release'](mf,'0'*64)
print('PASS sandbox deny legacy/network/external write, temp positive; invalid manifest, audit pin, missing/link/foreign root, future/forged alias')
app=boot['build_app'](mf,sha(mf.read_bytes()))
with TestClient(app) as c:
 def get(path):
  r=c.get(path);assert r.status_code==200,(path,r.status_code);return r.json()
 assert get('/openapi.json')['paths']
 for path in ('/api/v4/review?date=20261204','/api/v4/research/lane?date=20261204'):
  assert get(path)['history_status']=='HISTORICAL_SOURCE_UNAVAILABLE'
 print('PASS explicit unavailable history, startup and OpenAPI')
 for day,n in [('20261210',1),('20261211',0),('20261214',0)]:
  x=get('/api/v4/research/a-share/top200-hit?date='+day)
  assert x['requested_date']==day and len(x['dates'])==n and all(v['date']==day for v in x['dates'])
  pool=get('/api/v4/preselection-pools?date='+day+'&offset=0&limit=200')
  assert pool['trade_date']==day==pool['selected_date']
  if day=='20261214':assert pool['row_count']==0
  print('PASS',day,'9A',n,'pool',pool['row_count'])
 for reference in refs:
  url='/api/v4/workbench/stage?date=20261211&stage=STAGE_'+reference['stage']+'&limit=50'
  groups=get(url)['markets'];rows=groups['A']['rows']
  assert len(rows)==10 and sha('|'.join(row['symbol'] for row in rows).encode())==reference['old_sha']
  assert all(not row['formal_eligible'] and not row['orders_sent'] for row in rows)
  print('PASS ordered stage',reference['stage'])
 hk=get(url+'&market=HK')['markets']
 assert not hk['A']['rows'] and hk['HK']['rows']==groups['HK']['rows']
 assert not get(url.replace('20261211','20261214'))['markets']['A']['rows']
 app.state.publication_index.verified_stage_root=Path.cwd()/'absent'
 empty=get(url)['markets']
 assert not empty['A']['rows'] and empty['HK']['rows']==groups['HK']['rows']
 assert get('/api/v4/runtime/history-status')['protected_open_denials']==0
 print('PASS market isolation, workflow day and missing source')
