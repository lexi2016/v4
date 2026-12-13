"""Reversible, digest-gated individual file replacements. Never overwrite unexpected bytes."""
import hashlib,os,stat,tempfile
from pathlib import Path

def digest(p):
    if p.is_symlink() or p.absolute()!=p or p.resolve()!=p:
        raise ValueError("non-physical path")
    try:
        s=p.stat()
    except FileNotFoundError:
        return None
    if s.st_uid!=os.getuid() or s.st_nlink!=1 or not stat.S_ISREG(s.st_mode):
        raise ValueError("unsafe file")
    return hashlib.sha256(p.read_bytes()).hexdigest()

def apply_one(row,old,reverse=False):
    t=Path(row['dst'])
    a,b=row['before'],row['after']
    if reverse:a,b=b,a
    d=digest(t)
    if d==b:return
    if d!=a:raise ValueError('unrecognized state')
    if b is None:
        if not reverse or digest(t)!=row['after']:raise ValueError("withdrawal conflict")
        t.unlink()
    else:
        src=old if reverse else Path(row['src'])
        if digest(src)!=b:raise ValueError('source changed')
        tmp=None
        try:
            with tempfile.NamedTemporaryFile(prefix='.v4074-',dir=t.parent,delete=False) as f:
                tmp=Path(f.name)
                f.write(src.read_bytes());f.flush()
                os.fchmod(f.fileno(),row['mode']);os.fsync(f.fileno())
            if digest(tmp)!=b or digest(t)!=a:raise ValueError("commit conflict")
            if a is None:
                os.link(tmp,t);tmp.unlink()
            else:os.replace(tmp,t)
        finally:
            if tmp:tmp.unlink(missing_ok=True)
    if digest(t)!=b:raise ValueError('postcondition')
    fd=os.open(t.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
