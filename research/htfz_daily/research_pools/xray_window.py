"""Resolve the two meanings of highest volume. Preserve the original rolling-high flag."""
from pathlib import Path
import os
import pandas as pd

from xray_features import HISTORY, sample
from xray_outcomes import KEY, SEAL


def at_peak(x):
    """D-20:D-1 only. Any tied maximum with nonpositive change qualifies."""
    v=x.vol.shift(1)
    down=v.where(x.close.shift(1)<=x.pre_close.shift(1),-1)
    peak=v.rolling(20).max()
    return down.rolling(20).max().eq(peak).where(peak.notna())


def main():
    from archetype_data import bind, END, daily, save, digest, read
    j=Path(os.environ['J'])
    assert digest(j/'decisions.json')==SEAL
    assert digest(j/'decisions.csv')==read(j/'decisions.json')['decisions']
    r,_=bind()
    s=sample()
    x=daily(r,HISTORY,END).sort_values(KEY[::-1])
    x=x[x.ts_code.isin(s.ts_code)].copy()
    x['window_peak']=x.groupby('ts_code').vol.transform(
        lambda v:at_peak(x.loc[v.index,['vol','close','pre_close']]))
    out=s[KEY].merge(x[KEY+['window_peak']],on=KEY,how='left',validate='1:1')
    assert len(out)==3626 and out.window_peak.notna().all()
    out.to_csv(j/'window.csv',index=False,mode='x')
    save(j/'window.json',dict(module=digest(__file__),data=digest(j/'window.csv'),
         rows=len(out),max_date=END,source=SEAL,reason='single pre-D window, ties any; retain rolling flag'))


if __name__=='__main__':
    main()
