"""Static upper bound on affected random paths, no changes or new portfolio replay."""
import numpy as np
import pandas as pd
from persist048_data import Z,KEY,D,TAIL,bind,stats,save
from persist048_eval import market

def review():
    r,days=bind()
    s=stats(r,TAIL)
    q=market(r,days)
    u=s[s.trade_status.eq(1)].merge(q,on=KEY)
    flag=(u.st_flag==1)&~u.ts_code.str.startswith(('30','68'))&(u.trade_date>='20260706')
    pct=np.where(u.ts_code.str.startswith(('30','68')),20,np.where(u.st_flag.eq(1),5,10))
    dn=np.floor(u.pre_close*(100-pct)+.50000001)/100
    up=np.floor(u.pre_close*(100+pct)+.50000001)/100
    down10=np.floor(u.pre_close*90+.50000001)/100
    up10=np.floor(u.pre_close*110+.50000001)/100
    def keys(cond):
        return set(map(tuple,u.loc[cond,KEY].values))
    opening=keys(flag&(u.open>=up-1e-8)&(u.open<up10-1e-8))
    pending=keys(flag&(u.open<=dn+1e-8)&(u.open>down10+1e-8))
    closing=keys(flag&(u.close<=dn+1e-8)&(u.close>down10+1e-8))
    normal=keys(u.close>dn+1e-8)
    b=set(map(tuple,s[s.st_flag==1][KEY].values))
    orders=pd.read_csv(Z/'orders.csv',dtype={'try_day':str,'exit_day':str})
    st=sum(any((d,z.code) in b for d in days if z.try_day<=d<=z.exit_day)
           for z in orders[orders.result=='buy'].itertuples())
    assert st==0
    paths=pd.read_csv(Z/'random_paths.csv')
    draw=np.load(Z/'random.npy').astype('U9')
    out=[]
    for h in [5,20]:
        for protect in [True,False]:
            entries=set()
            sales=set()
            for i,d in enumerate(days[:82]):
                for c in set(draw[:,i,:].flatten())-{''}:
                    entry=(days[i+1],c) in opening
                    due=(days[i+h],c)
                    sell=due in closing or (protect and any((dt,c) in pending for dt in days[i+2:i+h+1]))
                    if due not in normal:
                        sell=sell or any((dt,c) in pending for dt in days[i+h+1:])
                    if entry or sell:
                        ids=np.where((draw[:,i,:]==c).any(axis=1))[0]
                        if entry:
                            entries.update(ids)
                        if sell:
                            sales.update(ids)
            subset=paths[(paths.h==h)&(paths.stop_on==protect)]
            mask=(subset.path.isin(entries)&subset.open_limit_up.gt(0))|(subset.path.isin(sales)&subset.blocked.gt(0))
            out.append(dict(h=h,stop=protect,possible=int(mask.sum()),path_ids=subset.path[mask].tolist(),
                            random_floor_pct=(subset.ret_pct+100).where(~mask,0).mean()-100))
    save(Z/'limits.json',dict(arm_st=st,upper_bounds=out))
    print(out)

if __name__=='__main__':
    review()
