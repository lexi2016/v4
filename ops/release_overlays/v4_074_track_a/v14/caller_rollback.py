"""Extra frozen Main receipt-only delta. Files under this run alone, never a release."""
from project import *
from caller_candidate import RELATIVE, BASE, build
from transaction import apply_one
import tempfile
from unittest.mock import patch

sys.path.insert(0,str(ACTIVE[0]))
from ops import run_v4_macos_scheduler_daemon as daemon
from infrastructure.owned_io import SafeRoot

app=ACTIVE[0]
source=app/RELATIVE
assert len(ROWS)==31 and source.resolve()==source
assert all(str(source)!=r['target'] for r in ROWS+json.loads((RUN/'v13/private/web/rollback.json').read_bytes())['rows'])
base=source.read_bytes()
assert digest(base)==BASE
backup=HERE/'private/caller.original'
if not backup.exists():
    with backup.open('xb') as f:f.write(base)
    backup.chmod(0o400)
assert backup.resolve()==backup and backup.read_bytes()==base and backup.stat().st_mode&0o777==0o400
old={i:before(i) for i in (0,15,30,14)}
ROWS.append(dict(id=31,role='main/'+RELATIVE,target=str(source),old=BASE,mode=source.stat().st_mode&0o777))
old[31]=base
changed,diff=build()
assert diff==(HERE/'caller.patch').read_text()
next_files={0:(HERE/'main/ops/dualcore_freeze.py').read_bytes(),31:changed.encode()}
assert digest(next_files[0])==json.loads((HERE/'evidence/review-pins.json').read_bytes())['signer']
manifest=update_manifest(old[15],[0,31],app,next_files)
next_files[15]=wire(manifest)
registry=json.loads(old[30])
prior=copy.deepcopy(registry['roles'])
role=RUNTIME_ROLES[0]
members=registry['roles'][role]['members']
for i in [0,31]:
    key=str(Path(ROWS[i]['target']).relative_to(app))
    assert members[key]['sha256']==digest(old[i])
    members[key]=dict(size=len(next_files[i]),sha256=digest(next_files[i]))
next_files[30]=wire(registry)
job=plistlib.loads((FOLDER/'14').read_bytes())
env=job['EnvironmentVariables']
key='V4_MAIN_CURRENT_ROLE_PIN'
env[key]=jobs[0][key]
pin(env,key,registry['roles'],role,prior)
next_files[14]=plistlib.dumps(job,fmt=plistlib.FMT_BINARY if old[14].startswith(b'bplist') else plistlib.FMT_XML)
sequence=[0,31,15,30,14]
report=dict(mode='ISOLATED_INCOMPLETE_NEVER_LOAD',owner=role,role_sha=sha(registry['roles'][role]),
            reverse=sequence[::-1],live_writes=0,reloads=0,inventory=[],interruptions=[])
with tempfile.TemporaryDirectory(dir=HERE/'box') as td:
    sim=Path(td)
    assert sim.resolve()==sim and sim.is_relative_to(HERE/'box')
    tx=[]
    paths={}
    for i in sequence:
        p=sim/str(i)
        b=backup if i==31 else BOOK.parent/str(i)
        n=sim/(str(i)+'.new')
        p.write_bytes(old[i])
        p.chmod(ROWS[i]['mode'])
        n.write_bytes(next_files[i])
        n.chmod(0o400)
        paths[Path(ROWS[i]['target'])]=n
        row=dict(src=str(n),dst=str(p),mode=ROWS[i]['mode'],before=digest(old[i]),after=digest(next_files[i]))
        tx.append((row,b))
        report['inventory'].append({k:row[k] for k in ('mode','before','after')}|dict(id=i,key=ROWS[i]['role']))
    for stop in range(len(tx)+1):
        for row,b in tx[:stop]:apply_one(row,b)
        for n in range(2):
            for row,b in reversed(tx):apply_one(row,b,True)
            for row,b in tx:
                dest=Path(row['dst'])
                assert dest.read_bytes()==b.read_bytes() and dest.stat().st_mode&0o777==row['mode']
            assert not list(sim.glob('.v4074-*'))
        report['interruptions'].append(stop)
    read=SafeRoot.read_bytes
    def projected(self,rel,*,max_bytes):
        p=self.root/rel
        assert p.is_relative_to(V) and '..' not in p.parts
        q=paths.get(p,p)
        return read(SafeRoot(q.parent),q.name,max_bytes=max_bytes)
    def verify():
        daemon._verify_main_runtime_role(env[key],app,env['V4_RELEASE_ID'],manifest)
    with patch.object(SafeRoot,'read_bytes',projected):
        verify()
        paths[source]=backup
        try:verify()
        except ValueError as exc:report['replaced_caller_denied']=str(exc)[:90]
        else:raise AssertionError('drift accepted')
    report.update(members=len(members),reverse_passes_per_stop=2,residual=0)
assert base==source.read_bytes() and all(before(i)==old[i] for i in (0,15,30,14))
with (HERE/'evidence/rollback-caller.json').open('xb') as f:f.write(wire(report))
print(report['mode'],report['members'],report['replaced_caller_denied'],len(report['interruptions']),'x2')
