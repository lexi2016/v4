"""Evaluate the locked three-account family on existing DEV ledgers only."""
import json,sys,math
from statistics import NormalDist
from pathlib import Path
import numpy as np
import pandas as pd

if not __debug__:raise RuntimeError('normal mode required')
N=NormalDist()
def stats(x):
    n=len(x); a=x-x.mean()
    lrv=a@a/n+2*sum((1-j/41)*(a[:-j]@a[j:])/n for j in range(1,41))
    if lrv<=0:return None,None,None
    t=x.mean()*math.sqrt(n/lrv)
    start=np.random.default_rng(6901).integers(n,size=(9999,23))
    cs=np.r_[0.,np.cumsum(np.tile(a,2))]
    b=(cs[start[:,:22]+40]-cs[start[:,:22]]).sum(1)+cs[start[:,-1]+23]-cs[start[:,-1]]
    return t,2*N.cdf(-abs(t)),(1+(b>=x.sum()).sum())/10000

def moment(series):
    x=series-series.mean()
    z=x/np.std(series)
    return series.mean()/np.std(series,ddof=1),np.mean(z**3),np.mean(z**4)

def run(roots):
    panels=[];arms=[]
    for root in roots:
        path=root/'dev/stats'
        d,m,f,z=[pd.read_csv(path/(k+'.csv')) for k in ('daily','master','fills','positions')]
        assert d.date.between('2018-01-02','2021-12-28').all() and f.code.str.startswith('HK.').all()
        assert d.groupby(['tag','ticks']).size().eq(903).all()
        order=d[d.ticks==5].pivot(index='date',columns='tag',values='nav')
        nav=np.vstack([np.full(len(order.columns),1e8),order.values])
        arithmetic=nav[1:]/nav[:-1]-1
        log=np.diff(np.log(nav),axis=0)
        series={}
        for j,name in enumerate(order.columns):
            series[name]=(log[:,j],*moment(arithmetic[:,j]))
            if name not in ('F1','BM0'):arms.append(series[name][1])
        panels.append((d,m,f,z,series,order))
    assert len(arms)==15
    gamma=.5772156649015329
    hurdle=np.std(arms,ddof=1)*((1-gamma)*N.inv_cdf(1-1/15)+gamma*N.inv_cdf(1-1/(15*math.e)))
    d,m,f,z,series,order=panels[-1]
    for *_,old in panels[:-1]:
        pd.testing.assert_frame_equal(order[['BM0','F1']],old[['BM0','F1']])
    rows=[]
    for tag in ['BM0','F1','COMBO','H60','H80','MONTH']:
        daily,master,fills,lots,returns,_=panels[2 if tag=='COMBO' else -1]
        def pick(a):return a[(a.tag==tag)&(a.ticks==5)]
        book=pick(daily);lot=pick(lots);r=pick(master).iloc[0]
        p=(lot.sale+lot.mv-lot.cost-lot.carry).groupby(lot.code).sum().sort_values(ascending=False)
        assert p.sum()==book.nav.iloc[-1]-100000000
        ret1=master[(master.tag==tag)&(master.ticks==1)].total.iloc[0]
        y,sr,sk,ku=returns[tag]
        dsr=N.cdf((sr-hurdle)*math.sqrt(len(y)-1)/math.sqrt(1-sk*sr+(ku-1)*sr**2/4))
        row=dict(tag=tag,T1=ret1,T5=r.total,DD=r.mdd,exposure=r.exposure,names=book.held.mean(),
                 turnover=r.turnover,effective=r.turnover/r.exposure,retention=r.total/ret1,
                 buys=r.buys,fills=r.fills,top5=' '.join(p.head().index),
                 sr_daily=sr,skew=sk,kurtosis=ku,dsr=dsr,dsr_threshold=hurdle)
        for k in [1,3,5]:row['ex'+str(k)]=(p.sum()-p.head(k).sum())/1e8
        for base in ['F1','BM0','absolute']:
            delta=y-(returns[base][0] if base!='absolute' else 0.)
            row.update({key+'_'+base:v for key,v in zip(('NW_t','NW_p','block_p'),stats(delta))})
        row['gate']=row['exposure']>=.4 and row['names']>=4 and row['ex3']>=.05
        rows.append(row)
    out=roots[-1]/'dev'
    table=pd.DataFrame(rows).set_index('tag')
    holm=pd.read_csv(out/'stats/holm.csv').set_index('tag')
    assert np.allclose(table.loc[holm.index,'block_p_F1'],holm.p5)
    assert table.loc[holm.index,'gate'].sum()==0
    table.to_csv(out/'verdict.csv',float_format='%.10f')
    print(table[['T1','T5','DD','exposure','names','turnover','effective','retention','ex1','ex3','NW_t_F1','NW_p_F1','block_p_F1','dsr','gate']].round(5).to_string())
    month=f[f.tag=='MONTH']
    days=pd.to_datetime(order.index)
    assert all(days[t].month!=days[t+1].month for t in month.issued)
    print('MONTH issued at month end',len(month),'delayed fills',sum(month.t!=month.issued+1))
    print('daily control NAV identical across five runs',len(order))
if __name__=='__main__':run(list(map(Path,sys.argv[1:])))
