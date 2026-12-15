"""No quote audit. No output files. Run with -B in the delivered directory."""
import sys
from pathlib import Path
import hashlib
import numpy as np
import pandas as pd
import QGQM_166_eval as ev
from QGQM_166_fit import P, groups, CTRL, ARMS, rnk

def readonly(event,args):
    if event=='open':
        f,mode,flags=args
        if flags & 3 or (isinstance(f,str) and f.lower().endswith(('.parquet','.db','.sqlite'))):
            raise PermissionError('audit requires read-only non-market inputs')

def verify():
    sys.addaudithook(readonly)
    for line in Path(P+'LOCK.txt').read_text().splitlines():
        sha,name=line.split()
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest()==sha
    fixed=None
    for j in [1,2,3]:
        def get(s): return pd.read_csv(f'{P}{s}_W{j}.csv',float_precision='round_trip')
        cal=get('calendar')
        selected=get('selected')
        f=get('features')
        est=get('estimates')
        if fixed is None: fixed=groups(f[CTRL].values,f.code.values)
        assert np.array_equal(fixed,f.group)
        assert np.allclose(rnk(f[CTRL].values),f[['A_'+k for k in CTRL]])
        assert cal.trade_date.is_unique and cal.trade_date.is_monotonic_increasing
        assert set(cal.trade_date.str[:4].astype(int))=={2009+2*j,2010+2*j}
        assert cal.d3.equals(cal.trade_date.shift(-3))
        assert not cal[ARMS].tail(3).values.any() and not (cal.D1*cal.C1).any()
        assert np.array_equal(cal.C1,np.select([cal.eligible&(cal.pressure>=.8)&(cal.ret<0),
                                                cal.eligible&(cal.jump>=.8)],[1,2],0))
        assert cal.loc[cal.D1>0,['pressure','jump']].lt(.7).all().all()
        assert not cal.loc[~cal.eligible,ARMS].values.any()
        assert all(np.array_equal(np.bincount(cal.C1),np.bincount(cal[k])) for k in ARMS)
        ix=['dim','code','arm']
        obs=selected.merge(est[est.arm!='B'],on=ix,validate='1:1')
        assert len(obs)==540
        for x in obs.itertuples():
            ids=np.fromstring(x.calendar_index_0based,dtype=int,sep=' ')
            assert len(ids)==len(set(ids))==x.n and ids.min()>=0 and ids.max()<len(cal)-3
            label=cal[x.arm].values[ids]
            assert np.all(label>0) and (label==1).sum()==x.pressure_n
            assert x.dim!=1 or x.n==x.pressure_n
        assert obs.groupby(ix[:2])[['n','pressure_n']].nunique().eq(1).all().all()
        for (arm,k),e in est.groupby(['arm','dim']):
            x=f[CTRL[:7] if arm=='B' else CTRL].values
            assert np.max(abs(np.column_stack([np.ones(60),x]).T@e.resid.values))<1e-7
            assert np.allclose(e.post,e.resid*e.weight)
            assert (e.loc[(~e.valid)|(e.tau2==0),'weight']==0).all()
    ev.evaluate()
    print('PASS plan pins, 3 calendars, 1620 selections, projections, EB, ranks, null, distribution, gates')

if __name__=='__main__':
    verify()
