"""Static leave-name-out attribution. Unspent capital earns zero, no rerouting."""
from pathlib import Path
import sys
import pandas as pd

def report(root, out, tags):
    def read(name):
        return pd.read_csv(root/(name+'.csv'))
    daily, lots, req = map(read, ('daily','positions','requests'))
    rows, names = [], []
    for (tag,k), group in lots[lots.tag.isin(tags)].groupby(['tag','ticks']):
        d = daily[(daily.tag==tag)&(daily.ticks==k)]
        reasons = req[(req.tag==tag)&(req.ticks==k)].reason.value_counts()
        net = group.sale-group.cost-group.carry+group.mv
        assert net.sum()==d.nav.iloc[-1]-100000000
        profit = net.groupby(group.code).sum().sort_values(ascending=False)
        names.append(profit.rename('pnl_cents').reset_index().assign(tag=tag,ticks=k,
                     fraction_net=profit.values/net.sum(),fraction_gains=profit.values/profit[profit>0].sum()))
        for mode,drop in [('all',[]),('ex2013',['HK.02013'])]+[(f'ex{i}',profit.index[:i]) for i in (1,3,5)]:
            ok=group[(group.status=='SETTLED')&~group.code.isin(drop)].pnl
            pnl=profit[profit.index.isin(drop)].sum()
            rows.append(dict(tag=tag,ticks=k,mode=mode,removed=' '.join(drop),contribution=pnl/net.sum(),
                 net_return=(net.sum()-pnl)/1e8,n=len(ok),win=(ok>0).mean(),payoff=-ok[ok>0].mean()/ok[ok<0].mean(),
                 holding_days=d.held.sum(),mean_count=d.held.mean(),peak=d.held.max(),mean_slot=(d.mv/d.nav).sum()/d.held.sum(),
                 idle_days=(d.held==0).sum(),requests=str(reasons.to_dict())))
    pd.concat(names).to_csv(out/'names.csv',index=False)
    pd.DataFrame(rows).to_csv(out/'leaveout.csv',index=False)

if __name__=='__main__':
    report(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3:])
