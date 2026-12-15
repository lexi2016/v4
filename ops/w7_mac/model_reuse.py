"""Read-only shared model verification, suitable for installation as a standalone module."""
import hashlib
import json
import os
from pathlib import Path
import stat

ROOT = Path.home() / 'Library/Application Support/com.lexi.v5.research/shared_models'
MANIFEST_SHA = '446895badfe71ced7cd5385917d1ff13055381edf7720fb38f75e4b32921375b'
REV = '026768c4a015b591b54b240743edeac1de0970fa'
LIMIT = 1_000_000_000


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(8*1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def readonly(path, directory=False):
    s=path.lstat()
    if (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)) is False:
        raise ValueError('SHARED_TYPE')
    if s.st_uid!=os.getuid() or (stat.S_IMODE(s.st_mode)!=0o500 if directory else stat.S_IMODE(s.st_mode)!=0o444) or (not directory and s.st_nlink!=1):
        raise ValueError('SHARED_PERMISSIONS')


def verify(root=ROOT, manifest_sha=MANIFEST_SHA):
    root=Path(root)
    model=root/'Fin-R1'
    manifest=root/'Fin-R1.manifest.json'
    if root.resolve()!=root or not root.is_dir():
        raise ValueError('SHARED_MODEL_UNAVAILABLE')
    for p in (root,model):
        readonly(p,True)
    readonly(manifest)
    if sha(manifest)!=manifest_sha:
        raise ValueError('SHARED_MANIFEST_SHA')
    data=json.loads(manifest.read_bytes())
    if data.get('revision')!=REV or data.get('repo')!='SUFE-AIFLM-Lab/Fin-R1':
        raise ValueError('SHARED_MODEL_ID')
    files=data.get('files')
    if not isinstance(files,dict) or not files or set(p.name for p in model.iterdir())!=set(files):
        raise ValueError('SHARED_MODEL_FILES')
    total=0
    for name,expected in files.items():
        if Path(name).name!=name or name in ('.','..'):
            raise ValueError('SHARED_MODEL_NAME')
        p=model/name
        readonly(p)
        if sha(p)!=expected:
            raise ValueError('SHARED_MODEL_FILE')
        total+=p.stat().st_size
    if total!=data.get('bytes') or total<=LIMIT:
        raise ValueError('SHARED_MODEL_SIZE')
    return model


def guard_large(size, repo, revision):
    """Reject unknown large models. The verified path is the only permitted large source."""
    if not isinstance(size,int) or size<0:
        raise ValueError('MODEL_SIZE_UNKNOWN')
    if size<=LIMIT:
        return None
    if repo!='SUFE-AIFLM-Lab/Fin-R1' or revision!=REV:
        raise ValueError('LARGE_MODEL_UNKNOWN')
    return verify()


def reuse():
    return guard_large(LIMIT+1,'SUFE-AIFLM-Lab/Fin-R1',REV)
