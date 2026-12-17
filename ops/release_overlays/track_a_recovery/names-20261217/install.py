import sys,os
sys.path.insert(0,os.getcwd())
import os,subprocess,json,plistlib,sys,time,stat
from pathlib import Path
from transaction import apply_one,digest
d=Path.cwd()
assert d==Path(os.environ['D']) and __debug__
assert digest(d/'names-20261217/webplan.json')==sys.argv[1]
doc=json.loads(Path('names-20261217/webplan.json').read_bytes())
rows=doc['rows']
repo=Path(os.environ['C'])/'source'
def git(*args):
    return subprocess.check_output(['git','-C',repo,*args],text=True).strip()
job=Path(os.environ['P'])
domain='gui/'+str(os.getuid())
target=domain+'/'+job.stem
assert job.stem=='com.lexi.v4core.r21-isolated-18874'
overlay='r16_v4_core/v4_core/read_models/workflows.py'
def baseline_overlay():
    assert not git('diff','--cached','--name-only') and git('diff','HEAD','--name-only')==overlay
    assert digest(repo/overlay)=='89b4116ded5e9407864a7d929f52a64ef5517936c292721006348b553f5c0fa4'
baseline_overlay()
assert git('rev-parse','HEAD')==doc['base']
assert subprocess.run(['git','-C',repo,'symbolic-ref','-q','HEAD']).returncode==1
assert set(git('diff','--name-only',doc['base'],doc['commit']).splitlines())=={str(Path(r['dst']).relative_to(repo)) for r in rows if Path(r['dst']).is_relative_to(repo)}
def backup(r):
    dst=Path(r['dst'])
    return dst.with_name('.'+dst.name+'.track-a-'+(r['before'] or 'absent')[:12])
def verify(r):
    dst=Path(r['dst'])
    assert digest(dst)==r['before'] and digest(Path(r['src']))==r['after']
    if r['before']:
        bp=backup(r)
        if not bp.exists():
            with bp.open('xb') as f:
                f.write(dst.read_bytes())
                os.fchmod(f.fileno(),0o400)
                os.fsync(f.fileno())
        assert digest(bp)==r['before']
def launch(*args):
    subprocess.run(['launchctl',*args],check=True,timeout=20)
def ready():
    for _ in range(60):
        if subprocess.run(['curl','--noproxy','*','-fs','--max-time','1','http://127.0.0.1:18874/healthz'],stdout=subprocess.DEVNULL).returncode==0:return
        time.sleep(.25)
    raise RuntimeError('health timeout')
def drained(attempts=30):
    for _ in range(attempts):
        q=subprocess.run(['lsof','-nP','-a','-iTCP:18874','-sTCP:LISTEN','-t'],capture_output=True,timeout=4)
        if q.returncode==1 and not q.stdout and not q.stderr:return
        time.sleep(.2)
    raise RuntimeError('listener timeout')
old=plistlib.loads(job.read_bytes())
new=plistlib.loads(Path(rows[-1]['src']).read_bytes())
assert old['ProgramArguments']==new['ProgramArguments'] and old['Label']==new['Label']==job.stem and not new['KeepAlive']
info=subprocess.check_output(['launchctl','print',target],text=True)
assert old['EnvironmentVariables']['V4_RELEASE_MANIFEST_SHA256'] in info
assert all(old.get(k)==new.get(k) for k in set(old)|set(new) if k!='EnvironmentVariables')
assert {k for k in set(old['EnvironmentVariables'])|set(new['EnvironmentVariables']) if old['EnvironmentVariables'].get(k)!=new['EnvironmentVariables'].get(k)}=={'V4_CANDIDATE_COMMIT_SHA','V4_RELEASE_MANIFEST_SHA256'}
for r in rows: verify(r)
assert sys.argv[2:] == ['execute']
assert not os.getenv("BASELINE") and not os.getenv("SOCKET")
"""An idle read-only SSE heartbeat is distinct from work in progress."""
import subprocess,time
def sample(pid):
    rec=[]
    raw=subprocess.check_output(['/usr/sbin/netstat','-anbv','-p','tcp'],text=True,timeout=4)
    for line in raw.splitlines():
        f=line.split()
        if len(f)<6 or f[3]!='127.0.0.1.18874' or f[5] in ('TIME_WAIT','LISTEN'):continue
        assert f[0]=='tcp4' and f[1:3]==['0','0'] and f[4].startswith('127.0.0.1.')
        assert f[5]=='ESTABLISHED' and f[10]=='python:'+pid
        rec.append((f[4],int(f[6]),int(f[7])))
    assert len(rec)==1
    peer=[cols for line in raw.splitlines() if len(cols:=line.split())>=8 and cols[3]==rec[0][0] and cols[4]=='127.0.0.1.18874']
    assert len(peer)==1 and peer[0][0]=='tcp4' and peer[0][1:3]==['0','0'] and peer[0][5]=='ESTABLISHED'
    return rec[0]
