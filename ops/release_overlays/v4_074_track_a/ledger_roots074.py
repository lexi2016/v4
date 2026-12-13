"""Exercise real V4 dispatcher dry-run parents using the installed ledger and no workload."""
from inventory import *
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from contextlib import ExitStack

if not __debug__: raise RuntimeError('checks required')
US=T/'dispatcher'
MAIN=T/'main_dispatcher'
roots=[r/'dry-run' for r in [US,MAIN]]
for p in roots:
 assert p.resolve(strict=True)==p and p.is_dir() and p.stat().st_uid==os.getuid()
assert not US.samefile(MAIN) and not roots[0].samefile(roots[1])
if len(sys.argv)>1:
 p=Path(sys.argv[1]);slot=sys.argv[2]
 assert p.parent in roots and p.name.startswith('v4074-') and p.resolve()==p
 assert slot in ['2100','2200']
 sys.path.insert(0,os.environ['M'])
 from infrastructure.scheduling.execution_ledger import ExecutionLedger
 action=NS(mode=NS(value='DRY_RUN'),scheduled_date='20990107',business_date='20990107',target_date='20990107',slot=slot)
 print("READY",flush=True)
 assert input()=="RUN"
 r=ExecutionLedger(p).try_claim_dispatch(action)
 print(json.dumps(dict(pid=os.getpid(),acquired=r.acquired,rel=r.relative_path,root=p.parent.parent.name)),flush=True)
 assert sys.stdin.read()==""
else:
 f=Path(os.environ["LA"])/'com.lexi.v4.us-market-digest.plist'
 assert hashlib.sha256(f.read_bytes()).hexdigest()=='55b2747179560e4351f11262c4b57e5ab34fcea754e38c20f9f53d8dff6d0725'
 cfg=plistlib.loads(f.read_bytes())
 a=cfg['ProgramArguments']
 assert a[a.index('--ledger-root')+1]==str(US)==cfg['EnvironmentVariables']['V4_DISPATCH_LEDGER_ROOT']
 loaded=subprocess.check_output(['launchctl','print',f'gui/{os.getuid()}/'+cfg['Label']],text=True)
 assert 'state = not running' in loaded and str(US) in loaded
 witness=json.loads((roots[1]/'registration_check.json').read_bytes())
 assert not witness['active'] and not witness['natural'] and witness['independently_opened']==[MAIN.stat().st_dev,MAIN.stat().st_ino]
 print('US registered + loaded, Main registered inspect only, synthetic DRY_RUN, no workload',flush=True)
 for slot in ('2100','2200'):
  for i,j in [(0,0),(1,1),(0,1)]:
   with ExitStack() as stack:
    dirs={n:stack.enter_context(TemporaryDirectory(dir=roots[n],prefix='v4074-')) for n in set([i,j])}
    procs=[]
    try:
     for n in [i,j]:
      policy='(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath '+json.dumps(dirs[n])+')(literal "/dev/null"))(deny file-read* (subpath '+json.dumps(str(Path.home()/'Library/Application Support/com.lexi.v35.local'))+')(subpath "'+str(Path.home()/'Desktop/学习/v4_app')+'"))'
      procs.append(subprocess.Popen(['/usr/bin/sandbox-exec','-p',policy,sys.executable,'-B',__file__,dirs[n],slot],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True))
     for proc in procs:assert proc.stdout.readline().strip()=='READY'
     for proc in procs:proc.stdin.write('RUN\n');proc.stdin.flush()
     pair=[json.loads(proc.stdout.readline()) for proc in procs]
     assert len({r['pid'] for r in pair})==2 and all(proc.poll() is None for proc in procs)
     assert all(r['rel']==f'claims/dry_run/20990107/{slot}/dispatch.claim.json' for r in pair)
     assert sum(r['acquired'] for r in pair)==(1 if i==j else 2)
     print(json.dumps(pair),flush=True)
    finally:
     for proc in procs:
      if proc.poll() is None:proc.stdin.close()
     for proc in procs:proc.wait(timeout=10)
