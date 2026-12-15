"""Descriptive robustness checks only; no new entry conditions."""
import os
from pathlib import Path

import pandas as pd

from xray_summary import cell, discrimination
from xray_outcomes import KEY


def paired(x,k):
    f=x.groupby([k,'above']).net20.agg(['mean',lambda t:100*t.gt(0).mean()]).unstack().dropna()
    gap=f['mean'][True]-f['mean'][False]
    return dict(pairs=len(gap),positive=int(gap.gt(0).sum()),net_pp=gap.mean(),
                win_pp=(f['<lambda_0>'][True]-f['<lambda_0>'][False]).mean())


def main():
    from binding import save,read,digest
    j=Path(os.environ['J'])
    assert digest(j/'outcomes.csv')==read(j/'linked.json')['outcomes']
    assert digest(j/'window.csv')==read(j/'window.json')['data']
    assert digest('xray_window.py')==read(j/'window.json')['module']
    x=pd.read_csv(j/'outcomes.csv').merge(pd.read_csv(j/'window.csv'),on=KEY,validate='1:1').copy()
    assert len(x)==3598
    x['nonpositive']=x.window_peak.astype(float)
    ranks={}
    for c in ['green','above','wave_ok','gentle','stall','nonpositive','raw19']:
        x[c]=x[c].astype(float)
        ranks[c]=discrimination(x[x.bull],x[x.hole],c)
    x['above']=x.above.astype(bool)
    info=dict(single_window=cell(x[x.window_peak]),
              diff=int(x.nonpositive.ne(x.stall).sum()),ranks=ranks,
              paired={k:paired(x,k) for k in KEY},
              by_dates=x.groupby(['trade_date','on']).net20.mean().groupby('on').mean().to_dict(),
              inputs=[digest(j/p) for p in ('linked.json','window.json')],source=digest(__file__))
    save(j/'controls.json',info)
    print(info['single_window'],info['diff'],info['paired'],ranks['nonpositive'])


if __name__=='__main__':
    main()
