"""Daily open/close sequential self-financing replay, consistent random paths."""
from collections import namedtuple,Counter
from dataclasses import dataclass
import math
import numpy as np
import pandas as pd
from persist048_data import Z,KEY,D,C,TAIL,bind,stats,save,digest
from persist048_eval import market,SEAL
from rank046 import csv
from rank046_eval import holm

Bar=namedtuple('Bar','op lo cl pc up dn')
BUDGET=1_000_000.

def quotes(q,state,days):
    u=q.merge(state,on=KEY,validate='1:1')
    u=u[u.trade_status.eq(1)&u.st_flag.isin([0,1])]
    books={d:{} for d in days}
    for d,c,o,l,k,p,st in u[KEY+['open','low','close','pre_close','st_flag']].itertuples(index=False,name=None):
        pct=20 if c.startswith(('30','68')) else (5 if st else 10)
        books[d][c]=Bar(o,l,k,p,math.floor(p*(100+pct)+.50000001)/100,math.floor(p*(100-pct)+.50000001)/100)
    return [books[d] for d in days]

def lots(code,money,op):
    n=math.floor(money/op)
    if code.startswith('68'):
        return n if n>=200 else 0
    return n//100*100

@dataclass
class Position:
    cost:float
    shares:float
    last:float
    stop:float
    due:int
    entry:int
    log:dict
    pending:str=''

def sale(p,px,day,reason,phase):
    fee=p.cost*.0075
    net=p.shares*px-fee
    if p.log is not None:
        p.log.update(exit_day=day,exit_px=px,phase=phase,reason=reason,fee=fee,
                     proceeds=net,pnl=net-p.cost,ret_pct=(net/p.cost-1)*100)
    return net

def simulate(days,books,lists,h,protect,tag=None):
    cash=BUDGET
    held={}
    orders=[]
    series=[]
    nav=[1.]
    counts=Counter()
    track=tag is not None
    for i in range(1,len(days)):
        d=days[i]
        bars=books[i]
        sold=set()
        for c,p in list(held.items()):
            b=bars.get(c)
            if b:
                factor=b.pc/p.last
                p.shares/=factor
                p.stop*=factor
                p.last=b.op
            if p.pending:
                if b and b.op>b.dn+1e-8:
                    cash+=sale(p,b.op,d,p.pending,'open')
                    del held[c]
                    sold.add(c)
                else:
                    counts['blocked']+=1
        opening=cash+sum(p.shares*p.last for p in held.values())
        if i<=len(lists):
            for rank,c in enumerate(lists[i-1],1):
                if not c:
                    break
                log=None
                if track:
                    log=dict(arm=tag,h=h,stop_on=protect,signal=days[i-1],position=rank,code=c,
                             try_day=d,open_equity=opening,available=cash)
                    orders.append(log)
                b=bars.get(c)
                if c in held or c in sold:
                    result='held_or_sold'
                elif len(held)>=10:
                    result='full'
                elif b is None:
                    result='missing_or_suspended'
                elif b.op>=b.up-1e-8:
                    result='open_limit_up'
                else:
                    n=lots(c,.10*opening,b.op)
                    cost=n*b.op
                    if not n or cost>cash:
                        result='insufficient'
                    else:
                        result='buy'
                        base=books[i-1][c]
                        floor=base.lo*b.pc/base.cl
                        initial=floor if protect and floor<b.op-1e-8 else 0.
                        cash-=cost
                        held[c]=Position(cost,n,b.op,initial,i+h-1,i,log)
                        if track:
                            log.update(entry=b.op,qty=n,cost=cost,signal_low_adj=floor,
                                       initial_stop=initial,due=days[i+h-1],reason='unrealized')
                counts[result]+=1
                if track:
                    log['result']=result
        assert cash>=0 and len(held)<=10
        for c,p in list(held.items()):
            b=bars.get(c)
            if b:
                p.last=b.cl
            if p.pending:
                continue
            if i>=p.due:
                if not b or b.cl<=b.dn+1e-8:
                    p.pending='deferred'
                    counts['blocked']+=1
                else:
                    cash+=sale(p,b.cl,d,'maturity','close')
                    del held[c]
                continue
            if not protect or not b:
                continue
            if b.cl<p.stop-1e-8:
                p.pending='stop'
                counts['triggers']+=1
                if track:
                    p.log.update(breach=d,breach_close=b.cl,breach_line=p.stop)
            if i==p.entry:
                p.stop=max(p.stop,b.lo)
                if track:
                    p.log.update(fixed_stop=p.stop)
        mv=sum(p.shares*p.last for p in held.values())
        nav.append((cash+mv)/BUDGET)
        if track:
            series.append(dict(trade_date=d,arm=tag,h=h,stop_on=protect,nav=nav[-1],
                               cash=cash,mv=mv,held=len(held),exposure=mv/(cash+mv)))
    counts['unrealized']=len(held)
    return np.asarray(nav),orders,series,counts

