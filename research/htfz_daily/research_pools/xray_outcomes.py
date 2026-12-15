"""Outcomes can only be joined after 044 signal-side sealing; no decisions are changed."""
from pathlib import Path
import os
import numpy as np
import pandas as pd

SEAL='dd474d67c1173b831d6832a7a55fac52df3e843d7b18b0c9c4ac1301909a3de2'
EVAL='c1f4982275d3ac82aa2079ea21e68ecde8adbae6fceef95d0387993039dd9861'
T=[1,3,5,10,20]
KEY=['trade_date','ts_code']


def first(mask):
    idx=np.flatnonzero(mask)
    return int(idx[0]+1) if len(idx) else np.nan


def path(x):
    c=x.close.to_numpy()
    p=x.pre_close.to_numpy()
    o=x.open.to_numpy()
    w=x.W.to_numpy()/x.adj_factor.to_numpy()
    y=x.Y.to_numpy()/x.adj_factor.to_numpy()
    assert len(c)==20 and np.isfinite(c+p+o).all()
    wealth=np.cumprod(np.r_[c[0]/o[0],c[1:]/p[1:]])
    overnight=np.r_[0.,wealth[:-1]*(o[1:]/p[1:]-1)]*100
    intra=np.r_[100*(c[0]/o[0]-1),wealth[:-1]*(c[1:]-o[1:])/p[1:]*100]
    net=100*(wealth-1)-.75
    assert np.isclose(overnight.sum()+intra.sum()-.75,net[-1])
    weak=~x['on'].to_numpy(dtype=bool)
    down_w=c<w
    down_y=c<y
    info=dict(first_white=first(down_w),first_yellow=first(down_y),
              first_white2=first(np.r_[False,down_w[1:]&down_w[:-1]]),
              first_cata=first(wealth<=.85+1.e-12),first_weak=first(weak),
              first_bad=first(weak&down_w),first_s1=first(x.s1.to_numpy()&x.r60.ge(.5).to_numpy()),
              overnight=overnight.sum(),intraday=intra.sum(),min_gross=100*(wealth.min()-1))
    for day in T:
        info['day'+str(day)]=net[day-1]
        for k,v in [('w',down_w),('y',down_y),('weak',weak),('sync',down_w&weak),
                    ('cut',wealth<=.85+1.e-12)]:
            info[f'{k}{day}']=bool(v[:day].any())
    return info


def distribution(x):
    x=x.copy()
    x['bull']=x.net20.ge(50)
    x['hole']=x.net20.le(-15)
    x['double']=x.net20.ge(100)
    x['green']=x.stage.eq(1).where(x.stage.notna())
    x['both']=x.brick19.astype('boolean') & x.trend_push.astype('boolean')
    x['above']=x.wy.gt(0).where(x.wy.notna())
    x['rising']=x.ysign.gt(0).where(x.ysign.notna())
    x['wave_ok']=x.proof.eq(1).where(x.proof.notna() & x.proof.ne(-2))
    x['switch']=x.b60-x.m5
    return x


def main():
    from archetype_data import bind,Z,LAST,digest,read,save
    from xray_features import environment,HISTORY
    from archetypes import features
    j=Path(os.environ['J'])
    assert digest(j/'decisions.json')==SEAL
    a=read(j/'decisions.json')
    assert a['source']==digest('xray_features.py') and digest(j/'decisions.csv')==a['decisions']
    assert digest(Z/'eval.json')==EVAL
    assert digest(Z/'observations.csv')==read(Z/'eval.json')['outputs']['observations']
    d=pd.read_csv(j/'decisions.csv',dtype={'trade_date':str})
    e=pd.read_csv(Z/'observations.csv',dtype={'trade_date':str,'entry_day':str,'end20':str})
    x=d.merge(e[e.group=='主升加速'][KEY+['entry_day','end20','net20','net1','net5','status20']],
              on=KEY,how='left',validate='1:1')
    assert len(x)==3626 and x.net20.count()==3598 and x.net20.ge(50).sum()==113
    assert x.loc[x.net20.ge(50),'ts_code'].nunique()==40 and x.net20.ge(100).sum()==18
    r,dates=bind()
    bars,b,_=environment(r,dates,LAST,turn=False)
    np.testing.assert_allclose(b.b60.loc[x.trade_date],x.b60,rtol=0,atol=1e-10)
    bycode=bars[bars.ts_code.isin(d.ts_code)].groupby('ts_code')
    result=[]
    for code,g in x[x.net20.notna()].groupby('ts_code'):
        y=bycode.get_group(code).reset_index(drop=True)
        line=features(y)
        hist=y.join(line[['W','Y','s1','r60']]).set_index('trade_date').join(b[['on']])
        for row in g.itertuples():
            i=dates.index(row.trade_date)
            t=dates[i+1:i+21]
            assert t[0]==row.entry_day and t[-1]==row.end20
            info=path(hist.loc[t])
            assert np.isclose(info['day20'],row.net20,rtol=0,atol=1e-8)
            result.append(dict(trade_date=row.trade_date,ts_code=code,**info))
    z=distribution(x.merge(pd.DataFrame(result),on=KEY,validate='1:1'))
    assert len(z)==3598
    z.to_csv(j/'outcomes.csv',mode='x',index=False)
    save(j/'linked.json',dict(locked_signals=SEAL,locked_outcomes=EVAL,calc=digest(__file__),
       outcomes=digest(j/'outcomes.csv'),all_reconciled=len(z),rows_omit=int(x.net20.isna().sum()),
       omitted=x[x.net20.isna()].status20.value_counts().to_dict(),max_date=LAST,
       bull=int(z.bull.sum()),double=int(z.double.sum()),fail=int(z.hole.sum())))
    print(read(j/'linked.json'))
    print(z.groupby('stage')[['net20','bull','hole','double']].agg({'net20':['size','mean'],'bull':'sum','hole':'sum','double':'sum'}))


if __name__=='__main__':
    main()
