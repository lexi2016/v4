"""Compact tables from the single preregistered run. No access to market sources."""
from pathlib import Path
import sys
import numpy as np
import pandas as pd


def summarize(root):
    r, t, d, control = [pd.read_csv(root/(k+'.csv')) for k in ['results','trades','daily','random']]
    assert len(r)==35 and len(control)==1990 and len(d)==733
    audit, cases = [], []
    dates = d.set_index('date')
    for (model, gate), z in control.groupby(['model','gate']):
        b = r[(r.model==model)&(r.gate==gate)&(r.arm=='B')].iloc[0]
        assert len(z)==199 and z.entries.eq(b.entries).all()
        near = z.loc[(z.exposure-b.exposure).abs().nsmallest(20).index]
        a = t[(t.model==model)&(t.arm=='A')]
        f = t[(t.model==model)&(t.gate==gate)&(t.arm=='B')]
        keys = ['code','signal']
        same = a.merge(f,on=keys)
        winners = a[(a.entry<'2016')&(a.exit!='MTM')&(a.net>0)].nlargest(10,'net')
        top = winners.merge(f,on=keys,how='left',suffixes=('_A','_B'))
        assert len(top)==10
        audit.append(dict(model=model,gate=gate,entries=b.entries,B_net=b.net,B_dd=b.dd,B_exp=b.exposure,
            D_n=len(z),D_mean=z.net.mean(),D_p05=z.net.quantile(.05),D_p95=z.net.quantile(.95),
            D_exp=z.exposure.mean(),D_dd=z.dd.mean(),D_ge=int((z.net>=b.net).sum()),
            D_dd_ge=int((z.dd>=b.dd).sum()),tail=(1+(z.net>=b.net).sum())/200,
            near20_net=near.net.mean(),near20_dd=near.dd.mean(),near20_exp=near.exposure.mean(),
            near20_min=near.exposure.min(),near20_max=near.exposure.max(),
            A_fills=len(a),same=len(same),A_only=len(a)-len(same),B_only=len(f)-len(same),
            top_held=top.entry_B.count(),A_top_pp=winners.contribution_pp.sum(),B_same_top_pp=top.contribution_pp_B.sum()))
        for w in top.itertuples():
            held = f[(f.code==w.code)&(f.entry<=w.signal)&(f.exit>w.signal)]
            later = f[(f.code==w.code)&(f.signal>w.signal)&(f.signal<w.exit_A)]
            cases.append(dict(model=model,gate=gate,code=w.code,signal=w.signal,A_net=w.net_A,A_pp=w.contribution_pp_A,
                              B_net=w.net_B,B_pp=w.contribution_pp_B,allowed=dates.loc[w.signal,gate],
                              other_holding=bool(len(held)),later_in_window=later.entry.min() if len(later) else ''))
    for name, rows in [('comparison',audit),('winners',cases)]:
        pd.DataFrame(rows).to_csv(root/(name+'.csv'),index=False)
    for row in r.itertuples():
        key = '_'.join([row.model,row.gate,row.arm])
        nav = np.r_[1.,d[key]]
        assert abs(nav[-1]-1-row.net)<1e-9
        assert abs((nav/np.maximum.accumulate(nav)-1).min()-row.dd)<1e-9
        assert abs(d[key+'_exp'].mean()-row.exposure)<1e-9
        if row.arm!='C':
            part = t[(t.model==row.model)&(t.gate==row.gate)&(t.arm==row.arm)]
            assert len(part)==row.entries and abs(part.contribution_pp.sum()/100-row.net)<1e-7
    print('35 accounts, 1990 random paths, 100 winner checks')


if __name__=='__main__':
    summarize(Path(sys.argv[1]))
