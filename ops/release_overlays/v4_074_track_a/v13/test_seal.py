from seal import *
from tempfile import TemporaryDirectory
from unittest.mock import patch
import datetime

if not __debug__:raise RuntimeError("test checks required")
src=source_files()
def fixture(d):
    for n,b in src.items():
        if n not in NEW:(d/n).write_bytes(b)
    (d/'research.receipt.json').write_bytes((TARGET/'research.receipt.json').read_bytes())

def state(d):
    return {n.name:(sha(n.read_bytes()),stat.S_IMODE(n.stat().st_mode)) for n in d.iterdir()}

for stage in range(8):
    with TemporaryDirectory(dir=HERE/'private') as tmp:
        d=Path(tmp)
        fixture(d)
        baseline=state(d)
        ticks=[]
        def stop(n):
            ticks.append(n)
            if len(ticks)==stage:raise InterruptedError(n)
        try:seal(d,src,stop)
        except InterruptedError:
            assert stage>0 and baseline==state(d)
            print('RESTORED',stage)
        else:
            assert stage==0 and len(ticks)==7
            assert all(state(d)[n]==(sha(b),0o400) for n,b in src.items())
            assert json.loads((d/SIDECAR).read_bytes())['natural_slot'] is False
            final=state(d)
            try:seal(d,src,stop)
            except RuntimeError as ex:assert str(ex)=='NOT_PRISTINE' and state(d)==final
            else:raise AssertionError
            print('6/6 READ_ONLY, receipt, replay denied')
for case in ('mode','wrong_sha','missing','symlink','occupation'):
    with TemporaryDirectory(dir=HERE/'private') as tmp:
        d=Path(tmp);fixture(d)
        f=d/'B1-60.csv'
        if case=='mode':f.chmod(0o400)
        if case=='wrong_sha':f.write_bytes(b'wrong')
        if case=='missing':f.unlink()
        if case=='symlink':f.unlink();f.symlink_to(d/'OLD28_R1.csv')
        if case=='occupation':(d/NEW[1]).write_text('external')
        prior=state(d)
        try:seal(d,src,lambda n:None)
        except (RuntimeError,OSError):assert state(d)==prior
        else:raise AssertionError
        print('REJECTED',case)
with patch('seal.dt.datetime') as t:
    t.now.return_value=CUTOFF
    try:clock()
    except RuntimeError as ex:assert str(ex)=='STOP_0730'
    else:raise AssertionError
print('07:30 STOP, offline test only')
