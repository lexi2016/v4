from QGQM_171_reader import *
x=source(['trade_date','ts_code','is_st_snapshot','amount','volume','open','high','low','close','pre_close','is_limit_down_est','J']+native,start='20240101',stop='20261030')
x['eligible']=x.is_st_snapshot.eq(0)&(x.amount>=45e6)&(x.volume>0)&(x.open>0)&(x.close>0)&(x.low>0)&(x.high>=x.low)&(x.pre_close>0)
x['native']=x[native[:4]].eq(1).any(axis=1)
x['native_ok']=x.native&x.eligible
x['st_na']=x.is_st_snapshot.isna()
x['st_zero']=x.is_st_snapshot.eq(0)
x['down_na']=x.is_limit_down_est.isna()&x.eligible
x['armed']=x[native[:3]].eq(1).any(axis=1)&x.eligible
x['nonzero_line']=(x.zge_white_line>0)&(x.zge_yellow_line>0)
x['J_na']=x.J.isna()
z=x.groupby('trade_date')[['eligible','native','native_ok','st_na','st_zero','down_na','armed','nonzero_line','J_na']].sum()
z['n']=x.groupby('trade_date').size()
z.to_csv(T/(P+'daily_coverage.csv'))
print(z.tail(8).to_string(),flush=True)
print(z.loc['20240626':'20240712'].to_string(),flush=True)
f=pd.read_csv(T/'private/outcomes.csv')
assert z.native_ok.sum()==(f.group=='ALL').sum()
assert z.armed.sum()==(f.b123&(f.group=='ALL')).sum()
