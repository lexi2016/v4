"""Signal-only process. No return or portfolio imports."""
import math,sys,io,json
from datetime import datetime
import numpy as np
import pandas as pd
from persist048_data import Z,D,C,KEY,START,END,PLAN,bind,stats,history,PINS,digest,save,frozen
from rank046 import csv,prepare,definitions,original

def percentiles(x,dates):
    x=x.copy()
    group=x.groupby(D).amount
    x['pct']=group.rank(ascending=False,method='average')/group.transform('size')
    x['change']=x.close/x.pre_close-1
    ranks=x.sort_values([D,'change',C],ascending=[True,False,True]).groupby(D).head(200)
    board=ranks.pct.to_numpy().reshape(-1,200)
    calendar=sorted(x[D].unique())
    counts=x.groupby(D).size()
    out=[]
    for d in dates:
        i=calendar.index(d)
        assert i>=19
        sample=board[i-19:i+1].flatten()
        assert len(sample)==4000 and np.isfinite(sample).all()
        a,m,b=np.quantile(sample,[.25,.5,.75])
        out.append([d,calendar[i-19],counts[d],m,b-a])
    return x.set_index(KEY)[['pct','amount']],pd.DataFrame(out,columns=[D,'from_day','market_n','pref_pct_20d','iqr_20d'])

def four(f,lookup,prefs):
    u=f.copy()
    u['p_key']=lookup.loc[list(zip(u.day,u.code)),'pct'].to_numpy()
    d=lookup.loc[list(zip(u.trade_date,u.code))]
    u['p_D']=d.pct.to_numpy()
    u['amount_yi']=d.amount.to_numpy()/1e8
    u=u.merge(prefs,on=D,validate='m:1')
    u['stock_amt_pct']=(u.p_key+u.p_D)/2
    u['align']=np.exp(-abs(u.stock_amt_pct-u.pref_pct_20d)/u.iqr_20d.clip(lower=.10))
    u['score2']=u.score1/(u.tret*u.tvr)*(1-u[['p_key','p_D']].max(axis=1))
    u['score3']=u.score2*u['align']
    u=u.sort_values([D,'code'])
    for i,k in enumerate(['score','score1','score2','score3']):
        assert np.isfinite(u[k]).all()
        r=u.groupby(D)[k].rank(method='first',ascending=False).astype(int)
        if i==0 and 'rank0' in u:
            assert r.equals(u.rank0)
        u['rank'+str(i)]=r
    return u.sort_values([D,'rank0']).reset_index(drop=True)

def tickets(f):
    result=[]
    for a in range(4):
        k='rank'+str(a)
        u=f[f[k]<=10].sort_values([D,k]).copy()
        u['arm']=a
        u['position']=u[k]
        result.append(u)
    return pd.concat(result,ignore_index=True)

def screen(x,cal,dates):
    ns=original('20261214')
    line="ds=pd.bdate_range(end='2026-12-14',periods=30).strftime('%Y%m%d').tolist()"
    src=frozen('screen_method.txt').decode()
    assert src.count(line)==1
    definitions(src.replace(line,'ds=window[-30:]'),['bscreen'],ns)
    base=x.loc[x.trade_date.isin(dates)]
    eligible=base.loc[base.eligible].groupby(D).ts_code.apply(lambda v:sorted(v)).to_dict()
    pre=base.loc[ns['base'](base)]
    key=(x.close>x.open)&(100*(x.close/x.pre_close-1)>=4-1e-8)&(x.vr20>=1.5-1e-12)&(2*x.close>=x.high+x.low-1e-8)&(x.high>x.low)
    possible=key.groupby(x.ts_code).shift().groupby(x.ts_code).rolling(5).max().droplevel(0)
    pre=pre.loc[possible.reindex(pre.index).eq(1)]
    ids=set(pre.ts_code)
    print('pre',len(pre),len(ids),flush=True)
    raw=x[x.ts_code.isin(ids)]
    ns['packages']=lambda pool:raw['ts_code trade_date pre_close open high low close vol amount'.split()].itertuples(index=False,name=None)
    stock=ns['enrich'](ids)
    events=[]
    for d in dates:
        ns['window']=cal[:cal.index(d)+1]
        b=pre[pre.trade_date==d].set_index(C)
        bars={k:stock[k].loc[stock[k].day<=d] for k in b.index}
        sel,_=ns['bscreen'](b,bars)
        for i,z in sel.iterrows():
            t=bars[z.code].iloc[-1-z.days]
            assert t.day==z.day<d and t.key
            squeeze=1-z.amp/(16 if z.code.startswith(('30','68')) else 12)
            score1=t.ret*t.vr*t.clv*(squeeze/math.sqrt(z.vr5*z.vr20))
            assert math.isclose(score1/(1+min(abs(z.wdev),abs(z.ydev))),z.score,rel_tol=1e-12)
            events.append(dict(z,trade_date=d,rank0=i+1,score1=score1,clv=t.clv))
    return pd.DataFrame(events).drop(columns='name'),eligible

