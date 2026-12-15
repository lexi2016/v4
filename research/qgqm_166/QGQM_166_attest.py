"""Replay original feature computation, hash CSVs in memory and audit accesses."""
import hashlib, os, sys, time, resource, json
from pathlib import Path
import pandas as pd
import QGQM_166_fit as f

def sha(data):
    return hashlib.sha256(data).hexdigest()

def attest():
    start=time.monotonic()
    target={p.name:sha(p.read_bytes()) for kind in ['calendar','selected','features','estimates']
            for p in Path.cwd().glob(f.P+kind+'_W*.csv')}
    assert len(target)==12
    observed,events={},[]
    allow={Path(os.environ[k]).resolve():v for k,v in zip(('DAILY','EOD'),f.PINS)}
    runtime=Path(sys.base_prefix).parent.parent
    prefix=f.P
    f.P=prefix+'replay_'
    def audit(event,args):
        if event!='open' or isinstance(args[0],int):return
        path=Path(os.fsdecode(args[0])).resolve()
        if args[2]&3:
            if path.parent!=Path.cwd() or path.name not in (f.P+'READ_AUDIT.json',prefix+'IO_PROOF.json'):
                raise PermissionError('unexpected write')
        elif path in allow:
            events.append(dict(file=path.name,bytes=path.stat().st_size,pin=allow[path]))
        elif not any(path.is_relative_to(v) for v in [runtime,Path(sys.prefix),Path('/usr'),Path('/System'),Path('/private/etc')]):
            raise PermissionError('unexpected read: '+path.name)
    def capture(name,data):
        key=prefix+name+'.csv'
        digest=sha(pd.DataFrame(data).to_csv(index=False,float_format='%.17g').encode())
        assert digest==target[key]
        observed[key]=digest
    sys.addaudithook(audit)
    f.save=capture
    d=f.load()
    cal=f.market(d)
    g=None
    for j in (1,2,3):g=f.window(d,cal,j,g)
    assert observed==target and [e['pin'] for e in events]==f.PINS
    receipt=dict(scope='CPython open hook during computation + macOS sandbox; not OS-wide telemetry',
        ordered_pinned_market_opens=events,other_user_data_opens_accepted=len(events)-len(allow),
        csv_sha256_equal=observed,seconds=time.monotonic()-start,
        peak_rss_darwin_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    with open(prefix+'IO_PROOF.json','x') as out: json.dump(receipt,out,indent=2)
    print('PASS replay',len(events),'pinned inputs',len(observed),'byte-identical derived CSVs')
if __name__=='__main__': attest()