def paired(paths):
    gross=paths[:,1:]/paths[:,:-1]
    n=gross.shape[1]
    starts=np.random.default_rng(4802).integers(0,n,(10000,math.ceil(n/20),1))
    ix=((starts+np.arange(20))%n).reshape(10000,-1)[:,:n]
    excess=paths[:4,-1]-paths[4,-1]
    boot=np.stack([np.prod(g[ix],axis=1) for g in gross])
    diff=boot[:4]-boot[4]
    ci=np.quantile(diff,[.025,.975],axis=1)
    p=((diff-excess[:,None]>=excess[:,None]).sum(axis=1)+1)/10001
    return excess,ci,p,holm(p[2:])

def run():
    r,days=bind()
    q=market(r,days)
    books=quotes(q,stats(r,TAIL),days)
    t=pd.read_csv(Z/'tickets.csv',dtype={D:str})
    arms=[g.groupby(D).code.apply(list).tolist() for _,g in t.groupby('arm')]
    rnd=np.load(Z/'random.npy').astype('U9').tolist()
    assert len(rnd)==512 and all(len(u)==82 for u in arms)
    orders,series,summary,simulations=[],[],[],[]
    for on in (True,False):
        for h in (5,20):
            paths=[]
            counters=[]
            for a,l in enumerate(arms+rnd):
                nav,o,s,stat=simulate(days,books,l,h,on,a if a<4 else None)
                paths.append(nav)
                orders.extend(o)
                series.extend(s)
                counters.append(stat)
                if a>=4:
                    simulations.append(dict(path=a-4,stop_on=on,h=h,ret_pct=(nav[-1]-1)*100,
                         mdd_pct=(nav/np.maximum.accumulate(nav)-1).min()*100,**stat))
            ref=np.mean(paths[4:],axis=0)
            assert all(len(u)==len(days) for u in paths)
            u=np.vstack(paths[:4]+[ref])
            diff,ci,p,adj=paired(u)
            for i,d in enumerate(days[1:],1):
                series.append(dict(trade_date=d,arm='random',h=h,stop_on=on,nav=ref[i]))
            for i,path in enumerate(u):
                row=dict(arm=i if i<4 else 'random',h=h,stop_on=on,ret_pct=(path[-1]-1)*100,
                         mdd_pct=100*(path/np.maximum.accumulate(path)-1).min())
                if i<4:
                    row.update(excess_pp=100*diff[i],lo_pp=100*ci[0,i],hi_pp=100*ci[1,i],
                               p=p[i],holm=adj[i-2] if i>=2 else None,**counters[i])
                summary.append(row)
            print('account complete',on,h,flush=True)
    tr=pd.DataFrame(orders)
    net=pd.DataFrame(series)
    assert len(tr)==4*len(t)
    for (a,h,on),v in tr.groupby(['arm','h','stop_on']):
        s=net[(net.arm==a)&(net.h==h)&(net.stop_on==on)]
        assert (s.cash>=0).all() and (s.held<=10).all()
        assert np.isclose(s.cash.iloc[-1],BUDGET-v.cost.sum()+v.proceeds.sum())
        assert (v.cost.dropna()<=v.loc[v.cost.notna(),'open_equity']*.1+1e-6).all()
        exits=v.dropna(subset=['exit_day'])
        assert (exits.exit_day>exits.try_day).all()
        stops=exits[exits.reason=='stop']
        assert (stops.exit_day>stops.breach).all() and (stops.breach_close<stops.breach_line).all()
    csv(tr,'orders')
    csv(net,'nav')
    csv(pd.DataFrame(simulations).fillna(0),'random_paths')
    result=pd.DataFrame(summary)
    csv(result,'accounts')
    print(result.round(4).to_string(index=False))
    save(Z/'cash_receipt.json',dict(seal=SEAL,source=digest(__file__),tickets=len(tr),paths=len(simulations),
         verified=['cash','positions','exit_time','no_borrow','max_order'],files={f:digest(Z/(f+'.csv'))
         for f in 'orders nav accounts random_paths metrics outcomes latest'.split()}))

if __name__=='__main__':
    run()
