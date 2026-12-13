from pathlib import Path
import hashlib, json, os, sys, time, resource
import numpy as np
import pandas as pd
import pyarrow
from reader import DateBoundedParquet, pq

START=time.monotonic()
CAP='2021-12-31'
SRC=Path(__file__).resolve().parent
OUT=SRC.parent/'stats'
PINS=json.loads((SRC/'pins.json').read_bytes())

def checked(path,pin):
    if not path.is_absolute() or path.resolve()!=path or not path.is_file():
        raise ValueError('noncanonical input')
    with path.open('rb') as handle:
        if hashlib.file_digest(handle,'sha256').hexdigest()!=PINS[pin]:
            raise ValueError('pin mismatch '+pin)
    return path

def inputs():
    if not __debug__: raise RuntimeError('assertions required')
    # Only our own marker is used for testing denial. No protected path probe.
    try: (SRC.parent/'dev.sb').read_bytes()
    except PermissionError: pass
    else: raise RuntimeError('missing sandbox')
    def dev(key):
        name=key+'.csv'
        return pd.read_csv(checked(Path(os.environ['DEV'])/name,'dev/'+name))
    e,d,c=map(dev,['intents','donors','coverage'])
    assert len(e)==len(d)==655 and (e.period=='DEV').all()
    assert len(c)==903 and c.t.tolist()==list(range(903)) and c.date.is_unique and c.date.is_monotonic_increasing
    assert c.date.between('2018-01-01',CAP).all()
    e=e.merge(d,on=['date','code','donor','cohort'],validate='1:1')
    assert len(e)==655 and e.signal.is_unique and e.ch.isin([1,2,3]).all() and (e.cohort>=50).all()
    assert (e.code!=e.donor).all() and e.amplitude_bin.isin([0,1]).all()
    path=Path(os.environ['BARS'])
    assert path.parts[-2:]==('2018_2021','daily_bars.parquet')
    cols='code date open high low close trade amount'.split()
    with DateBoundedParquet(checked(path,'daily_bars')) as buf:
        pf=pq.ParquetFile(buf,pre_buffer=False,buffer_size=0,memory_map=False)
        assert pf.num_row_groups==987 and pf.schema.names==cols
        for k in range(987):
            s=pf.metadata.row_group(k).column(1).statistics
            assert s and s.has_min_max and '2018-01-01'<=str(s.min)==str(s.max)<=CAP
        assert buf.payload_read_bytes==0
        buf.enable(pf,range(987),cols)
        table=pf.read(columns=cols,use_threads=False,use_pandas_metadata=False)
        raw=table.to_pandas(ignore_metadata=True)
    assert len(raw)==404893 and raw.date.between('2018-01-01',CAP).all()
    assert not raw.duplicated(['date','code']).any()
    days=np.unique(raw.date.to_numpy(str))
    si=days.searchsorted(c.date.to_numpy(str))
    assert len(days)==987 and (days[si]==c.date).all()
    audit=dict(first=days[0],last=days[-1],sessions=len(si),groups=len(days),rows=len(raw),
               payload=buf.payload_read_bytes,deny_self=True,dev_only=True,versions=[sys.version,np.__version__,pd.__version__,pyarrow.__version__])
    return e,c,raw,days,si,audit

def classify(x,ref,line):
    up=np.flatnonzero(x>=1.20*ref-1e-10)
    dn=np.flatnonzero(x<=.90*ref+1e-10)
    u=int(up[0]) if len(up) else 40
    d=int(dn[0]) if len(dn) else 40
    if u<d:
        path=x[u:u+5]
        hits=int((path>=1.15*ref-1e-10).sum())
        if hits>=3:return 'M'
        if hits+5-len(path)>=3:return 'BOUNDARY'
    if d<u or (u==40 and x[:10].min()<.97*line):return 'F'
    return 'MID'

