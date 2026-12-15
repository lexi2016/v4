from core import *
def summarize(results,metric,ci):
    stats=[];series=[];effects=[];intervals=[]
    for (w,arm),(d,t) in results.items():
        ref=results[w,'Base'][1]
        r09,t09=results[w,'B_only']
        assert t.index.equals(ref.index) and (t.buy==ref.buy).all() and (t.exit==ref.exit).all()
        big=ref.gross.ge(.3-1e-12)
        assert big.sum()==(150 if w=='HIST' else 29)
        kept=t.loc[big,'paid']
        assert kept.gt(0).all()
        ret,dd,s=metric(d.ret.values)
        buy=t.paid.groupby(t.buy).sum()/1.00375
        sale=((t.paid+t.pnl)/.99625).groupby(t.exit).sum()
        prev=d.nav.shift(fill_value=1.)
        turn=(d.date.map(buy).fillna(0)+d.date.map(sale).fillna(0))/(2*prev)
        d['one_way_turn']=turn
        adj=t.pnl-t09.pnl
        assert abs(adj.sum()-(ret-r09.nav.iloc[-1]+1))<1e-10
        by=adj.groupby(level='code').sum().sort_values(ascending=False)
        effects.append(pd.DataFrame(dict(window=w,arm=arm,code=by.index,delta_pp=by.values*100)))
        stats.append(dict(window=w,arm=arm,ret=ret,annual=(1+ret)**(252/len(d))-1,sharpe=s,dd=dd,
            p5=d.ret.quantile(.05),turn_daily=turn.mean(),turn_total=turn.sum(),kept=len(kept),bulls=int(big.sum()),
            bull_cap=kept.sum()/ref.loc[big,'paid'].sum(),fills=len(t),closed=t.gross.count(),open=t.gross.isna().sum(),
            stale=int(t.stale.gt(0).sum()),delta_pp=adj.sum()*100,top=by.index[0],top_pp=by.iloc[0]*100,
            residual_pp=100*(adj.sum()-by.iloc[0]),min_w=t.weight.min(),max_w=t.weight.max()))
        series.append(d)
        if arm in ('A','B','U'):
            for k in (5,20):
                intervals.append(dict(window=w,arm=arm,block=k,**ci(r09.ret.values,d.ret.values,k)))
    pd.DataFrame(stats).sort_values('window',kind='stable').to_csv('metrics.csv',index=False)
    pd.concat(series).to_csv('daily_nav.csv',index=False)
    pd.DataFrame(intervals).to_csv('intervals.csv',index=False)
    pd.concat(effects).query('delta_pp!=0').to_csv('contributions.csv',index=False)
