"""Causal first pullback after confirmed F1 breakout. HK sessions, not calendar days."""
from collections import defaultdict
from dataclasses import replace
import numpy as np
import pandas as pd

def patterns(q,i,j):
    start=i-int(q.streak[i,j])+1
    c=pd.Series(q.c[start:i+1,j])
    ema=lambda x:x.ewm(span=10,adjust=False).mean()
    white=ema(ema(c))
    yellow=sum(c.rolling(n).mean() for n in (14,28,57,114))/4
    low=pd.Series(q.l[start:i+1,j]).rolling(9).min()
    high=pd.Series(q.h[start:i+1,j]).rolling(9).max()
    rsv=100*(c-low)/(high-low).clip(lower=.01)
    smooth=lambda x:x.ewm(alpha=1/3,adjust=False).mean()
    k=smooth(pd.Series([50.,*rsv.iloc[8:]]))
    osc=3*k-2*smooth(k)
    return white.iloc[-1],yellow.iloc[-1],osc.iloc[-1],osc.iloc[-2]

def delay(q,orders,out):
    service={i:t for t,i in enumerate(q.si)}
    log=[]; delayed=defaultdict(list); original={}
    for block in orders.values():
        for s in block:
            j=q.index[s.code]
            base=q.si[s.t]
            start_j=patterns(q,base,j)[2]
            for i in range(base+1,min(base+11,q.si[-1]+1)):
                t=service.get(i)
                if not q.valid[i,j] or q.l[i,j]<q.l[base,j]:
                    log.append((s.key,i-base,t,'BROKEN_OR_INVALID'));break
                if t is None:continue
                if q.rank[t,j]<.5:
                    log.append((s.key,i-base,t,'RS_EXIT'));break
                channel=s.ch&int(q.flags[i,j])
                if not channel or not np.isfinite(q.rank[t,j]):continue
                w,y,now,prev=patterns(q,i,j)
                close=q.c[i,j]
                shrink=q.v[i,j]<min(q.v[base,j],q.v[i-5:i,j].mean())
                support=any(abs(q.l[i,j]/x-1)<=.02 and close>=x for x in (w,y))
                stable=prev<start_j and now>=prev and close>=q.c[i-1,j]
                touch=support and 2*close>=q.l[i,j]+q.h[i,j]
                passed=w>=y and shrink and (touch or stable)
                log.append((s.key,i-base,t,'ENTER' if passed else 'WAIT',w,y,now,prev,shrink,touch,stable))
                if passed:
                    assert (t,s.code) not in original
                    original[t,s.code]=s.t
                    delayed[t].append(replace(s,t=t,ch=channel,close=close))
                    break
    pd.DataFrame(log,columns='signal lag t action white yellow J prior_J shrink touch stable'.split()).to_csv(out/'delays.csv',index=False)
    q.original=original
    return delayed
