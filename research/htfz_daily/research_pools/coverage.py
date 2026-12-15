"""Audit comparison coverage independently. Never add/drop a signal."""
import sys

import numpy as np
import pandas as pd

from astra import history
from binding import DATES, PACK, ROOT, S, checked, quotes, read, RECEIPT, save
from patterns import previous_white
import json


def coverage(day):
    assert day in DATES
    a=pd.read_csv(ROOT["X"]/f"A-{day}.csv",index_col="code")
    b=pd.read_csv(ROOT["X"]/f"BCD-{day}.csv",index_col="code")
    cube,codes,days,names,audit=history(day)
    ro,rh,rl,rc,v,m,fac,status,st=cube
    valid=((status==1)&(np.minimum.reduce([ro,rl,v,m,fac])>0)
           &(rh>=np.maximum(rc,ro))&(rl<=np.minimum(rc,ro)))
    clock=pd.to_datetime(days,format="%Y%m%d").to_numpy()
    bad_a=[]
    for j,(code,live) in enumerate(zip(codes,valid)):
        if code not in a.index or not a.at[code,"A_valid"]:
            continue
        i=np.flatnonzero(live)
        resets=np.flatnonzero(np.diff(clock[i])>np.timedelta64(30,"D"))+1
        seg=i[resets[-1] if len(resets) else 0:]
        # Last five possible T0s plus preceding 20-day cooldown: 114 observations for Y, 60 valid
        # distances in the lagged DNA window, exchange lag >=20.
        anchors=i[(i>=len(days)-26)&(i<len(days)-1)]
        if not len(anchors) or seg[0]>anchors[0] or np.count_nonzero(seg<=anchors[0]-20)<114+60-1:
            bad_a.append(code)
            continue
        # 033 overhead looks at the preceding 10 observed bars. The negative
        # body quantile needs 60 negative observations, not just 60 bars.
        adj=fac[j,seg]
        op,high,low,cl=(q[j,seg]*adj for q in (ro,rh,rl,rc))
        prev=np.r_[cl[0],cl[:-1]]
        tr=np.maximum.reduce([high-low,abs(high-prev),abs(low-prev)])
        tr[19]=tr[:20].mean()
        tr[:19]=np.nan
        atr=pd.Series(tr).ewm(alpha=.05,adjust=False).mean().to_numpy()
        with np.errstate(invalid="ignore",divide="ignore"):
            bm=(cl-op)/np.r_[np.nan,atr[:-1]]
        valid_neg=np.isfinite(bm)&(bm<0)
        count=np.r_[0,np.cumsum(valid_neg)]
        first=seg.searchsorted(anchors[0])-10
        end=seg.searchsorted(seg[first:]-20,side="right")
        obs=count[end]-count[np.maximum(0,end-250)]
        if obs.min()<60 or not (atr[113:]>0).all():
            bad_a.append(code)
    dates=sorted(d for d in PACK if d<=day)[-30:]
    pool=set(b.index)
    raw=pd.concat([quotes(d,pool) for d in dates])
    c=raw.pivot(index="code",columns="day",values="c").reindex(index=b.index,columns=dates)
    p=raw.pivot(index="code",columns="day",values="prev").reindex(index=b.index,columns=dates)
    continuous=c.notna().all(axis=1)&(p/c.shift(axis=1)-1).abs().iloc[:,1:].le(1e-5).all(axis=1)
    receipt=read(S/f"receipts/a-{day}.json")
    pin=RECEIPT["source"][day]["selector_sha256"]
    manifest=json.loads(checked(receipt["selector"],pin).split(b"\n",1)[1])
    w=previous_white(manifest,dates[-6:-1],pool)
    missing=[]
    for code in b.index[continuous]:
        known=[]
        for d in dates[-6:-1]:
            h=w.get((code,d))
            known.append(h["zge_white_line"] if h and abs(h["close"]-c.at[code,d])<1e-5 else np.nan)
        below=c.loc[code,dates[-6:-1]].to_numpy()<np.array(known)
        if not np.isfinite(known[-1]) or (not below.any() and not np.isfinite(known).all()):
            missing.append(code)
    bad=b.index[~continuous].tolist()
    blocked={"A":bad_a,"B":bad,"D":sorted(set(bad+missing))}
    for k,vals in blocked.items():
        tab=a if k=="A" else b
        print(day,k,"incomplete",len(vals),"removed_controls",int(tab.loc[vals,k+"_valid"].sum()),
              "selected",tab.loc[vals].index[tab.loc[vals,k]].tolist(),flush=True)
        assert not tab.loc[vals,k].any()
    save(ROOT["X"]/f"complete-{day}.json",blocked)


if __name__=="__main__":
    for day in DATES:
        coverage(day)
