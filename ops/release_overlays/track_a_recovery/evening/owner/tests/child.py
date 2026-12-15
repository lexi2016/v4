"""Probe the actual child environment builder without starting a scheduler job."""
from pathlib import Path
import hashlib,os,sys,subprocess,plistlib,types
from unittest.mock import patch
job=Path(os.environ['LA'])/'com.lexi.v4.scheduler.plist'
e=plistlib.loads(job.read_bytes())['EnvironmentVariables']
sys.path.insert(0,e['V4_APP_ROOT'])
from ops.run_v4_macos_scheduler_daemon import _scheduler_child_invocation,_loaded_daemon_identity
from ops.research_panel_formula_groups_daily import _verified_main_manifest
pin='V4_RELEASE_MANIFEST_SHA256'
keys=['V4_APP_ROOT','V4_RELEASE_ID','V4_RELEASE_MANIFEST_PATH','V4_MAIN_CURRENT_ROLE_PIN']
if len(sys.argv)==2:
 assert sys.argv[1]=='--test-child'
 try:p=_verified_main_manifest(e)
 except ValueError as error: print(str(error));sys.exit(3)
 print(hashlib.sha256(p.read_bytes()).hexdigest());sys.exit(0)
os.environ.update({k:e[k] for k in keys})
os.environ.pop(pin,None)
with patch('subprocess.run',return_value=types.SimpleNamespace(stdout='Tue Dec 15 21:00:00 2026')) as stub:
 meta=_loaded_daemon_identity(e['V4_RELEASE_ID'])
 assert stub.call_count==1 and stub.call_args.args[0][0]=='/bin/ps'
for slot in ('1540','1610','1630','1640'):
 cmd,env=_scheduler_child_invocation([],slot,'20261215')
 assert cmd[4:6]==['-m','ops.run_v4_macos_scheduler'] and all(env[k]==os.environ[k] for k in keys+[pin])
 for valid in (True,False):
  child=dict(env)
  if not valid:del child[pin]
  proc=subprocess.run(cmd[:4]+['-I',str(Path(__file__).absolute()),'--test-child'],env=child,capture_output=True,text=True,timeout=12)
  print('isolated child',slot,valid,proc.returncode,proc.stdout.strip(),proc.stderr[:120],flush=True)
  assert (proc.returncode,proc.stdout.strip())==((0,meta['release_manifest_sha256']) if valid else (3,'FORMULA_MAIN_RELEASE_MANIFEST_SHA_DRIFT'))
