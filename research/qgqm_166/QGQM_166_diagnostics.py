"""Post-gate attribution only. Replay only flagged fits, do not change model output."""
import sys, json, os, hashlib, io
from pathlib import Path
import pandas as pd
import numpy as np
import pyarrow.parquet as pq
import QGQM_166_fit as f

def diagnose():
    audit=json.loads(Path(f.P+'READ_AUDIT.json').read_text())
    dfs=[]
    for key,a,pin in zip(['DAILY','EOD'],audit['inputs'],f.PINS,strict=True):
        raw=Path(os.environ[key]).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==a['sha']==pin
        dfs.append(pq.ParquetFile(io.BytesIO(raw)).read(columns=a['columns'].split(),use_threads=False)
                   .to_pandas().rename(columns={'ts_code':'code'}))
    d=dfs[0].merge(dfs[1],on=['code','trade_date'],validate='1:1').set_index(['trade_date','code']).sort_index().unstack()
    rows=[]
    def capture(frame,event,arg):
        if event=='return' and frame.f_code is f.huber.__code__:
            loc=frame.f_locals
            x=loc['x']; ok=loc['ok']
            meta.update(iterations=loc['_']+1,rank_x=np.linalg.matrix_rank(x),
                        rank_bread=np.linalg.matrix_rank(x[ok]),n_inlier=ok.sum(),
                        hold_missing=(x[:,3]==1).sum(),missing_inlier=x[ok,3].sum())
    for j in (1,2,3):
        def read(s):return pd.read_csv(f'{f.P}{s}_W{j}.csv')
        c=read('calendar')
        w=d.loc[c.trade_date]
        _,_,_,ys,h=f.primitives(w,c.C1.values)
        t=read('estimates')
        failed=t[~t.valid].merge(read('selected'),on=['window','arm','dim','code'],validate='1:1')
        for r in failed.itertuples():
            i=w.close.columns.get_loc(r.code)
            y=ys[r.dim-1][:,i]
            ref=c.eligible.values&~c[f.ARMS].any(axis=1).values&np.isfinite(y)
            ev=np.zeros(len(w),bool)
            ev[np.fromstring(r.calendar_index_0based,dtype=int,sep=' ')]=True
            meta=dict(window=j,code=r.code,arm=r.arm,dim=r.dim)
            sys.setprofile(capture)
            try: b,_,_,good=f.huber(y,h[:,i],ev,ref)
            finally: sys.setprofile(None)
            assert not good and abs(b-r.raw)<1e-10
            rows.append(meta)
    f.save('fit_failures',rows)
    print(pd.DataFrame(rows).groupby(['arm','rank_x','rank_bread','hold_missing','missing_inlier']).iterations.agg(['size','max']))
if __name__=='__main__': diagnose()
