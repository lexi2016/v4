import os,sys,tempfile,subprocess,time,json,datetime as dt
from pathlib import Path
import repo_freeze_guard as g
import export_align as export
from hashlib import sha256

root=Path(tempfile.mkdtemp(dir=Path.cwd()/"cases"))
os.environ['HOME']=str(root)
g.LOCKS=root/'Library/Application Support/com.lexi.v4.local/state/locks'
g.LOCKS.mkdir(parents=True)
guard=Path(g.__file__)
def trial(name):
    script="import sys;sys.path.insert(0,sys.argv[1]);import repo_freeze_guard as g;\nwith g.exclusive(sys.argv[2]): print('OK',flush=True);input()"
    with subprocess.Popen([sys.executable,'-IBS','-c',script,str(guard.parent),name],stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE,text=True) as owner:
        assert owner.stdout.readline().strip()=='OK'
        start=time.monotonic()
        try:
            with g.exclusive(name):raise AssertionError("second writer")
        except BlockingIOError:pass
        print(name,"1 winner 1 BlockingIOError",time.monotonic()-start)
        owner.communicate("\n",timeout=3)
        assert owner.returncode==0
trial(g.WRITER)
trial("scheduler_singleton.lock")
for t,deny in [(759,False),(800,True),(1615,True),(1616,False)]:
    try:g.check(dt.datetime(2026,12,18,t//100,t%100,tzinfo=g.BJT))
    except PermissionError:assert deny
    else:assert not deny
gate=g.LOCKS/'FREEZE_GATE.json'
gate.write_text('{"enabled":true}')
try:g.check()
except PermissionError:pass
else:raise AssertionError()
gate.unlink()
repo=root/'source'
core=repo/'r16_v4_core'
core.mkdir(parents=True)
manifest=root/'release_manifest_live_18874.json'
manifest.write_text('{}')
(core/'x').write_text('a')
try:
    with g.transaction(repo):
        raise RuntimeError("failure")
except RuntimeError:pass
for p in [core,core/'x',manifest]:
    assert p.stat().st_mode & 0o222==0
print('PASS time boundaries, gate and seal on exception')
day='2026-12-18'
panel=root/'selector_20261218.parquet'
panel.write_bytes(b'V4_LOGICAL_PANEL_V1\n{}')
pointer=root/'pointer'
pointer.write_text(str(panel))
staged=root/'staged'
staged.mkdir()
def save(obj):
    data=json.dumps(obj).encode()
    digest=sha256(data).hexdigest()
    (staged/(digest+'.json')).write_bytes(data)
    return dict(path=digest+'.json',sha256=digest)
assert export.decision(pointer,staged,day)["status"]=="ALIGN"
ref=save(dict(role="workbench/daily",source_date=day,source_refs=dict(selector_close=dict(sha256=sha256(panel.read_bytes()).hexdigest()))))
save(dict(capture_owner="v4_core.a_workbench_owner_completion",trade_date=day,sources={"workbench/daily":ref}))
assert export.decision(pointer,staged,day)["status"]=="NOOP"
panel.write_bytes(panel.read_bytes()+b' ')
assert export.decision(pointer,staged,day)["status"]=="ALIGN"
print("PASS ALIGN, NOOP, changed digest")
