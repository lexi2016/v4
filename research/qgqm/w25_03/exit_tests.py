"""Shadow-only sell ablations. No re-ranking of entries or change to the native portfolio."""
import json
import numpy as np
import pandas as pd
from inputs import require,frozen
from fixed import once,fourth,can_sell
from portfolio import index_trades


def clock(m,sl,i,flow,base):
    # Three active closes starting at entry. Already queued native orders retain priority.
    sessions=np.flatnonzero(~(sl.is_halt|sl.is_delisted)&(np.arange(len(m.cal))>i))
    if len(sessions)<3:
        return dict(base)
    t=sessions[2]
    if flow[t] or t==len(m.cal)-1 or sl.close_adj[t]>sl.open_adj[i+1]:
        return dict(base)
    if any(day and day<=m.cal[t] for day in (base['trim_signal'],base['final_signal'])):
        return dict(base)
    k=t+1
    while k<len(m.cal) and not can_sell(m.ledger,sl,k):
        k+=1
    if k<len(m.cal):
        price=sl.open_adj[k]*.997
    else:
        price=sl.mtm_close_adj[np.flatnonzero(np.isfinite(sl.mtm_close_adj))[-1]]
    return dict(ret=price/(sl.open_adj[i+1]*1.003)-1,exit=m.cal[k] if k<len(m.cal) else 'MTM',
                reason='CHOP_DAY3' if k<len(m.cal) else 'MTM',trim='',trim_signal='',trim_reason='',
                deferred=k-t-1,final_signal=m.cal[t])


def simulate(m,items,group,ledger,profiles,out):
    entries,_=index_trades(m,ledger,group)
    table=[]
    meta=profiles.set_index(['code','decision'])
    cuts=profiles.decision.unique()
    for (c,i),actual in sorted(entries.items()):
        mask=np.arange(len(m.cal))==i
        sl=frozen.cross(group[c],group[c],mask)
        f=items[c].frame
        base=once(m,sl,i,'NATIVE')
        require(abs(base['ret']-actual['ret'])<1e-7 and base['exit']==actual['exit_date'],
                'replay mismatch')
        path={'NATIVE':base}
        for policy in ['FULL','RUNNER','DEFENSIVE']:
            path[policy]=once(m,sl,i,policy)
        strong=f.red.eq(4).to_numpy() & sl.is_yang & f.ret.ge(.04).to_numpy()
        path['FOUR4']=fourth(m,sl,i,strong,base)
        flow=f.liquid_up.eq(True).to_numpy()
        path['CHOP3']=clock(m,sl,i,flow,base)
        # Select using information available at signal, never by which counterfactual later won.
        path['REGIME']=path['RUNNER'] if flow[i] else path['CHOP3']
        snap=max(d for d in cuts if d<=m.cal[i])
        z=meta.loc[(c,snap)]
        rule='NATIVE' if z.top_n<8 else 'RUNNER' if z.top_deviation>0 else 'FULL'
        path['OWN_TOP']=path[rule]
        for name,case in path.items():
            table.append(dict(code=c,date=m.cal[i],entry=m.cal[i+1],kind=actual['kind'],trending=flow[i],
                            policy=name,decision=snap,top_rule=rule,**case,
                            bp=(case['ret']-base['ret'])*1e4))
    f=pd.DataFrame(table)
    f.to_csv(out/'fixed_sales.csv',index=False)
    rows=[]
    for k,g in f.groupby('policy'):
        for year in ('all','2014','2015','2016'):
            v=g if year=='all' else g[g.entry.str.startswith(year)]
            rows.append(dict(policy=k,year=year,n=len(v),mean=v.ret.mean(),mean_bp=v.bp.mean(),
                median_bp=v.bp.median(),better=v.bp.gt(1e-6).sum(),worse=v.bp.lt(-1e-6).sum(),
                changed=(v.bp.abs()>1e-6).sum(),open=v.exit.eq('MTM').sum(),trimmed=v.trim.ne('').sum(),
                outside_largest=v.bp.drop(v.bp.abs().idxmax()).mean() if len(v)>1 else np.nan))
    pd.DataFrame(rows).to_csv(out/'sale_summary.csv',index=False)
