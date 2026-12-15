"""Raw limits, forward-only price chain and stable 2026 calendar."""
import numpy as np
import pandas as pd
from guard import table,sha,SRC

PLAN='31526d01850c95737efa8770d3fbd432e82eb9ff1c04eb945ab2526e55da4b19'
K=['trade_date','ts_code']
def lag(x,n=1):
    return x.shift(n)

def load(end='20261215'):
    assert sha(SRC/'PLAN.md')==PLAN
    q=table('quotes',K+['open','high','low','close','pre_close','vol'])
    mv=table('market_value',K+['circ_mv','board_id'])
    status=table('status',K+['st_flag','trade_status'])
    f=q[q.trade_date<=end].merge(mv,on=K,how='left',validate='1:1').merge(status,on=K,how='left',validate='1:1')
    assert not f.duplicated(K).any() and len(f[f.trade_date==end])>5000
    assert f[['open','high','low','close','pre_close','vol']].gt(0).all().all()
    f['cap']=f.groupby('trade_date').circ_mv.rank(pct=True)
    f['pct']=np.select([f.board_id.eq(4),f.board_id.isin([2,3]),f.st_flag.eq(1).fillna(False).astype(bool)&f.trade_date.lt('20260706')],[30,20,5],10)
    f['ok']=f.trade_status.eq(1).fillna(False)
    f['bm']=f.board_id.isin([0,1,2,3])&f.ok&f.st_flag.eq(0).fillna(False)&f.cap.le(.8)
    f['ret']=f.close/f.pre_close-1
    f['up']=np.floor(f.pre_close*(100+f.pct)+.50000001)/100
    f['dn']=np.floor(f.pre_close*(100-f.pct)+.50000001)/100
    f['buy']=f.ok&(f.open<f.up-1e-8)
    f['sell_o']=f.ok&(f.open>f.dn+1e-8)
    f['sell_c']=f.ok&(f.close>f.dn+1e-8)
    f['limit']=f.close>=f.up-1e-8
    f['top']=f.sort_values(K).groupby('trade_date').ret.rank(ascending=False,method='first')
    f=f.sort_values(['ts_code','trade_date'])
    prev=f.groupby('ts_code').close.shift()
    f['factor']=(prev/f.pre_close).fillna(1).groupby(f.ts_code).cumprod()
    f['index']=(1+f.ret.where(f.bm).groupby(f.trade_date).mean()).cumprod().reindex(f.trade_date).to_numpy()
    days=sorted(f.trade_date.unique())
    assert days[0]=='20260105' and (end!='20261215' or len(days)==230)
    codes=sorted(f.ts_code.unique())
    def mat(k):
        return f.pivot(index='trade_date',columns='ts_code',values=k).reindex(index=days,columns=codes)
    a={k:mat(k).eq(True).fillna(False).astype(bool) for k in ('bm','buy','sell_o','sell_c','limit','ok')}
    for k in ('open','high','low','close','pre_close','vol','index','factor','top','cap'):
        a[k]=mat(k).astype(float)
    for k in ['open','high','low','close']:
        a[k[0]]=a[k]*a['factor']
    assert (a['bm'].sum(axis=1)>3000).all()
    return a,days,codes

if __name__=='__main__':
    a,days,codes=load()
    print(len(days),days[139],days[209],days[-21],len(codes),a['bm'].sum().sum(),a['top'].le(200).sum().sum())
    print(table('names',['ts_code','name']).shape)
