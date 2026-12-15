"""Causal structural tags. Search backward only as specified in ARCHETYPES.md."""
import numpy as np
import pandas as pd

TAGS = ['未归类','破底反转','主升加速','温和蓄势','资料待核']


def features(raw):
    x=raw.copy()
    # Scale only by the contemporaneous cumulative factor; ratios, not values
    # rebased to the last date of the study, are used in all comparisons.
    for c in ['open','high','low','close']:
        x[c]=raw[c]*raw.adj_factor
    c,o,h,l,v=x.close,x.open,x.high,x.low,x.vol
    x['W']=c.ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean()
    x['Y']=sum(c.rolling(n).mean() for n in (14,28,57,114))/4
    x['ma5']=c.rolling(5).mean()
    x['v5']=v/v.rolling(5).mean()
    x['v20']=v/v.rolling(20).mean()
    ret=100*(raw.close/raw.pre_close-1)
    x['change']=ret
    x['key']=(o<c)&(ret>=4-1e-8)&(x.v20>=1.5)&(h>l)&(2*c>=h+l-1e-8)
    x['brk']=x.key & (c>h.shift().rolling(20).max())
    x['r60']=c/c.shift(60)-1
    x['s1']=(h>=.95*h.rolling(20).max()) & (x.v20>=2) & (
        (ret<=-4+1e-8) | ((h>l)&(h-np.maximum(o,c)>=.35*(h-l)-1e-10)&(2*c<=h+l)))
    x['end_s1']=x.s1 & (x.r60>=.5)
    return x


def last_true(a):
    idx=np.flatnonzero(a.to_numpy())
    return None if len(idx)==0 else int(a.index[idx[-1]])


def turn(x,t):
    for r in [t,t-1]:
        a,b=x.iloc[r-1],x.iloc[r]
        bull=b.close>b.open and b.close>=a.close
        wick=min(b.close,b.open)-b.low
        tail=wick>0 and wick>=abs(b.close-b.open) and 2*b.close>=b.high+b.low
        if not (bull or tail):
            continue
        k=last_true(x.key.iloc[r-15:r])
        levels=[('黄线',a.Y,b.Y,x.Y.iat[t])]
        if k is not None:
            levels.insert(0,('关键低',x.low.iat[k],x.low.iat[k],x.low.iat[k]))
        for line,prior,now,end in levels:
            if (a.close<prior or b.low<now) and b.close>=now and x.close.iat[t]>=end:
                return True, dict(reclaim_day=b.trade_date,reclaim_line=line,
                    spring_key=x.trade_date.iat[k] if line=='关键低' else '',
                    reclaim_price=now/b.adj_factor,breach='昨收失守' if a.close<prior else '盘中跌穿',
                    reclaim_bar='阳线收复' if bull else '下影收复')
    return False,{}


def push(x,t):
    k=last_true(x.brk.iloc[t-10:t])
    if k is None:
        return False,{}
    a,b=x.iloc[t-1],x.iloc[t]
    after=x.iloc[k+1:t+1]
    h=x.iloc[k:t+1]
    info=dict(break_day=x.trade_date.iat[k],s1_any=bool(h.s1.any()),s1_high=bool(h.end_s1.any()))
    contact=after.tail(2)
    held=(after.close>=np.minimum(after.W,after.ma5)).all()
    touch=(contact.low<=np.maximum(contact.W,contact.ma5)).any()
    ok=held and b.close>=(x.open.iat[k]+x.close.iat[k])/2 and b.close>=b.Y and (
        b.ma5>a.ma5 or b.W>a.W) and (touch or b.close>=a.close) and not info['s1_high']
    return bool(ok),info


def build(x,t):
    k=t-1-int(np.argmax(x.close.iloc[t-5:t].to_numpy()[::-1]))
    prior=x.iloc[k-9:k-4]
    wave=x.iloc[k-4:k+1]
    after=x.iloc[k+1:t+1]
    up=wave.vol[wave.close>wave.open]
    down=wave.vol[wave.close<wave.open]
    mean=wave.vol.mean()
    info=dict(wave_start=wave.trade_date.iat[0],wave_end=wave.trade_date.iat[-1],
              wave_ratio=mean/prior.vol.mean(),pull_ratio=after.vol.mean()/mean)
    ok=(wave.close.iat[-1]>wave.open.iat[0] and mean>prior.vol.mean() and len(up)>=2
        and up.mean()>(down.mean() if len(down) else 0) and after.vol.mean()<mean
        and x.vol.iat[t]<mean and x.close.iat[t]<wave.close.iat[-1]
        and after.close.min()>=wave.low.min() and x.close.iat[t]>=x.Y.iat[t])
    return bool(ok),info


def tag(x,t):
    b=x.iloc[t]
    info=dict(white=b.W/b.adj_factor,yellow=b.Y/b.adj_factor,vr5=b.v5,vr20=b.v20,
              r60_pct=b.r60*100,close=b.close/b.adj_factor)
    if t<115 or x.Y.iloc[t-2:t+1].isna().any() or x.r60.iloc[t-10:t+1].isna().any():
        return dict(info,group=TAGS[4],raw_tags='UNKNOWN')
    flags=[]
    for i,fn in enumerate((turn,push,build),1):
        hit,detail=fn(x,t)
        info.update(detail)
        if hit:
            flags.append(i)
    return dict(info,group=TAGS[flags[0] if flags else 0],
                raw_tags='|'.join(map(str,flags)) if flags else '0')
