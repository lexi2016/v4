"""Prepare a private standalone release and candidate plist. Never load it here."""
import os,sys,shutil,hashlib,json,plistlib,ast
from pathlib import Path
root=Path(__file__).resolve().parent
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def stage():
    work=Path(os.environ['W'])/'ops'
    label='com.lexi.hkc.hk032-radar'
    home=Path.home()/'Library/Application Support'/label
    release=home/'releases'/digest(root/'radar.py')[:16]
    release.mkdir(mode=0o700,parents=True,exist_ok=False)
    for file in ('radar.py','hk032_features.py','feature_sources.json','model.json','v5_hk_catalyst_sources.py'):
        shutil.copyfile(root/file,release/file)
    src=Path(os.environ['U'])/'v5_freeze_pack_uploader.py'
    text=src.read_text()
    selected=[ast.get_source_segment(text,node) for node in ast.parse(text).body
              if getattr(node,'name',None) in ('FreezePackError','sha256_bytes')]
    assert len(selected)==2
    (release/'v5_freeze_pack_uploader.py').write_text('import hashlib\n'+'\n\n'.join(selected)+'\n')
    (release/'weights').mkdir()
    for k,seal in json.loads((root/'model.json').read_text())['weights_sha256'].items():
        assert digest(work/'weights'/k)==seal
        shutil.copyfile(work/'weights'/k,release/'weights'/k)
        assert digest(release/'weights'/k)==seal
    vend=Path(os.environ['LGB'])/'lightgbm'
    assert (vend/'VERSION.txt').read_text().strip()=='4.6.0'
    shutil.copytree(vend,release/'vendor/lightgbm',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    assert digest(vend/'lib/lib_lightgbm.dylib')==digest(release/'vendor/lightgbm/lib/lib_lightgbm.dylib')
    cfg=dict(Label=label,ProgramArguments=[sys.executable,'-I','-B',str(release/'radar.py')],
             StartCalendarInterval=[dict(Weekday=k,Hour=8,Minute=31) for k in range(1,6)],
             RunAtLoad=False,KeepAlive=False,ProcessType='Background',WorkingDirectory=str(release),
             StandardOutPath=str(home/'radar.log'),StandardErrorPath=str(home/'radar.err'),
             EnvironmentVariables=dict(OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1',LC_ALL='C',TZ='Asia/Hong_Kong'))
    path=work/(label+'.plist')
    path.write_bytes(plistlib.dumps(cfg))
    pins={str(p.relative_to(release)):digest(p) for p in sorted(release.rglob('*')) if p.is_file()}
    pins[path.name]=digest(path)
    (work/'release.json').write_text(json.dumps(pins,indent=2))
    print(release)
if __name__=='__main__':
    stage()
