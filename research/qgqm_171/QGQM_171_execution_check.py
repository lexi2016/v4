"""Independent equality/limit flags at actual opening and exit with the original paths."""
from QGQM_171_reader import *
x=source('trade_date ts_code is_st_snapshot open high low close volume pre_close pct_chg is_limit_down_est limit_up_price_est is_one_word_limit_up_est price_limit_pct_est'.split(),start='20240711')
f=pd.read_csv(T/'private/outcomes.csv',float_precision='round_trip')
f=f[f.group.eq('ALL')].copy()
x.trade_date=x.trade_date.astype(int)
x=x.set_index(['trade_date','ts_code'])
rows=[]
for key in ['entry_day','exit2','exit5']:
    y=f.dropna(subset=[key]).join(x,on=[key,'ts_code'],validate='m:1')
    one=(y.high==y.low)&(y.open==y.close)&(y.open==y.high)
    traded=y.status.eq('FILLED')
    y['flat_negative']=one&(y.pct_chg<0)
    y['flag_down']=one&y.is_limit_down_est.eq(1)
    y['potential_st']=one&(y.pct_chg<=-4.5)
    y['one_up']=y.is_one_word_limit_up_est.eq(1)
    y['open_up']=y.open.ge(y.limit_up_price_est)&y.limit_up_price_est.gt(0)
    rate=np.where(y.ts_code.str.startswith(('30','68')),.2,.1)
    y['aligned']=abs(y.limit_up_price_est-y.pre_close*(1+rate))<=.00500001
    y['aligned_open_up']=y.open_up&y.aligned
    y['mismatched_open_up']=y.open_up&~y.aligned
    y['near_5pct']=((y.open-1.05*y.pre_close).abs()<=.00500001)&(rate==.1)
    y['flag5']=y.price_limit_pct_est.eq(5)
    for scope,sub in [('all_native',y),('Ref_B123',y[y.b123]),('A1',y[y.b123&y.A1]),('A2',y[y.b123&y.A2])]:
        z=sub[sub.status.eq('FILLED')]
        rows.append(dict(key=key,scope=scope,filled=len(z),st_missing=z.is_st_snapshot.isna().sum(),
                         st=z.is_st_snapshot.eq(1).sum(),**z[['flat_negative','flag_down','potential_st','one_up','open_up','aligned_open_up','mismatched_open_up','near_5pct','flag5']].sum().to_dict()))
    if key=='entry_day':
        print(y[traded & y.open_up][['open','pre_close','limit_up_price_est','price_limit_pct_est']].head())
        print('reject other',int((y.status.eq('UNBUYABLE_LIMIT_UP')&~y.open_up).sum()))
    else:
        print(y[traded & y.flat_negative][['pct_chg','is_limit_down_est','is_st_snapshot']].head())
print(pd.DataFrame(rows).to_string(index=False))
pd.DataFrame(rows).to_csv(T/(P+'limit_check.csv'),index=False)
