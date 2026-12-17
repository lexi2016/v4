from pathlib import Path as P
import tempfile,os,sys,json,types,hashlib
sys.path.insert(0,os.environ['M'])
src=P('stage/research_panel_history_checkpoint.py').absolute()
api=types.ModuleType('subject');api.__file__=str(src)
exec(compile(src.read_bytes(),str(src),'exec'),vars(api))
def deny(n,func):
 try:func()
 except (api.HistoryCheckpointError,ValueError):print('PASS rejected',n);return
 raise AssertionError(n)
with tempfile.TemporaryDirectory(dir='tests') as tmp:
 root=P(tmp).resolve()
 os.environ['V4_A_SHARE_DAILY_PRODUCT_ROOT']=str(root)
 q=root/'daily_products/a_share/history'/('1'*64)/'000001.SZ'
 q.mkdir(parents=True)
 p=q/'checkpoint.json'
 cache=dict(source_identity={'asof':'20261113'},evaluations={'20261113':{'a':1}})
 p.write_bytes(api._bytes(cache))
 old=api._legacy_stamp(p);old[0]+=1
 raw=p.read_bytes()
 sha=api._sha(raw)
 seed=q/('seed-'+sha+'.json');os.link(p,seed)
 def delta(base):
  payload={'storage_schema':api.DELTA_SCHEMA,'base':base,'metadata':dict(source_identity={'asof':'20261214'}),'asof':'20261214','derive_coverage_dates':False,'upserts':{'20261214':{}},'removed':[]}
  data=api._bytes(payload);digest=api._sha(data);file=q/('delta-'+digest+'.json');file.write_bytes(data)
  return dict(path=str(file),sha256=digest)
 ref=delta(dict(path=str(seed),sha256=sha))
 def verify(stamp=old,d='20261113',r=ref):
  assert api._reattest_device(p,stamp,d,'20261214',r)==api._legacy_stamp(p)
 verify()
 verify(r=delta(None))
 print('PASS seed, independent base')
 def head(stamp):
  r=dict(storage_schema=api.HEAD_SCHEMA,asof='20261214',delta=ref,legacy_stamp=stamp,legacy_asof='20261113')
  (q/'head-20261214.json').write_bytes(api._bytes(r))
 earlier=list(old);earlier[0]+=1;head(earlier)
 assert api._reattest_device(p,old,'20261113','20261216',ref)==api._legacy_stamp(p)
 for i in (1,2,3):
  bad=list(earlier);bad[i]+=1;head(bad)
  deny('older witness changed '+str(i),lambda:api._reattest_device(p,old,'20261113','20261216',ref))
 head(['bad',*old[1:]])
 deny('malformed older device',lambda:api._reattest_device(p,old,'20261113','20261216',ref))
 head(earlier)
 print('PASS two remounts')
 for i in (1,2,3):
  item=list(old);item[i]+=1
  deny(str(i),lambda:verify(stamp=item))
 deny('bad day',lambda:verify(d='20261214'))
 deny('wrong digest',lambda:verify(r={**ref,'sha256':'0'*64}))
 deny('commit strict',lambda:api._check_legacy_stamp(p,old))
 os.environ['V4_A_SHARE_DAILY_PRODUCT_ROOT']=str(root/'else')
 deny('wrong registered root',verify)
 os.environ['V4_A_SHARE_DAILY_PRODUCT_ROOT']=str(root)
 saved=p.stat();p.write_bytes(raw.replace(b'"a":1',b'"a":2'));os.utime(p,ns=(saved.st_atime_ns,saved.st_mtime_ns))
 deny('tampered same size timestamp',verify)
 p.write_bytes(raw);os.utime(p,ns=(saved.st_atime_ns,saved.st_mtime_ns))
 seed.unlink();seed.write_bytes(raw)
 deny('same bytes detached seed',verify)
 seed.unlink();seed.symlink_to(p)
 deny('symlink seed',verify)