def heartbeat(pid):
    prev=sample(pid)
    seen=[]
    begin=time.monotonic()
    while time.monotonic()-begin < 12:
        time.sleep(.5)
        now=sample(pid)
        assert now[:2]==prev[:2]
        # ': keepalive\n\n' plus HTTP/1.1 chunk start and end.
        delta=now[2]-prev[2]
        assert delta in (0,18),delta
        if delta:seen.append(time.monotonic())
        prev=now
    assert 2<=len(seen)<=3 and all(4<=y-x<=6 for x,y in zip(seen,seen[1:]))
    print('SSE only: no input or pending bytes, 18-byte keepalive count',len(seen))
    return prev

def idle_web():
    listen=subprocess.check_output(['lsof','-nP','-a','-iTCP:18874','-sTCP:LISTEN','-t'],text=True).strip()
    assert listen.isdecimal() and ('pid = '+listen+'\n') in info
    q=subprocess.run(['lsof','-nP','-a','-iTCP:18874','-sTCP:ESTABLISHED','-t'],capture_output=True)
    assert not q.stderr
    before=None
    if q.returncode==0:
        assert listen.encode() in q.stdout.splitlines()
        before=heartbeat(listen)
    else:
        assert q.returncode==1 and not q.stdout
    subprocess.run([sys.executable,'-IB',d/'names-20261217/idle.py'],check=True,timeout=18)
    if before is not None:assert sample(listen)==before
    else:
        after=subprocess.run(['lsof','-nP','-a','-iTCP:18874','-sTCP:ESTABLISHED','-t'],capture_output=True)
        assert after.returncode==1 and not after.stdout and not after.stderr
idle_web()
baseline_overlay()
assert git('rev-parse','HEAD')==doc['base']
for row in rows:verify(row)
def registered():
    r=subprocess.run(['launchctl','print',target],capture_output=True,text=True,timeout=8)
    if r.returncode==0:
        if not any(pl['EnvironmentVariables']['V4_RELEASE_MANIFEST_SHA256'] in r.stdout for pl in (old,new)):
            raise RuntimeError('unrecognized registration')
        return True
    if 'Could not find service' not in r.stderr:raise RuntimeError('unknown registration state')
    return False
def unregister():
    launch('bootout',target)
    # launchd may finish removing the registration after the listener exits.
    for _ in range(150):
        if not registered():
            drained()
            if not registered():
                return
        time.sleep(.2)
    raise RuntimeError('registration drain timeout')

def stop_failed_candidate():
    # Bootout can time out after launchd has already removed the label.
    # Only a conclusively unregistered, drained generation is safe to replace.
    try:
        if registered():
            unregister()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print("ROLLBACK_RECHECK", type(exc).__name__, flush=True)
    end=time.monotonic()+35
    while time.monotonic()<end:
        try:
            if not registered():
                drained(2)
                if not registered():
                    return
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
        time.sleep(.25)
    raise RuntimeError("ROLLBACK_PENDING_DRAIN: retained signed files and backups, no PID signals")

changing=False
try:
    unregister()
    changing=True
    for r in rows: apply_one(r,None)
    git('read-tree',doc['commit'])
    git('update-ref','--no-deref','HEAD',doc['commit'],doc['base'])
    baseline_overlay()
    assert all(digest(Path(r['dst']))==r['after'] for r in rows)
    launch('bootstrap',domain,str(job))
    ready()
    subprocess.run([sys.executable,'-IB',d/'names-20261217/tests/web.py'],check=True,timeout=30)
    assert all(digest(Path(r['dst']))==r['after'] for r in rows)
except BaseException:
    if changing:
        stop_failed_candidate()
        for r in reversed(rows):apply_one(r,backup(r),True)
        if git('rev-parse','HEAD')==doc['commit']:git('update-ref','--no-deref','HEAD',doc['base'],doc['commit'])
        git('read-tree',doc['base'])
        assert all(digest(Path(r['dst']))==r['before'] for r in rows)
    # Original label can still be retiring on the error path.
    for _ in range(150):
        if not registered():
            launch('bootstrap',domain,str(job))
            break
        if subprocess.run(['curl','--noproxy','*','-fs','--max-time','1','http://127.0.0.1:18874/healthz'],stdout=subprocess.DEVNULL).returncode==0:
            break
        time.sleep(.2)
    else:raise RuntimeError('rollback registration drain timeout')
    ready()
    assert registered()
    raise
print('verified',doc['commit'],len(rows))
