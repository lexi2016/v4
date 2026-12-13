"""Run only the existing --inspect mode. Keep other roles, base and launch identity pinned."""
from native_fixture import *
import subprocess
def inspect():
    regs=BASE/'two.json'
    target=json.loads(regs.read_bytes())['roles']
    original=plistlib.loads((FOLDER/'27').read_bytes())['EnvironmentVariables']
    env=dict(jobs[3])
    env['V4_SHARED_DATA_ROOT']=str(SHARED)
    for name,key in ((OWNER,'V4_NATIVE_OWNER_ADDON_ROLE_PIN'),(MAIN,'V4_NATIVE_FORMAL_MAIN_ROLE_PIN')):
        assert sha(json.loads((FOLDER/'30').read_bytes())['roles'][name])==json.loads(original[key])['role_sha256']
        env[key]=wire(dict(path=str(regs),role_sha256=sha(target[name]))).decode()
    assert target[MAIN]['ledger_root']==str(T/'main_dispatcher') and target[MAIN]['data_root']==str(T/'data')
    assert [sys.executable,'-IBS']==pl[3]['ProgramArguments'][:2]
    assert digest(ENTRY.read_bytes())==env['V4_DYNAMIC_D1_ADDON_ENTRY_SHA256']
    cmd=[sys.executable,'-IBS',str(ENTRY),'--native-plan','--inspect']
    cwd=Path(pl[3]['WorkingDirectory'])
    assert cwd.is_relative_to(V) and cwd.resolve()==cwd
    for error in ('','V4_NATIVE_OWNER_ADDON_ROLE_PIN','V4_NATIVE_FORMAL_MAIN_ROLE_PIN','V4_NATIVE_STAGE_HANDOFF_ROLE_PIN','V4_DYNAMIC_D1_ADDON_ENTRY_SHA256'):
        settings=os.environ|env
        if error:
            settings[error]='0'*64 if error.endswith('SHA256') else json.dumps({**json.loads(env[error]),'role_sha256':'0'*64})
        result=subprocess.run(cmd,cwd=cwd,env=settings,timeout=25,capture_output=True)
        print(error or 'positive',result.returncode,len(result.stdout),digest(result.stdout),result.stderr[-240:].decode(),flush=True)
        if not error:
            assert result.returncode==0 and not result.stderr and digest(result.stdout)=='8fc426292e22040e1c44ece25debb047a674849d4a3141c68bc109a3f700fa0d'
        else:
            assert result.returncode and not result.stdout and (b'PIN_MISMATCH' in result.stderr or b'SHA_MISMATCH' in result.stderr)
if __name__=='__main__':inspect()
