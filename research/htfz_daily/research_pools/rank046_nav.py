"""Close-to-open and open-to-close books, with a separate fixed-ticket shadow."""
import numpy as np
import pandas as pd
from rank046 import daily,csv
from rank046_eval import getfile,verify,D

def simulate(quotes,dates,signals,arm,h,mode):
    key=f'rank{arm}'
    picks={d:list(g.sort_values(key).itertuples()) for d,g in signals[signals[key]<=10].groupby(D)}
    cash=1.
    live={}
    logs=[]
    out=[]
    prior=1.
    for i,d in enumerate(dates):
        q=quotes[d]
        old=sum(w['mv'] for w in live.values())
        for k,w in live.items():
            if k in q:
                w['mv']*=q[k].open/q[k].pre_close
        opening=cash+sum(w['mv'] for w in live.values())
        target=.10*opening
        for t in picks.get(dates[i-1] if i else '',[]):
            k=t.ts_code
            bar=q.get(k)
            half=bool(t.weak or t.risk==1)
            amount=target*(.5 if half and mode=='policy' else 1.)
            status='enter'
            if k in live:
                status='held'
            elif len(live)>=10:
                status='capacity'
            elif bar is None or (bar.high==bar.low and bar.close>bar.pre_close):
                status='blocked'
            elif cash+1e-12<amount:
                status='cash'
            entry=dict(arm=arm,h=h,mode=mode,signal=t.trade_date,code=k,entry=d,half=half,
                       status=status,cost=0.,exit_day='',due=dates[i+h-1],deferred=0,pnl=np.nan)
            logs.append(entry)
            if status!='enter':
                continue
            cash-=amount
            entry.update(cost=amount,mv=amount)
            live[k]=entry
        assert len(live)<=10 and cash>=-1e-10
        invested=sum(w['mv'] for w in live.values())
        for k,w in list(live.items()):
            bar=q.get(k)
            if bar is not None:
                w['mv']*=bar.close/bar.open
            if d>=w['due']:
                if bar is None or (bar.high==bar.low and bar.close<bar.pre_close):
                    w['deferred']+=1
                    continue
                proceeds=w['mv']-.0075*w['cost']
                cash+=proceeds
                w.update(exit_day=d,pnl=proceeds-w['cost'])
                del live[k]
        nav=cash+sum(w['mv'] for w in live.values())
        out.append(dict(arm=arm,h=h,mode=mode,date=d,nav=nav,overnight=opening/prior-1,
            intraday=nav/opening-1,prev_exp=old/prior,open_exp=invested/opening,n_close=len(live),cash=cash))
        prior=nav
    assert not live
    assert np.isclose(sum(w['pnl'] for w in logs if w['status']=='enter'),nav-1)
    return pd.DataFrame(out),pd.DataFrame(logs)

def shadow(base,logs,quotes,dates):
    # Fixed schedule and full-book dollar tickets. Release half of the designated costs into cash.
    g=logs[(logs.status=='enter')&logs.half]
    a=base.copy()
    a['mode']='fixed_half'
    freed=0.
    live={}
    prev=1.
    for i,d in enumerate(dates):
        q=quotes[d]
        prevexp=base.at[i,'prev_exp']*(base.at[i-1,'nav'] if i else 1.)-sum(live.values())
        for k in live:
            if k in q:
                live[k]*=q[k].open/q[k].pre_close
        opened=(base.at[i-1,'nav'] if i else 1.)*(1+base.at[i,'overnight'])+freed-sum(live.values())
        gross=base.at[i,'open_exp']*(base.at[i-1,'nav'] if i else 1.)*(1+base.at[i,'overnight'])
        for t in g[g.entry==d].itertuples():
            live[t.code]=t.cost/2
            freed+=t.cost/2
        a.at[i,'prev_exp']=prevexp/prev
        a.at[i,'open_exp']=(gross-sum(live.values()))/opened
        for k in live:
            if k in q:
                live[k]*=q[k].close/q[k].open
        for t in g[g.exit_day==d].itertuples():
            freed-=live.pop(t.code)-t.cost*.0075/2
        a.at[i,'cash']+=freed
        nav=base.at[i,'nav']+freed-sum(live.values())
        a.at[i,'nav']=nav
        a.at[i,'overnight']=opened/prev-1
        a.at[i,'intraday']=nav/opened-1
        prev=nav
    assert not live and np.isclose(nav,base.nav.iat[-1]-g.pnl.sum()/2)
    return a

def mdd(x):
    v=np.r_[1.,np.asarray(x)]
    return 100*(v/np.maximum.accumulate(v)-1).min()

def equalize(books):
    for key,ret in [('prev_exp','overnight'),('open_exp','intraday')]:
        common=books.groupby('date')[key].transform('min')
        books[ret]=books[ret]*common/books[key].replace(0,np.nan)
        books[ret]=books[ret].fillna(0)
        books[key]=common
    books['nav']=((1+books.overnight)*(1+books.intraday)).groupby(books.arm).cumprod()
    books['mode']='equal'
    books['cash']=np.nan
    return books

def run():
    r,dates=verify()
    c=getfile('calendar')
    c['week']=pd.to_datetime(c[D]).dt.to_period('W-SUN').astype(str)
    weeks=((1+c.index_ret).groupby(c.week).prod()-1).nsmallest(3)
    f=getfile('signals').rename(columns={'code':'ts_code'})
    q=daily(r,dates[0],dates[-1])
    q=q[q.ts_code.isin(set(f.loc[f[['rank0','rank1','rank2']].min(axis=1)<=10,'ts_code']))]
    quotes={d:{z.ts_code:z for z in a.itertuples()} for d,a in q.groupby(D)}
    books=[]
    tape=[]
    for h in [5,20]:
        bas=[]
        for arm in [0,1,2]:
            b,t=simulate(quotes,dates,f,arm,h,'normal')
            bas.append(b)
            tape.append(t)
        books.extend(bas)
        books.append(equalize(pd.concat(bas,ignore_index=True)))
        books.append(shadow(b,t,quotes,dates))
        b,t=simulate(quotes,dates,f,2,h,'policy')
        books.append(b)
        tape.append(t)
    path=pd.concat(books,ignore_index=True)
    tape=pd.concat(tape,ignore_index=True)
    assert tape.shape[0]==739*8
    csv(tape,'tickets')
    csv(path,'nav')
    rows=[]
    for (h,arm,mode),p in path.groupby(['h','arm','mode']):
        assert list(p.date)==dates
        for label in ['all',*weeks.index]:
            mask=p.date.isin(dates if label=='all' else c.loc[c.week==label,D])
            v=p[mask]
            start=p.nav.shift(fill_value=1)[mask].iat[0]
            rows.append(dict(arm=arm,h=h,mode=mode,window=label,first=v.date.iat[0],last=v.date.iat[-1],
                market=100*weeks.get(label,np.nan),avg_open_pct=100*v.open_exp.mean(),avg_prev_pct=100*v.prev_exp.mean(),
                net=100*(v.nav.iat[-1]/start-1),mdd=mdd(v.nav/start),min_cash=v.cash.min()))
    csv(pd.DataFrame(rows),'stress')
if __name__=='__main__':
    run()
