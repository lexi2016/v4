"""File transaction tests in private numbered fixtures only. No service management."""
from project import *
from transaction import apply_one,digest as check_file
import tempfile
import stat

source={i:before(i) for i in range(len(ROWS))}
scope=json.loads((FOLDER/'scope.json').read_bytes())
forward={int(i):(FOLDER/i).read_bytes() for i in scope['affected']}
assert set(forward)=={0,3,4,6,10,11,12,13,14,15,18,19,21,22,23,26,27,30}
assert all(digest(b)==scope['affected'][str(i)][1] for i,b in forward.items())
assert not set(r['target'] for r in ROWS)&set(r['target'] for r in json.loads((RUN/'v13/private/web/rollback.json').read_bytes())['rows'])
base_registry=json.loads(source[30])
new_roles=json.loads(forward[30])['roles']
allgroups={
    'signer_main':([0,15,30,14],(RUNTIME_ROLES[0],)),
    'consumer_carry':([3,4,30,27],(OWNER,MAIN)),
    'stage_ap_consumer':([6,10,11,12,13,21,26,19,23,30,18,22,27],(RUNTIME_ROLES[1],)),
    'combined':([0,3,4,6,10,11,12,13,21,26,15,19,23,30,14,18,22,27],(RUNTIME_ROLES[0],RUNTIME_ROLES[1],MAIN,OWNER))}
for label,(order,role_scope) in allgroups.items():
    proposed={i:forward[i] for i in order}
    idx=copy.deepcopy(base_registry)
    for key in role_scope:idx['roles'][key]=new_roles[key]
    proposed[30]=wire(idx)
    if 27 in proposed:
        job=plistlib.loads(source[27]);e=job['EnvironmentVariables']
        for key,role in [('V4_NATIVE_FORMAL_MAIN_ROLE_PIN',MAIN),('V4_NATIVE_OWNER_ADDON_ROLE_PIN',OWNER),
                         ('V4_NATIVE_STAGE_HANDOFF_ROLE_PIN',RUNTIME_ROLES[1])]:
            if role in role_scope:
                e[key]=plistlib.loads(forward[27])['EnvironmentVariables'][key]
            assert json.loads(e[key])['role_sha256']==sha(idx['roles'][role])
        if OWNER in role_scope:e['V4_SHARED_DATA_ROOT']=str(SHARED)
        proposed[27]=plistlib.dumps(job,fmt=plistlib.FMT_BINARY if source[27].startswith(b'bplist') else plistlib.FMT_XML)
    if label=='combined':assert proposed==forward
    if label=='signer_main':
        # An isolated signer DOES NOT imply permission to switch the Main ledger.
        job=plistlib.loads(source[14])
        for key in ('V4_DUALCORE_INTAKE_PIN','V4_MAIN_CURRENT_ROLE_PIN'):
            job['EnvironmentVariables'][key]=plistlib.loads(forward[14])['EnvironmentVariables'][key]
        proposed[14]=plistlib.dumps(job,fmt=plistlib.FMT_BINARY if source[14].startswith(b'bplist') else plistlib.FMT_XML)
    manifest=dict(name=label,phase="FILE_REHEARSAL_ONLY_HOLD",index_changes=role_scope,order=order,
                  reverse=order[::-1],live_writes=0,reloads=0,inventory=[],interruptions=[])
    with tempfile.TemporaryDirectory(dir=HERE/'box') as folder:
        sim=Path(folder)
        assert sim.resolve()==sim and sim.is_relative_to(HERE/'box')
        tx=[]
        for i in order:
            p=sim/str(i);new=sim/(str(i)+'.new')
            orig=BOOK.parent/str(i)
            if source[i] is not None:
                p.write_bytes(source[i]);p.chmod(ROWS[i]['mode'])
            new.write_bytes(proposed[i]);new.chmod(0o400)
            row=dict(src=str(new),dst=str(p),mode=ROWS[i]['mode'] or 0o644,before=ROWS[i]['old'],after=digest(proposed[i]))
            tx.append((row,orig))
            manifest['inventory'].append({k:row[k] for k in ('mode','before','after')}|{'id':i,'key':ROWS[i]['role']})
        for stop in range(len(tx)+1):
            for r,o in tx[:stop]:apply_one(r,o)
            for n in (1,2):
                for r,o in reversed(tx):apply_one(r,o,True)
                for r,o in tx:
                    p=Path(r['dst'])
                    assert check_file(p)==r['before']
                    if r['before']:assert p.read_bytes()==o.read_bytes() and stat.S_IMODE(p.stat().st_mode)==r['mode']
                    else:assert not os.path.lexists(p)
                assert not list(sim.glob('.v4074-*'))
            manifest['interruptions'].append(stop)
        row,old=tx[0]
        foreign=Path(row['dst']);foreign.write_bytes(b'unknown')
        for reverse in (False,True):
            try:apply_one(row,old,reverse)
            except ValueError as exc:assert str(exc)=='unrecognized state'
            else:raise AssertionError('FOREIGN_OVERWRITE')
        assert foreign.read_bytes()==b'unknown'
    manifest.update(reverse_passes_per_stop=2,drift_denials=2,residual=0)
    with (HERE/'evidence'/('rollback-'+label+'.json')).open('xb') as f:f.write(wire(manifest))
    print(label,len(order),'targets',len(order)+1,'interruption boundaries x2, modes, drift, residuals PASS',flush=True)
for i in source:assert before(i)==source[i]
