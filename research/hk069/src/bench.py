"""Rebuild the frozen Connect clock. Only observations available at T are eligible."""
import hashlib, json, resource, sys, time, os
from pathlib import Path
import numpy as np
import pandas as pd
from data import OUT, START, SRC
from rebuild import rebuild
from features import pre_event
from signals import build, signed_overlap
from clocks import compute, prefix
from reader import DateBoundedParquet, pq

def digest():
    return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(SRC.iterdir()) if p.is_file()}

def inspect_dev(q):
    out={}
    for name in list(json.loads((SRC/'ipo.json').read_text()))+['daily_bars']:
        p=Path(os.environ['BARS']) if name=='daily_bars' else Path(os.environ['J'])/name[2:]
        with DateBoundedParquet(p) as buf:
            pf=pq.ParquetFile(buf,pre_buffer=False)
            out[name]=[pf.metadata.num_rows,pf.schema.names]
            assert buf.payload_read_bytes==0
    (OUT/'schema.json').write_text(json.dumps(out,indent=1))
    year={}
    for y in ['2018','2019','2020','2021','ALL']:
        ii=q.si if y=='ALL' else q.si[np.char.startswith(q.dates,y)]
        ok=q.flags[ii]>0
        keys=q.codes[ok.any(axis=0)]
        assert all(s.startswith('HK.') for s in keys)
        year[y]=dict(names=len(keys),days=int(ok.sum()),valid_days=int((ok&q.good[ii]).sum()),
                     valid_names=int((ok&q.good[ii]).any(axis=0).sum()))
        pd.DataFrame(dict(code=keys)).to_csv(OUT/('eligible_'+y+'.csv'),index=False)
    return year

def main(stage):
    assert stage in ('canary','full') and __debug__
    pins=digest()
    assert pins['market.py']=='03289c821e7d3bb9e7463ad9597909dc213bcc6f77537c2c00aef121a0b23460'
    q,old,a=rebuild()
    base=pre_event(q)
    assert len(base)==3134
    build(q,base)
    signed_overlap(q,old)
    ev,arrays=compute(q)
    assert len(ev)==484 and ev.signal.is_unique
    sha=hashlib.sha256(ev.to_csv(index=False,float_format='%.17g').encode()).hexdigest()
    assert sha=='32b27764d284b8f500d802c185480f163858843a2bbbc1a3dbb25334d11e2d72',sha
    a.update(events_sha=sha,n=len(ev),green_yellow=int((ev.P0_id<=1).sum()),pins=pins)
    if stage=='canary':
        p=prefix(q,ev,arrays)
        assert len(p)==15 and not p['diff'].any()
        p.to_csv(OUT/'prefix.csv',index=False)
        a['coverage']=inspect_dev(q)
    else:
        c=json.loads((OUT/'canary.json').read_bytes())
        assert all(pins[k]==v for k,v in c['pins'].items())
        from portfolio import run
        ev[['signal','t','date','code','Sortino60','Sortino15','P0']].to_csv(OUT/'S1.csv',index=False)
        run(q,arrays[2])
    a.update(elapsed_s=time.monotonic()-START,rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    with (OUT/(stage+'.json')).open('x') as f:json.dump(a,f,default=str,indent=2)
    print(stage,a['elapsed_s'],a['rss'],a.get('coverage'),a['green_yellow'])

if __name__=='__main__':main(sys.argv[1])
