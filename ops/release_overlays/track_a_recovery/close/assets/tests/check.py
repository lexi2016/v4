from pathlib import Path as P
import os,sys,json,hashlib,types,tempfile
sys.path.insert(0,os.environ['M'])
p=P('close/assets/stage/complete_workbench_v192_assets.py')
api=types.ModuleType('candidate')
exec(compile(p.read_bytes(),str(p),'exec'),vars(api))
def require_failure(fn):
 try:fn()
 except (ValueError,KeyError,PermissionError,FileNotFoundError):return
 raise AssertionError('expected rejection')
with tempfile.TemporaryDirectory(dir='close/assets/tests') as tmp:
 root=P(tmp).resolve()
 p=root/'prior.json'
 good=b'{"items":{}}'
 ref=dict(path=str(p),sha256=hashlib.sha256(good).hexdigest())
 def read(day='20261109'):return api._optional_recurrence(dict(score_action={'index':ref}),day,20261215)
 assert read() is None
 p.write_bytes(good)
 assert read()=={'items':{}}
 for d in ('20261215','20261216','20261333','00000000'):
  require_failure(lambda:read(d))
 p.write_bytes(b'{}')
 require_failure(read)
 p.unlink();p.symlink_to(root/'absent');require_failure(read)
 p.unlink();ref['sha256']='bad';require_failure(read)
 print('PASS missing prior, valid, bad date, current, future, changed bytes, dangling link, malformed SHA')
