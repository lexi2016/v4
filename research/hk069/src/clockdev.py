import datetime as dt
import numpy as np, pandas as pd, hashlib
from collections import defaultdict
from features import *
def next_date(s):
    return str(dt.date.fromisoformat(str(s))+dt.timedelta(days=1))

def permission(days,codes,events):
    """For each channel activate only after BOTH publication and legal effectiveness.
    Late articles cannot revise past slices. A known tie with distinct actions blocks.
    """
    codeidx={c:i for i,c in enumerate(codes)}
    paths=defaultdict(list)
    for e in events:
        ch,c,eff,pub=(e[k] for k in ('channel','code','effective','published'))
        if not eff or not pub or c not in codeidx or ch not in ('SH','SZ'):continue
        if ch=='SH' and eff<'2018-01-01':continue
        known=max(eff,next_date(pub))
        i=int(days.searchsorted(known))
        if i<len(days):paths[(codeidx[c],ch)].append((i,eff,e['action']))
    buy=np.zeros((len(days),len(codes)),np.uint8)
    sell=np.zeros_like(buy)
    conflict=0
    for (j,ch),changes in paths.items():
        state=set()
        eff=''
        bit=1 if ch=='SH' else 2
        # Only activation time orders the updates, never an unseen successor.
        last=0
        for i,d,action in sorted(changes)+[(len(days),'','')]:
            if i>last:
                if state=={'BUY'}:buy[last:i,j]|=bit
                if state in ({'BUY'},{'SELL'}):sell[last:i,j]|=bit
                if len(state)>1:conflict+=i-last
            if d>eff:state={action};eff=d
            elif d==eff:state.add(action)
            last=i
    return buy,sell,conflict

def ages(days,codes,facts):
    # A listing fact is first observable at its actual panel D0. Conflicts veto
    # prospectively only, including conflicting records first seen together.
    first={}
    out=np.full((len(days),len(codes)),np.nan)
    for c,seen,listed in facts:
        if not seen or not listed or listed>seen or listed<'1970-01-01':continue
        k=(c,listed)
        first[k]=min(first.get(k,seen),seen)
    by=defaultdict(list)
    for (c,d),v in first.items():by[c].append((v,d))
    count=0
    for j,c in enumerate(codes):
        entries=sorted(by.get(c,[]))
        if not entries:continue
        seen,listed=entries[0]
        lo=days.searchsorted(seen)
        hi=days.searchsorted(entries[1][0]) if len(entries)>1 else len(days)
        if hi<len(days):count+=1
        out[lo:hi,j]=(days[lo:hi].astype('datetime64[D]')-np.datetime64(listed,'D')).astype(int)
    return out,count

def shift_cells(frame):
    # Only members of the complete, ex-ante profile universe supply donors.
    amed=frame.adv.median()
    rmed=frame.a.median()
    out={}
    for _,grp in frame.groupby([frame.adv>=amed,frame.a>=rmed]):
        c=sorted(grp.index)
        for k,x in enumerate(c):out[x]=(c[(k+1)%len(c)] if len(c)>1 else '')
    return out

def profile(q,i):
    eligible=q.cohort[i]&(q.streak[i]>=101)&(q.gn[i]>=80)&np.isfinite(q.r60[i])
    ind=np.flatnonzero(eligible)
    if not len(ind):return pd.DataFrame(),{}
    # Inside the 100 completed HK days T-100..T-1, ninety-six 5-day draws.
    b=np.quantile(q.draw[i-96:i,ind],.8,axis=0)
    df=pd.DataFrame(dict(adv=q.adv[i,ind],a=q.r60[i,ind],G=q.g100[i,ind],Z=q.z100[i,ind],
                         b=b),index=q.codes[ind]).dropna()
    df['g']=df.G.rank(method='average',pct=True)
    df['z']=df.Z.rank(method='average',pct=True)
    return df,shift_cells(df)

def prep(q):
    prepare(q)
    q.draw=1-ratio(q.c,roll(q.c,5,'max'))
    q.g100=roll(lag(q.gap),100,'mean',80)
    q.gn=roll(lag(np.isfinite(q.gap).astype(float)),100,'sum')
    q.z100=roll(lag((q.ret==0).astype(float)),100,'mean')
    return q