def generate(r,dates):
    end=dates[-1]
    q=history(r,end)
    lookup,prefs=percentiles(q[q.trade_date>='20260601'],dates)
    q=q[~q.ts_code.str.endswith('.BJ')].sort_values([C,D]).copy()
    q['adj_factor']=(q.groupby(C).close.shift()/q.pre_close).fillna(1.).groupby(q.ts_code).cumprod()
    f,eligible=screen(prepare(q,stats(r,end)),sorted(q.trade_date.unique()),dates)
    out=four(f,lookup,prefs)
    prefs['B']=prefs.trade_date.map(out.groupby(D).size()).fillna(0).astype(int)
    prefs['eligible']=prefs.trade_date.map(lambda d:len(eligible[d]))
    rng=np.random.default_rng(4801)
    random=np.full((512,len(dates),10),b'',dtype='S9')
    for i,d in enumerate(dates):
        pool=np.asarray(eligible[d],dtype='S9')
        n=min(10,prefs.B.iloc[i])
        random[:,i,:n]=pool[np.array([rng.choice(len(pool),n,replace=False) for _ in range(512)])]
    return out,prefs,random

if __name__=='__main__':
    r,days=bind()
    assert not (Z/'seal.json').exists()
    if sys.argv[1]=='pilot':
        a,p,z=generate(r,days[:5])
        csv(a,'pilot')
        csv(p,'pilot_days')
        np.save(Z/'pilot.npy',z)
        print(len(a),p)
    elif sys.argv[1]=='seal':
        a,p,z=generate(r,days[:82])
        for part,name in [(a,'pilot'),(p,'pilot_days')]:
            pilot=pd.read_csv(Z/(name+'.csv'),dtype={D:str,'day':str,'from_day':str})
            pd.testing.assert_frame_equal(part[part.trade_date<=days[4]],pilot,check_dtype=False,rtol=1e-10,atol=1e-10)
        assert np.array_equal(z[:,:5],np.load(Z/'pilot.npy'))
        t=tickets(a)
        assert len(t)==4*p.B.clip(upper=10).sum() and len(p)==82
        assert not t.duplicated([D,'arm','code']).any()
        assert p.trade_date.tolist()==days[:82] and (p.eligible>0).all()
        csv(a,'signals')
        csv(t,'tickets')
        csv(p,'calendar')
        np.save(Z/'random.npy',z)
        files={k:digest(Z/k) for k in ['signals.csv','tickets.csv','calendar.csv','random.npy']}
        source={k:digest(k) for k in ['persist048_data.py','persist048_signal.py','rank046.py','patterns.py','binding.py','archetype_data.py']}
        save(Z/'seal.json',dict(at=datetime.now().astimezone().isoformat(),plan=PLAN,files=files,
             pins=PINS,source=source,screen=__import__('hashlib').sha256(frozen('screen_method.txt')).hexdigest()))
        print(len(a),len(t),p.B.describe(),files,digest(Z/'seal.json'))
