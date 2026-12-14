"""Actual denominators including stored controls. No replay of R06 strategy."""
from pathlib import Path
import json
import sys

import pandas as pd
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'checks'))
from ledger import audit
from verdict import stats

def main(run, controls, out):
    out.mkdir()
    for name in ('daily','fills','marks','positions'):
        group=pd.read_csv(run/(name+'.csv'),float_precision='round_trip')
        base=pd.read_csv(controls/(name+'.csv'),float_precision='round_trip')
        pd.concat([base[base.tag.isin(['BM0','F1'])],group]).to_csv(out/(name+'.csv'),index=False)
    (out/'ledger.json').write_text(json.dumps(audit(out,account_count=6),indent=2))
    names=('BM0','F1','STRUCTURE')
    daily, fills, marks, positions=[pd.read_csv(out/(name+'.csv')) for name in ('daily','fills','marks','positions')]
    metrics=[]
    for tag in names:
        for k in (5,1):
            d=daily[(daily.tag==tag)&(daily.ticks==k)].copy()
            f=fills[(fills.tag==tag)&(fills.ticks==k)].copy()
            p=positions[(positions.tag==tag)&(positions.ticks==k)].copy()
            m=marks[(marks.tag==tag)&(marks.ticks==k)].copy()
            assert (p.sale-p.cost-p.carry+p.mv).sum()==int(d.nav.iloc[-1])-100000000
            nav=np.r_[100000000,d.nav.to_numpy()]
            ret=nav[-1]/nav[0]-1
            profits=(p.sale-p.cost-p.carry+p.mv).groupby(p.code).sum().sort_values(ascending=False)
            m=m.merge(d[['t','nav']],on='t',validate='many_to_one')
            weights=m.shares*m.mark*100/m.nav
            expo=(d.mv/d.nav).mean()
            turns=f.gross.sum()/2/d.nav.mean()*365.25/1457
            assert len(d)==903 and d.date.between('2018-01-02','2021-12-28').all()
            if tag=='STRUCTURE':
                look=d.set_index('t').date.to_dict()
                assert all(look[x][:7]!=look[x-1][:7] for x in f.loc[f.side=='B','t'])
                assert d.held.max()<=10
            if k==1:
                row.update(T1=ret,retention=metrics[-1]['T5']/ret if ret else None)
                continue
            base=daily[(daily.tag=='F1')&(daily.ticks==5)]
            t,pv,b=stats(np.diff(np.log(nav))-np.diff(np.log(np.r_[100000000,base.nav])))
            top=profits.head(3).sum()
            row=dict(tag=tag,T5=ret,dd=float(max(1-nav/np.maximum.accumulate(nav))),
                     exposure=float(expo),names=float(d.held.mean()),idle=float(d.held.eq(0).mean()),turn=float(turns),
                     effective=float(turns/expo) if expo else None,ex1=ret-profits.head(1).sum()/1e8,
                     ex3=ret-top/1e8,top3=float(top/(ret*1e8)) if ret>0 else None,
                     top3_of_positive=float(top/profits.clip(lower=0).sum()) if len(profits)>=3 and profits.clip(lower=0).sum()>0 else None,
                     nw_t=t,nw_p=pv,block_p=b,dsr=None,buys=int(sum(f.side=='B')),
                     max_weight=float(weights.max()) if len(weights) else 0.,
                     drift_over_cap_days=int(m.loc[weights>.125,'t'].nunique()),gate=False)
            metrics.append(row)
    for row in metrics:
        row['ex1']=float(row['ex1']);row['ex3']=float(row['ex3'])
        for key in ('nw_t','nw_p','block_p'):
            if row[key] is not None:
                row[key]=float(row[key])
    (out/'metrics.json').write_text(json.dumps(metrics,indent=2,allow_nan=False))
if __name__=='__main__':
    main(*map(Path,sys.argv[1:]))
