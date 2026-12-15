"""Actual equal-sleeve NAV, including idle cash. No external orders."""
import numpy as np
import pandas as pd
from inputs import require,sleeve,frozen
from portfolio import index_trades
from habits import build,choices


def universe(m,items):
    base={k:{} for k in ['B1_old','W25_01B','Raw','All_Unified']}
    for c,item in items.items():
        base['B1_old'][c]=item.b1
        base['W25_01B'][c]=item.w25
        base['Raw'][c]=sleeve(item,item.raw)
        base['All_Unified'][c]=sleeve(item,item.common)
    return base


def history_arms(m,items):
    profile,perms,quarter,meta=build(m,items)
    arms={'C_match':{},'C_anti':{}}
    masks={}
    shifts={}
    for i,c in enumerate(m.codes):
        item=items[c]
        yes,no,shift=choices(item,profile,quarter)
        arms['C_match'][c]=sleeve(item,yes[i])
        arms['C_anti'][c]=sleeve(item,no[i])
        shifts[c]=shift[i]
        masks[c]=yes[perms[quarter,:,i].T,np.arange(len(quarter))]
    return arms,meta,perms,masks,shifts


def summary(m,r):
    nav=r['daily_nav']
    last=r['initial_total_nav']
    stats={}
    for yr in ('2014','2015','2016'):
        end=nav[max(i for i,d in enumerate(m.cal) if d.startswith(yr))]
        stats[yr]=end/last-1
        last=end
    return dict(net=r['total_nav_ret'],drawdown=r['max_drawdown'],exposure=r['mean_daily_gross_exposure'],
                entries=r['filled_initial_entries'],closed=r['completed_trade_count'],rejected=r['rejected_entry_count'],
                covers=r['covered_stock_count'],opens=r['open_position_count'],fees=r['total_fees_paid'],
                delays=r['deferred_sell_bars_total'],**stats)


def evaluate(m,arms,out):
    cfg=m.ledger.PortfolioConfig()
    ledgers={}
    totals=[]
    trades=[]
    stocks=[]
    daily=pd.DataFrame({'date':m.cal})
    gates={}
    for name,group in arms.items():
        s=list(group.values())
        n=sum(int(t.entry_signal.sum()) for t in s)
        paths=m.ledger.run_four_shadow_ledgers(s,m.cal,cfg)
        stress=paths.pop('STRESS_100BP')
        paths.update({'stress_'+k:v for k,v in stress.items()})
        if name in ('B1_old','W25_01B'):
            ref=m.refs['25'] if name=='W25_01B' else m.original
            require(n==ref['signals']['triggers'],'baseline triggers')
            for key,base in ref['ledgers'].items():
                calc=m.new._compact_ledger(paths[key],sum(d<'2016' for d in m.cal),key)
                require(calc==base, 'baseline mismatch '+name+' '+key)
        ledgers[name]=paths['SWING']
        gate=m.ledger.evaluate_participation_and_power_gate(paths['SWING'],s,b1_reference=ledgers['B1_old'])
        gates[name]=gate
        for key,r in paths.items():
            totals.append(dict(arm=name,horizon=key,signals=n,**summary(m,r)))
            if key.startswith('stress'):
                continue
            daily[name+'_'+key]=r['daily_nav']
            ind,wealth=index_trades(m,r,group)
            for c in group:
                stocks.append(dict(arm=name,horizon=key,code=c,net=wealth[c]-1))
            for (c,i),t in ind.items():
                trades.append(dict(arm=name,horizon=key,code=c,signal=m.cal[i],
                    **{k:v for k,v in t.items() if k!='actions'}))
    for name,rows in [('accounts',totals),('trades',trades),('stocks',stocks),('nav',daily)]:
        pd.DataFrame(rows).to_csv(out/(name+'.csv'),index=False,encoding='utf-8-sig')
    return ledgers,gates


def null_runs(m,items,masks,perms,out):
    cfg=m.ledger.PortfolioConfig()
    results=[]
    for j in range(perms.shape[1]):
        group=[sleeve(items[c],masks[c][j]) for c in m.codes]
        t2=m.ledger.run_fixed_horizon_ledger(group,m.cal,2,cfg)
        swing=m.ledger.run_closed_swing_ledger(group,m.cal,cfg)
        results.append(dict(draw=j+1,unchanged=(perms[:,j]==np.arange(60)).sum(),
            T2=t2['total_nav_ret'],SWING=swing['total_nav_ret'],trades=swing['completed_trade_count'],
            gross=swing['mean_daily_gross_exposure']))
        if len(results)%50==0:
            print('permutations',len(results),flush=True)
    pd.DataFrame(results).to_csv(out/'permutations.csv',index=False)
